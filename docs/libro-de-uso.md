<!-- DOC-TYPE: REFERENCIA · detalle de la guía raíz AGENTS.md -->
# Libro de uso persistente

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
