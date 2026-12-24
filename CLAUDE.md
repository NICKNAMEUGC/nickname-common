<!-- DOC-TYPE: AUTORITATIVO -->
# nickname-common

Librería Python compartida por los agentes del ecosistema (~14 repos la consumen).
Solo stdlib, cero dependencias externas. Aporta: logging estándar, validación de
config, health checks, clientes Odoo/HubSpot, registro central de modelos LLM y
política del plano IA por clase de trabajo (`ai_policy.py`),
presupuesto/observabilidad de gasto LLM (`budget.py`, `cost_catalog.py`,
`models/llm_usage.py`), huellas de idempotencia (`fingerprint.py`), eval
harness, activity logging y modelos de datos.

GitHub: https://github.com/NICKNAMEUGC/nickname-common · v0.2.2 · Python >=3.12 · CI: `.github/workflows/verify.yml` (pytest en PR)

## Reglas del repo
- Cero dependencias externas (`setup.py` con `install_requires=[]`). Cada agente trae las suyas (Flask, etc.).
- NO tiene `.env` propio — hereda del agente que lo importa (`.env.example` documenta las vars).
- Cambios aquí afectan a TODOS los consumidores: tests + `verify.sh` en verde antes de push, y bump del pin en los agentes que deban recibir el cambio (sin bump, Railway no lo ve).
- Contexto Odoo del tenant (companies, stages, gotchas): `.ag/odoo_reference.md`. Servicios y reglas técnicas: `.ag/api/registry.yaml`.

## Instalación
```bash
# Desarrollo local (editable)
pip install -e ~/Desktop/Apps/nickname-common

# En requirements.txt de agentes: pin por SHA (obtenerlo del repo, no de este doc)
git -C ~/Desktop/Apps/nickname-common rev-parse HEAD
# nickname-common @ git+https://github.com/NICKNAMEUGC/nickname-common.git@<SHA>
```

## API pública
```python
from nickname_common import (
    setup_logger,        # [SERVICE] [LEVEL] msg — respeta LOG_LEVEL, cachea por nombre
    setup_logger_safe,   # igual + RedactingFilter (redacción NO es default)
    load_config,         # load_config(required=[...], optional={...}) — ValueError si falta required
    DeepHealthChecker,   # checks paralelos con timeout → status online/degraded/offline
    RedactingFilter, redact,  # enmascara keys (Anthropic/OpenAI/Google/HubSpot), Bearer/Basic, hex≥40, passwords, emails
)
from nickname_common.odoo_client import OdooService
#   XML-RPC + circuit breaker (60s tras fallo de red/timeout — NO de auth) + lazy auth + RLock. company_id default=2 (hardcoded).
#   search / search_read / read / create / write / unlink / execute_with_context / test_connection
from nickname_common.odoo_expediente import ExpedienteReader, ExpedienteCatalog, ModelSpec, OdooReadIdentity, ExpedienteScopeError
#   OPT-IN, solo lectura: expedientes de servicios centrales aislados por company_id explícito (ver sección propia).
from nickname_common.hubspot_client import HubSpotService
#   REST + retry en 429 (10s x intento, max 3). search_all (paginado) / search_modified / get_associations
from nickname_common.llm import get_model, all_models, all_tiers, provider_of, capabilities, is_routable, gemini_config_sdk, gemini_config_rest
from nickname_common.llm import complete_for, ClassNotApiExecutable, CascadeExhausted  # puerta NUEVA (plano IA, ola 1)
from nickname_common.llm import AuthorProvenance, SelfAuditRejected, AuditProvenanceUnknown  # independencia del auditor (clase auditoria_ejecutiva)
from nickname_common.llm import router_allowed_for_policy, FINISH_REASONS  # router de complete_for; motivos de fin normalizados
from nickname_common.llm import complete    # LEGADO: se conserva para quien ya la usa; código nuevo → complete_for
from nickname_common.ai_policy import policy_for, api_chain, api_chain_for_tier, via_serves_tier, subscription_chain, all_classes, as_dict, POLICY_VERSION, anthropic_direct_allowed, ANTHROPIC_DIRECT_AUTHORIZED, BROKER_RULES
from nickname_common.assurance_subscription import evaluate_subscription_audit  # auditoría por suscripción: validación deny-by-default; siete vías fijadas, una sociedad cada una (`cesar-free-management` es el piloto; Próspera, el `str` literal `prospera_biotech`), ver docs/assurance-subscription-route.md
from nickname_common.supabase_agent_rest import SupabaseAgentClient, ServicePolicy, ReadSpec, ChangeSpec, env_credentials  # OPT-IN: PostgREST de la cohorte E11, política cerrada, lecturas GET y cambios solo PENDING_E4; contrato en docs/supabase-agent-rest.md
from nickname_common.rls_plan import plan, upgrade_sql, downgrade_sql, CONTRACTS_V1  # OPT-IN: SQL versionado de ENABLE+FORCE RLS por sociedad con rol segregado; no conecta ni aplica; lista y exclusiones en docs/rls-company-plan.md
from nickname_common.evals import run_golden, load_golden   # EvalReport con accuracy
from nickname_common.activity_logger import ActivityLogger  # escribe .ag/decisions_log.md (fcntl + Lock)
from nickname_common.models import (
    Task, TaskStatus, TaskPriority, TasksResponse,
    HealthCheck, HealthResponse, ServiceStatus,
    AutomationJob, AutomationSeverity, AutomationsResponse,
    ActivityEntry, ActivityLevel,
    AutomationRunV1, LLMUsageEventV1, RunStatus, SourceStatus, LLMOutcome, CostSource,
)
from nickname_common.budget import BudgetGuard, BudgetStore, BudgetStatus, BudgetExhausted, BudgetBlockedReason
from nickname_common.cost_catalog import estimate_cost_micros, known_models, CATALOG_VERSION
from nickname_common.fingerprint import fingerprint, idempotency_key
```

