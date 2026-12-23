"""Vía de auditoría por suscripción: deny-by-default, sintético y offline.

Ningún test lanza un CLI, un modelo ni toca la red. Las identidades, claves de
firma y referencias son ficticias. El camino ELIGIBLE solo se alcanza
parcheando la allowlist del código en el test.
"""

import hashlib
import hmac
from datetime import datetime, timedelta, timezone

import pytest

from nickname_common import ai_policy, assurance_subscription as asub
from nickname_common.fingerprint import fingerprint
from nickname_common.llm import AuthorProvenance

_NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
# Seis vías nuevas (WI-E4-CESAR-DICTAMEN-SIETE-20261223): slug → (sociedad, autor, huella derivada del Mini).
_PROSPERA = "prospera_biotech"
_SIETE_DATOS = {
    "nickname_media": (12, "cto_ai_ops", "7c7928290ecfe1a677dd07be9ec6370b7ab5321d7b44473812be63253008c18a"),
    "onne_efficiency": (1, "cto_ai_ops", "82568701d26f0edf558ee9ac69d928ba4e9fc9512393aefd1656866b7a23b843"),
    "hawkx_group": (4, "cfo_finance_grc", "35d6dd3fef75796def66e9d7070b8ae9644c4c9a1d1538315d2f4c41501f4435"),
    "lenker_auto": (3, "cfo_finance_grc", "108216899514cab5099f7fb7383fbfd649a71301565bb1f54a11d718f3624a3b"),
    "nickname_capital": (13, "cfo_finance_grc", "4828715e63e535089d73f434399b49c05ce9384e18d54d281d6aa85f69c95760"),
    "prospera_biotech": (_PROSPERA, "cso_regulatory_safety_prospera",
                         "1a642800b53ab30a66d02ac03fecc1085657ea91e94366f6c174ce45e683b351"),
}
_SIETE = {"cesar-free-" + slug.replace("_", "-"): v for slug, v in _SIETE_DATOS.items()}
_KEY = b"clave-de-ensayo-no-real"
_SRC = [hashlib.sha256(b"extracto-banco").hexdigest(), hashlib.sha256(b"libro-mayor").hexdigest()]
_DICTAMEN = {"conclusion": "sin salvedades", "sociedad": 2}
_AUTHOR = AuthorProvenance(family="anthropic", actor="emilia", credential_ref="aaaaaaaaaaaaaaaa")
_AUTHOR_DICT = {"family": "anthropic", "actor": "emilia", "credential_ref": "aaaaaaaaaaaaaaaa"}
_TARGET = hashlib.sha256(b"borrador-de-emilia").hexdigest()


def _route(billing=asub.FLAT_BILLING, cli="codex", **principal):
    p = {"actor": "assurance_supervisor", "account_id": "chatgpt_assurance_cesar", "family": "openai",
         "credential_ref": "1111111111111111", "pool": False, "dedicated_to": "assurance_supervisor",
         "signer_key_id": "cesar-firma-ensayo"}
    p.update(principal)
    return {"schema_version": asub.SCHEMA_VERSION, "route_id": "cesar_codex_v1",
            "channel": {"cli": cli, "billing": billing, "terms_ref": "terminos-ensayo",
                        "terms_admitted_ref": "decision-ensayo"},
            "principal": p}


def _sign(att):
    return hmac.new(_KEY, asub.attestation_payload(att), "sha256").hexdigest()


def _verify(key_id, payload, signature):
    return key_id == "cesar-firma-ensayo" and hmac.compare_digest(
        hmac.new(_KEY, payload, "sha256").hexdigest(), signature)


def _att(route=None, **over):
    route = route or _route()
    att = {"schema_version": asub.ATTESTATION_VERSION, "route_id": route["route_id"],
           "actor": route["principal"]["actor"], "credential_ref": route["principal"]["credential_ref"],
           "signer_key_id": route["principal"]["signer_key_id"], "company_id": 2,
           "author": dict(_AUTHOR_DICT), "target_digest": _TARGET,
           "source_digests": list(_SRC), "dictamen_digest": fingerprint(_DICTAMEN), "nonce": "n-001",
           "issued_at": (_NOW - timedelta(minutes=10)).isoformat(),
           "expires_at": (_NOW + timedelta(hours=1)).isoformat()}
    att.update(over)
    att["signature"] = over["signature"] if "signature" in over else _sign(att)
    return att


# Inventario sintético de credenciales de otros actores (incluye la del autor).
_OTHERS = frozenset({"aaaaaaaaaaaaaaaa", "cccccccccccccccc"})


def _eval(route=None, att=None, *, author=_AUTHOR, company_id=2, seen=(), others=_OTHERS, verify=_verify,
          dictamen=_DICTAMEN, sources=_SRC, now=_NOW, target=_TARGET):
    route = route or _route()
    return asub.evaluate_subscription_audit(
        route, author=author, attestation=att if att is not None else _att(route), target_digest=target,
        company_id=company_id,
        primary_source_digests=sources, dictamen=dictamen, now=now, seen_nonces=seen,
        other_actor_credential_refs=others, verify_signature=verify)


# Ámbito sintético para la vía de ensayo: las seis sociedades y el autor de ensayo.
_SYNTH_BINDING = asub.RouteBinding(company_ids=asub.CESAR_COMPANY_IDS, author_family="anthropic",
                                   author_actor="emilia", signer_public_key_sha256=hashlib.sha256(b"pub").hexdigest())


def _autorizar(monkeypatch, route, binding=_SYNTH_BINDING):
    """Sustituye el pin real por la vía de ensayo (la ref real no está en el repo)."""
    monkeypatch.setattr(asub, "AUTHORIZED_SUBSCRIPTION_ROUTES", {route["route_id"]: fingerprint(route)})
    if binding is not None:
        monkeypatch.setattr(asub, "ROUTE_BINDINGS", {route["route_id"]: binding})


@pytest.fixture
def autorizada(monkeypatch):
    route = _route()
    _autorizar(monkeypatch, route)
    return route


def test_sin_via_autorizada_todo_queda_en_audit_pending():
    assert set(asub.AUTHORIZED_SUBSCRIPTION_ROUTES) == {"cesar-free-management", *_SIETE}
    d = _eval()
    assert d.outcome == asub.AUDIT_PENDING
    assert d.reasons == ("via-no-autorizada",)


def test_politica_api_intacta():
    p = ai_policy.policy_for("auditoria_ejecutiva")
    assert p.lane == "api" and p.subscription_chain == ()
    assert ai_policy.RULE_AUDITOR_INDEPENDENT_FROM_AUTHOR in p.broker_rules


def test_camino_completo_solo_con_allowlist_de_codigo(autorizada):
    d = _eval(autorizada)
    assert (d.outcome, d.reasons) == (asub.ELIGIBLE, ())


def test_contrato_editado_tras_autorizar_no_vale(autorizada):
    route = _route(account_id="otra_cuenta")
    assert "via-no-autorizada" in _eval(route).reasons


@pytest.mark.parametrize("over,reason", [
    ({"pool": True}, "identidad-compartida"),
    ({"dedicated_to": "diego"}, "identidad-compartida"),
    ({"account_id": "chatgpt_personal"}, "cuenta-pool-o-personal"),
    ({"account_id": "chatgpt_profesional"}, "cuenta-pool-o-personal"),
    ({"family": "anthropic"}, "familia-claude"),
    ({"family": "xai"}, "familia-incoherente"),
    ({"api_key_env": "OPENAI_API_KEY"}, "api-de-pago"),
])
def test_principal_rechazado(autorizada, over, reason):
    d = _eval(_route(**over))
    # familia-claude con autor Claude también es misma-familia: prevalece REJECTED_SELF_AUDIT.
    assert d.outcome in (asub.REJECTED, asub.REJECTED_SELF_AUDIT) and reason in d.reasons


