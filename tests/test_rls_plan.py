"""Plan RLS por sociedad: caso real y regresiones puntuales sobre el SQL generado, sin base."""

import dataclasses

import pytest

from nickname_common.rls_plan import (
    CONTRACTS_V1,
    RlsContractError,
    RoleScope,
    TableContract,
    downgrade_sql,
    plan,
    upgrade_sql,
)

ROLE = "nk_agent_nickname_finance_dept"


def test_caso_real_aprobacion_de_finanzas():
    (step,) = plan()
    assert step.version == "nk_rls_company_v1__public__aprobacion" and step.consumer == "nickname-finance-dept"
    up = step.upgrade
    assert 'ALTER TABLE "public"."aprobacion" ENABLE ROW LEVEL SECURITY;' in up
    assert 'ALTER TABLE "public"."aprobacion" FORCE ROW LEVEL SECURITY;' in up
    assert up.count(f'FOR ALL TO "{ROLE}" USING') == 2
    assert "AS PERMISSIVE" in up and "AS RESTRICTIVE" in up
    pred = ('("company_id" = ANY (ARRAY[1,2,3,4,12,13]::integer[]) AND "company_id" = '
            "nullif(current_setting('nk.company_id', true), '')::integer)")
    assert up.count(f"USING {pred} WITH CHECK {pred}") == 2
    assert "NOT rolbypassrls" in up and "a.attnotnull" in up and "c.relowner" in up
    assert up.index("DO $nk_rls$") < up.index("ENABLE ROW LEVEL SECURITY")  # guarda antes de tocar


def test_plan_no_concede_privilegios_ni_crea_roles():
    for step in plan():
        text = (step.upgrade + step.downgrade).upper()
        for word in ("GRANT", "REVOKE", "CREATE ROLE", "ALTER ROLE", "SET ROLE", "ALTER DEFAULT PRIVILEGES"):
            assert word not in text


def test_bajada_restaura_el_estado_previo_declarado():
    (step,) = plan()
    assert "NO FORCE ROW LEVEL SECURITY" in step.downgrade and "DISABLE ROW LEVEL SECURITY" in step.downgrade
    ya_activa = dataclasses.replace(CONTRACTS_V1[0], prior_rls_enabled=True)
    down = downgrade_sql(ya_activa)
    assert "NO FORCE" in down and "DISABLE" not in down
    assert "c.relrowsecurity = true" in upgrade_sql(ya_activa)


def test_room_service_y_pbs_nunca_se_acreditan():
    for cid in (8, 14):
        bad = dataclasses.replace(CONTRACTS_V1[0], roles=(RoleScope(ROLE, frozenset({12, cid})),))
        with pytest.raises(RlsContractError):
            upgrade_sql(bad)


def test_sin_contrato_falla_cerrado():
    with pytest.raises(RlsContractError):
        plan(())
    with pytest.raises(RlsContractError):
        upgrade_sql(dataclasses.replace(CONTRACTS_V1[0], roles=()))
    with pytest.raises(RlsContractError):
        upgrade_sql(dataclasses.replace(CONTRACTS_V1[0], source=""))
    with pytest.raises(RlsContractError):
        upgrade_sql(dataclasses.replace(CONTRACTS_V1[0], roles=(RoleScope("service_role", frozenset({2})),)))
    with pytest.raises(RlsContractError):
        upgrade_sql(dataclasses.replace(CONTRACTS_V1[0], schema="auth"))
    with pytest.raises(RlsContractError):
        upgrade_sql(dataclasses.replace(CONTRACTS_V1[0], table='aprobacion"; DROP TABLE x; --'))


def test_huella_estable_y_tabla_repetida_rechazada():
    assert plan()[0].digest == plan()[0].digest
    with pytest.raises(RlsContractError):
        plan(CONTRACTS_V1 + CONTRACTS_V1)


def test_contrato_de_ejemplo_con_dos_roles_independientes():
    c = TableContract("x", "s", "t", (RoleScope("nk_a", frozenset({12})), RoleScope("nk_b", frozenset({2}))), "src")
    up = upgrade_sql(c)
    assert up.count("CREATE POLICY") == 4 and "ARRAY[12]" in up and "ARRAY[2]" in up
    assert downgrade_sql(c).count("DROP POLICY") == 4
