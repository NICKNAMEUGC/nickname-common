# DOC-TYPE: DICTAMEN
# Vía de suscripción plana para el dictamen de César (assurance_supervisor): viabilidad y contrato mínimo
# T-E4-ASSURANCE-RUTA-SUSCRIPCION-20261217 · base Common 6bfdd691 · contrato Apps `assurance_binding_v1.yaml` (PROPOSAL)

## Vía piloto (2026-12-23): `cesar-free-management`

Diego autoriza específicamente **un único informe técnico nuevo de Óscar para Management y su relectura independiente
por César**, sin datos financieros ni gasto (WI-E4-CESAR-DICTAMEN-INDEPENDIENTE-20261223). Common fija esa vía (la única hasta la extensión de la sección siguiente):

- `AUTHORIZED_SUBSCRIPTION_ROUTES = {"cesar-free-management": <huella>}`: la huella (`fingerprint`) cubre el contrato
  exacto, incluida la `credential_ref` real de la cuenta Codex Free (dominio `nickname_common.llm.credential_ref.v1`), que
  no vive en este repo ni en sus tests. Cualquier otro contrato o `route_id` sigue cerrado (`via-no-autorizada`).
- `ROUTE_BINDINGS["cesar-free-management"]`, inmutable y comprobado **siempre**, también con firma válida y huella
  coincidente: sociedad exclusiva `2` (nickname_management) → otra da `REJECTED` (`sociedad-denegada`); autor exacto
  `anthropic` / `cto_ai_ops` → otro autor válido da `REJECTED` (`autor-no-autorizado`). La credencial del autor la
  compara la atestación con la `AuthorProvenance` del consumidor (ref del OAuth efectivo, mismo dominio).
- `signer_public_key_sha256` del binding es el pin SHA-256 de la clave pública Ed25519 en bruto (32 bytes) de César;
  `signer_key_id` lleva sus 32 primeros hex. El `verify_signature` del consumidor debe resolver la clave por ese pin.
  La clave privada y la de Óscar viven fuera de los repos (custodia en el Mini).
- Siguen obligatorias todas las garantías anteriores: firma verificada por el consumidor, ledger de nonces, inventario
  de otros actores, objeto auditado, fuentes primarias, autoauditoría y política de pago sin cambios.

La vía no acredita ningún dictamen: `ELIGIBLE` solo saldrá con una atestación real de César sobre el informe real.

## Extensión a las siete sociedades (2026-12-23): seis vías nuevas, una por sociedad

Diego pide extender el primer dictamen real independiente a las siete sociedades, una por una, conservando Management sin
repetir y sin gasto (WI-E4-CESAR-DICTAMEN-SIETE-20261223, que es el `terms_admitted_ref` de las seis). Cada vía es el
contrato del piloto (cuenta Codex Free exclusiva, canal `codex` `included_free`, mismo `signer_key_id` de César) salvo
`route_id = "cesar-free-" + slug.replace("_", "-")` y `terms_admitted_ref`. Las huellas se derivaron en el Mini con la
`credential_ref` real, que no vive en este repo. `cesar-free-management` no cambia.

| Vía (`route_id`) | Ámbito (`ROUTE_BINDINGS`, singleton) | Autor exacto (`anthropic` /) y objeto técnico auditado |
|---|---|---|
| `cesar-free-nickname-media` | Odoo `12` | `cto_ai_ops` |
| `cesar-free-onne-efficiency` | Odoo `1` | `cto_ai_ops` |
| `cesar-free-hawkx-group` | Odoo `4` | `cfo_finance_grc` (Pedro): solo disponibilidad de parte, referencia y corte, sin cifras ni importes |
| `cesar-free-lenker-auto` | Odoo `3` | `cfo_finance_grc` (Pedro): ídem |
| `cesar-free-nickname-capital` | Odoo `13` | `cfo_finance_grc` (Pedro): ídem |
| `cesar-free-prospera-biotech` | `"prospera_biotech"` (`str`) | `cso_regulatory_safety_prospera` (Antonio): solo disponibilidad de la sonda técnica en su ámbito, sin ciencia |

El objeto de esas cuatro vías es deliberadamente limitado: el dictamen de César no ve cifras, importes ni contenido científico, solo
disponibilidad, referencia y corte (HawkX, Lenker, Capital) o disponibilidad de la sonda técnica (Próspera). Los dos actores
los confirmó la coordinación tras lecturas reales y con la autoridad de los productores de origen.

**Próspera** no es una sociedad Odoo acreditada: `CESAR_COMPANY_IDS` sigue siendo `{1, 2, 3, 4, 12, 13}` (enteros). Su única
vía admite el `str` literal exacto `prospera_biotech` en la invocación (`company_id`), en el binding y en la atestación
firmada; un entero, `bool`, `float`, un alias (mayúsculas, espacios, guiones, salto de línea) u otro ámbito no coincide
(`sociedad-denegada` / `sociedad-no-coincide`, o `faltan-datos` por el camino legado). El literal sobre cualquier otra vía
da `REJECTED` (`sociedad-denegada`). `RouteBinding.company_ids` es `frozenset[int | str]`, pero al importar `_validate_authorized` exige que la única vía con el
singleton `{"prospera_biotech"}` sea `cesar-free-prospera-biotech` y que esa vía no tenga otro ámbito; cualquier otra vía solo
admite enteros de `CESAR_COMPANY_IDS` (un alias `str` en otra vía, o un entero en la de Próspera, revienta). La validación de IDs legada no cambia.