def test_cli_claude_y_facturacion_por_uso_rechazadas(autorizada):
    route = _route()
    route["channel"] = dict(route["channel"], cli="claude", billing="metered")
    d = _eval(route)
    assert d.outcome == asub.REJECTED
    assert {"familia-claude", "api-de-pago"} <= set(d.reasons)


def test_credencial_de_otro_actor(autorizada):
    d = _eval(autorizada, others={"1111111111111111"})
    assert d.outcome == asub.REJECTED and "credencial-de-otro-actor" in d.reasons


def test_terminos_no_admitidos_queda_pendiente(monkeypatch):
    route = _route()
    route["channel"]["terms_admitted_ref"] = ""
    _autorizar(monkeypatch, route)
    d = _eval(route)
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("terminos-no-admitidos",))


@pytest.mark.parametrize("author,reason", [
    (AuthorProvenance("openai", "pedro", "bbbbbbbbbbbbbbbb"), "misma-familia"),
    (AuthorProvenance("anthropic", "assurance_supervisor", "bbbbbbbbbbbbbbbb"), "mismo-actor"),
    (AuthorProvenance("anthropic", "emilia", "1111111111111111"), "misma-credencial"),
])
def test_autoauditoria(autorizada, author, reason):
    d = _eval(autorizada, author=author)
    assert d.outcome == asub.REJECTED_SELF_AUDIT and reason in d.reasons


@pytest.mark.parametrize("author", [None, AuthorProvenance("desconocida", "emilia", "aaaaaaaaaaaaaaaa"),
                                    AuthorProvenance("anthropic", "", "aaaaaaaaaaaaaaaa"),
                                    AuthorProvenance("anthropic", "emilia", "")])
def test_procedencia_del_autor_desconocida(autorizada, author):
    d = _eval(autorizada, author=author)
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("procedencia-autor-desconocida",))


@pytest.mark.parametrize("route", [None, {}, {"schema_version": "otra"}, "texto"])
def test_contrato_ilegible_faltan_datos(route):
    d = asub.evaluate_subscription_audit(route, author=_AUTHOR, attestation=None, target_digest=_TARGET,
                                         company_id=2,
                                         primary_source_digests=_SRC, dictamen=_DICTAMEN, now=_NOW,
                                         seen_nonces=set())
    assert (d.outcome, d.reasons, d.route_fingerprint) == (asub.AUDIT_PENDING, ("faltan-datos",), None)


def test_principal_incompleto_faltan_datos(autorizada):
    assert "faltan-datos" in _eval(_route(credential_ref="no-hex")).reasons


@pytest.mark.parametrize("drop", ["nonce", "signature", "source_digests", "issued_at", "company_id"])
def test_atestacion_incompleta(autorizada, drop):
    att = _att(autorizada)
    att.pop(drop)
    d = _eval(autorizada, att)
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("faltan-datos",))


def test_sin_atestacion_ni_verificador(autorizada):
    assert _eval(autorizada, att={}).reasons == ("faltan-datos",)
    d = _eval(autorizada, verify=None)
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("sin-verificador-de-firma",))


def test_firma_manipulada_y_verificador_roto(autorizada):
    att = _att(autorizada)
    att["dictamen_digest"] = fingerprint({"conclusion": "otra"})
    d = _eval(autorizada, att, dictamen={"conclusion": "otra"})
    assert d.outcome == asub.REJECTED and d.reasons == ("firma-invalida",)

    def roto(*_):
        raise RuntimeError("custodia caída")
    assert "firma-invalida" in _eval(autorizada, verify=roto).reasons
    assert "firma-invalida" in _eval(autorizada, verify=lambda *_: 1).reasons


def test_repeticion(autorizada):
    d = _eval(autorizada, seen={"n-001"})
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("repeticion",))


@pytest.mark.parametrize("kw,reason", [
    ({"company_id": 3}, "sociedad-no-coincide"),
    ({"company_id": 8}, "sociedad-denegada"),
    ({"company_id": 14}, "sociedad-denegada"),
    ({"sources": _SRC[:1]}, "fuente-no-coincide"),
    ({"dictamen": {"conclusion": "otra"}}, "dictamen-no-coincide"),
    ({"now": _NOW + timedelta(hours=2)}, "caducada"),
    ({"now": _NOW - timedelta(hours=1)}, "fecha-invalida"),
])
def test_vinculos_de_la_atestacion(autorizada, kw, reason):
    d = _eval(autorizada, **kw)
    assert d.outcome == asub.REJECTED and reason in d.reasons


@pytest.mark.parametrize("over", [
    {"actor": "otro"}, {"credential_ref": "2222222222222222"}, {"signer_key_id": "otra-clave"},
    {"route_id": "otra_via"},
])
def test_identidad_de_la_atestacion_no_coincide(autorizada, over):
    d = _eval(autorizada, _att(autorizada, **over))
    assert d.outcome == asub.REJECTED and "identidad-no-coincide" in d.reasons


@pytest.mark.parametrize("issued,expires", [
    (_NOW, _NOW - timedelta(minutes=1)),
    (_NOW - timedelta(hours=1), _NOW + timedelta(hours=24)),
    ("2026-12-17T11:00:00", "2026-12-17T13:00:00"),
])
def test_fechas_invalidas(autorizada, issued, expires):
    att = _att(autorizada, issued_at=issued if isinstance(issued, str) else issued.isoformat(),
               expires_at=expires if isinstance(expires, str) else expires.isoformat())
    d = _eval(autorizada, att)
    assert d.outcome != asub.ELIGIBLE


def test_motivos_sin_valores_ni_secretos():
    d = _eval(_route(account_id="chatgpt_personal", credential_ref="1111111111111111"),
              author=AuthorProvenance("openai", "assurance_supervisor", "1111111111111111"))
    texto = " ".join(d.reasons)
    for valor in ("chatgpt_personal", "1111111111111111", "assurance_supervisor", "emilia"):
        assert valor not in texto


def test_allowlist_mal_formada_revienta():
    with pytest.raises(ValueError):
        asub._validate_authorized({"cesar": "no-es-huella"})


# --- Modalidad included_free (Codex Free sin pago) ---------------------------------

def test_included_free_codex_solo_con_su_huella_exacta(monkeypatch):
    route = _route(billing=asub.INCLUDED_FREE)
    assert _eval(route).reasons == ("via-no-autorizada",)
    _autorizar(monkeypatch, route)
    assert (_eval(route).outcome, _eval(route).reasons) == (asub.ELIGIBLE, ())


def test_huella_de_plan_de_pago_no_autoriza_included_free(autorizada):
    assert "via-no-autorizada" in _eval(_route(billing=asub.INCLUDED_FREE)).reasons


@pytest.mark.parametrize("cli,family", [("grok", "xai"), ("agy", "gemini")])
def test_included_free_fuera_de_codex_rechazado(monkeypatch, cli, family):
    route = _route(billing=asub.INCLUDED_FREE, cli=cli, family=family)
    _autorizar(monkeypatch, route)
    d = _eval(route)
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("modalidad-no-admitida",))


