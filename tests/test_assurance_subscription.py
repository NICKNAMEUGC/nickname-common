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


def _route(**principal):
    p = {"actor": "assurance_supervisor", "account_id": "chatgpt_assurance_cesar", "family": "openai",
         "credential_ref": "1111111111111111", "pool": False, "dedicated_to": "assurance_supervisor",
         "signer_key_id": "cesar-firma-ensayo"}
    p.update(principal)
    return {"schema_version": asub.SCHEMA_VERSION, "route_id": "cesar_codex_v1",
            "channel": {"cli": "codex", "billing": asub.FLAT_BILLING, "terms_ref": "terminos-ensayo",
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
           "source_digests": list(_SRC), "dictamen_digest": fingerprint(_DICTAMEN), "nonce": "n-001",
           "issued_at": (_NOW - timedelta(minutes=10)).isoformat(),
           "expires_at": (_NOW + timedelta(hours=1)).isoformat()}
    att.update(over)
    att["signature"] = over.get("signature") or _sign(att)
    return att


def _eval(route=None, att=None, *, author=_AUTHOR, company_id=2, seen=(), others=(), verify=_verify,
          dictamen=_DICTAMEN, sources=_SRC, now=_NOW):
    route = route or _route()
    return asub.evaluate_subscription_audit(
        route, author=author, attestation=att if att is not None else _att(route), company_id=company_id,
        primary_source_digests=sources, dictamen=dictamen, now=now, seen_nonces=set(seen),
        other_actor_credential_refs=set(others), verify_signature=verify)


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
    d = asub.evaluate_subscription_audit(route, author=_AUTHOR, attestation=None, company_id=2,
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
