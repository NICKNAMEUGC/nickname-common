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


@pytest.fixture
def autorizada(monkeypatch):
    route = _route()
    monkeypatch.setattr(asub, "AUTHORIZED_SUBSCRIPTION_ROUTES", {route["route_id"]: fingerprint(route)})
    return route


def test_sin_via_autorizada_todo_queda_en_audit_pending():
    assert asub.AUTHORIZED_SUBSCRIPTION_ROUTES == {}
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
    monkeypatch.setattr(asub, "AUTHORIZED_SUBSCRIPTION_ROUTES", {route["route_id"]: fingerprint(route)})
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
    monkeypatch.setattr(asub, "AUTHORIZED_SUBSCRIPTION_ROUTES", {route["route_id"]: fingerprint(route)})
    assert (_eval(route).outcome, _eval(route).reasons) == (asub.ELIGIBLE, ())


def test_huella_de_plan_de_pago_no_autoriza_included_free(autorizada):
    assert "via-no-autorizada" in _eval(_route(billing=asub.INCLUDED_FREE)).reasons


@pytest.mark.parametrize("cli,family", [("grok", "xai"), ("agy", "gemini")])
def test_included_free_fuera_de_codex_rechazado(monkeypatch, cli, family):
    route = _route(billing=asub.INCLUDED_FREE, cli=cli, family=family)
    monkeypatch.setattr(asub, "AUTHORIZED_SUBSCRIPTION_ROUTES", {route["route_id"]: fingerprint(route)})
    d = _eval(route)
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("modalidad-no-admitida",))


@pytest.mark.parametrize("billing", ["free", "Included_Free", " included_free", None, "metered"])
def test_modalidad_desconocida_es_de_pago(monkeypatch, billing):
    route = _route(billing=billing)
    monkeypatch.setattr(asub, "AUTHORIZED_SUBSCRIPTION_ROUTES", {route["route_id"]: fingerprint(route)})
    d = _eval(route)
    assert d.outcome == asub.REJECTED and "api-de-pago" in d.reasons


def test_included_free_con_clave_de_pago_rechazado(monkeypatch):
    route = _route(billing=asub.INCLUDED_FREE, env="OPENAI_API_KEY")
    monkeypatch.setattr(asub, "AUTHORIZED_SUBSCRIPTION_ROUTES", {route["route_id"]: fingerprint(route)})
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
    monkeypatch.setattr(asub, "AUTHORIZED_SUBSCRIPTION_ROUTES", {route["route_id"]: fingerprint(route)})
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
    assert asub.AUTHORIZED_SUBSCRIPTION_ROUTES == {}
    assert _eval(route).outcome == asub.AUDIT_PENDING
    monkeypatch.setattr(asub, "AUTHORIZED_SUBSCRIPTION_ROUTES", {route["route_id"]: fingerprint(route)})
    assert _eval(route).outcome == asub.ELIGIBLE


@pytest.mark.parametrize("principal", [
    {"account_id": "chatgpt_assurance_otro"},
    {"actor": "auditor_b", "dedicated_to": "auditor_b"},
    {"account_id": "chatgpt_assurance_otro", "actor": "auditor_b", "dedicated_to": "auditor_b"},
])
def test_included_free_fuera_de_la_cuenta_y_actor_aprobados(monkeypatch, principal):
    route = _route(billing=asub.INCLUDED_FREE, **principal)
    monkeypatch.setattr(asub, "AUTHORIZED_SUBSCRIPTION_ROUTES", {route["route_id"]: fingerprint(route)})
    d = _eval(route)
    assert (d.outcome, d.reasons) == (asub.REJECTED, ("modalidad-no-admitida",))
    # La misma cuenta/actor con plan plano de pago no se ve afectada por esta restricción.
    flat = _route(**principal)
    monkeypatch.setattr(asub, "AUTHORIZED_SUBSCRIPTION_ROUTES", {flat["route_id"]: fingerprint(flat)})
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