@pytest.mark.parametrize("billing", ["free", "Included_Free", " included_free", None, "metered"])
def test_modalidad_desconocida_es_de_pago(monkeypatch, billing):
    route = _route(billing=billing)
    _autorizar(monkeypatch, route)
    d = _eval(route)
    assert d.outcome == asub.REJECTED and "api-de-pago" in d.reasons


def test_included_free_con_clave_de_pago_rechazado(monkeypatch):
    route = _route(billing=asub.INCLUDED_FREE, env="OPENAI_API_KEY")
    _autorizar(monkeypatch, route)
    assert "api-de-pago" in _eval(route).reasons


# --- Atestación v2: objeto auditado y autor exacto ---------------------------------

def test_atestacion_v1_no_vale(autorizada):
    att = _att(autorizada, schema_version="assurance_subscription_attestation/v1")
    assert _eval(autorizada, att).reasons == ("faltan-datos",)


def test_objetivo_distinto_rechazado(autorizada):
    otro = hashlib.sha256(b"otro-objeto").hexdigest()
    d = _eval(autorizada, _att(autorizada, target_digest=otro))
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("objetivo-no-coincide",))
    d = _eval(autorizada, target=otro)
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("objetivo-no-coincide",))


@pytest.mark.parametrize("target", [None, "", _TARGET.upper(), _TARGET[:-1], _TARGET + "\n", " " + _TARGET])
def test_objetivo_del_consumidor_defectuoso(autorizada, target):
    assert _eval(autorizada, target=target).reasons == ("faltan-datos",)


@pytest.mark.parametrize("over", [{"target_digest": None}, {"target_digest": _TARGET.upper()},
                                  {"author": None}, {"author": "emilia"}])
def test_atestacion_sin_objetivo_o_autor(autorizada, over):
    assert _eval(autorizada, _att(autorizada, **over)).reasons == ("faltan-datos",)


@pytest.mark.parametrize("author", [
    dict(_AUTHOR_DICT, actor="pedro"),
    dict(_AUTHOR_DICT, actor="Emilia"),
    dict(_AUTHOR_DICT, credential_ref="bbbbbbbbbbbbbbbb"),
    dict(_AUTHOR_DICT, credential_ref="AAAAAAAAAAAAAAAA"),
    dict(_AUTHOR_DICT, family="xai"),
    dict(_AUTHOR_DICT, login="humano"),
    {"family": "anthropic", "actor": "emilia"},
])
def test_autor_de_la_atestacion_no_coincide(autorizada, author):
    d = _eval(autorizada, _att(autorizada, author=author))
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("autor-no-coincide",))


@pytest.mark.parametrize("author", [
    AuthorProvenance("anthropic", "emilia", "AAAAAAAAAAAAAAAA"),
    AuthorProvenance("anthropic", "emilia", "aaaaaaaaaaaaaaa"),
    AuthorProvenance("anthropic", "emilia", "aaaaaaaaaaaaaaaa\n"),
    AuthorProvenance("anthropic", "emilia", " aaaaaaaaaaaaaaaa"),
    AuthorProvenance("anthropic", "emilia", "persona@ejemplo.test"),
    AuthorProvenance("anthropic", "emilia", None),
    AuthorProvenance("human", "emilia", "aaaaaaaaaaaaaaaa"),
    AuthorProvenance("unknown", "emilia", "aaaaaaaaaaaaaaaa"),
    AuthorProvenance("Anthropic", "emilia", "aaaaaaaaaaaaaaaa"),
    AuthorProvenance(["anthropic"], "emilia", "aaaaaaaaaaaaaaaa"),
    AuthorProvenance("anthropic", "Emilia", "aaaaaaaaaaaaaaaa"),
    AuthorProvenance("anthropic", " emilia", "aaaaaaaaaaaaaaaa"),
    AuthorProvenance("anthropic", "persona@ejemplo.test", "aaaaaaaaaaaaaaaa"),
])
def test_referencia_de_autor_defectuosa_queda_pendiente(autorizada, author):
    d = _eval(autorizada, author=author)
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("procedencia-autor-desconocida",))


@pytest.mark.parametrize("principal", [{"actor": "Emilia", "dedicated_to": "Emilia"},
                                       {"actor": " emilia", "dedicated_to": " emilia"}])
def test_alias_del_auditor_no_esquiva_autoauditoria(monkeypatch, principal):
    route = _route(**principal)
    _autorizar(monkeypatch, route)
    d = _eval(route)
    assert d.outcome == asub.REJECTED_SELF_AUDIT and "mismo-actor" in d.reasons


def test_alias_de_credencial_del_auditor_no_esquiva_autoauditoria():
    route = _route(credential_ref="AAAAAAAAAAAAAAAA")
    assert _eval(route).outcome == asub.REJECTED_SELF_AUDIT


# --- Fuentes: sin filtrado silencioso ---------------------------------------------

@pytest.mark.parametrize("sources", [
    _SRC + [_SRC[0]], _SRC + ["no-es-digest"], [_SRC[0].upper(), _SRC[1]], [_SRC[0] + "\n", _SRC[1]],
    [], _SRC[0], None, (d for d in _SRC),
])
def test_fuentes_del_consumidor_defectuosas(autorizada, sources):
    assert _eval(autorizada, sources=sources).reasons == ("faltan-datos",)


@pytest.mark.parametrize("att_sources", [
    _SRC + [_SRC[0]], [_SRC[0].upper(), _SRC[1]], _SRC + ["x"], [_SRC[0], _SRC[1] + "\n"],
])
def test_fuentes_de_la_atestacion_defectuosas(autorizada, att_sources):
    d = _eval(autorizada, _att(autorizada, source_digests=att_sources))
    assert d.outcome == asub.REJECTED and d.reasons == ("fuente-no-coincide",)


def test_fuentes_en_otro_orden_valen(autorizada):
    assert _eval(autorizada, sources=tuple(reversed(_SRC))).outcome == asub.ELIGIBLE


# --- Repetición, expiración y alias de identidad y sociedad -----------------------

@pytest.mark.parametrize("nonce", ["", "   ", " n-001", "n-001 ", "n-001\n", "n 001", None, 1])
def test_nonce_no_canonico(autorizada, nonce):
    d = _eval(autorizada, _att(autorizada, nonce=nonce), seen={"n-001"})
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("faltan-datos",))


@pytest.mark.parametrize("signature", ["", "   ", "abc def"])
def test_firma_no_canonica(autorizada, signature):
    assert _eval(autorizada, _att(autorizada, signature=signature)).reasons == ("faltan-datos",)


def test_expiracion_exacta(autorizada):
    expires = _NOW + timedelta(hours=1)
    assert _eval(autorizada, now=expires - timedelta(microseconds=1)).outcome == asub.ELIGIBLE
    d = _eval(autorizada, now=expires)
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("caducada",))


@pytest.mark.parametrize("now", [None, "2026-12-17T12:00:00+00:00", datetime(2026, 12, 17, 12, 0)])
def test_reloj_del_consumidor_defectuoso_no_lanza(autorizada, now):
    assert _eval(autorizada, now=now).outcome != asub.ELIGIBLE


@pytest.mark.parametrize("over", [
    {"actor": " assurance_supervisor"}, {"actor": "Assurance_Supervisor"},
    {"credential_ref": "1111111111111111 "}, {"signer_key_id": "cesar-firma-ensayo\n"},
    {"signer_key_id": "Cesar-Firma-Ensayo"}, {"route_id": "cesar_codex_v1 "},
])
def test_alias_de_identidad_en_la_atestacion(autorizada, over):
    d = _eval(autorizada, _att(autorizada, **over))
    assert d.outcome == asub.REJECTED and "identidad-no-coincide" in d.reasons


