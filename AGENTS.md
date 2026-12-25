<!-- DOC-TYPE: AUTORITATIVO -->
# nickname-common

Librería Python compartida por los agentes del ecosistema (unos 14 repos la consumen). Aporta logging, validación de
configuración, health checks, clientes Odoo y HubSpot, registro central de modelos LLM y política del plano IA,
presupuesto y coste LLM, huellas de idempotencia, evals, activity logging y modelos de datos.

GitHub: https://github.com/NICKNAMEUGC/nickname-common · versión en `setup.py` · Python >=3.12 · CI en `.github/workflows/verify.yml`.
Esta guía la cargan Codex (directa) y Claude Code (`CLAUDE.md` solo la importa). El detalle vive en `docs/`: lee el
documento de la tabla antes de tocar su módulo.

| Si vas a… | Lee antes |
|---|---|
| importar algo, instalar o saber qué variable lee cada módulo | [API pública y variables](docs/api-publica.md) |
| tocar o usar `odoo_expediente.py` (lectura aislada por sociedad) | [Expedientes](docs/odoo-expediente.md) |
| cambiar un modelo, un tier, `llm.py` o `ai_policy.py`, llamar a `complete_for` o escribir evals | [Registro LLM y plano IA](docs/registro-llm-y-plano-ia.md) |
| cortar gasto o medir coste (`budget.py`, `cost_catalog.py`, `fingerprint.py`, `models/llm_usage.py`) | [Presupuesto y coste](docs/presupuesto-y-coste-llm.md) |
| usar `usage_ledger.py`: reservas, topes o prueba de precio | [Libro de uso](docs/libro-de-uso.md) |
| auditar por suscripción (`assurance_subscription.py`) | [Vía de suscripción](docs/assurance-subscription-route.md) |
| usar PostgREST desde un agente (`supabase_agent_rest.py`) | [Wrapper Supabase](docs/supabase-agent-rest.md) |
| generar SQL de RLS por sociedad (`rls_plan.py`) | [Plan RLS](docs/rls-company-plan.md) |

## Reglas del repo

- **Cero dependencias externas**: `install_requires=[]` en `setup.py`. Cada agente trae las suyas.
- **Sin `.env` propio**: hereda la configuración del agente que lo importa. Nunca copies aquí secretos de un consumidor.
- **Un cambio aquí afecta a todos los consumidores**: tests y `scripts/verify.sh` en verde antes de publicar.
- **El pin manda**: mergear en `main` no actualiza a nadie. Cada consumidor fija un SHA y, sin subirlo, el arreglo no
  llega a producción. Obtén el SHA del repo, nunca de un documento, y no uses `@main`.
- Contexto Odoo del tenant (sociedades, stages, gotchas): `.ag/odoo_reference.md` de Apps. Servicios y reglas técnicas:
  `.ag/api/registry.yaml` de Apps. Credenciales, solo por nombre de variable.
- No mantengas aquí listas de consumidores, ids de modelo ni precios: se leen del código o con un comando.

## Dinero (CFO-NO-FLOAT)

- **Nunca `float` para importes.** Enteros en unidades menores (céntimos o micros) o `Decimal`, de principio a fin:
  parseo, suma, comparación y redondeo. Redondea una sola vez, al final.
- Los costes LLM van en micros enteros (`cost_micros`, `month_limit_micros`, `max_cost_micros`).
- Excepción heredada: `llm._usd_to_micros` pasa por `float` el coste en USD del proveedor y lo redondea una vez a micros. No la copies.
- **Un importe desconocido es `None`, nunca 0.** Ni se suma, ni se estima, ni se presenta como ahorro.
- Un importe de negocio lleva su sociedad y su moneda explícitas; no se mezclan.

## Contratos que no se rompen

### `odoo_client.py` (`OdooService`)
- `company_id` por defecto es **2** y está fijado en el código. Para otra sociedad, pásalo como argumento o con `ODOO_COMPANY_ID`.
- Circuit breaker: un fallo de red o timeout rechaza llamadas durante 60 s. No reintentes en caliente.
- Un fallo de autenticación (`OdooAuthenticationError`) **no** abre el circuito a propósito: falla rápido y explícito.
- Autenticación perezosa y `RLock`. `execute` y los consumidores antiguos no cambian de semántica sin plan de adopción.
- `execute_read_safe` no deja texto del servidor ni de la red en logs, `_last_error` ni excepciones.

### `odoo_expediente.py` (opt-in, solo lectura)
- Cada llamada exige un `company_id` explícito y permitido; no hay sociedad por defecto.
- Sociedades **8 (Room Service) y 14 (PBS) denegadas siempre**, aunque figuren en la lista. Marketplace queda fuera.
- Solo `search_read` sobre el catálogo fijado por el runtime. Quien llama no elige método, context ni sudo, y no hay
  rutas con punto, `any` ni `child_of`.
- Una relación cruzada, omitida, compartida o no verificable lanza `ExpedienteScopeError`, sin valores ni IDs.
- Los borradores usan otra identidad Odoo y E4; nunca este adaptador.

