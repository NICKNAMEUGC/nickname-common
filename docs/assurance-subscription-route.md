# DOC-TYPE: DICTAMEN
# Vía de suscripción plana para el dictamen de César (assurance_supervisor): viabilidad y contrato mínimo
# T-E4-ASSURANCE-RUTA-SUSCRIPCION-20261217 · base Common 6bfdd691 · contrato Apps `assurance_binding_v1.yaml` (PROPOSAL)

## Estado (2026-12-23): Codex Free verificado en el CLI, servicio sin habilitar

Diego ya autorizó (23/12) el uso condicionado de una cuenta Codex Free exclusiva de César, sin gasto: no queda ninguna
decisión de gasto pendiente ni posterior. En el Mac Mini (23/12) se verificó, sin
claves de API: lectura de la cuenta (`account/read`), límites de uso del plan Free (`rateLimits`) y un
`codex exec` efímero correcto. Eso acredita el **canal del CLI**, no el servicio:

| Plano | Estado |
|---|---|
| Canal CLI `codex` con plan Free, sin claves de pago | Verificado en el Mini (23/12) |
| Modalidad `included_free` en el validador | Implementada: solo CLI `codex`, familia `openai`, cuenta `chatgpt_assurance_cesar` y actor `assurance_supervisor` exactos; declarada como incluida sin pago (no afirma una suscripción plana de pago) |
| Vía exacta en `AUTHORIZED_SUBSCRIPTION_ROUTES` | **Vacía (cerrada).** Bloqueo técnico, no de gasto: falta el pin firmado (huella del contrato con la `credential_ref` real, en un SHA revisado) y la custodia de la clave de firma |
| Relectura primaria con un objeto real | **Pendiente.** El job de auditoría tiene que releer las fuentes primarias de un objeto real con identidad propia y producir su `target_digest` y `source_digests` |
| Dictamen productivo acreditado | **Ninguno.** No se ha emitido ni verificado ningún dictamen por esta vía |

Hasta que la huella entre en la allowlist con un SHA nuevo de Common revisado, todo dictamen por suscripción
sigue en `AUDIT_PENDING` (o `REJECTED`). Este documento no contiene identificadores de cuenta, `credential_ref`
reales ni claves.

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
2. Alta de la cuenta dedicada en `ai_accounts.yaml` y su `credential_ref` (el login en el Mini ya está verificado en el CLI).
3. Contrato de atestación por sociedad con claves de firma y custodia (Gobierno).
4. Contrato del job de auditoría con relectura de fuentes primarias (Oficina / Review Fixer).
5. Broker con guarda de actor y credencial, no solo de familia, que llame a `evaluate_subscription_audit`.
6. SHA nuevo de Common con la huella de la vía en `AUTHORIZED_SUBSCRIPTION_ROUTES`, revisado de forma independiente.
