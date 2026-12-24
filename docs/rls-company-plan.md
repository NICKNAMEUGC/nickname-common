<!-- DOC-TYPE: contrato de módulo · nickname_common/rls_plan.py · S31RL (V3 §E, 531–557, punto 10) -->

# Plan RLS por sociedad para tablas operativas con `company_id`

`nickname_common.rls_plan` genera el SQL de subida y bajada de una migración versionada por tabla.
**No conecta, no aplica y no se ejecuta al arrancar.** El consumidor copia el paso a su migración
(Alembic o SQL numerado) y la aplica como despliegue revisado. Este documento no afirma que ninguna
base lo tenga aplicado ni que los roles existan o estén autorizados.

## Qué hace cada migración

1. **Guarda que falla cerrado** antes de tocar nada (`DO … RAISE EXCEPTION 'nk_rls: …'`):
   - la tabla existe y su columna de sociedad es entera y NOT NULL;
   - el estado RLS previo es el declarado en el contrato;
   - cada rol existe y no es superusuario ni tiene `BYPASSRLS`;
   - ningún rol pertenece a otro que eluda la RLS ni al propietario de la tabla, que podría desactivarla.
2. `ENABLE` y `FORCE ROW LEVEL SECURITY`. FORCE somete también al propietario, que se queda sin
   filas al no tener política.
3. **Un rol segregado por sociedad**: `company_role(consumidor, sociedad)` =
   `nk_agent_<consumidor>__c<sociedad>`. En todo el plan, cada rol acredita UNA sola sociedad, y
   `plan()` rechaza que un mismo rol aparezca con dos. Por rol, dos políticas `FOR ALL TO <rol>`,
   una PERMISSIVE y otra RESTRICTIVE, con el mismo predicado en `USING` y `WITH CHECK`:
   `company_id = <sociedad del rol> AND company_id = nk.company_id de la sesión`.
   - La sociedad la fija el propietario en la política. Variar `nk.company_id` en una sesión del rol
     nunca da acceso a otra sociedad: el parámetro solo es una comprobación de coherencia, y sin él
     no se ve nada.
   - La RESTRICTIVE impide que otra política permisiva amplíe el acceso.
4. **Sin privilegios ni roles**: el plan no contiene `GRANT`, `REVOKE`, `CREATE`/`ALTER ROLE` ni
   `SET ROLE`. Los nombres de rol son de contrato y no presuponen que existan ni que estén
   autorizados. Crearlos (`NOLOGIN NOBYPASSRLS`), dar la pertenencia del login del servicio y
   conceder los privilegios de tabla son decisiones aparte del propietario. Si faltan, la guarda aborta.

**Bajada** (reversible): borra las dos políticas por rol (sin `IF EXISTS`, así un estado distinto
falla) y restaura exactamente el estado RLS previo declarado.

Sociedades: solo `{1, 2, 3, 4, 12, 13}`. La 8 (ROOM SERVICE) y la 14 (PBS) se rechazan siempre.

## Lista explícita (`CONTRACTS_V1`)

Esquemas leídos sin modificarlos: los árboles de `arq-y2-v3/arboles/` y, con `git show` (nunca
datos ni ERP), `nickname-onne-sales-agent@031917f` y `nickname-people-dept@b369a2d`. Se cotejan con
el censo V3 §E del 22/12. Estado previo en todas: RLS 0/0, según el censo de su base.

| Consumidor | Tabla (`public`) | Roles (uno por sociedad) | Contrato de sociedad | Origen del esquema |
|---|---|---|---|---|
| nickname-finance-dept | `aprobacion` | `nk_agent_nickname_finance_dept__c{1,2,3,4,12,13}` | `finanzas/vendor/odoo_mastery/cfo/config.py` `COMPANIES`, sin la 8 | `alembic/versions/0004_aprobaciones.py` |
| nickname-onne-sales-agent | `collab_payment_link_command` | `nk_agent_nickname_onne_sales_agent__c1` | `CHECK (company_id = 1)` de su migración (ONNE EFFICIENCY) | `migrations/104_collab_payment_link_effect.sql` |
| nickname-onne-sales-agent | `collab_supplier_invoice_command` | igual | igual | `migrations/105_collab_supplier_invoice_effect.sql` |
| nickname-onne-sales-agent | `collab_campaign_command` | igual | igual | `migrations/108_collab_campaign_effect.sql` |
| nickname-onne-sales-agent | `collab_master_data_handoff_command` | igual | igual | `migrations/109_collab_master_data_handoff.sql` |