@pytest.mark.parametrize("principal", [
    {"actor": "Assurance_Supervisor"}, {"account_id": "cuenta cesar"},
    {"signer_key_id": " cesar-firma-ensayo"}, {"credential_ref": "1111111111111111\n"}, {"family": "OpenAI"},
])
def test_alias_en_el_contrato_de_via(principal):
    assert "faltan-datos" in _eval(_route(**principal)).reasons


@pytest.mark.parametrize("route_id", [None, "Cesar_Codex_V1", "cesar_codex_v1 "])
def test_route_id_no_canonico(route_id):
    route = dict(_route(), route_id=route_id)
    assert "faltan-datos" in _eval(route).reasons


@pytest.mark.parametrize("over,reason", [
    ({"dedicated_to": " assurance_supervisor"}, "identidad-compartida"),
    ({"account_id": "ChatGPT_Personal"}, "cuenta-pool-o-personal"),
    ({"account_id": " chatgpt_profesional "}, "cuenta-pool-o-personal"),
])
def test_alias_de_identidad_compartida_rechazado(over, reason):
    d = _eval(_route(**over))
    assert d.outcome == asub.REJECTED and reason in d.reasons


@pytest.mark.parametrize("att_cid,cid", [(True, 1), ("2", 2), (2.0, 2), (0, 2), (-2, 2), (None, 2)])
def test_alias_de_sociedad_en_la_atestacion(autorizada, att_cid, cid):
    d = _eval(autorizada, _att(autorizada, company_id=att_cid), company_id=cid)
    assert d.outcome == asub.REJECTED and "sociedad-no-coincide" in d.reasons


@pytest.mark.parametrize("cid", [True, "2", 2.0, 0, None])
def test_sociedad_del_consumidor_defectuosa(autorizada, cid):
    d = _eval(autorizada, company_id=cid)
    assert d.outcome != asub.ELIGIBLE and "faltan-datos" in d.reasons


# --- Segunda revisión: included_free nominal, autoauditoría prevalente, inventarios ---

def test_included_free_nominal_aprobado_y_pin_cerrado(monkeypatch):
    route = _route(billing=asub.INCLUDED_FREE)
    assert (route["principal"]["account_id"], route["principal"]["actor"]) == (
        asub.INCLUDED_FREE_ACCOUNT_ID, asub.INCLUDED_FREE_ACTOR)
    assert route["route_id"] not in asub.AUTHORIZED_SUBSCRIPTION_ROUTES
    assert _eval(route).outcome == asub.AUDIT_PENDING
    _autorizar(monkeypatch, route)
    assert _eval(route).outcome == asub.ELIGIBLE


@pytest.mark.parametrize("principal", [
    {"account_id": "chatgpt_assurance_otro"},
    {"actor": "auditor_b", "dedicated_to": "auditor_b"},
    {"account_id": "chatgpt_assurance_otro", "actor": "auditor_b", "dedicated_to": "auditor_b"},
])
def test_included_free_fuera_de_la_cuenta_y_actor_aprobados(monkeypatch, principal):
    route = _route(billing=asub.INCLUDED_FREE, **principal)
    _autorizar(monkeypatch, route)
    d = _eval(route)
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("modalidad-no-admitida",))
    # La misma cuenta/actor con plan plano de pago no se ve afectada por esta restricción.
    flat = _route(**principal)
    _autorizar(monkeypatch, flat)
    assert "modalidad-no-admitida" not in _eval(flat).reasons


@pytest.mark.parametrize("principal", [
    {"account_id": "ChatGPT_Assurance_Cesar"}, {"account_id": " chatgpt_assurance_cesar"},
    {"actor": "Assurance_Supervisor", "dedicated_to": "Assurance_Supervisor"},
])
def test_included_free_alias_de_cuenta_o_actor(principal):
    d = _eval(_route(billing=asub.INCLUDED_FREE, **principal))
    assert d.outcome == asub.REJECTED and "modalidad-no-admitida" in d.reasons


@pytest.mark.parametrize("author,reason", [
    (AuthorProvenance("anthropic", "assurance_supervisor", None), "mismo-actor"),
    (AuthorProvenance(None, " Assurance_Supervisor ", "no-hex"), "mismo-actor"),
    (AuthorProvenance("OpenAI", "", ""), "misma-familia"),
    (AuthorProvenance(" openai", None, None), "misma-familia"),
    (AuthorProvenance("human", "persona@ejemplo.test", "1111111111111111 "), "misma-credencial"),
    (AuthorProvenance(None, None, "1111111111111111".upper()), "misma-credencial"),
    ({"actor": "assurance_supervisor"}, "mismo-actor"),
])
def test_coincidencia_con_el_auditor_prevalece_sobre_autor_malformado(autorizada, author, reason):
    d = _eval(autorizada, author=author)
    assert d.outcome == asub.REJECTED_SELF_AUDIT
    assert reason in d.reasons and "procedencia-autor-desconocida" in d.reasons


@pytest.mark.parametrize("author", [AuthorProvenance(None, None, None), AuthorProvenance("", "", ""), "emilia", 7])
def test_autor_vacio_no_coincide_con_nada(autorizada, author):
    d = _eval(autorizada, author=author)
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("procedencia-autor-desconocida",))


@pytest.mark.parametrize("others", [
    None, (), frozenset(), "aaaaaaaaaaaaaaaa", {"AAAAAAAAAAAAAAAA"}, {"aaaaaaaaaaaaaaaa", None},
    [1], {"aaaaaaaaaaaaaaaa ": 1}, ["aaaaaaaaaaaaaaaa\n"],
])
def test_inventario_de_otros_actores_sin_evidencia_queda_pendiente(autorizada, others):
    d = _eval(autorizada, others=others)
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("inventario-otros-actores-desconocido",))


def test_inventario_omitido_no_se_asume_vacio(autorizada):
    d = asub.evaluate_subscription_audit(
        autorizada, author=_AUTHOR, attestation=_att(autorizada), target_digest=_TARGET, company_id=2,
        primary_source_digests=_SRC, dictamen=_DICTAMEN, now=_NOW, seen_nonces=set(), verify_signature=_verify)
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("inventario-otros-actores-desconocido",))


@pytest.mark.parametrize("seen", [None, "n-001", "x", {"n-001 "}, {None}, [1], {"n-001": 1}, ["n 002"]])
def test_ledger_de_nonces_mal_formado_queda_pendiente(autorizada, seen):
    d = _eval(autorizada, seen=seen)
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("ledger-nonces-invalido",))


@pytest.mark.parametrize("seen,outcome", [([], asub.ELIGIBLE), (("n-002",), asub.ELIGIBLE),
                                          (["n-001"], asub.REJECTED), (frozenset({"n-001"}), asub.REJECTED)])
def test_ledger_de_nonces_valido(autorizada, seen, outcome):
    assert _eval(autorizada, seen=seen).outcome == outcome


def test_nulos_en_todas_las_fronteras_no_lanzan(autorizada):
    for route in (None, autorizada):
        d = asub.evaluate_subscription_audit(
            route, author=None, attestation=None, target_digest=None, company_id=None,
            primary_source_digests=None, dictamen=None, now=None, seen_nonces=None,
            other_actor_credential_refs=None, verify_signature=None)
        assert d.outcome == asub.AUDIT_PENDING
    d = _eval(autorizada, _att(autorizada, author={"family": None, "actor": None, "credential_ref": None}),
              seen=None, others=None)
    assert d.outcome == asub.REJECTED and "autor-no-coincide" in d.reasons