## Expedientes de servicios centrales (`odoo_expediente.py`, opt-in)
- Envuelve un `OdooService` **inyectado por el runtime** (no lee credenciales del entorno) y reutiliza su `execute`. `OdooService`, `ODOO_COMPANY_ID` y `self.company_id` no cambian para los callers legacy.
- Cada RPC exige un `company_id` de expediente explícito (int real > 0, en `allowed_company_ids`; sin compañía por defecto; company 8 ROOM SERVICE y 14 PBS denegadas siempre, aunque figuren en la lista) y fuerza `['&', ['company_id','=',cid], <dominio del llamante como UNA expresión>]` + context `{'allowed_company_ids': [cid]}`, nuevo en cada llamada. Un OR u operador colgante no relaja la compañía.
- Las lecturas salen por `OdooService.execute_read_safe` (mismo lock y breaker; sin texto del servidor ni de la red en logs, `_last_error` ni excepciones: `OdooSafeReadError` estático). `execute` y los callers legacy no cambian.
- Solo `search_read`; `read(ids)` = `search_read` con dominio de IDs y compañía. Sin método, context ni sudo elegibles por el llamante. Hojas de dominio: campos del catálogo, sin rutas con punto ni `any`/`child_of`.
- Catálogo (`ExpedienteCatalog`) fijado por el runtime: modelos, campos y relaciones Many2one/x2many. Cada registro devuelve solo `id` y los campos autorizados pedidos (se descartan columnas que añada el servidor), con su `company_id` y sin IDs duplicados; cada relación se verifica en su modelo destino con el mismo dominio exacto de compañía y el mismo context más `active_test=False` (solo esa relectura interna de IDs: un registro archivado de la misma sociedad cuenta como existente; el dominio, los IDs, los campos y las lecturas principales no cambian). Cruzada, omitida, ajena, compartida (`company_id=False`) o no verificable → `ExpedienteScopeError`, con razón estática y nombres del catálogo (nunca valores, IDs ni entrada del llamante). Modelos sin `company_id` (`ir.*`, `res.currency`…) y relaciones a modelos fuera del catálogo se rechazan al construir.
- Identidad: solo `OdooReadIdentity("joquetey_shared", "monitor")` (slug canónico de la celda), de solo lectura; Marketplace queda fuera del wiring. Celdas `pbs` y `room_service` denegadas. La preparación de borradores usa otra identidad Odoo (canal de borradores existente y E4) que no pasa por este adaptador.