## Estado previo (2026-12-23, antes del pin): Codex Free verificado en el CLI

Diego ya autorizó (23/12) el uso condicionado de una cuenta Codex Free exclusiva de César, sin gasto: no queda ninguna
decisión de gasto pendiente ni posterior. En el Mac Mini (23/12) se verificó, sin
claves de API: lectura de la cuenta (`account/read`), límites de uso del plan Free (`rateLimits`) y un
`codex exec` efímero correcto. Eso acredita el **canal del CLI**, no el servicio:

| Plano | Estado |
|---|---|
| Canal CLI `codex` con plan Free, sin claves de pago | Verificado en el Mini (23/12) |
| Modalidad `included_free` en el validador | Implementada: solo CLI `codex`, familia `openai`, cuenta `chatgpt_assurance_cesar` y actor `assurance_supervisor` exactos; declarada como incluida sin pago (no afirma una suscripción plana de pago) |
| Vía exacta en `AUTHORIZED_SUBSCRIPTION_ROUTES` | Entonces vacía. **Hoy fijada** `cesar-free-management` (sección anterior), con firmas Ed25519 en custodia del Mini |
| Relectura primaria con un objeto real | **Pendiente.** El job de auditoría tiene que releer las fuentes primarias de un objeto real con identidad propia y producir su `target_digest` y `source_digests` |
| Dictamen productivo acreditado | **Ninguno.** No se ha emitido ni verificado ningún dictamen por esta vía |

Fuera de la vía fijada, todo dictamen por suscripción sigue en `AUDIT_PENDING` (o `REJECTED`). Este documento no
contiene `credential_ref` reales ni claves.

## Dictamen histórico (2026-12-17)

**Entonces no existía una vía de suscripción compatible** y se mantuvo `AUDIT_PENDING`. La tabla siguiente es el
bloqueo de esa fecha; lo que ha cambiado está en el estado del 2026-12-23. La política del código
(`nickname_common/assurance_subscription.py`) no admite ninguna vía: `AUTHORIZED_SUBSCRIPTION_ROUTES` está vacío.

| Requisito | Estado | Evidencia |
|---|---|---|
| Términos y canal admitidos | Ausente | No hay decisión registrada que admita el uso de un plan ChatGPT/Codex para dictámenes de un servicio de negocio; el broker no conoce la clase (`broker_config.json`, política 2026-10-20.1) |
| Principal técnico propio | Ausente (23/12: cuenta Codex Free exclusiva de César, verificada en el CLI) | `ai_accounts.yaml`: las cuentas no Claude están todas en el pool (`pool: true`) o son personales de Diego |
| Credencial propia y distinta | Ausente | Sin cuenta dedicada no hay referencia opaca propia de César |
| Familia no Claude | Disponible en el pool (`codex`, `grok`, `agy`) | No basta: el pool es compartido |
| Trazabilidad criptográfica (fuente primaria + sociedad) | Ausente | No hay contrato de atestación firmada ni custodia de claves de firma |
| Rechazo de identidad compartida, repetición, falta de datos, firma y fechas | **Implementado** en el validador | `tests/test_assurance_subscription.py` |

Bloqueos de `assurance_binding_v1.yaml` → `subscription_route.blockers` siguen vigentes (comprobado el 2026-12-17:
ninguna cuenta dedicada nueva en `ai_accounts.yaml`). Entonces abrir la vía parecía exigir gasto nuevo (asiento
dedicado) y quedó como decisión de Diego (`decision_diego_gasto`); superado el 23/12 con la cuenta Free sin gasto.

## Qué NO cambia

- `ai_policy`: `auditoria_ejecutiva` sigue `lane=api` sin cadena de suscripción y `validate()` sigue rechazando la
  regla `auditor_independiente_del_autor` en cualquier clase de suscripción.
- `complete_for(author=, actor=)`: sin cambios.
- El módulo no ejecuta nada: no lanza CLIs ni modelos, no lee credenciales ni toca la red.

## Contrato mínimo para integrar después (broker / Oficina)

Vía (`assurance_subscription_route/v1`):

```yaml
schema_version: assurance_subscription_route/v1
route_id: <id estable>
channel: {cli: codex|grok|agy, billing: flat_subscription|included_free (included_free solo codex/openai con la cuenta y el actor aprobados),
          terms_ref: <documento de términos>, terms_admitted_ref: <decisión de Diego>}
principal: {actor: <actor auditor>, account_id: <cuenta dedicada, fuera del pool>, family: openai|xai|gemini (coherente con cli),
            credential_ref: <16 hex opacos>, pool: false, dedicated_to: <mismo actor>, signer_key_id: <clave de firma del auditor>}
```