# --- Ámbito de sociedades de la vía César (Apps@ed20b788, Oficina@f684b235) -------

def test_ambito_de_sociedades_fijado():
    assert asub.CESAR_COMPANY_IDS == {1, 2, 3, 4, 12, 13}
    assert not asub.CESAR_COMPANY_IDS & asub.DENIED_COMPANY_IDS


@pytest.mark.parametrize("cid", [1, 2, 3, 4, 12, 13])
def test_sociedad_del_ambito_coincidente(autorizada, cid):
    d = _eval(autorizada, _att(autorizada, company_id=cid), company_id=cid)
    assert (d.outcome, d.reasons) == (asub.ELIGIBLE, ())


@pytest.mark.parametrize("cid", [8, 14, 99, 5, 15])
def test_sociedad_fuera_del_ambito_aunque_coincida(autorizada, cid):
    d = _eval(autorizada, _att(autorizada, company_id=cid), company_id=cid)
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("sociedad-denegada",))


@pytest.mark.parametrize("att_cid,cid,reason", [
    (2, 99, "sociedad-denegada"), (2, 8, "sociedad-denegada"), (2, 14, "sociedad-denegada"),
    (99, 2, "sociedad-no-coincide"), (8, 2, "sociedad-no-coincide"), (14, 2, "sociedad-no-coincide"),
    (1, 13, "sociedad-no-coincide"),
])
def test_sociedad_discrepante(autorizada, att_cid, cid, reason):
    d = _eval(autorizada, _att(autorizada, company_id=att_cid), company_id=cid)
    assert (d.outcome, d.reasons) == (asub.REJECTED, (reason,))


# --- Pin de la vía única cesar-free-management (WI-E4-CESAR-DICTAMEN-INDEPENDIENTE-20261223) ---
# La credential_ref real no está en el repo: aquí va una sintética, así que la huella real
# nunca coincide y el camino ELIGIBLE solo se ensaya sustituyendo la huella, NO el ámbito.

_REAL_ID = "cesar-free-management"
_REAL_SIGNER = "cesar-ddc75dcb2c5967fe9505dc2f1e4411f9"
_CTO = AuthorProvenance(family="anthropic", actor="cto_ai_ops", credential_ref="bbbbbbbbbbbbbbbb")
_CTO_DICT = {"family": "anthropic", "actor": "cto_ai_ops", "credential_ref": "bbbbbbbbbbbbbbbb"}


def _real_route(route_id=_REAL_ID, billing=asub.INCLUDED_FREE,
                admitted="WI-E4-CESAR-DICTAMEN-INDEPENDIENTE-20261223"):
    return {"schema_version": "assurance_subscription_route/v1", "route_id": route_id,
            "channel": {"cli": "codex", "billing": billing,
                        "terms_ref": "https://help.openai.com/en/articles/11369540",
                        "terms_admitted_ref": admitted},
            "principal": {"actor": "assurance_supervisor", "family": "openai", "credential_ref": "2222222222222222",
                          "account_id": "chatgpt_assurance_cesar", "signer_key_id": _REAL_SIGNER,
                          "pool": False, "dedicated_to": "assurance_supervisor"}}


def _verify_real(key_id, payload, signature):
    return key_id == _REAL_SIGNER and hmac.compare_digest(hmac.new(_KEY, payload, "sha256").hexdigest(), signature)


def _eval_real(route=None, *, company_id=2, author=_CTO, att_author=None, att_company=None):
    route = route or _real_route()
    att = _att(route, author=dict(att_author or _CTO_DICT),
               company_id=company_id if att_company is None else att_company)
    return _eval(route, att, author=author, company_id=company_id, verify=_verify_real)


@pytest.fixture
def huella_real_sustituida(monkeypatch):
    """Solo la huella: el ámbito de ROUTE_BINDINGS es el real del módulo."""
    route = _real_route()
    _autorizar(monkeypatch, route, binding=None)
    return route


def test_pin_de_management_inmutable():
    assert asub.AUTHORIZED_SUBSCRIPTION_ROUTES[_REAL_ID] == (
        "50b69a938efbd41b62b11f07ba2d131408aec5d037970ad0b187b0c9479cf97b")
    b = asub.ROUTE_BINDINGS[_REAL_ID]
    assert (b.company_ids, b.author_family, b.author_actor) == (frozenset({2}), "anthropic", "cto_ai_ops")
    assert b.signer_public_key_sha256 == "ddc75dcb2c5967fe9505dc2f1e4411f95fcba748437a84ca9cbc9224444a63c9"
    assert _REAL_SIGNER == "cesar-" + b.signer_public_key_sha256[:32]
    assert set(asub.ROUTE_BINDINGS) == set(asub.AUTHORIZED_SUBSCRIPTION_ROUTES)
    with pytest.raises(TypeError):
        asub.AUTHORIZED_SUBSCRIPTION_ROUTES["otra"] = "0" * 64
    with pytest.raises(Exception):
        b.company_ids = frozenset({1})


def test_ref_distinta_de_la_real_no_coincide_con_la_huella():
    d = _eval_real()
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("via-no-autorizada",))


def test_via_real_en_su_ambito_es_elegible(huella_real_sustituida):
    assert (_eval_real().outcome, _eval_real().reasons) == (asub.ELIGIBLE, ())


@pytest.mark.parametrize("cid", [1, 3, 4, 12, 13, 8, 14, 99])
def test_via_real_otra_sociedad_aunque_coincida_y_firme(huella_real_sustituida, cid):
    d = _eval_real(company_id=cid)
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("sociedad-denegada",))


@pytest.mark.parametrize("author", [
    AuthorProvenance("anthropic", "emilia", "bbbbbbbbbbbbbbbb"),
    AuthorProvenance("anthropic", "cto_ai_ops_bis", "bbbbbbbbbbbbbbbb"),
    AuthorProvenance("gemini", "cto_ai_ops", "bbbbbbbbbbbbbbbb"),
    AuthorProvenance("xai", "oscar", "dddddddddddddddd"),
])
def test_via_real_otro_autor_valido_aunque_coincida_y_firme(huella_real_sustituida, author):
    att_author = {"family": author.family, "actor": author.actor, "credential_ref": author.credential_ref}
    d = _eval_real(author=author, att_author=att_author)
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("autor-no-autorizado",))


def test_via_real_autor_openai_es_autoauditoria(huella_real_sustituida):
    author = AuthorProvenance("openai", "cto_ai_ops", "bbbbbbbbbbbbbbbb")
    d = _eval_real(author=author, att_author=dict(_CTO_DICT, family="openai"))
    assert d.outcome == asub.REJECTED_SELF_AUDIT and {"misma-familia", "autor-no-autorizado"} <= set(d.reasons)


def test_via_real_conserva_garantias_previas(huella_real_sustituida):
    assert _eval(huella_real_sustituida, _att(huella_real_sustituida, author=_CTO_DICT), author=_CTO,
                 verify=None).reasons == ("sin-verificador-de-firma",)
    assert _eval(huella_real_sustituida, _att(huella_real_sustituida, author=_CTO_DICT), author=_CTO,
                 verify=_verify).reasons == ("firma-invalida",)
    assert _eval(huella_real_sustituida, _att(huella_real_sustituida, author=_CTO_DICT), author=_CTO,
                 verify=_verify_real, seen=None).reasons == ("ledger-nonces-invalido",)
    assert _eval(huella_real_sustituida, _att(huella_real_sustituida, author=_CTO_DICT), author=_CTO,
                 verify=_verify_real, seen={"n-001"}).reasons == ("repeticion",)
    assert _eval(huella_real_sustituida, _att(huella_real_sustituida, author=_CTO_DICT), author=_CTO,
                 verify=_verify_real, others=None).reasons == ("inventario-otros-actores-desconocido",)
    d = _eval_real(att_company=1)
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("sociedad-no-coincide",))