Las cuatro de Ventas ÔNNE coinciden con las 4 columnas `company_id` del censo para esa base.

## Excluidas (sin contrato completo: fallo cerrado)

| Consumidor | Tabla | Motivo |
|---|---|---|
| nickname-people-dept | `cambio` (`0003_cambios.py:37`, `company_id integer NOT NULL`) | Pertenencia mixta. `personas/cambios.py` `_compania()` guarda `company_id = 0` en los cambios sin sociedad (Factorial). Esas filas no son de ninguna sociedad: con RLS por sociedad ningún rol podría leerlas ni crearlas. Necesita un contrato propio para las filas sin sociedad. Además, sus sociedades declaradas (`personas/config.py` `SOCIEDADES`) incluyen la 8. |
| nickname-people-dept | `persona` (`odoo_company_id integer`, anulable) | Columna anulable y con otro nombre: referencia informativa, no pertenencia. Es la segunda columna del censo para esa base. |
| nickname-department-gateway | `audit_events` | `company_id` anulable: pertenencia mixta con filas globales. |
| nickname-legal-dept | `recibo_sociedad` | `company_id` textual (slugs). Necesita un contrato de correspondencia con los enteros. Ya tiene ENABLE, sin FORCE. |
| nickname-executive-office | `office_*`, `office_chat.*`, `office_assurance.*` | `company_id` textual y RLS/FORCE propia ya versionada en sus migraciones. No se superpone. |
| nickname-commercial-dept | (1 en el censo) | Sin la tabla en el esquema local leído. |
| nickname-marketing-dept | (1 en el censo) | Sin esquema local que leer: no se supone. |
| Plataforma marketplace, globales y supuestas | — | Fuera del alcance por mandato. |

Para añadir una tabla hace falta su contrato completo en `CONTRACTS_V1`: consumidor, origen,
columna entera NOT NULL sin filas sin sociedad, estado RLS previo y sociedades declaradas por el
propio agente (un rol por sociedad).

## Adopción por un consumidor

```python
from nickname_common.rls_plan import plan
pasos = [s for s in plan() if s.consumer == "nickname-onne-sales-agent"]
# Migración versionada del consumidor (nunca al arrancar):
def upgrade():
    for s in pasos: op.execute(s.upgrade)
def downgrade():
    for s in reversed(pasos): op.execute(s.downgrade)
```

El servicio tiene que conectarse, para cada sociedad, con un login miembro del rol de esa sociedad
y fijar `SET LOCAL nk.company_id = '<sociedad>'` en cada transacción. Hasta entonces, aplicar la
migración deja sin filas al rol actual, que por FORCE incluye al propietario: está hecho así, para
fallar cerrado.

## Límites

- Un login que pertenezca a varios roles de sociedad suma sus accesos (la pertenencia la decide el
  propietario). La separación exige un login por sociedad.
- La guarda comprueba atributos y pertenencias cuando se aplica la migración, no después. Un cambio
  de rol posterior hay que vigilarlo aparte, con el inventario de roles y concesiones de V3 §E.
- Las funciones `SECURITY DEFINER`, las vistas sin `security_invoker` y los disparadores del
  propietario pueden eludir la RLS. Este plan no los audita.

## Pruebas

- `tests/test_rls_plan.py`: pruebas directas del SQL generado, sin base.
- `tests/test_rls_plan_pg18.py`: prueba mínima opcional en PostgreSQL 18. Se salta sin
  `NK_PG18_TEST_DSN`; necesita una base desechable y un usuario que pueda crear roles. Aplica el SQL
  generado a una tabla sintética con un rol por sociedad y comprueba:
  - lectura y escritura cruzadas: fila ajena invisible; inserción, movimiento y borrado denegados;
  - que una sesión que cambia `nk.company_id` a otra sociedad no ve ni escribe nada;
  - que con la sesión vacía no hay filas y que el propietario se queda sin acceso por FORCE;
  - la bajada.

  En otra pasada, la guarda rechaza un rol con BYPASSRLS. Todo termina en ROLLBACK.