## Registro LLM (`llm.py`) — fuente única de nombres de modelo
- Tiers: `gemini_flash`, `gemini_flash_lite`, `gemini_pro`, `imagen`, `gemini_embedding`, `claude_sonnet`, `claude_opus`, `claude_haiku`, `gpt_quality`, `gpt_fast`, `grok_fast`, `grok_quality` → `get_model(tier)`. Los ids concretos viven SOLO en `_DEFAULTS` / `_ROUTER_SLUGS` de `llm.py` (no copiarlos aquí); `provider_of()` devuelve `gemini` | `anthropic` | `openai` | `xai`.
- **Reparación 2026-10-17 (ola 1 del plano IA)**: `claude_sonnet` y `grok_fast`/`grok_quality` apuntaban a modelos que ya no existen (verificado por API; histórico de retiradas en el comentario de `_DEFAULTS`). Se sustituyeron por los vigentes de su familia: es reparación, no cambio de calidad. El refresco de calidad del resto (Gemini 3.x) es la decisión D-E, servicio a servicio con su eval (ola 2). Ojo al subir el pin: la familia Claude 5.x rechaza `temperature` (Opus siempre; Sonnet/Haiku con valores no default) — un consumidor que llame a Anthropic con `get_model("claude_sonnet")` y `temperature` recibirá 400.
- **D-F (Diego, 2026-10-18) — Gemini 3.x en todos los tiers Gemini**, en directo y en OpenRouter: OpenRouter retira `google/gemini-2.5-flash`, `-flash-lite` y `-pro` el 2026-10-20 (su `expiration_date`) y Google ya da 404 «no longer available to new users» a `gemini-2.5-flash-lite` por la API directa. Ids verificados el 2026-10-18 en `GET /v1beta/models` de Google y en el listado público de OpenRouter (los concretos, en `_DEFAULTS` / `_ROUTER_SLUGS`). Smoke real por tier y vía: `scripts/smoke_gemini_tiers.py --live` (NO corre en CI; claves del entorno, salida sin contenido); evidencia del 2026-10-18 en `docs/evidence/gemini3-smoke-20261018.json`.
- Tiers nuevos (ola 1): `claude_opus`, `claude_haiku`, `gpt_quality`, `gpt_fast` (chat, enrutables) y `gemini_embedding` (NO enrutable ni de chat, como `imagen`: se llama por su endpoint con `get_model`). Guard L-014 por familia: `claude-*`, `gpt-*`, `gemini-embedding-*` (no `text-embedding-*`, que es también OpenAI). Los ids directos de xAI no son verificables sin `XAI_API_KEY`: los `grok_*` siguen dry.
- `gemini_flash_lite` (2026-09-11, SPEC-RAILWAY-AUTOMATION-MIGRATION-20260911 WI-1): tier de coste mínimo para los jobs recurrentes en Railway — clasificar un delta ya acotado, resumir comentarios anonimizados. Misma familia/capacidades que `gemini_flash` (`capabilities("gemini_flash_lite") == capabilities("gemini_flash")`), mismo razonamiento mínimo por defecto, mismo trato en la cascada (`google-direct` incluido en `_GEMINI_DIRECT_TIERS`). Slug OpenRouter: `google/<id del tier>`.
- Override de emergencia sin deploy: env `NK_MODEL_<TIER>` (p.ej. `NK_MODEL_GEMINI_FLASH`) en Railway.
- Guard L-014: un override no puede cruzar de familia (`NK_MODEL_GEMINI_FLASH=grok-4` → `CrossProviderOverrideError`). Desde la ola 1 cubre también el slug de OpenRouter `NK_MODEL_<TIER>_SLUG` (prefijo de proveedor + familia, en `router_slug`, así que `complete()` lo hereda).
- `gemini_config_sdk()` / `gemini_config_rest()` piden razonamiento MÍNIMO por defecto (`thinking_budget=0`, protege `max_output_tokens`). ⚠️ **Gemini 3.x no es homogéneo** (verificado por API el 2026-10-18): `gemini-3.5-flash-lite` RECHAZA `thinkingBudget=0` (400) y quiere `thinkingLevel=minimal`; `gemini-3.8-flash` acepta `thinkingBudget=0` y RECHAZA `minimal`; `gemini-3.1-pro-preview` y `gemini-2.5-pro` solo funcionan razonando; `gemini-4-argon` (el `gemini_pro` desde el 2026-10-18, D-F bis) acepta `thinkingBudget=0`, RECHAZA `minimal` y sin thinkingConfig razona en dinámico. Por eso aceptan `model=` o `tier=` y traducen al formato de ese modelo (`_GEMINI_MIN_THINKING`); sin modelo envían `thinking_budget=0` como siempre (vale para `gemini_flash` y `gemini_pro`, NO para `gemini_flash_lite`: pasarle `tier=`). `thinking_level=` fija el nivel de Gemini 3.x (excluyente con un budget > 0). El leg directo lo resuelve solo. Modelo fuera de la tabla: `pro` en el id → sin thinkingConfig; si no, budget 0.
- En OpenRouter el razonamiento de Gemini 3.x es obligatorio (`reasoning.enabled=false` → 400): los tiers `gemini_flash`/`gemini_flash_lite` salen con `reasoning.effort="low"` por defecto, también en `complete()` legado (0 tokens de razonamiento medidos; sin eso los 16 tokens por defecto de `complete()` se los comería el razonamiento). `gemini_pro` conserva el dinámico.
- xAI Fase 1 (dry): `complete(tier, messages, ...)` solo para `grok_*`. Sin `XAI_API_KEY` o sin `NK_XAI_LIVE=1` falla cerrado y no llama a la red. Tests inyectan `http_post`. Grok no cubre embeddings ni imagen (`capabilities()`).
- **Cascada de fallback de `complete()` LEGADO** (mandato 2026-08-31, `.ag/decisions_log.md` → LLM-FALLBACK-OPENROUTER-MANDATORY): con `NK_ROUTER=openrouter`, un fallo de TRANSPORTE (HTTP ≥400, red, timeout, o falta de `OPENROUTER_API_KEY`) cae al siguiente proveedor con credencial: `openrouter → gemini_directo (solo tiers gemini) → openai → anthropic`. Un 200 con JSON inválido NO encadena (`parsed_json=None` como siempre). `LLMResult.provider` etiqueta el leg real: `openrouter:google` / `google-direct` / `openai-fallback` / `anthropic-fallback`. Si todo falla: `CascadeExhausted` (hereda de `ProviderNotConfigured`) con la cadena de intentos sin contenido. Los legs openai/anthropic cruzan familia POR DISEÑO (el guard L-014 es de overrides de env, no de la cascada). Embeddings/imagen siguen sin enrutarse ni fallbackearse; el leg anthropic no tiene `response_format` nativo — schema por instrucción de sistema + parseo.
- **Plano IA — `ai_policy.py` es la FUENTE CANÓNICA de la política por clase de trabajo** (SPEC-AI-PLANE-20261017 §4; decisiones D1, D2, D3, D4 y D-A de Diego del 2026-10-17). Vive en este paquete y no en un YAML de `apps-config` porque los servicios de Railway no tienen ese repo; cualquier export (broker, Command Center) se genera con `ai_policy.as_dict()`. Clases: `clasificacion_masiva`, `cliente_dinero_tiempo_real`, `cliente_dinero_asincrono`, `codigo`, `revision`, `contexto_largo`, `coordinacion`, `embeddings`, `imagen`, `agente_departamento` (2026-11-14: un único paso `claude_opus@anthropic_direct`, sin caída a ningún otro proveedor ni modelo), `auditoria_ejecutiva` (política `2026-12-14.1`, SPEC-OFICINA-EJECUTIVA-CHAT-20261214 §6: `gpt_quality@openai_direct` → `gpt_quality@openrouter`, sin paso Claude ni cadena de suscripción, con la regla `auditor_independiente_del_autor`, que ejecuta `complete_for` y que `validate()` solo admite en clases `lane=api` sin suscripción), `razonamiento_ejecutivo` (política `2026-12-19.1`, orden E4 de Diego 02233f4c: `lane=subscription`, `api_chain` vacía, `subscription_chain` exclusivamente CLI `claude`, sin fallback ni reglas de broker; `complete_for` la rechaza con `ClassNotApiExecutable`; el broker de Apps genera su config desde `as_dict()`). Cada una declara `lane` (`api` | `subscription`), `api_chain` (pasos `{tier, via}`, vía ∈ `openrouter` / `anthropic_direct` / `openai_direct` / `gemini_direct`) y `subscription_chain` (CLIs `claude` / `codex` / `agy` / `grok` para el broker de la ola 4; `agy` es Antigravity CLI, que sustituye a Gemini CLI desde la política 2026-10-20.1 porque Google la cerró a las cuentas particulares; la regla «familia distinta a la del autor» de `revision` la aplica el broker). Se valida al cargar `nickname_common.llm` (que importa `ai_policy` al final): tier inexistente, vía incoherente con la familia, embeddings/imagen por OpenRouter o una lista D-A mal formada rompen el arranque, no la primera llamada. La política habla de tiers, nunca de modelos. Orden de las cadenas (D2 + SPEC §4): `claude_*@openrouter` es la vía normal de Claude (BYOK, crédito Team) y va primero; en Gemini y GPT, que no tienen crédito, la vía directa va antes y `@openrouter` queda como último recurso medido. `codigo` no tiene cadena API: su último recurso OpenRouter con cuota agotada es la regla de broker `openrouter_ultimo_recurso_cuota_agotada`.
- **D-A (híbrido)**: Claude sale por OpenRouter con BYOK hacia la organización de Anthropic (lo absorbe el crédito de API del plan Team; cifra y cuenta en la SPEC §0) y cada agente conserva su clave OpenRouter con tope diario. Ese tope solo cubre el gasto BYOK si la clave tiene `includeByokInLimit: true` (lo fija la política de una clave por agente de `.ag/api/credentials_map.md`; comprobarlo en cada clave con `GET /api/v1/key` antes de contar con él). Además, `claude_sonnet@anthropic_direct` es el respaldo si OpenRouter cae, y la clave sola NO lo autoriza (la misma `ANTHROPIC_API_KEY` compartida existe en otros servicios, ver `credentials_map.md`): el paso exige además que `NK_AGENT_NAME` esté en `ai_policy.ANTHROPIC_DIRECT_AUTHORIZED` — por decisión de Diego, `nickname-recobro-agent`, `nickname-facturas-agent`, en `nickname-odoo-agent` solo los jobs CFO (`job_id` que empiece por `cfo`) y, desde el 2026-11-14 (política `2026-11-14.1`), los doce servicios de departamento virtual solo con los jobs `resumen_parte` y `agente_responsable` (clase `agente_departamento`; el esfuerzo de `reasoning={"effort": …}` llega a la API como `output_config.effort`). Si no, se salta con `no-autorizado-D-A`. El BYOK se configura en la cuenta de OpenRouter, no en código.
- **`complete_for(clase, messages, *, guard, budget_exempt=None, json_schema=None, max_tokens=1024, temperature=None, http_post=None, timeout=30, service/job_id/run_id/reason, tier=None, stop=None, json_schema_strict=True, data_collection="deny", reasoning=None, byok_provider_order=True, author=None, actor=None)`** — la puerta nueva. Recorre la `api_chain` de la clase reutilizando los legs de la cascada:
  - Antes de tocar red o presupuesto se resuelve el modelo de todos los pasos: un override roto (`NK_MODEL_<TIER>` o `_SLUG`) revienta con `CrossProviderOverrideError`, no encadena.
  - **Router (2026-10-18)**: paso `@openrouter` siempre que haya `OPENROUTER_API_KEY`, sin necesidad de `NK_ROUTER=openrouter` (la política de la clase ya decide cuándo se usa OpenRouter). **Palanca de rollback sin deploy: `NK_ROUTER=off`** → los pasos OpenRouter se saltan (`router-apagado`); `router_allowed_for_policy()` lo expone. `complete()` legado NO cambia: sigue enrutando solo con `NK_ROUTER=openrouter`. Paso directo solo con su clave (y `anthropic_direct`, con la autorización D-A). Un paso que no se intenta queda en la lista de intentos con su motivo: `router-apagado`, `sin-credencial`, `no-autorizado-D-A`, `sin-precio` o `puerta-caida`.
  - Solo los fallos de TRANSPORTE encadenan (HTTP ≥400, red, timeout); un 200 con JSON inválido no (evento `content_error`). Un fallo de PUERTA (red, timeout, 401, 402: la clave o el host, no el modelo) salta el resto de pasos de la misma vía (`puerta-caida`). Todo agotado → `CascadeExhausted` con `vía[tier](motivo)` y `exc.usage_event` (`timeout` si todos los intentos de red fueron timeouts; si no, `transport_error`), sin contenido. Clase sin `api_chain` (carril suscripción) o de tiers que no son de chat → `ClassNotApiExecutable` (ValueError), sin red.
  - **Presupuesto obligatorio**: `guard` es un argumento requerido; `guard=None` exige `budget_exempt="<motivo>"` (si no, ValueError). Con guard: `check_before_call()` antes del primer paso (el `BudgetExhausted` sale sin tocar la red y con `exc.usage_event` budget_blocked); tras el éxito `record_call(coste)` y `check_call_cost(coste)` — si se supera el tope por llamada se propaga `BudgetExhausted` con la respuesta pagada en `exc.result`. **Con guard, un paso directo cuyo modelo no tiene precio verificado en `cost_catalog` se salta en cerrado (`sin-precio`)**: Anthropic y OpenAI directos no informan coste y el guard no podría sumarlos. Desde el 2026-10-18 los modelos del registro de Claude y GPT tienen precio en el catálogo, así que sus respaldos directos SÍ corren con guard y suman coste de catálogo (`cost_source=catalog`); `sin-precio` queda para overrides sin precio. Con `budget_exempt` explícito se ejecutan siempre. Un coste desconocido es `None`/`unavailable` y el guard NUNCA lo suma como 0.
  - Coste: el que informa OpenRouter (con BYOK, `usage.is_byok=true`, el gasto es la SUMA de `usage.cost` —comisión de OpenRouter— y `cost_details.upstream_inference_cost` —lo que factura el proveedor—; sin BYOK, `usage.cost`; sin la marca, el mayor de los dos) → catálogo verificado (con los tokens de razonamiento de Gemini, `thoughtsTokenCount`, como salida) → `None`/`unavailable`, nunca 0 y con aviso en el log si había guard. El resultado lleva `usage_event` (`LLMUsageEventV1`, sin PII ni prompt; `output_tokens` facturados, razonamiento incluido; `service` sale de `NK_AGENT_NAME`).
  - `LLMResult.provider` etiqueta el paso real: `openrouter:anthropic` / `openrouter:openai` / `openrouter:google` / `anthropic-direct` / `openai-direct` / `google-direct`. Diferencias con los legs legados, solo en `complete_for`: `temperature` no se envía si no se pide (Claude 5.x y GPT de razonamiento la rechazan); `anthropic-direct` usa structured outputs nativos (`output_config.format`); `openai-direct` usa `max_completion_tokens`.
  - **`tier=`** (fase «solo transporte» de D-E: cambiar de familia exige eval, así que el consumidor fija el tier que ya usa): mismas vías de la clase con ese tier, cada una una vez y solo si le sirve; si la clase tiene pasos de la familia del tier manda su orden (D2: Claude por OpenRouter primero, Gemini/GPT directo primero); si ninguna vía de la clase le sirve, o la clase no tiene cadena API, la cadena legado del tier (`openrouter` → directo de su familia). Mismo BudgetGuard y mismo `LLMUsageEventV1` (`reason` lleva `;tier:<tier>`). Lógica en `ai_policy.api_chain_for_tier`.
  - **Leg OpenRouter, preferencia BYOK** (2026-10-18, también en `complete()` legado): slugs `google/*` salen con `provider.order=["google-ai-studio"]` y `anthropic/*` con `["anthropic"]`, siempre con `allow_fallbacks=true` (Vertex u otros siguen de respaldo). `byok_provider_order=False` no lo envía. El BYOK no está garantizado en cada llamada (una real del 2026-10-18 salió por AI Studio con `is_byok=false`). En `complete()` legado, con `is_byok=true`, `usage["cost_micros"]` es comisión + `upstream_inference_cost` (antes solo la comisión, 0: el BudgetGuard de sus consumidores sumaba 0).
  - **Leg OpenRouter**: `provider.data_collection="deny"` por defecto (solo proveedores que no guardan ni entrenan; `data_collection=None` no lo envía) y `reasoning` en passthrough (`{"effort": ...}`, `{"enabled": False}`, `{"max_tokens": n}`; en Gemini directo se traduce a thinkingLevel/budget; Anthropic/OpenAI directos lo ignoran). ⚠️ Gemini 3.x en OpenRouter rechaza `{"enabled": False}`.
  - **Independencia del auditor (2026-12-14)**: en las clases con la regla `auditor_independiente_del_autor` (hoy `auditoria_ejecutiva`) la comprobación la hace el cliente común, no quien llama. `author=AuthorProvenance(family, actor, credential_ref)` es la procedencia del autor de lo que se audita y `actor=` quien audita. Antes de cada intento de red se descarta el paso (`self-audit:mismo-actor` / `misma-familia` / `misma-credencial` en la lista de intentos) si coincide con el autor el actor, la familia efectiva del modelo (`provider_of` del tier del paso: OpenRouter no es otra familia) o la credencial que usaría la vía. Vale igual con `tier=` fijado, en cada fallback, con overrides `NK_MODEL_<TIER>`/`_SLUG` (no cruzan de familia, L-014) y en la cadena legado. Tres salidas, las tres sin heredar de `ProviderNotConfigured`: ningún paso independiente → **`SelfAuditRejected`** (antes de tocar presupuesto o red); `author` ausente, incompleto o de familia que no sea la de `provider_of`, o sin `actor` → **`AuditProvenanceUnknown`** (el consumidor lo traduce a `AUDIT_PENDING`); queda algún paso independiente pero ninguno responde → `CascadeExhausted` de siempre. En una clase sin la regla, `author`/`actor` son un `ValueError`. `complete()` legado no conoce clases: no sirve para auditar.
  - **`LLMResult.family` y `LLMResult.credential_ref`** (solo `complete_for`; `None` en `complete()`): familia efectiva del modelo que respondió (`anthropic` / `openai` / `gemini` / `xai`) y referencia opaca de la clave usada (digest truncado con separación de dominio: nunca la clave, la misma clave da la misma referencia en cualquier servicio y vía). Son la procedencia que el servicio guarda del autor y entrega después al auditor como `AuthorProvenance`.
  - **`LLMResult.finish_reason`** normalizado en TODOS los legs (también los de `complete()`): `stop` | `length` | `content_filter` | `other` (`FINISH_REASONS`).
  - **Multimodal**: `content` puede ser una lista de partes estilo OpenAI (`text`, `image_url` con data: URI o URL, `file` con `file_data` PDF en base64). OpenRouter y OpenAI (chat/completions) las reciben tal cual (un `file_data` sin prefijo se completa a data: URI); Anthropic como bloques `image` (base64/url) y `document` (solo PDF); Gemini como `inlineData` / `fileData`. El sistema solo admite texto. Una parte inválida es ValueError (no encadena, no toca la red).
  - **`stop=[...]`** en todos los legs (`stop` / `stop_sequences` / `stopSequences`; algunos GPT de razonamiento lo rechazan con 400, que encadena). **`json_schema_strict`** fija el `strict` del json_schema de los legs estilo OpenAI (por defecto True).
  - `complete()` legado NO cambia su semántica (router con `NK_ROUTER=openrouter`, misma cascada, etiquetas `*-fallback`, `usage_event=None`); hereda del registro D-F, el `reasoning.effort=low` de los tiers gemini flash, `finish_reason` y la traducción multimodal de los legs.
