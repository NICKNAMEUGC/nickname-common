<!-- DOC-TYPE: contrato de módulo · nickname_common/supabase_agent_rest.py · WI-ARQ-Y2-V3-20261222-S01CO -->

# Wrapper Supabase REST de agentes (cohorte E11)

Módulo opt-in `nickname_common.supabase_agent_rest`. Nada lo importa por defecto. Este
documento fija el contrato de aplicación. **No afirma** que ningún servicio lo haya adoptado,
que los roles existan en la base ni qué permisos SQL, RLS o `BYPASSRLS` tienen: eso se
acredita aparte, en la base y en el servicio de destino.

## Contrato

| Pieza | Regla |
|---|---|
| Identidad | La fija el runtime en `ServicePolicy.identity` y tiene que ser una de las 23 de `COHORT_E11` (inventario E11, con `" / "` normalizado a `"/"`). La columna S/SR del inventario es configuración histórica y nunca autoridad: no se lee. |
| Política | `ServicePolicy` cerrada, fijada por el runtime y nunca por el payload. Define `reads` (`ReadSpec`: tabla, columnas, filtros por columna con operadores `eq/neq/gt/gte/lt/lte`, `max_rows` ≤ 1000 y `scope_column`) y `changes` (`ChangeSpec`). El llamante solo elige la **operación por nombre**: no puede pasar rutas, tablas, `select` ni filtros libres. |
| Ámbito | Cada llamada trabaja con **una** sociedad: un entero de `{1, 2, 3, 4, 12, 13}` presente en `company_ids` o, si no, un ámbito con nombre que la política permita expresamente en `named_scopes` (`[a-z][a-z0-9_]*`, nunca numérico). Las sociedades 8 (ROOM SERVICE) y 14 (PBS) se deniegan siempre, ya al construir la política. `bool` y los textos numéricos no cuentan como sociedad. |
| Credencial | Un JWT propio por identidad para el rol `role_for(identity)` = `nk_agent_<identidad>` (`/` → `__`, `-` → `_`). No hay fallback a claves compartidas. Antes de transportar se exige que `role`, `nk_identity`, `nk_scopes` (que incluya el ámbito pedido, con su mismo tipo) y `exp` cuadren con la política. `service_role`, `anon` o el rol de otra identidad lanzan `SupabaseScopeError`. El JWT sale solo del resolver del runtime (`credentials=`), nunca de argumentos del llamante. |
| Firma del JWT | La comprobación local de claims es un filtro previo y **no autentica**: Supabase (PostgREST) verifica la firma del JWT con el secreto del proyecto antes de servir datos, y sin firma válida no los sirve. |
| Clave de pasarela | La cabecera `apikey` solo admite una clave pública identificable: publicable (`sb_publishable_…`) o `anon` legada (JWT con `role=anon`). Solo identifica la pasarela, no autoriza ni decide el rol. Una secreta (`sb_secret_…`), `service_role`, el JWT de un rol o cualquier otra lanza `SupabaseScopeError` sin red. |
| Lecturas | Opcionales: una política puede no tener ninguna. Solo `GET /rest/v1/<tabla>`, sin redirecciones (llevarían el token a otro destino), con `select`, `<scope_column>=eq.<ámbito>` forzado, filtros codificados y `limit=max_rows`. A la vuelta, cada fila debe tener el ámbito pedido y las columnas pedidas; solo se devuelven esas columnas. |
| Cambios de negocio | `propose_change(op, ámbito, before=, after=, signer=)` devuelve un sobre `PENDING_E4` completo: `before`, `after` (mismas columnas de la política y distintos), `rollback` (la misma operación con los valores de `before`), `signer` y `signature` = `{required: "human_individual", signer, content_fingerprint, status: "UNSIGNED"}`; la huella cubre todo el contenido, firmante incluido. Si falta antes, después o una persona firmante individual (no vale una identidad de la cohorte ni un rol `nk_agent_*`), se deniega con `SupabaseScopeError`. **Nunca se transporta ni se ejecuta** (`executed: false`): el módulo no tiene métodos de escritura y no recoge ni valida la firma. |
| Configuración ausente | Sin URL, clave de pasarela o JWT del rol, con un JWT ilegible o caducado, o con una URL que no sea `https://<host>` → `WAITING_FOR_EXTERNAL_CONFIG`, sin red. |
| Errores | Razones estáticas y nombres de la política. Nunca el token ni valores de la petición o de la respuesta. `SupabaseTransportError` lleva solo el estado HTTP o `timeout`/`red`; un timeout no prueba un fallo en origen. |

## Configuración por nombre

Las lee `env_credentials()`. Solo estas, nunca valores en Git:

| Variable | Contenido |
|---|---|
| `NK_SUPABASE_URL` | `https://<proyecto>.supabase.co`, sin ruta ni barra final |
| `NK_SUPABASE_GATEWAY_KEY` | Clave **pública** de la pasarela (cabecera `apikey`): `sb_publishable_…` o `anon` legada. Nunca una secreta ni `service_role`. No decide el rol: sin el JWT del rol no hay llamada. |
| `NK_SUPABASE_ROLE_JWT_<IDENTIDAD>` | JWT del rol de esa identidad; nombre en `env_name_for(identity)`, p. ej. `NK_SUPABASE_ROLE_JWT_NICKNAME_FACTURAS_AGENT__WORKER` |

`SUPABASE_KEY`, `SUPABASE_ANON_KEY` y `SUPABASE_SERVICE_ROLE_KEY` no se leen nunca. La
ubicación de los valores la resuelve `.ag/api/credentials_map.md`.

## Uso

```python
from nickname_common.supabase_agent_rest import (
    ReadSpec, ChangeSpec, ServicePolicy, SupabaseAgentClient, env_credentials,
)
policy = ServicePolicy(
    identity="nickname-facturas-agent/worker",
    company_ids=frozenset({12}),
    reads={"facturas_abiertas": ReadSpec("facturas", ("id", "numero", "estado", "company_id"),
                                         filters={"estado": frozenset({"eq"})})},
    changes={"marcar_revisada": ChangeSpec("facturas", ("estado",))},
)
sb = SupabaseAgentClient(policy, credentials=env_credentials())
out = sb.read("facturas_abiertas", 12, {"estado": ("eq", "abierta")})  # OK | WAITING_FOR_EXTERNAL_CONFIG
draft = sb.propose_change("marcar_revisada", 12, before={"estado": "abierta"},
                          after={"estado": "revisada"}, signer="<persona firmante>")  # PENDING_E4, sin ejecutar
```

## Límites

- Las comprobaciones de los claims son locales: sin la firma, que valida PostgREST, un JWT
  fabricado pasaría este filtro y lo rechazaría el servidor. La segregación efectiva depende de
  que cada rol exista sin `BYPASSRLS` y con RLS por ámbito, y eso no lo acredita este módulo.
- `ReadSpec` trabaja en el esquema por defecto de PostgREST, sin `Accept-Profile`.
- Tests: `tests/test_supabase_agent_rest.py` (caso real `nickname-facturas-agent/worker` y
  regresiones con dobles simples, sin red).