@pytest.mark.parametrize("route", [
    _real_route(route_id="cesar-free-management-2"),
    _real_route(route_id="cesar-free-otra"),
    _real_route(billing=asub.FLAT_BILLING),
])
def test_otras_vias_siguen_cerradas(route):
    d = _eval_real(route)
    assert d.outcome == asub.AUDIT_PENDING and "via-no-autorizada" in d.reasons


def test_via_autorizada_sin_ambito_no_es_elegible(monkeypatch, huella_real_sustituida):
    monkeypatch.setattr(asub, "ROUTE_BINDINGS", {})
    d = _eval_real()
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("via-no-autorizada",))


@pytest.mark.parametrize("binding", [
    None,
    asub.RouteBinding(frozenset({8}), "anthropic", "cto_ai_ops", "0" * 64),
    asub.RouteBinding(frozenset({99}), "anthropic", "cto_ai_ops", "0" * 64),
    asub.RouteBinding(frozenset(), "anthropic", "cto_ai_ops", "0" * 64),
    asub.RouteBinding({2}, "anthropic", "cto_ai_ops", "0" * 64),
    asub.RouteBinding(frozenset({2}), "human", "cto_ai_ops", "0" * 64),
    asub.RouteBinding(frozenset({2}), "anthropic", "CTO_AI_OPS", "0" * 64),
    asub.RouteBinding(frozenset({2}), "anthropic", "cto_ai_ops", "no-es-pin"),
])
def test_allowlist_sin_ambito_valido_revienta(binding):
    bindings = {} if binding is None else {"via": binding}
    with pytest.raises(ValueError):
        asub._validate_authorized({"via": "0" * 64}, bindings)


# --- Seis vías nuevas, una sociedad por vía (WI-E4-CESAR-DICTAMEN-SIETE-20261223) -------
# Como en el piloto, la credential_ref real no está en el repo: la huella real nunca coincide con
# el contrato sintético, así que ELIGIBLE solo se ensaya sustituyendo la huella, NO el ámbito.

_ADMITIDO_SIETE = "WI-E4-CESAR-DICTAMEN-SIETE-20261223"
_PIN_CESAR = "ddc75dcb2c5967fe9505dc2f1e4411f95fcba748437a84ca9cbc9224444a63c9"
_VIAS = list(_SIETE)
_ENTEROS_DEL_GRUPO = [1, 2, 3, 4, 12, 13]


def _ruta_siete(route_id):
    return _real_route(route_id=route_id, admitted=_ADMITIDO_SIETE)


def _autor_de(route_id):
    actor = _SIETE[route_id][1]
    return (AuthorProvenance("anthropic", actor, "bbbbbbbbbbbbbbbb"),
            {"family": "anthropic", "actor": actor, "credential_ref": "bbbbbbbbbbbbbbbb"})


_UNSET = object()


def _eval_via(route_id, *, company_id=_UNSET, att_company=_UNSET, author=None, att_author=None, **kw):
    cid = _SIETE[route_id][0] if company_id is _UNSET else company_id
    route = _ruta_siete(route_id)
    a, a_dict = _autor_de(route_id)
    att = _att(route, author=dict(att_author or a_dict), company_id=cid if att_company is _UNSET else att_company)
    kw.setdefault("verify", _verify_real)
    return _eval(route, att, author=author or a, company_id=cid, **kw)


@pytest.fixture
def huella_sustituida(monkeypatch):
    """Sustituye solo la huella de la vía en prueba; ROUTE_BINDINGS es el real del módulo."""
    def _aplicar(route_id):
        monkeypatch.setattr(asub, "AUTHORIZED_SUBSCRIPTION_ROUTES",
                            {**asub.AUTHORIZED_SUBSCRIPTION_ROUTES, route_id: fingerprint(_ruta_siete(route_id))})
    return _aplicar


def test_siete_vias_inmutables_y_exactas():
    assert dict(asub.AUTHORIZED_SUBSCRIPTION_ROUTES) == {
        _REAL_ID: "50b69a938efbd41b62b11f07ba2d131408aec5d037970ad0b187b0c9479cf97b",
        **{rid: v[2] for rid, v in _SIETE.items()}}
    assert set(asub.ROUTE_BINDINGS) == set(asub.AUTHORIZED_SUBSCRIPTION_ROUTES)
    assert len(set(asub.AUTHORIZED_SUBSCRIPTION_ROUTES.values())) == 7
    for rid, (cid, actor, _) in _SIETE.items():
        b = asub.ROUTE_BINDINGS[rid]
        assert isinstance(b.company_ids, frozenset) and b.company_ids == frozenset({cid})  # singleton
        assert (b.author_family, b.author_actor, b.signer_public_key_sha256) == ("anthropic", actor, _PIN_CESAR)
        with pytest.raises(Exception):
            b.company_ids = frozenset({1})
    with pytest.raises(TypeError):
        asub.ROUTE_BINDINGS["otra"] = None


def test_route_id_deriva_del_slug():
    assert set(_SIETE) == {"cesar-free-nickname-media", "cesar-free-onne-efficiency", "cesar-free-hawkx-group",
                           "cesar-free-lenker-auto", "cesar-free-nickname-capital", "cesar-free-prospera-biotech"}


def test_management_identico_al_piloto():
    b = asub.ROUTE_BINDINGS[_REAL_ID]
    assert (b.company_ids, b.author_family, b.author_actor, b.signer_public_key_sha256) == (
        frozenset({2}), "anthropic", "cto_ai_ops", _PIN_CESAR)
    assert asub.CESAR_COMPANY_IDS == {1, 2, 3, 4, 12, 13} and all(type(c) is int for c in asub.CESAR_COMPANY_IDS)
    assert asub.PROSPERA_SCOPE == _PROSPERA and _PROSPERA not in asub.CESAR_COMPANY_IDS


def test_sin_referencias_reales_de_credencial_en_el_codigo():
    import re
    from pathlib import Path
    for ruta in (Path(asub.__file__), Path(__file__).parent.parent / "docs" / "assurance-subscription-route.md"):
        assert not re.search(r"(?<![0-9a-f])[0-9a-f]{16}(?![0-9a-f])", ruta.read_text()), ruta.name


@pytest.mark.parametrize("route_id", _VIAS)
def test_via_nueva_con_ref_distinta_de_la_real_queda_pendiente(route_id):
    d = _eval_via(route_id)
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("via-no-autorizada",))


@pytest.mark.parametrize("route_id", _VIAS)
def test_via_nueva_en_su_ambito_es_elegible(huella_sustituida, route_id):
    huella_sustituida(route_id)
    d = _eval_via(route_id)
    assert (d.outcome, d.reasons) == (asub.ELIGIBLE, ())


