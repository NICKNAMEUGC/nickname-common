<!-- DOC-TYPE: REFERENCIA · detalle de la guía raíz AGENTS.md -->
# API pública y variables de entorno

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

## Instalación
```bash
# Desarrollo local (editable)
pip install -e ~/Desktop/Apps/nickname-common

# En requirements.txt de agentes: pin por SHA (obtenerlo del repo, no de este doc)
git -C ~/Desktop/Apps/nickname-common rev-parse HEAD
# nickname-common @ git+https://github.com/NICKNAMEUGC/nickname-common.git@<SHA>
```
