"""Independencia del auditor en complete_for (SPEC-OFICINA-EJECUTIVA-CHAT-20261214 §6).

Todo offline: http_post inyectado, cero red. La clase `auditoria_ejecutiva`
lleva la regla `auditor_independiente_del_autor` y es el cliente común, no
quien llama, el que descarta cada paso cuya familia de modelo, actor o
credencial coincida con los del autor. Cubre también las rutas que podrían
eludirlo: `tier=` fijado, fallbacks de la cadena, overrides de entorno y la
cadena legado del tier.
"""

import json

import pytest

from nickname_common import ai_policy, llm
from nickname_common.ai_policy import ApiStep, ClassPolicy
from nickname_common.budget import BudgetGuard

_MSG = [{"role": "user", "content": "audita"}]
_EXENTO = "test-offline"
_CLASE = "auditoria_ejecutiva"
_AUDITOR = "assurance_supervisor"
_K_OPENAI = "sk-openai-auditor"
_K_ROUTER = "sk-or-auditor"
_K_ANTHROPIC = "ak-autor"


@pytest.fixture(autouse=True)
def _entorno_limpio(monkeypatch):
    for var in (llm.ROUTER_ENV, llm.ROUTER_KEY_ENV, llm.ROUTER_AGENT_ENV,
                llm.GEMINI_KEY_ENV, llm.GEMINI_KEY_FALLBACK_ENV,
                llm.OPENAI_KEY_ENV, llm.ANTHROPIC_KEY_ENV):
        monkeypatch.delenv(var, raising=False)
    for tier in llm.all_tiers():
        monkeypatch.delenv(llm.ENV_PREFIX + tier.upper(), raising=False)
        monkeypatch.delenv(llm.ENV_PREFIX + tier.upper() + "_SLUG", raising=False)


@pytest.fixture
def claves(monkeypatch):
    """Las dos claves del auditor, distintas entre sí y de la del autor."""
    monkeypatch.setenv(llm.OPENAI_KEY_ENV, _K_OPENAI)
    monkeypatch.setenv(llm.ROUTER_KEY_ENV, _K_ROUTER)


class Red:
    """http_post falso: responde por host y apunta cada llamada."""

    def __init__(self, **por_host):
        self.por_host = por_host
        self.urls = []

    def __call__(self, url, headers, body, timeout):
        self.urls.append(url)
        for host, (status, payload) in self.por_host.items():
            if host in url:
                return status, json.dumps(payload)
        raise AssertionError(f"llamada inesperada: {url}")