@pytest.mark.parametrize("route_id", _VIAS)
def test_via_nueva_solo_acepta_su_huella_exacta(huella_sustituida, route_id):
    huella_sustituida(route_id)
    otro = _ruta_siete(route_id)
    otro["channel"]["terms_admitted_ref"] = "WI-E4-CESAR-DICTAMEN-INDEPENDIENTE-20261223"
    d = _eval(otro, _att(otro, author=_autor_de(route_id)[1], company_id=_SIETE[route_id][0]),
              author=_autor_de(route_id)[0], company_id=_SIETE[route_id][0], verify=_verify_real)
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("via-no-autorizada",))


@pytest.mark.parametrize("route_id", _VIAS)
def test_cruce_de_ambitos_entre_vias(huella_sustituida, route_id):
    huella_sustituida(route_id)
    propia = _SIETE[route_id][0]
    for otra in [*_ENTEROS_DEL_GRUPO, 8, 14]:
        if otra == propia:
            continue
        d = _eval_via(route_id, company_id=otra)
        assert (d.outcome, d.reasons) == (asub.REJECTED, ("sociedad-denegada",)), (route_id, otra)
    # La sociedad de otra vía no se cuela por la atestación ni por la invocación por separado.
    otra = 2 if propia != 2 else 1
    assert _eval_via(route_id, att_company=otra).reasons == ("sociedad-no-coincide",)
    assert set(_eval_via(route_id, company_id=otra, att_company=propia).reasons) == {
        "sociedad-no-coincide", "sociedad-denegada"}


@pytest.mark.parametrize("route_id", _VIAS)
@pytest.mark.parametrize("cid", [5, 6, 7, 9, 15, 99])
def test_id_desconocido_rechazado_en_cada_via(huella_sustituida, route_id, cid):
    huella_sustituida(route_id)
    d = _eval_via(route_id, company_id=cid, att_company=cid)
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("sociedad-denegada",))


@pytest.mark.parametrize("route_id", _VIAS)
@pytest.mark.parametrize("cid", [0, -1, True, 2.0, "2", None])
def test_id_malformado_nunca_elegible_en_cada_via(huella_sustituida, route_id, cid):
    huella_sustituida(route_id)
    d = _eval_via(route_id, company_id=cid)
    assert d.outcome != asub.ELIGIBLE and "faltan-datos" in d.reasons


@pytest.mark.parametrize("route_id", _VIAS)
def test_via_nueva_otro_autor_aunque_coincida_y_firme(huella_sustituida, route_id):
    huella_sustituida(route_id)
    propio = _SIETE[route_id][1]
    otros = {"cto_ai_ops", "cfo_finance_grc", "cso_regulatory_safety_prospera", "emilia"} - {propio}
    for actor in otros:
        d = _eval_via(route_id, author=AuthorProvenance("anthropic", actor, "bbbbbbbbbbbbbbbb"),
                      att_author={"family": "anthropic", "actor": actor, "credential_ref": "bbbbbbbbbbbbbbbb"})
        assert (d.outcome, d.reasons) == (asub.REJECTED, ("autor-no-autorizado",)), (route_id, actor)
    for family in ("gemini", "xai"):
        d = _eval_via(route_id, author=AuthorProvenance(family, propio, "bbbbbbbbbbbbbbbb"),
                      att_author={"family": family, "actor": propio, "credential_ref": "bbbbbbbbbbbbbbbb"})
        assert (d.outcome, d.reasons) == (asub.REJECTED, ("autor-no-autorizado",))
    d = _eval_via(route_id, author=AuthorProvenance("openai", propio, "bbbbbbbbbbbbbbbb"),
                  att_author={"family": "openai", "actor": propio, "credential_ref": "bbbbbbbbbbbbbbbb"})
    assert d.outcome == asub.REJECTED_SELF_AUDIT and {"misma-familia", "autor-no-autorizado"} <= set(d.reasons)


@pytest.mark.parametrize("route_id", _VIAS)
def test_via_nueva_autor_de_la_atestacion_distinto_del_del_consumidor(huella_sustituida, route_id):
    huella_sustituida(route_id)
    d = _eval_via(route_id, att_author=dict(_autor_de(route_id)[1], credential_ref="cccccccccccccccc"))
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("autor-no-coincide",))


@pytest.mark.parametrize("route_id", _VIAS)
def test_via_nueva_conserva_garantias_previas(huella_sustituida, route_id):
    huella_sustituida(route_id)
    assert _eval_via(route_id, seen={"n-001"}).reasons == ("repeticion",)
    assert _eval_via(route_id, seen=None).reasons == ("ledger-nonces-invalido",)
    assert _eval_via(route_id, others=None).reasons == ("inventario-otros-actores-desconocido",)
    assert _eval_via(route_id, others={"2222222222222222"}).reasons == ("credencial-de-otro-actor",)
    assert _eval_via(route_id, verify=None).reasons == ("sin-verificador-de-firma",)
    assert _eval_via(route_id, now=_NOW + timedelta(hours=2)).reasons == ("caducada",)
    assert _eval_via(route_id, target=hashlib.sha256(b"otro").hexdigest()).reasons == ("objetivo-no-coincide",)
    assert _eval_via(route_id, sources=_SRC[:1]).reasons == ("fuente-no-coincide",)
    d = _eval_via(route_id, dictamen={"conclusion": "otra"})
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("dictamen-no-coincide",))
    # Firma de otra clave: no vale.
    ruta = _ruta_siete(route_id)
    d = _eval(ruta, _att(ruta, author=_autor_de(route_id)[1], company_id=_SIETE[route_id][0]),
              author=_autor_de(route_id)[0], company_id=_SIETE[route_id][0], verify=_verify)
    assert d.outcome == asub.REJECTED and "firma-invalida" in d.reasons


@pytest.mark.parametrize("route_id", _VIAS)
def test_via_nueva_credencial_de_pago_o_cuenta_compartida_rechazada(huella_sustituida, route_id):
    huella_sustituida(route_id)
    for over, reason in (({"account_id": "chatgpt_personal"}, "cuenta-pool-o-personal"),
                         ({"pool": True}, "identidad-compartida"), ({"family": "anthropic"}, "familia-claude")):
        ruta = _ruta_siete(route_id)
        ruta["principal"].update(over)
        d = _eval(ruta, _att(ruta, author=_autor_de(route_id)[1], company_id=_SIETE[route_id][0]),
                  author=_autor_de(route_id)[0], company_id=_SIETE[route_id][0], verify=_verify_real)
        assert d.outcome in (asub.REJECTED, asub.REJECTED_SELF_AUDIT) and reason in d.reasons
    ruta = _ruta_siete(route_id)
    ruta["principal"]["env"] = "OPENAI_API_KEY"
    d = _eval(ruta, _att(ruta, author=_autor_de(route_id)[1], company_id=_SIETE[route_id][0]),
              author=_autor_de(route_id)[0], company_id=_SIETE[route_id][0], verify=_verify_real)
    assert d.outcome == asub.REJECTED and "api-de-pago" in d.reasons


# --- Próspera: str literal exacto, solo en su vía --------------------------------------

_VIA_PROSPERA = "cesar-free-prospera-biotech"


def test_prospera_elegible_con_literal_en_invocacion_binding_y_atestacion(huella_sustituida):
    huella_sustituida(_VIA_PROSPERA)
    assert asub.ROUTE_BINDINGS[_VIA_PROSPERA].company_ids == frozenset({_PROSPERA})
    d = _eval_via(_VIA_PROSPERA)
    assert (d.outcome, d.reasons) == (asub.ELIGIBLE, ())