Atestación por dictamen (`assurance_subscription_attestation/v2`; una v1 no vale), firmada sobre `attestation_payload()`
(huella canónica sin `signature`): `route_id`, `actor`, `credential_ref`, `signer_key_id`, `company_id`,
`author: {family, actor, credential_ref}` (procedencia exacta del autor), `target_digest` (SHA-256 del objeto auditado),
`source_digests` (SHA-256 de las fuentes primarias releídas con identidad propia, sin repetidos), `dictamen_digest`
(`fingerprint(dictamen)`), `nonce`, `issued_at`, `expires_at` (con zona horaria; ventana ≤ 24 h; en el instante exacto de
expiración ya está caducada), `signature`.

El consumidor aporta como valores de confianza, nunca copiados de la atestación: `author` (`AuthorProvenance`),
`target_digest`, `company_id` y `primary_source_digests` de su propia relectura; además `seen_nonces` (ledger: set, frozenset,
list o tuple de nonces exactos; puede estar vacío), `other_actor_credential_refs` (misma forma, referencias exactas de 16 hex;
omitido, vacío o con una entrada no exacta → `AUDIT_PENDING`, nunca se asume «sin otros actores») y
`verify_signature(key_id, payload, signature)` de la custodia de claves. Un `None` en cualquier frontera no lanza: deja el
resultado pendiente. Sin verificador →
`AUDIT_PENDING`.

Formas exactas, sin normalizar (fail closed): actor, `route_id`, `account_id`, `signer_key_id` y `cli` en minúsculas
`[a-z0-9][a-z0-9_-]*`; `credential_ref` 16 hex en minúsculas; digests 64 hex en minúsculas; familia del autor
`anthropic|openai|gemini|xai` (nunca `human`, `unknown` ni un login o correo humano); nonce sin espacios. Un valor del
consumidor defectuoso o repetido no se filtra: deja `AUDIT_PENDING`. Un alias en la atestación (espacios, mayúsculas, salto
de línea, sociedad como `True`, `"2"` o `2.0`) no coincide. La detección de autoauditoría compara cada dato por separado y en forma
laxa, para que un alias del auditor no la esquive: una coincidencia conocida de actor, familia o credencial da
`REJECTED_SELF_AUDIT` aunque otro dato del autor falte o esté mal formado.

Resultados: `ELIGIBLE` (solo con la vía exacta —por huella— en la allowlist del código) · `AUDIT_PENDING` (faltan datos,
procedencia del autor, términos, vía no autorizada, sin verificador, inventario de otros actores o ledger de nonces sin evidencia válida) · `REJECTED_SELF_AUDIT` (mismo actor, familia o
credencial que el autor) · `REJECTED` (Claude, API de pago o modalidad desconocida, `included_free` fuera de la cuenta, actor y CLI aprobados,
identidad compartida o personal, credencial de otro actor, firma, repetición, fechas, sociedad, fuente, objeto auditado o
autor no coincidente; sociedad fuera del ámbito).

Ámbito de sociedades de esta vía (`CESAR_COMPANY_IDS`): Odoo 1, 2, 3, 4, 12 y 13, según
`.ag/joquetey/organization_map.yaml` de Apps@ed20b788 y `contratos/odoo_companies_v1.json` de Oficina@f684b235. Cualquier
otro entero positivo, aunque coincida con la atestación, da `REJECTED` (`sociedad-denegada`); 8 (ROOM SERVICE) y 14 (PBS)
siguen denegadas siempre (`DENIED_COMPANY_IDS`). **Próspera queda pendiente**: es un ámbito sin sociedad Odoo acreditada y no
entra en esta vía hasta tenerla; nunca se sustituye por PBS (14) ni por un entero supuesto.

## Evidencia ausente para abrir la vía

1. ~~Decisión de Diego sobre el gasto de un asiento dedicado y sobre los términos del canal~~: Diego autorizó el 2026-12-23
   el uso condicionado de la cuenta Codex Free exclusiva, sin gasto (`included_free`); su autorización es la referencia
   `terms_admitted_ref`. No hace falta ninguna decisión de gasto posterior.
2. Alta de la cuenta dedicada en `ai_accounts.yaml` (la `credential_ref` ya está calculada en el Mini y cubierta por la huella).
3. ~~Claves de firma y custodia~~: dos firmas Ed25519 segregadas (César y Óscar) provisionadas fuera de los repos el
   2026-12-23; el pin público de César está en `ROUTE_BINDINGS`.
4. Contrato del job de auditoría con relectura de fuentes primarias (Oficina / Review Fixer).
5. Broker con guarda de actor y credencial, no solo de familia, que llame a `evaluate_subscription_audit`.
6. ~~SHA nuevo de Common con la huella de la vía~~: `cesar-free-management` mergeada; las seis vías nuevas, pendientes de revisión independiente y merge.
