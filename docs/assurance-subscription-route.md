# DOC-TYPE: DICTAMEN
# Vía de suscripción plana para el dictamen de César (assurance_supervisor): viabilidad y contrato mínimo
# T-E4-ASSURANCE-RUTA-SUSCRIPCION-20261217 · base Common 6bfdd691 · contrato Apps `assurance_binding_v1.yaml` (PROPOSAL)

## Dictamen (2026-12-17)

**No existe hoy una vía de suscripción compatible.** Se mantiene `AUDIT_PENDING`. La política del código
(`nickname_common/assurance_subscription.py`) no admite ninguna vía: `AUTHORIZED_SUBSCRIPTION_ROUTES` está vacío.

| Requisito | Estado | Evidencia |
|---|---|---|
| Términos y canal admitidos | Ausente | No hay decisión registrada que admita el uso de un plan ChatGPT/Codex para dictámenes de un servicio de negocio; el broker no conoce la clase (`broker_config.json`, política 2026-10-20.1) |
| Principal técnico propio | Ausente | `ai_accounts.yaml`: las cuentas no Claude están todas en el pool (`pool: true`) o son personales de Diego |
| Credencial propia y distinta | Ausente | Sin cuenta dedicada no hay referencia opaca propia de César |
| Familia no Claude | Disponible en el pool (`codex`, `grok`, `agy`) | No basta: el pool es compartido |
| Trazabilidad criptográfica (fuente primaria + sociedad) | Ausente | No hay contrato de atestación firmada ni custodia de claves de firma |
| Rechazo de identidad compartida, repetición, falta de datos, firma y fechas | **Implementado** en el validador | `tests/test_assurance_subscription.py` |

Bloqueos de `assurance_binding_v1.yaml` → `subscription_route.blockers` siguen vigentes (comprobado el 2026-12-17:
ninguna cuenta dedicada nueva en `ai_accounts.yaml`). Abrir la vía exige gasto nuevo (asiento dedicado), lo que
contradice la regla de cero gasto: es decisión de Diego (`decision_diego_gasto`).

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
channel: {cli: codex|grok|agy, billing: flat_subscription, terms_ref: <documento de términos>, terms_admitted_ref: <decisión de Diego>}
principal: {actor: <actor auditor>, account_id: <cuenta dedicada, fuera del pool>, family: openai|xai|gemini (coherente con cli),
            credential_ref: <16 hex opacos>, pool: false, dedicated_to: <mismo actor>, signer_key_id: <clave de firma del auditor>}
```

Atestación por dictamen (`assurance_subscription_attestation/v1`), firmada sobre `attestation_payload()` (huella canónica sin
`signature`): `route_id`, `actor`, `credential_ref`, `signer_key_id`, `company_id`, `source_digests` (SHA-256 de las fuentes
primarias releídas con identidad propia), `dictamen_digest` (`fingerprint(dictamen)`), `nonce`, `issued_at`, `expires_at`
(con zona horaria; ventana ≤ 24 h), `signature`.

El consumidor aporta: `seen_nonces` (ledger), `other_actor_credential_refs`, `primary_source_digests` de su propia relectura
y `verify_signature(key_id, payload, signature)` de la custodia de claves. Sin verificador → `AUDIT_PENDING`.

Resultados: `ELIGIBLE` (solo con la vía exacta —por huella— en la allowlist del código) · `AUDIT_PENDING` (faltan datos,
procedencia del autor, términos, vía no autorizada, sin verificador) · `REJECTED_SELF_AUDIT` (mismo actor, familia o
credencial que el autor) · `REJECTED` (Claude, API de pago, identidad compartida o personal, credencial de otro actor,
firma, repetición, fechas, sociedad o fuente no coincidente; sociedades 8 y 14 denegadas siempre).

## Evidencia ausente para abrir la vía

1. Decisión de Diego sobre el gasto de un asiento dedicado y sobre los términos del canal.
2. Alta de la cuenta dedicada en `ai_accounts.yaml` (login por Diego en el Mini) y su `credential_ref`.
3. Contrato de atestación por sociedad con claves de firma y custodia (Gobierno).
4. Contrato del job de auditoría con relectura de fuentes primarias (Oficina / Review Fixer).
5. Broker con guarda de actor y credencial, no solo de familia, que llame a `evaluate_subscription_audit`.
6. SHA nuevo de Common con la huella de la vía en `AUTHORIZED_SUBSCRIPTION_ROUTES`, revisado de forma independiente.
