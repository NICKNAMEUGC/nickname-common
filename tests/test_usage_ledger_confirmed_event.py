"""`confirmed_event`: prueba de precio completo de un intento OpenRouter. Dobles sin red."""

import dataclasses
import json

from nickname_common import llm
from nickname_common.models import CostSource, LLMOutcome, LLMUsageEventV1
from nickname_common.usage_ledger import confirmed_event


def body(usage, **top):
    return json.dumps({"choices": [{"message": {"content": "hola"}, "finish_reason": "stop"}],
                       "usage": {"prompt_tokens": 3, "completion_tokens": 2, **usage}, **top})


def event(cost_micros, **kw):
    return LLMUsageEventV1(service="ops", job_id="j", run_id="r", reason="t", provider="openrouter:google",
                           requested_model="m", outcome=LLMOutcome.SERVED, cost_micros=cost_micros,
                           cost_source=CostSource.PROVIDER_RESPONSE, **kw)


class FakePost:
    def __init__(self, text):
        self.text, self.calls = text, []

    def __call__(self, url, headers, payload, timeout):
        self.calls.append(url)
        return 200, self.text


def test_caso_real_byok_cost_0_sin_upstream_no_acredita_precio(monkeypatch):
    monkeypatch.setenv(llm.ROUTER_KEY_ENV, "sk-or-sintetica")
    post = FakePost(body({"cost": 0, "is_byok": True}))
    res = llm.complete_for("clasificacion_masiva", [{"role": "user", "content": "x"}],
                           guard=None, budget_exempt="test", http_post=post)
    assert res.usage_event.cost_micros == 0  # lo que se liquidaba como gasto cierto 0
    assert confirmed_event(res.usage_event, 200, post.text) is None
    assert res.text == "hola"


def test_doble_cero_expreso_byok_es_sano():
    ev = event(0)
    text = body({"cost": 0, "is_byok": True, "cost_details": {"upstream_inference_cost": 0}})
    assert confirmed_event(ev, 200, text) is ev


def test_byok_suma_exacta_en_micros():
    ev = event(41)
    text = body({"cost": 0.000001, "is_byok": True, "cost_details": {"upstream_inference_cost": 0.00004}})
    assert confirmed_event(ev, 200, text) is ev
    assert confirmed_event(event(40), 200, text) is None


def test_ordinario_explicito_es_sano_y_no_cuenta_dos_veces():
    ev = event(41)
    assert confirmed_event(ev, 200, body({"cost": 0.000041, "is_byok": False})) is ev
    repeated = body({"cost": 0.000041, "is_byok": False, "cost_details": {"upstream_inference_cost": 0.000041}})
    assert confirmed_event(ev, 200, repeated) is ev


def test_desglose_incierto_o_contradictorio_no_acredita():
    ev = event(41)
    for text in (
        body({"cost": 0.000041}),                                       # sin is_byok
        body({"cost": 0.000041, "is_byok": 1}),                         # is_byok no booleano
        body({"cost": "0.000041", "is_byok": False}),                   # cost no numérico
        body({"cost": -0.000041, "is_byok": False}),                    # cost negativo
        body({"cost": 0.000041, "is_byok": False, "cost_details": {"upstream_inference_cost": 0.00001}}),
        '{"usage": {"cost": 0.000041, "cost": 0, "is_byok": false}}',   # clave repetida
        '{"usage": {"cost": NaN, "is_byok": false}}',
        "no-json",
    ):
        assert confirmed_event(ev, 200, text) is None


def test_moneda_explicita_contradictoria_no_acredita():
    ev = event(41)
    base = {"cost": 0.000041, "is_byok": False}
    assert confirmed_event(ev, 200, body(base, currency="USD")) is ev
    assert confirmed_event(ev, 200, body(base, currency="EUR")) is None
    assert confirmed_event(ev, 200, body({**base, "currency": "EUR"})) is None
    assert confirmed_event(ev, 200, body({**base, "cost_details": {"currency": "credits"}})) is None


def test_cargos_adicionales_positivos_no_se_suman_ni_acreditan():
    ev0 = event(0)
    zero = {"cost": 0, "is_byok": True, "cost_details": {"upstream_inference_cost": 0}}
    for key in ("server_tool_cost", "upstream_inference_request_cost"):
        assert confirmed_event(ev0, 200, body({**zero, key: 0.01})) is None
        assert confirmed_event(ev0, 200, body({**zero, "cost_details": {**zero["cost_details"], key: 0.01}})) is None
        assert confirmed_event(ev0, 200, body({**zero, key: "0.01"})) is None
        assert confirmed_event(ev0, 200, body({**zero, key: 0})) is ev0
        assert confirmed_event(event(10_000), 200, body({**zero, key: 0.01})) is None  # tampoco atribuido


def test_error_decimal_no_acredita():
    assert confirmed_event(event(0), 200, '{"usage": {"cost": 1e999999999999, "is_byok": false}}') is None


def test_evento_o_estado_no_aptos_no_acreditan():
    text = body({"cost": 0.000041, "is_byok": False})
    assert confirmed_event(event(41), 500, text) is None
    assert confirmed_event(event(41), True, text) is None
    assert confirmed_event(dataclasses.replace(event(41), cost_source=CostSource.CATALOG), 200, text) is None
    assert confirmed_event(dataclasses.replace(event(41), provider="google-direct"), 200, text) is None
    assert confirmed_event(event(41, cost_currency="EUR"), 200, text) is None
