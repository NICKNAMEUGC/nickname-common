<!-- DOC-TYPE: REFERENCIA · detalle de la guía raíz AGENTS.md -->
# Presupuesto y coste LLM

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
