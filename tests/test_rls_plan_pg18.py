"""Prueba mínima en PostgreSQL 18 de lectura y escritura cruzadas con el SQL del plan RLS.

NO corre en CI ni en local por defecto: solo con ``NK_PG18_TEST_DSN`` apuntando a una base
DESECHABLE de PG18 y ``psql`` en el PATH. La conexión necesita poder crear roles (superusuario de
la base de pruebas). Todo va en una transacción que termina en ROLLBACK: los roles, el esquema,
las concesiones de la fixture y los datos sintéticos no quedan. Las concesiones son solo de la
fixture; el plan no concede nada.

    NK_PG18_TEST_DSN=postgresql://.../scratch python -m pytest tests/test_rls_plan_pg18.py -v
"""

import os
import shutil
import subprocess

import pytest

from nickname_common.rls_plan import RoleScope, TableContract, downgrade_sql, upgrade_sql

DSN = os.environ.get("NK_PG18_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN or not shutil.which("psql"),
                                reason="requiere NK_PG18_TEST_DSN (PG18 desechable) y psql")

CONTRACT = TableContract("prueba", "nk_rls_t", "aprobacion",
                         (RoleScope("nk_rls_t_a", frozenset({12})), RoleScope("nk_rls_t_b", frozenset({2}))),
                         "tests/test_rls_plan_pg18.py")

SETUP = """
BEGIN;
DO $$ BEGIN
  IF current_setting('server_version_num')::int < 180000 THEN RAISE EXCEPTION 'se requiere PostgreSQL 18'; END IF;
END $$;
CREATE ROLE nk_rls_t_owner NOLOGIN;
CREATE ROLE nk_rls_t_a NOLOGIN NOBYPASSRLS;
CREATE ROLE nk_rls_t_b NOLOGIN NOBYPASSRLS;
CREATE SCHEMA nk_rls_t AUTHORIZATION nk_rls_t_owner;
CREATE TABLE nk_rls_t.aprobacion (id integer PRIMARY KEY, company_id integer NOT NULL, dato text);
ALTER TABLE nk_rls_t.aprobacion OWNER TO nk_rls_t_owner;
INSERT INTO nk_rls_t.aprobacion VALUES (1, 12, 'media'), (2, 2, 'management');
GRANT USAGE ON SCHEMA nk_rls_t TO nk_rls_t_a, nk_rls_t_b, nk_rls_t_owner;
GRANT SELECT, INSERT, UPDATE, DELETE ON nk_rls_t.aprobacion TO nk_rls_t_a, nk_rls_t_b;
"""

CHECKS = """
SET LOCAL ROLE nk_rls_t_a;
SET LOCAL nk.company_id = '12';
DO $$ BEGIN
  IF (SELECT array_agg(id) FROM nk_rls_t.aprobacion) IS DISTINCT FROM ARRAY[1] THEN
    RAISE EXCEPTION 'A con 12: lectura cruzada'; END IF;
  UPDATE nk_rls_t.aprobacion SET dato = 'x' WHERE id = 2;
  IF FOUND THEN RAISE EXCEPTION 'A con 12: modificó una fila de 2'; END IF;
  DELETE FROM nk_rls_t.aprobacion WHERE id = 2;
  IF FOUND THEN RAISE EXCEPTION 'A con 12: borró una fila de 2'; END IF;
  BEGIN
    INSERT INTO nk_rls_t.aprobacion VALUES (3, 2, 'x');
    RAISE EXCEPTION 'A con 12: insertó en 2';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN
    UPDATE nk_rls_t.aprobacion SET company_id = 2 WHERE id = 1;
    RAISE EXCEPTION 'A con 12: movió su fila a 2';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  INSERT INTO nk_rls_t.aprobacion VALUES (4, 12, 'propia');
END $$;
SET LOCAL nk.company_id = '2';
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM nk_rls_t.aprobacion) THEN
    RAISE EXCEPTION 'A con sesión 2 no acreditada: la sesión sola dio acceso'; END IF;
  BEGIN
    INSERT INTO nk_rls_t.aprobacion VALUES (5, 2, 'x');
    RAISE EXCEPTION 'A con sesión 2: insertó en sociedad no acreditada';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END $$;
SET LOCAL nk.company_id = '';
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM nk_rls_t.aprobacion) THEN RAISE EXCEPTION 'A sin sociedad de sesión ve filas'; END IF;
END $$;
RESET ROLE;
SET LOCAL ROLE nk_rls_t_b;
SET LOCAL nk.company_id = '12';
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM nk_rls_t.aprobacion) THEN RAISE EXCEPTION 'B con sesión 12: lectura cruzada'; END IF;
END $$;
SET LOCAL nk.company_id = '2';
DO $$ BEGIN
  IF (SELECT array_agg(id) FROM nk_rls_t.aprobacion) IS DISTINCT FROM ARRAY[2] THEN
    RAISE EXCEPTION 'B con 2: no ve solo lo suyo'; END IF;
END $$;
RESET ROLE;
SET LOCAL ROLE nk_rls_t_owner;
SET LOCAL nk.company_id = '12';
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM nk_rls_t.aprobacion) THEN RAISE EXCEPTION 'FORCE: el propietario elude RLS'; END IF;
END $$;
RESET ROLE;
"""

AFTER_DOWNGRADE = """
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_class WHERE oid = 'nk_rls_t.aprobacion'::regclass
             AND (relrowsecurity OR relforcerowsecurity))
     OR EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = 'nk_rls_t.aprobacion'::regclass) THEN
    RAISE EXCEPTION 'la bajada no restauró el estado previo'; END IF;
END $$;
ROLLBACK;
"""


def _psql(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", DSN, "-f", "-"],
                          input=script, capture_output=True, text=True, timeout=60)


def test_pg18_lectura_y_escritura_cruzadas_denegadas_y_bajada():
    run = _psql(SETUP + upgrade_sql(CONTRACT) + CHECKS + downgrade_sql(CONTRACT) + AFTER_DOWNGRADE)
    assert run.returncode == 0, run.stderr


def test_pg18_guarda_rechaza_rol_con_bypassrls():
    setup = SETUP.replace("CREATE ROLE nk_rls_t_b NOLOGIN NOBYPASSRLS;", "CREATE ROLE nk_rls_t_b NOLOGIN BYPASSRLS;")
    run = _psql(setup + upgrade_sql(CONTRACT) + "ROLLBACK;\n")
    assert run.returncode != 0 and "nk_rls: rol segregado ausente, superusuario o con BYPASSRLS" in run.stderr