def _chat():
    return {"choices": [{"message": {"content": "dictamen"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5,
                      "cost": 0.0001}}


def _anthropic():
    return {"content": [{"type": "text", "text": "borrador"}], "stop_reason": "end_turn",
            "usage": {"input_tokens": 3, "output_tokens": 2}}


def _autor(**kw):
    base = dict(family="anthropic", actor="cfo_finance_grc", credential_ref="ref-del-autor")
    base.update(kw)
    return llm.AuthorProvenance(**base)


def _auditar(red, clase=_CLASE, **kw):
    kw.setdefault("author", _autor())
    kw.setdefault("actor", _AUDITOR)
    return llm.complete_for(clase, _MSG, guard=None, budget_exempt=_EXENTO, http_post=red, **kw)


_OK = {"api.openai.com": (200, _chat()), "openrouter.ai": (200, _chat())}


# --- Autor independiente: se audita y el resultado declara su procedencia -----

class TestAuditorIndependiente:
    def test_sirve_gpt_directo_y_expone_familia_y_credencial(self, claves):
        red = Red(**_OK)
        res = _auditar(red)
        assert red.urls == [llm.OPENAI_CHAT_URL]
        assert res.provider == "openai-direct"
        assert res.family == "openai"
        assert res.credential_ref == llm._credential_ref("openai_direct")

    def test_openrouter_no_es_otra_familia(self, claves):
        """El respaldo por OpenRouter sigue siendo GPT: la familia efectiva es la del tier."""
        red = Red(**{"api.openai.com": (500, {}), "openrouter.ai": (200, _chat())})
        res = _auditar(red)
        assert res.provider == "openrouter:openai"
        assert res.family == "openai"
        assert res.credential_ref == llm._credential_ref("openrouter")

    def test_la_referencia_de_credencial_es_opaca(self, claves, monkeypatch):
        ref = llm._credential_ref("openai_direct")
        assert len(ref) == 16 and int(ref, 16) >= 0
        assert _K_OPENAI not in ref and ref not in _K_OPENAI
        assert ref != llm._credential_ref("openrouter")
        # Misma clave por otra vía: misma referencia. Sin clave: no hay referencia.
        monkeypatch.setenv(llm.ROUTER_KEY_ENV, _K_OPENAI)
        assert llm._credential_ref("openrouter") == ref
        assert llm._credential_ref("anthropic_direct") is None

    def test_el_autor_sale_de_complete_for_y_el_auditor_lo_recibe(self, claves, monkeypatch):
        """Recorrido completo: el directivo autor (Opus directo) y César (GPT)."""
        monkeypatch.setenv(llm.ANTHROPIC_KEY_ENV, _K_ANTHROPIC)
        monkeypatch.setenv(llm.ROUTER_AGENT_ENV, "nickname-finance-dept")
        borrador = llm.complete_for(
            "agente_departamento", _MSG, guard=None, budget_exempt=_EXENTO,
            http_post=Red(**{"api.anthropic.com": (200, _anthropic())}),
            job_id="agente_responsable",
        )
        assert borrador.family == "anthropic"
        autor = llm.AuthorProvenance(
            family=borrador.family, actor="cfo_finance_grc",
            credential_ref=borrador.credential_ref,
        )
        res = _auditar(Red(**_OK), author=autor)
        assert (res.family, res.provider) == ("openai", "openai-direct")


# --- Rechazo fail-closed: misma familia, mismo actor, misma credencial --------

class TestAutoauditoria:
    def test_misma_familia(self, claves):
        red = Red(**_OK)
        with pytest.raises(llm.SelfAuditRejected, match="misma-familia") as exc:
            _auditar(red, author=_autor(family="openai"))
        assert red.urls == []
        assert "gpt_quality@openrouter(misma-familia)" in str(exc.value)

    @pytest.mark.parametrize("actor", [_AUDITOR, "  Assurance_Supervisor "])
    def test_mismo_actor(self, claves, actor):
        red = Red(**_OK)
        with pytest.raises(llm.SelfAuditRejected, match="mismo-actor"):
            _auditar(red, author=_autor(actor=actor))
        assert red.urls == []

    def test_misma_credencial_en_todos_los_pasos(self, monkeypatch):
        """La misma clave sirviendo las dos vías del auditor y al autor."""
        monkeypatch.setenv(llm.OPENAI_KEY_ENV, "k-compartida")
        monkeypatch.setenv(llm.ROUTER_KEY_ENV, "k-compartida")
        red = Red(**_OK)
        autor = _autor(credential_ref=llm._credential_ref("openrouter"))
        with pytest.raises(llm.SelfAuditRejected, match="misma-credencial"):
            _auditar(red, author=autor)
        assert red.urls == []

    def test_no_toca_el_presupuesto(self, claves):
        class Almacen:
            def get_month_used_micros(self):
                raise AssertionError("se consultó el presupuesto de una autoauditoría")

            def add_spent_micros(self, amount):
                raise AssertionError("se cargó gasto de una autoauditoría")

        guard = BudgetGuard(store=Almacen(), month_limit_micros=10_000_000)
        red = Red(**_OK)
        with pytest.raises(llm.SelfAuditRejected):
            llm.complete_for(_CLASE, _MSG, guard=guard, http_post=red,
                             author=_autor(family="openai"), actor=_AUDITOR)
        assert red.urls == []

    def test_no_se_confunde_con_un_proveedor_caido(self):
        """Un consumidor que degrada con ProviderNotConfigured no debe tragárselos."""
        for exc in (llm.SelfAuditRejected, llm.AuditProvenanceUnknown):
            assert not issubclass(exc, (llm.ProviderNotConfigured, OSError, ValueError))
        assert not issubclass(llm.AuditProvenanceUnknown, llm.SelfAuditRejected)
        assert not issubclass(llm.SelfAuditRejected, llm.AuditProvenanceUnknown)


# --- Procedencia desconocida: error distinto, traducible a AUDIT_PENDING ------

class TestProcedenciaDesconocida:
    @pytest.mark.parametrize("autor", [
        None,
        {"family": "anthropic", "actor": "cfo_finance_grc", "credential_ref": "ref"},
        _autor(family=""),
        _autor(family="desconocida"),
        _autor(family="OpenAI"),
        _autor(family="openrouter:anthropic"),
        _autor(family=None),
        _autor(actor=""),
        _autor(actor="   "),
        _autor(actor=None),
        _autor(credential_ref=""),
        _autor(credential_ref="  "),
        _autor(credential_ref=None),
    ])
    def test_autor_ausente_o_incompleto(self, claves, autor):
        red = Red(**_OK)
        with pytest.raises(llm.AuditProvenanceUnknown):
            _auditar(red, author=autor)
        assert red.urls == []

    @pytest.mark.parametrize("actor", [None, "", "   ", 7])
    def test_sin_actor_que_audita(self, claves, actor):
        red = Red(**_OK)
        with pytest.raises(llm.AuditProvenanceUnknown, match="actor="):
            _auditar(red, actor=actor)
        assert red.urls == []

    def test_sin_procedencia_tampoco_con_tier_fijado(self, claves):
        red = Red(**_OK)
        with pytest.raises(llm.AuditProvenanceUnknown):
            llm.complete_for(_CLASE, _MSG, guard=None, budget_exempt=_EXENTO,
                             http_post=red, tier="gpt_fast")
        assert red.urls == []


# --- Rutas alternativas: ninguna elude la comprobación ------------------------

class TestRutasAlternativas:
    def test_el_fallback_con_la_credencial_del_autor_no_se_intenta(self, claves):
        """El directo falla; el respaldo OpenRouter usa la clave del autor: descartado."""
        red = Red(**{"api.openai.com": (500, {}), "openrouter.ai": (200, _chat())})
        autor = _autor(credential_ref=llm._credential_ref("openrouter"))
        with pytest.raises(llm.CascadeExhausted) as exc:
            _auditar(red, author=autor)
        assert red.urls == [llm.OPENAI_CHAT_URL]
        assert "openrouter:openai[gpt_quality](self-audit:misma-credencial)" in str(exc.value)

    def test_autor_por_openrouter_con_la_misma_clave_que_el_respaldo(self, claves):
        """Autor real por complete_for (Claude por OpenRouter) y auditor con esa misma clave."""
        borrador = llm.complete_for(
            "cliente_dinero_tiempo_real", _MSG, guard=None, budget_exempt=_EXENTO,
            http_post=Red(**{"openrouter.ai": (200, _chat())}),
        )
        autor = llm.AuthorProvenance(borrador.family, "cfo_finance_grc", borrador.credential_ref)
        red = Red(**{"api.openai.com": (503, {}), "openrouter.ai": (200, _chat())})
        with pytest.raises(llm.CascadeExhausted, match="self-audit:misma-credencial"):
            _auditar(red, author=autor)
        assert red.urls == [llm.OPENAI_CHAT_URL]

    @pytest.mark.parametrize("tier, familia", [
        ("gpt_fast", "openai"),
        ("gpt_quality", "openai"),
        ("claude_sonnet", "anthropic"),
        ("claude_opus", "anthropic"),
        ("gemini_pro", "gemini"),
        ("grok_fast", "xai"),
    ])
    def test_tier_fijado_no_salta_la_familia(self, claves, tier, familia):
        red = Red(**_OK)
        with pytest.raises(llm.SelfAuditRejected, match="misma-familia"):
            _auditar(red, author=_autor(family=familia), tier=tier)
        assert red.urls == []

    def test_tier_fijado_no_salta_la_credencial(self, claves):
        red = Red(**_OK)
        autor = _autor(family="openai", credential_ref=llm._credential_ref("openrouter"))
        with pytest.raises(llm.SelfAuditRejected, match="misma-credencial"):
            _auditar(red, author=autor, tier="claude_haiku")
        assert red.urls == []

    def test_tier_fijado_no_salta_el_actor(self, claves):
        red = Red(**_OK)
        with pytest.raises(llm.SelfAuditRejected, match="mismo-actor"):
            _auditar(red, author=_autor(actor=_AUDITOR), tier="gpt_fast")
        assert red.urls == []

    def test_override_de_entorno_dentro_de_la_familia_sigue_comprobado(self, claves, monkeypatch):
        monkeypatch.setenv("NK_MODEL_GPT_QUALITY", "gpt-9-otro")
        monkeypatch.setenv("NK_MODEL_GPT_QUALITY_SLUG", "openai/gpt-9-otro")
        red = Red(**_OK)
        with pytest.raises(llm.SelfAuditRejected, match="misma-familia"):
            _auditar(red, author=_autor(family="openai"))
        assert red.urls == []

    @pytest.mark.parametrize("var, valor", [
        ("NK_MODEL_GPT_QUALITY", "claude-opus-5-5"),
        ("NK_MODEL_GPT_QUALITY_SLUG", "anthropic/claude-opus-5.5"),
    ])
    def test_un_override_no_cuela_un_modelo_de_la_familia_del_autor(
        self, claves, monkeypatch, var, valor
    ):
        """Autor Claude, tier GPT: el override que lo convertiría en Claude no llega a la red."""
        monkeypatch.setenv(var, valor)
        red = Red(**_OK)
        with pytest.raises(llm.CrossProviderOverrideError):
            _auditar(red)
        assert red.urls == []

    def test_cadena_legado_del_tier(self, claves, monkeypatch):
        """Ninguna vía de la clase sirve al tier: la cadena legado también se comprueba."""
        monkeypatch.setitem(ai_policy._POLICY, "auditoria_solo_directa", ClassPolicy(
            clase="auditoria_solo_directa", lane="api", description="d",
            api_chain=(ApiStep("gpt_quality", "openai_direct"),),
            broker_rules=(ai_policy.RULE_AUDITOR_INDEPENDENT_FROM_AUTHOR,),
        ))
        monkeypatch.setenv(llm.ANTHROPIC_KEY_ENV, _K_ANTHROPIC)
        legado = ai_policy.api_chain_for_tier("auditoria_solo_directa", "claude_sonnet")
        assert [(p.tier, p.via) for p in legado] == [
            ("claude_sonnet", "openrouter"), ("claude_sonnet", "anthropic_direct"),
        ]
        red = Red(**_OK)
        with pytest.raises(llm.SelfAuditRejected, match="misma-familia"):
            _auditar(red, clase="auditoria_solo_directa", tier="claude_sonnet")
        # Otra familia pero la clave de OpenRouter del autor: el paso legado se descarta.
        autor = _autor(family="openai", credential_ref=llm._credential_ref("openrouter"))
        with pytest.raises(llm.CascadeExhausted) as exc:
            _auditar(red, clase="auditoria_solo_directa", tier="claude_sonnet", author=autor)
        assert "openrouter:anthropic[claude_sonnet](self-audit:misma-credencial)" in str(exc.value)
        assert red.urls == []


# --- El resto de clases no cambia ---------------------------------------------

class TestRestoDeClases:
    def test_sin_la_regla_no_se_exige_procedencia(self, claves):
        red = Red(**_OK)
        res = llm.complete_for("cliente_dinero_tiempo_real", _MSG, guard=None,
                               budget_exempt=_EXENTO, http_post=red)
        assert res.provider == "openrouter:anthropic"
        assert res.family == "anthropic"

    @pytest.mark.parametrize("extra", [
        {"author": _autor()},
        {"actor": _AUDITOR},
        {"author": _autor(family="anthropic"), "actor": _AUDITOR},
    ])
    def test_author_y_actor_en_una_clase_sin_la_regla_son_un_error(self, claves, extra):
        """Nadie debe creer que se comprobó la independencia donde no se comprueba."""
        red = Red(**_OK)
        with pytest.raises(ValueError, match="auditor_independiente_del_autor"):
            llm.complete_for("cliente_dinero_tiempo_real", _MSG, guard=None,
                             budget_exempt=_EXENTO, http_post=red, **extra)
        assert red.urls == []

    def test_complete_legado_no_rellena_la_procedencia(self):
        assert llm.LLMResult(text="", provider="p", model="m", http_status=200).family is None