### `llm.py` y `ai_policy.py`
- Los ids de modelo viven **solo** en `_DEFAULTS` y `_ROUTER_SLUGS` de `llm.py`; el código pide un tier con `get_model(tier)`.
- `ai_policy.py` es la fuente canónica de la política por clase de trabajo. Los exports se generan con `as_dict()`; no se copian.
- **L-014**: un override (`NK_MODEL_<TIER>` o su `_SLUG`) no puede cruzar de familia: `CrossProviderOverrideError`.
- Código nuevo: `complete_for(clase, …)`. `complete()` es legado, conserva su semántica y no sirve para auditar.
- **Presupuesto obligatorio**: `guard` es requerido; `guard=None` exige `budget_exempt="<motivo>"`.
- Con guard, un paso directo sin precio verificado se salta en cerrado (`sin-precio`).
- Solo los fallos de transporte encadenan. Un 200 con JSON inválido no pasa al siguiente proveedor.
- Embeddings e imagen no se enrutan por OpenRouter ni tienen fallback.
- **`anthropic_direct` exige autorización D-A** en `ai_policy.ANTHROPIC_DIRECT_AUTHORIZED`; tener la clave no autoriza.
- El tope diario de una clave OpenRouter solo cubre el gasto BYOK con `includeByokInLimit: true`: compruébalo por clave.
- `agente_departamento` no cae a otro proveedor ni modelo. `razonamiento_ejecutivo` es solo suscripción y
  `complete_for` la rechaza (`ClassNotApiExecutable`).
- **Auditor independiente**: en `auditoria_ejecutiva` se descarta todo paso que comparta actor, familia o credencial con
  el autor. Sin paso independiente, `SelfAuditRejected`; sin procedencia, `AuditProvenanceUnknown`. No se sortea.
- Grok está en seco: sin `XAI_API_KEY` y `NK_XAI_LIVE=1` no hay red.
- No envíes `temperature` a Claude 5.x ni a GPT de razonamiento: la rechazan.
- Gemini 3.x no es homogéneo: pasa `tier=` o `model=` a `gemini_config_sdk()` y `gemini_config_rest()`; en OpenRouter
  no admite `reasoning.enabled=false`.
- `data_collection="deny"` por defecto en OpenRouter. Rollback sin deploy de `complete_for`: `NK_ROUTER=off`.
- Tras cambiar el registro, sincroniza a mano la lista del canary de NightWatch (`nightwatch/config.yaml`, task 15).

### `budget.py`, `cost_catalog.py`, `models/llm_usage.py`
- Fail-closed: un store que lanza o devuelve un negativo **bloquea**; nunca se interpreta como presupuesto disponible.
- El consumidor persiste el gasto y serializa la concurrencia en su `BudgetStore`; este módulo no lo hace.
- `cost_source="unavailable"` exige `cost_micros=None`; `provider_response` y `catalog` exigen valor. Si no, `ValueError`.
- **Prohibido añadir un modelo al catálogo sin verificar su precio.** Modelo ausente devuelve `None`.
- Los eventos no llevan PII, prompt ni respuesta.

### `fingerprint.py`
- `fingerprint(obj)` es SHA-256 de JSON canónico, estable al reordenar claves. Cambiarlo invalida las huellas guardadas
  de los consumidores.
- `idempotency_key(*parts)` se construye **siempre** con datos del periodo, nunca con la hora de ejecución.
- Huella sin cambios significa cero llamadas LLM; mismo periodo, no reprocesar.

### `usage_ledger.py` (opt-in)
- `UsageLedger.create` se ejecuta una vez y a mano, nunca al arrancar. Si `reserve` o `reserve_within_limit` lanzan, **no se llama** al modelo.
- **No es un `BudgetStore`** y no se escribe un adaptador que lo sortee. `complete_for` tampoco lo alimenta en general.
- Mes sin eventos no es gasto cero: el primer intento exige una autorización externa. No fabriques un evento a 0.
- `pending`, `cost_unknown` y `outcome_uncertain` bloquean; nada se libera por tiempo.
- Una unidad de gasto es un único libro. `reserve` no comprueba topes; para eso está `reserve_within_limit`.
- Que la ruta exista no acredita un volumen persistente: compruébalo en el destino.
- `confirmed_event` devuelve `None` si la respuesta no prueba su precio: no lo liquides como gasto cierto.

### Otros módulos opt-in
- `supabase_agent_rest.py`: política cerrada, lecturas GET y cambios solo `PENDING_E4`.
- `rls_plan.py`: genera SQL versionado; no conecta ni aplica.
- `assurance_subscription.py`: deny-by-default, siete vías fijadas y una sociedad cada una.
- `logging`: la redacción **no** es el valor por defecto. Con payloads sensibles, `setup_logger_safe()`.

## Pruebas y CI

```bash
python -m pip install -e . && python -m pip install -r requirements-dev.txt   # en un venv 3.12
python -m pytest tests/ -q --tb=short          # lo mismo que corre CI en cada PR, sin filtro -m
bash scripts/verify.sh                         # residuales, instalación, tests y escaneo de secretos
```

- Los tests inyectan el transporte: ninguno debe llamar a un proveedor real. `scripts/smoke_gemini_tiers.py --live` es manual y no corre en CI.
- Este repo no tiene tests `eval`. Si añades uno, suma `-m "not eval"` a `verify.yml` y `verify.sh`, o CI llamará a un LLM real.
- Cambiar modelo o prompt en un servicio con golden set exige pasar su eval antes del deploy.
- Los ejemplos de [Libro de uso](docs/libro-de-uso.md) se ejecutan en `tests/test_usage_ledger.py`: si los editas, corre ese fichero.

## Consumidores y pins

```bash
grep -rn "nickname-common" ~/Desktop/Apps/*/requirements*.txt                 # quién consume
grep -rn "nickname-common" ~/Desktop/Apps/*/requirements*.txt | grep "@main"  # quién no fija SHA
```

Un cambio en los clientes Odoo o HubSpot, o en el registro LLM, exige tests de compatibilidad y plan de adopción por consumidor.