- El canary de NightWatch (task 15) vigila a diario que los modelos del registro sigan vivos. xAI queda `unmonitored` hasta provisionar key (Fase 2). Su lista NO se lee de aquí: vive en `nightwatch/config.yaml` (`tasks.15_model_canary.models`) del repo NightWatch y se sincroniza a mano con `_DEFAULTS` tras cada cambio del registro (la ola 6 lo cambia para que lea el registro).
- Origen del patrón (retirada silenciosa de gemini-2.0-flash): L-014 en `.ag/learnings.md`.

## Evals (`evals.py`)
- Golden sets JSONL (`{"id", "input", "expected"}`) + `run_golden(path, fn)` → accuracy y fallos.
- Convención para CONSUMIDORES con golden set propio: tests marcados `@pytest.mark.eval` llaman al LLM REAL → excluir en su CI con `pytest -m "not eval"`, correr aparte con `pytest -m eval -v` (con keys). Ejemplo real: `nickname-management-gmail` (`management_inbox_classification` en `.ag/contracts/governance.yaml`, `eval_gate: pytest -m eval ≥0.85`).
- Este repo NO tiene hoy tests `eval` propios ni marker registrado; su CI/`verify.sh` corren `pytest tests/` sin filtro `-m` (ver Testing). Si se añade un test `eval` aquí, hay que sumar `-m "not eval"` a `verify.yml`/`verify.sh` o correrá en CI contra un LLM real sin keys.
- Gate: cambio de modelo o prompt en un servicio con golden set debe pasar su eval antes de deploy.

