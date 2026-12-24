<!-- DOC-TYPE: contrato de módulo · nickname_common/rls_plan.py · S31RL (V3 §E, 531–557, punto 10) -->

# Plan RLS por sociedad para tablas operativas con `company_id`

`nickname_common.rls_plan` genera el SQL de subida y bajada de una migración versionada por tabla.
**No conecta, no aplica y no se ejecuta al arrancar.** El consumidor copia el paso a su migración
(Alembic) y la aplica como despliegue revisado. Este documento no afirma que ninguna base lo tenga
aplicado ni que los roles existan.

## Qué hace cada migración

1. **Guarda que falla cerrado** antes de tocar nada (`DO … RAISE EXCEPTION 'nk_rls: …'`):
   - la tabla existe y su columna de sociedad es entera y NOT NULL;
   - el estado RLS previo es el declarado en el contrato;
   - cada rol segregado existe y no es superusuario ni tiene `BYPASSRLS`;
   - ningún rol pertenece a otro que eluda la RLS ni al propietario de la tabla, que podría desactivarla.
2. `ENABLE` y `FORCE ROW LEVEL SECURITY`. FORCE somete también al propietario, que se queda sin
   filas al no tener política.
3. Por cada rol, dos políticas `FOR ALL TO <rol>`, una PERMISSIVE y otra RESTRICTIVE, con el mismo
   predicado en `USING` y `WITH CHECK`:
   `company_id = ANY (<sociedades acreditadas por el propietario>) AND company_id = nk.company_id de la sesión`.
   - La acreditación está en la propia política, escrita por el propietario. El parámetro
     `nk.company_id` solo estrecha a una sociedad: si no está acreditada, no se ve ni se escribe.
     Sin parámetro, no se ve nada.
   - La RESTRICTIVE impide que otra política permisiva amplíe el acceso.
4. **Sin privilegios**: el plan no contiene `GRANT`, `REVOKE`, `CREATE`/`ALTER ROLE` ni `SET ROLE`.
   Crear el rol `NOLOGIN NOBYPASSRLS`, la pertenencia del login del servicio y las concesiones de
   tabla son pasos aparte del propietario. Si faltan, la guarda aborta.

**Bajada** (reversible): borra las dos políticas por rol (sin `IF EXISTS`, así un estado distinto
falla) y restaura exactamente el estado RLS previo declarado.

Sociedades: solo `{1, 2, 3, 4, 12, 13}`. La 8 (ROOM SERVICE) y la 14 (PBS) se rechazan siempre.

## Lista explícita (`CONTRACTS_V1`)

Las tablas se han identificado leyendo, sin modificarlos, los árboles locales de los agentes en
`arq-y2-v3/arboles/`. Se cotejan con el censo V3 §E del 22/12: 32 columnas `company_id` en 21 bases.

| Consumidor | Tabla | Rol segregado | Sociedades | Origen |
|---|---|---|---|---|
| nickname-finance-dept | `public.aprobacion` (`company_id integer NOT NULL`, RLS 0/0) | `nk_agent_nickname_finance_dept` | 1, 2, 3, 4, 12, 13 | `alembic/versions/0004_aprobaciones.py`. Sociedades: `finanzas/vendor/odoo_mastery/cfo/config.py` sin la 8 |

## Excluidas (sin contrato completo: fallo cerrado)

| Consumidor | Tabla | Motivo |
|---|---|---|
| nickname-department-gateway | `audit_events` | `company_id` anulable: pertenencia mixta con filas globales. Necesita un contrato de filas sin sociedad. |
| nickname-legal-dept | `recibo_sociedad` | `company_id` textual (slugs). Necesita un contrato de correspondencia con los enteros. Ya tiene ENABLE, sin FORCE. |
| nickname-executive-office | `office_*`, `office_chat.*`, `office_assurance.*` | `company_id` textual y RLS/FORCE propia ya versionada en sus migraciones. No se superpone. |
| nickname-commercial-dept | (1 en el censo) | Sin la tabla en el esquema local leído. |
| nickname-onne-sales-agent (4), nickname-people-dept (2), nickname-marketing-dept (1) | — | Sin árbol local que leer: no se suponen. |
| Plataforma marketplace, globales y supuestas | — | Fuera del alcance por mandato. |

Para añadir una tabla hace falta su contrato completo en `CONTRACTS_V1`: consumidor, origen,
columna entera NOT NULL, estado RLS previo, rol y sociedades declaradas por el propio agente.

## Adopción por un consumidor

```python
from nickname_common.rls_plan import plan
step = next(s for s in plan() if s.consumer == "nickname-finance-dept")
# Migración versionada del consumidor (nunca al arrancar):
def upgrade(): op.execute(step.upgrade)
def downgrade(): op.execute(step.downgrade)
```

El servicio tiene que conectarse con un login miembro del rol segregado y fijar
`SET LOCAL nk.company_id = '<sociedad>'` en cada transacción. Hasta entonces, aplicar la migración
deja sin filas al rol actual, que por FORCE incluye al propietario: está hecho así, para fallar
cerrado.

## Límites

- Entre las sociedades acreditadas a un mismo rol, la elección la hace la sesión. Separar
  sociedades dentro de un servicio exige roles distintos.
- La guarda comprueba atributos y pertenencias cuando se aplica la migración, no después. Un
  cambio de rol posterior hay que vigilarlo aparte, con el inventario de roles y concesiones de V3 §E.
- Las funciones `SECURITY DEFINER`, las vistas sin `security_invoker` y los disparadores del
  propietario pueden eludir la RLS. Este plan no los audita.

## Prueba en PostgreSQL 18 (la ejecuta Diego)

`tests/test_rls_plan_pg18.py` se salta sin `NK_PG18_TEST_DSN`. Con una base **desechable** de PG18
y un usuario que pueda crear roles:

```bash
NK_PG18_TEST_DSN=postgresql://<usuario>@localhost/<base_desechable> \
  ~/.local/state/nickname/arq-y2-v3/runtime/s01co/.venv/bin/python -m pytest tests/test_rls_plan_pg18.py -v
```

La prueba aplica el SQL generado a una tabla sintética, comprueba lectura y escritura cruzadas
(fila ajena invisible, inserción, movimiento y borrado denegados, sesión no acreditada y sesión
vacía sin filas, propietario sin acceso por FORCE) y la bajada. En otra pasada, la guarda rechaza
un rol con BYPASSRLS. Todo termina en ROLLBACK.