@pytest.mark.parametrize("valor", [
    True, False, 1, 1.0, 0, None, 14, 2, "Prospera_biotech", "PROSPERA_BIOTECH", "prospera-biotech", " prospera_biotech",
    "prospera_biotech ", "prospera_biotech\n", "prospera", "prospera_biotech_2", "nickname_management", "",
    ["prospera_biotech"], ("prospera_biotech",),
])
def test_prospera_alias_o_tipo_distinto_en_la_invocacion_no_es_elegible(huella_sustituida, valor):
    huella_sustituida(_VIA_PROSPERA)
    d = _eval_via(_VIA_PROSPERA, company_id=valor, att_company=valor)
    assert d.outcome != asub.ELIGIBLE


@pytest.mark.parametrize("valor", [
    True, 1, 1.0, None, 14, 2, "Prospera_biotech", "prospera-biotech", " prospera_biotech", "prospera_biotech\n",
    ["prospera_biotech"],
])
def test_prospera_alias_en_la_atestacion_firmada_no_coincide(huella_sustituida, valor):
    huella_sustituida(_VIA_PROSPERA)
    d = _eval_via(_VIA_PROSPERA, att_company=valor)
    assert d.outcome == asub.REJECTED and "sociedad-no-coincide" in d.reasons


@pytest.mark.parametrize("cid", [*_ENTEROS_DEL_GRUPO, 8, 14, 99])
def test_prospera_no_admite_enteros_aunque_coincidan_y_firmen(huella_sustituida, cid):
    huella_sustituida(_VIA_PROSPERA)
    d = _eval_via(_VIA_PROSPERA, company_id=cid, att_company=cid)
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("sociedad-denegada",))


@pytest.mark.parametrize("route_id", [r for r in _VIAS if r != _VIA_PROSPERA])
def test_literal_de_prospera_denegado_en_las_demas_vias(huella_sustituida, route_id):
    huella_sustituida(route_id)
    d = _eval_via(route_id, company_id=_PROSPERA, att_company=_PROSPERA)
    # faltan-datos: el literal no es un ID de sociedad en esa vía (camino legado intacto).
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("faltan-datos", "sociedad-denegada"))


def test_literal_de_prospera_denegado_en_management(monkeypatch):
    route = _real_route()
    _autorizar(monkeypatch, route, binding=None)
    d = _eval(route, _att(route, author=_CTO_DICT, company_id=_PROSPERA), author=_CTO, company_id=_PROSPERA,
              verify=_verify_real)
    assert d.outcome == asub.REJECTED and "sociedad-denegada" in d.reasons


def test_literal_de_prospera_en_via_de_ensayo_con_ambito_entero_no_es_elegible(autorizada):
    d = _eval(autorizada, _att(autorizada, company_id=_PROSPERA), company_id=_PROSPERA)
    assert d.outcome == asub.REJECTED and "sociedad-denegada" in d.reasons


def test_literal_de_prospera_sin_ambito_en_binding_no_es_elegible(monkeypatch, huella_sustituida):
    huella_sustituida(_VIA_PROSPERA)
    monkeypatch.setattr(asub, "ROUTE_BINDINGS", {**asub.ROUTE_BINDINGS, _VIA_PROSPERA: asub.RouteBinding(
        frozenset({2}), "anthropic", "cso_regulatory_safety_prospera", _PIN_CESAR)})
    d = _eval_via(_VIA_PROSPERA)
    assert d.outcome == asub.REJECTED and "sociedad-denegada" in d.reasons


def test_literal_de_prospera_en_via_no_autorizada_no_es_elegible():
    d = _eval_via(_VIA_PROSPERA)
    assert d.outcome == asub.AUDIT_PENDING and "via-no-autorizada" in d.reasons


def test_scope_desconocido_en_texto_sigue_el_camino_legado(autorizada):
    d = _eval(autorizada, _att(autorizada, company_id="otro_scope"), company_id="otro_scope")
    assert (d.outcome, d.reasons) == (asub.AUDIT_PENDING, ("faltan-datos",))


def _ambito(ids, actor="cso_regulatory_safety_prospera"):
    return asub.RouteBinding(ids, "anthropic", actor, "0" * 64)


def test_validacion_de_ambito_prospera_solo_en_su_via():
    assert asub.PROSPERA_ROUTE_ID == "cesar-free-prospera-biotech" and asub.PROSPERA_ROUTE_ID in _SIETE
    asub._validate_authorized({asub.PROSPERA_ROUTE_ID: "0" * 64}, {asub.PROSPERA_ROUTE_ID: _ambito(frozenset({_PROSPERA}))})
    asub._validate_authorized(asub.AUTHORIZED_SUBSCRIPTION_ROUTES)  # el arranque real sigue siendo válido


@pytest.mark.parametrize("route_id", ["via", "cesar-free-management", *[r for r in _SIETE if r != "cesar-free-prospera-biotech"]])
def test_singleton_str_en_otra_via_revienta_al_arrancar(route_id):
    with pytest.raises(ValueError):
        asub._validate_authorized({route_id: "0" * 64}, {route_id: _ambito(frozenset({_PROSPERA}))})


@pytest.mark.parametrize("alias", ["Prospera_biotech", "prospera-biotech", " prospera_biotech", "prospera_biotech\n",
                                   "PROSPERA_BIOTECH", "prospera", "otro_scope", "2"])
@pytest.mark.parametrize("route_id", ["via", "cesar-free-nickname-media", "cesar-free-onne-efficiency"])
def test_alias_str_en_otra_via_revienta_al_arrancar(route_id, alias):
    with pytest.raises(ValueError):
        asub._validate_authorized({route_id: "0" * 64}, {route_id: _ambito(frozenset({alias}), "cto_ai_ops")})


@pytest.mark.parametrize("ids", [frozenset({2}), frozenset({12}), frozenset({1, 2, 3, 4, 12, 13}), frozenset({14}),
                                 frozenset({_PROSPERA, 2}), frozenset({"Prospera_biotech"}), frozenset({"otro_scope"})])
def test_via_de_prospera_solo_admite_su_singleton_str(ids):
    with pytest.raises(ValueError):
        asub._validate_authorized({asub.PROSPERA_ROUTE_ID: "0" * 64}, {asub.PROSPERA_ROUTE_ID: _ambito(ids)})


@pytest.mark.parametrize("route_id", ["via", "cualquier-nombre-generico", "cesar-free-management"])
def test_via_generica_con_enteros_sigue_valida(route_id):
    asub._validate_authorized({route_id: "0" * 64}, {route_id: _ambito(frozenset({2}), "cto_ai_ops")})
    asub._validate_authorized({route_id: "0" * 64}, {route_id: _ambito(asub.CESAR_COMPANY_IDS, "cto_ai_ops")})


def test_el_tipo_de_ambito_admite_int_y_str():
    assert asub.RouteBinding.__annotations__["company_ids"] == "frozenset[int | str]"


@pytest.mark.parametrize("ids", [
    frozenset({_PROSPERA, 2}), frozenset({_PROSPERA, "otro"}), frozenset({"Prospera_biotech"}),
    frozenset({"prospera-biotech"}), frozenset({"otro_scope"}), frozenset({True}), frozenset({2.0}),
    frozenset({"2"}), {_PROSPERA}, [_PROSPERA], (_PROSPERA,), _PROSPERA,
])
def test_ambito_con_scope_invalido_revienta(ids):
    b = asub.RouteBinding(ids, "anthropic", "cso_regulatory_safety_prospera", "0" * 64)
    with pytest.raises(ValueError):
        asub._validate_authorized({"via": "0" * 64}, {"via": b})