## Observabilidad y presupuesto LLM (WI-1, SPEC-RAILWAY-AUTOMATION-MIGRATION-20260911)

Nace del incidente de agotamiento de límites por ejecuciones recurrentes sobre contexto
conversacional largo (supervisión de Room Service cada 15 min, >200k tokens por pasada).
Cuatro piezas, cada una en su propio módulo, cero dependencias externas:

- **`models/llm_usage.py`** — `AutomationRunV1` (una ejecución de un job: huella,
  si hubo novedad, si hizo falta LLM) y `LLMUsageEventV1` (una llamada real o
  bloqueada: proveedor, modelo, tokens, coste, motivo). Invariante DURO
  reforzado en `__post_init__` — no una convención: `cost_source="unavailable"`
  exige `cost_micros=None`; `cost_source` en `{provider_response, catalog}`
  exige `cost_micros` con valor. Construir uno inconsistente lanza
  `ValueError` en el momento, no produce un "0 gastado" silencioso más tarde.
  Ninguno de los dos modelos lleva PII, prompt ni respuesta — son metadatos
  de ejecución y gasto exclusivamente.
- **`budget.py`** — `BudgetGuard`: corte de gasto mensual fail-closed
  (`check_before_call()`) + auditoría post-hoc del tope por llamada
  (`check_call_cost()`, el coste real solo se conoce tras la respuesta) +
  registro (`record_call()`, un `cost_micros=None` NUNCA suma como 0). El
  estado de gasto acumulado lo persiste el CONSUMIDOR detrás del protocolo
  `BudgetStore` (Railway Volume, tabla, lo que tenga) — este módulo no sabe
  de ficheros ni de DBs, y no serializa nada por sí mismo: un store con
  escritura concurrente debe serializarse en el propio store (ver tests de
  concurrencia en `tests/test_budget.py` para el patrón con `threading.Lock`).
  Un store que lanza excepción o devuelve un negativo BLOQUEA
  (`BudgetBlockedReason.STORE_UNAVAILABLE`) — nunca se interpreta como
  presupuesto disponible. `BudgetStatus.store_error` (y `to_dict()["budget.
  readable"]`) distingue esa causa de un mes agotado de verdad: ambas dan
  `blocked=True`, pero solo una necesita arreglar el store en vez de esperar
  al mes que viene.
- **`cost_catalog.py`** — fallback de coste SOLO para cuando el proveedor no
  lo informa (p.ej. el leg `google-direct`, que da tokens pero nunca coste).
  El leg OpenRouter primario SÍ trae coste real vía `usage.include=True` y no
  pasa por aquí. En `complete_for` es además la puerta de los pasos directos
  con guard: modelo sin precio aquí → `sin-precio`. Desde el 2026-10-18 (D-F) entran además los Gemini 3.x y los Claude/GPT del registro con el método 2 del módulo (`pricing` pass-through del endpoint de PRIMERA parte de OpenRouter, deshaciendo su `discount`; el listado general puede dar el precio de otro endpoint y con descuento — gemini-3.8-flash, ver comentario) y tramo de contexto largo (`overrides` con `min_prompt_tokens`); los tres Gemini, contrastados además con cargos upstream reales del smoke. Catálogo deliberadamente corto: `gemini-2.5-pro`
  (verificado 2026-08-25) y `gemini-2.5-flash-lite` (cargo real y readback
  del 2026-09-13, `docs/evidence/flash-lite-cost-20260913.json`). Flash-Lite
  cubre texto estándar sin caché ni herramientas; audio, prioridad, batch y
  descuentos no se infieren de ese precio. Añadir un
  modelo sin verificarlo así está prohibido — un precio no verificado que se
  usara para "cortar presupuesto" o "declarar ahorro" sería exactamente el
  antipatrón que la SPEC prohíbe en su §17. Modelo ausente → `None`, nunca un
  número inventado.
- **`fingerprint.py`** — `fingerprint(obj)` (SHA-256 de JSON canónico,
  estable ante reordenar claves de dict) e `idempotency_key(*parts)` (clave
  legible tipo `"feedback:2026-09-10"`, construida SIEMPRE con datos del
  periodo, nunca con la hora de ejecución). Es lo que permite "huella sin
  cambios → cero LLM" (checkers de delta) y "mismo periodo → no reprocesar"
  (informes diarios idempotentes).

Patrón de uso en código NUEVO (plano IA, ola 1) — `complete_for` hace el
presupuesto, el coste y el evento por ti:
```python
from nickname_common.budget import BudgetGuard, BudgetExhausted
from nickname_common.llm import complete_for, CascadeExhausted

guard = BudgetGuard(store=mi_store, month_limit_micros=LIMITE_MES, per_call_limit_micros=TOPE_LLAMADA)
try:
    # en odoo-agent, los jobs CFO pasan job_id="cfo_<job>" para el respaldo D-A
    res = complete_for("clasificacion_masiva", mensajes, guard=guard, json_schema=schema)
except BudgetExhausted as exc:
    ...  # conservar lo determinista; exc.usage_event / exc.result si los hay
except CascadeExhausted as exc:
    ...  # todos los pasos fallaron; exc.usage_event (transport_error)
guardar(res.usage_event.to_dict())
```

Patrón legado (consumidores de `complete()`), combinado a mano en un job:
```python
from nickname_common.fingerprint import fingerprint, idempotency_key
from nickname_common.budget import BudgetGuard, BudgetExhausted
from nickname_common.models import AutomationRunV1, LLMUsageEventV1, CostSource
from nickname_common import llm
from nickname_common.cost_catalog import estimate_cost_micros

huella = fingerprint({"sha": sha, "ci": ci_status})
if huella == huella_anterior:
    return  # AutomationRunV1(changed=False, llm_required=False, llm_calls=0)

try:
    guard.check_before_call()
except BudgetExhausted:
    return  # conservar resultado determinista, marcar outcome=budget_blocked

resultado = llm.complete("gemini_flash_lite", mensajes, json_schema=schema)
cost = resultado.usage.get("cost_micros")
cost_source = CostSource.PROVIDER_RESPONSE if cost is not None else CostSource.CATALOG
if cost is None:
    cost = estimate_cost_micros(resultado.model, input_tokens=..., output_tokens=...)
    cost_source = CostSource.CATALOG if cost is not None else CostSource.UNAVAILABLE
guard.record_call(cost)
```

## Libro de uso persistente (`usage_ledger.py`, opt-in)
Almacén SQLite (stdlib) de intentos LLM para servicios cuyo gasto acumulado se pierde o se duplica al reiniciar. **Nada lo importa ni lo usa por defecto**, sin variables de entorno. Un fichero = un servicio + una moneda. El gasto del mes se proyecta desde `LLMUsageEventV1` completos; no hay forma de sumar un importe suelto.

```python
import tempfile, uuid
from datetime import datetime, timezone
from pathlib import Path
from nickname_common.models import CostSource, LLMOutcome, LLMUsageEventV1
from nickname_common.usage_ledger import UsageLedger, UsageLedgerError

ruta = Path(tempfile.mkdtemp()) / "uso.sqlite3"   # directorio privado, ruta absoluta
# Alta: UNA vez y a mano, nunca al arrancar. Guardar ledger_id fuera del fichero.
ledger_id = UsageLedger.create(ruta, service="mi-servicio", currency="USD", first_period="2027-01").ledger_id
# Arranque del servicio: solo reabre; si el fichero falta o es otro, UsageLedgerError.
ledger = UsageLedger(ruta, ledger_id=ledger_id, service="mi-servicio", currency="USD")

TOPE_MICROS = 5_000_000   # del consumidor; el libro no conoce topes

def comprobar_margen(intento, ahora, primer_intento_autorizado):
    """Decide el CONSUMIDOR, antes de reservar. La autorización llega de fuera y vale para UN intento."""
    try:
        gastado = ledger.month_used_micros(ahora)
    except UsageLedgerError as exc:
        if exc.code == "month_without_events" and intento == primer_intento_autorizado:
            return   # autorizado sin gasto conocido: no equivale a haber gastado 0
        raise        # pendiente, incierto, libro inválido o mes vacío sin autorización
    if gastado >= TOPE_MICROS:
        raise RuntimeError("tope mensual alcanzado")

def registrar(intento, ahora, coste, primer_intento_autorizado=None):
    ciclo = uuid.uuid4().hex
    comprobar_margen(intento, ahora, primer_intento_autorizado)
    ledger.reserve(intento, run_id=ciclo, provider="openrouter:google", at=ahora)  # si lanza, NO llamar
    evento = LLMUsageEventV1(   # aquí iría el evento completo de ESE intento de red
        service="mi-servicio", job_id="job", run_id=ciclo, reason="ejemplo", provider="openrouter:google",
        requested_model="modelo", outcome=LLMOutcome.SERVED, cost_micros=coste, cost_source=CostSource.PROVIDER_RESPONSE)
    ledger.settle(intento, evento)
    ledger.settle(intento, evento)   # repetir la confirmación no suma

enero, febrero = datetime(2027, 1, 15, tzinfo=timezone.utc), datetime(2027, 2, 1, tzinfo=timezone.utc)
primero = uuid.uuid4().hex           # en real, el UUID que fija quien autoriza, no este proceso
registrar(primero, enero, 41, primer_intento_autorizado=primero)
registrar(uuid.uuid4().hex, enero, 41)               # ya hay gasto cierto: decide el tope
print(ledger.month_used_micros(enero))               # 82
print(ledger.month_usage(febrero).used_micros)       # None: febrero está vacío, no a cero
```

- Estados: `cost_known` (incluye 0 informado), `cost_unknown`, `outcome_uncertain` (timeout/transporte) y `pending`. Los tres últimos bloquean `month_used_micros` de su mes (`reconciliation_required`); `month_usage` da el recuento y `unresolved()` lo que hay que conciliar.
- **Mes sin eventos ≠ cero**: `month_used_micros` lanza `month_without_events` y `month_usage` da `used_micros=None` con recuentos a 0. Solo devuelve 0 si hay intentos y todos acreditan 0. Cada mes empieza así, y su primer intento exige una autorización separada, ajena al libro y ligada a un `attempt_id` concreto (de un solo uso: la identidad no se reserva dos veces). El libro no la guarda ni la comprueba, y no hay que fabricar un evento a 0 para desbloquear el mes.
- **Validez**: cada operación revalida todas las filas con las reglas del alta y el cierre (identidades, proveedor, periodo cubierto, estado, coste y forma de la huella). Una sola inválida, aunque sea de otro mes, da `ledger_invalid` e impide leer y reservar.
- **No es compatible con `BudgetGuard`**: `record_call` solo entrega un importe y omite los `None`. Pasarlo como `store` bloquea (`STORE_UNAVAILABLE`); no escribir un adaptador que lo sortee. `complete_for` tampoco puede alimentarlo en general: emite un evento por cascada, no por intento, y un paso previo fallido no consta. Conectarlo exige un cambio aparte del transporte.
- Límites: el gasto es el REGISTRADO, no el total del servicio si hay llamadas por otra vía. `first_period` es una declaración del operador (servicio que ya gastó este mes → el siguiente). Una llamada en curso también es `pending`: bloquea la lectura del mes y no prueba que el proceso muriera. Un `pending` se cierra con su evento; `cost_unknown` y `outcome_uncertain` son definitivos (no hay vía de corrección). En el ejemplo anterior leer y reservar son pasos separados: dos procesos pueden pasar a la vez el tope, y `reserve` no lo comprueba (con 99 de 100, dos reservas de 1 acaban en 101); para eso está la reserva con tope de abajo. No detecta la restauración de una copia antigua del mismo libro ni una edición manual coherente (otro importe, otro mes cubierto o una fila borrada). Que la ruta exista no acredita un volumen persistente: comprobarlo en el destino.

### Reserva con tope (`reserve_within_limit`, opt-in)
Comprueba el margen y registra el intento en la misma transacción SQLite. Nadie la usa todavía; `reserve` y `settle` no cambian, ni el esquema.

```python
import tempfile, uuid
from datetime import datetime, timezone
from pathlib import Path
from nickname_common.models import CostSource, LLMOutcome, LLMUsageEventV1
from nickname_common.usage_ledger import UsageLedger, UsageLedgerError

ledger = UsageLedger.create(   # alta, como arriba: una vez y a mano
    Path(tempfile.mkdtemp()) / "uso.sqlite3", service="mi-servicio", currency="USD", first_period="2027-01")

def registrar(intento, coste, apertura=None):
    ciclo = uuid.uuid4().hex
    ledger.reserve_within_limit(   # si lanza, NO llamar
        intento, run_id=ciclo, provider="openrouter:google", at=datetime(2027, 1, 15, tzinfo=timezone.utc),
        period="2027-01", currency="USD",
        month_limit_micros=100,    # tope vigente, lo fija el consumidor
        max_cost_micros=41,        # máximo ACOTADO de este intento; si no se conoce, no hay llamada
        opening_attempt_id=apertura)
    ledger.settle(intento, LLMUsageEventV1(   # aquí iría el evento completo de ESE intento de red
        service="mi-servicio", job_id="job", run_id=ciclo, reason="ejemplo", provider="openrouter:google",
        requested_model="modelo", outcome=LLMOutcome.SERVED, cost_micros=coste, cost_source=CostSource.PROVIDER_RESPONSE))

primero = uuid.uuid4().hex         # en real, el UUID que fija quien autoriza abrir el mes, no este proceso
registrar(primero, 41, apertura=primero)
registrar(uuid.uuid4().hex, 41)    # mes ya abierto: sin apertura
try:
    registrar(uuid.uuid4().hex, 41)
except UsageLedgerError as exc:
    rechazo = exc.code             # month_limit_exceeded: 82 + 41 > 100
```

- Admite si gasto cierto del mes + `max_cost_micros` ≤ `month_limit_micros`. Ambos, enteros positivos en micros; `period` y `currency` deben coincidir con el mes UTC de `at` y con el libro. Ese mes se calcula una sola vez, con una única lectura del desfase: el admitido es el registrado (solo en esta vía; `reserve` y las lecturas no cambian). No estima precios ni guarda el tope o el máximo.
- **Un intento en curso como mucho**: cualquier `pending`, `cost_unknown` u `outcome_uncertain` del libro, **también de otro mes**, da `reconciliation_required` (más estricto que `month_used_micros`, que mira solo su mes). Nada se libera por tiempo. Como `cost_unknown` y `outcome_uncertain` no tienen vía de corrección, uno solo cierra esta vía en ese libro hasta que exista una conciliación, que es un cambio aparte.
- **Mes vacío**: exige `opening_attempt_id`, la referencia externa a ESE primer intento (si es otro, `opening_mismatch`). En un mes con intentos se rechaza (`month_already_opened`): no es un permiso ordinario. No acredita gasto cero; quien autoriza responde del gasto previo que el libro no ve.
- **Una unidad de gasto = un único libro completo**. No protege una credencial o un tope repartidos entre varios libros, ni las llamadas que salgan por `reserve` sin tope o sin pasar por el libro.
- El libro no acredita la autoridad ni la vigencia del tope y de la apertura, que `at` sea la hora real, que el máximo sea cierto ni el límite efectivo del proveedor. Si el coste real supera el máximo declarado, se registra tal cual y puede rebasar el tope; la siguiente reserva ya lo cuenta.

### Prueba de precio del intento (`confirmed_event`, opt-in, S0.2a)
`confirmed_event(event, status, text)` devuelve **el mismo** `event` solo si la respuesta cruda del intento prueba su precio completo; si no, `None`. Nadie la llama por defecto: `complete_for`, `complete`, `settle` y el cálculo de coste no cambian. Sirve igual a los tres consumidores (Ops y los otros dos servicios que liquidan en el libro), con este patrón:

```python
import dataclasses
from nickname_common.models import CostSource
from nickname_common.usage_ledger import confirmed_event

crudo = []
def post(url, headers, body, timeout):          # envuelve el http_post que ya use el servicio
    status, text = http_post_real(url, headers, body, timeout)
    crudo.append((status, text))                 # en memoria; nunca al log
    return status, text

res = complete_for(clase, mensajes, guard=..., http_post=post)
ev = confirmed_event(res.usage_event, *crudo[-1])   # el intento servido es el último
if ev is None:                                   # sin precio probado: no liquidar como gasto cierto
    ev = dataclasses.replace(res.usage_event, cost_micros=None, cost_source=CostSource.UNAVAILABLE)
ledger.settle(intento, ev)                       # cost_unknown bloquea en vez de liquidar 0
```

- Exige HTTP 200; evento `served`, `provider` `openrouter:*`, USD y `cost_source=provider_response` (nunca catálogo); `usage.is_byok` booleano explícito; `usage.cost` numérico JSON, finito y ≥ 0; con BYOK, además `cost_details.upstream_inference_cost`. El total (cost + upstream con BYOK, solo cost sin él) se suma en `Decimal`, sin floats, y se redondea una vez a micros (mitad al par): tiene que coincidir con `event.cost_micros`.
- Devuelve `None` si: falta `is_byok` o `cost`; hay BYOK sin upstream (el caso real de Ops: `is_byok=true`, `cost=0` y sin upstream se liquidaba 0 y dejaba pasar otra llamada); sin BYOK, upstream es distinto de 0 y de `cost`; hay claves repetidas, `NaN`/`Infinity` o cualquier error decimal; aparece una `currency` explícita distinta de `USD` en la respuesta, `usage` o `cost_details`; o `server_tool_cost` o `upstream_inference_request_cost` son positivos o no válidos. Esos dos cargos no se convierten, suman ni atribuyen, porque la respuesta no acredita que `cost` los incluya.
- Admite el doble cero expreso (BYOK con `cost=0` y `upstream=0`) y el ordinario explícito (`is_byok=false` con `cost`, y upstream ausente, 0 o igual a `cost`).
- No registra el cuerpo, no muta el evento ni el texto del resultado y no inventa gasto.

## Env vars (del consumidor)
| Variable | Módulo | Default |
|---|---|---|
| `LOG_LEVEL` | logging | INFO |
| `ODOO_URL` / `ODOO_DB` / `ODOO_USERNAME` / `ODOO_API_KEY` | odoo_client | — |
| `ODOO_COMPANY_ID` | odoo_client | 2 |
| `ODOO_XMLRPC_TIMEOUT` / `ODOO_CIRCUIT_BREAKER_TIMEOUT` | odoo_client | 20s / 60s |
| `HUBSPOT_ACCESS_TOKEN` | hubspot_client | — |
| `NK_MODEL_<TIER>` | llm | defaults del registro |
| `XAI_API_KEY` | llm.complete | no provisionada (Fase 1) |
| `NK_XAI_LIVE` | llm.complete | off; `1` habilita HTTP live (Fase 2) |
| `NK_ROUTER` / `OPENROUTER_API_KEY` / `NK_AGENT_NAME` | llm.complete y complete_for (enrutador; `NK_AGENT_NAME` también es el `service` del evento de uso y la identidad que autoriza D-A) | `complete()`: sin la var no enruta, `openrouter` enruta · `complete_for`: con la clave enruta, `off` apaga (rollback) |
| `GEMINI_API_KEY` (alias `GOOGLE_AI_API_KEY`) | llm.complete (leg gemini_directo) y complete_for (`gemini_direct`) | — (sin key, leg saltado) |
| `OPENAI_API_KEY` / `NK_MODEL_OPENAI_FALLBACK` | llm.complete (leg openai) y complete_for (`openai_direct`, modelo del tier) | — / `gpt-4o-mini` |
| `ANTHROPIC_API_KEY` / `NK_MODEL_ANTHROPIC_FALLBACK` | llm.complete (leg anthropic) y complete_for (`anthropic_direct`: además de la clave, autorización D-A en `ai_policy`) | — / `claude-haiku-4-5-20251001` |
| `AG_DECISIONS_LOG` | activity_logger | auto-detect |

## Testing
```bash
cd ~/Desktop/Apps/nickname-common
python3 -m pytest tests/ -q --tb=short   # unit (CI corre esto en PR, SIN filtro -m)
bash scripts/verify.sh                    # versión + install + tests + scan de secretos
```

## Consumidores
No mantener lista aquí — verla en vivo:
```bash
grep -rn "nickname-common" ~/Desktop/Apps/*/requirements*.txt                 # quién consume
grep -rn "nickname-common" ~/Desktop/Apps/*/requirements*.txt | grep "@main"  # quién NO pinea SHA
```
Patrón observado: los agentes locales sin Railway (Fiscal, LinkedIn) son los que más usan `@main` en vez de pin — menos presión de coordinar un bump. Lo que importa operativamente es el gotcha 4, no memorizar el listado exacto.

## Gotchas (solo de este repo)
1. **Circuit breaker Odoo**: tras un fallo de conexión/timeout (no de autenticación) rechaza llamadas durante 60s — no reintentar en caliente. Un fallo de auth (`OdooAuthenticationError`, ej. API key rotada) NO abre el circuito a propósito: falla rápido y explícito en vez de parecer una caída de red (ver `tests/test_odoo_client.py`).
2. **Redacción NO es default**: logs con payloads sensibles → `setup_logger_safe()` explícito.
3. **`company_id=2` es default hardcodeado** en `OdooService` — override por argumento o `ODOO_COMPANY_ID` (multi-company: ver `.ag/odoo_reference.md`).
4. **El pin manda**: mergear en main NO actualiza a nadie — sin bump de SHA en el agente, el fix no llega a producción.
