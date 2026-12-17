"""Vía de auditoría ejecutiva por suscripción plana: validación de contrato, deny-by-default.

SPEC-OFICINA-EJECUTIVA-CHAT-20261214 §6 y `assurance_binding_v1.yaml` (Apps) →
`subscription_route: NOT_ADMITTED`. Este módulo NO ejecuta nada: no lanza CLIs
ni modelos, no lee credenciales ni toca la red. Solo decide si un contrato de
vía y la atestación de un dictamen bastarían para dar por independiente una
auditoría hecha por suscripción. Mientras no haya una vía autorizada en
`AUTHORIZED_SUBSCRIPTION_ROUTES` (vacío) el resultado es como mucho
`AUDIT_PENDING`: ningún contrato se autoriza a sí mismo.

No sustituye ni relaja `complete_for(author=, actor=)` ni `ai_policy.validate`:
la clase `auditoria_ejecutiva` sigue siendo `lane=api` sin cadena de
suscripción. Un broker u Oficina que quiera usar esta vía la integra aparte,
llamando a `evaluate_subscription_audit` antes de aceptar un dictamen.

Motivos estáticos (nunca valores, IDs ni claves). Precedencia del resultado:
`REJECTED_SELF_AUDIT` > `REJECTED` > `AUDIT_PENDING` > `ELIGIBLE`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Any, Callable, Container, Iterable, Mapping

from nickname_common.fingerprint import fingerprint
from nickname_common.llm import AuthorProvenance
from nickname_common.odoo_expediente import DENIED_COMPANY_IDS

SCHEMA_VERSION = "assurance_subscription_route/v1"
ATTESTATION_VERSION = "assurance_subscription_attestation/v1"

ELIGIBLE = "ELIGIBLE"
AUDIT_PENDING = "AUDIT_PENDING"
REJECTED_SELF_AUDIT = "REJECTED_SELF_AUDIT"
REJECTED = "REJECTED"

# Vías autorizadas: route_id → huella (`fingerprint`) del contrato exacto aprobado.
# Solo cambia con un SHA nuevo de Common, revisado, y con la decisión de Diego
# citada en el comentario de cada entrada. Vacío: no hay vía por suscripción.
AUTHORIZED_SUBSCRIPTION_ROUTES: Mapping[str, str] = MappingProxyType({})

# Familia de modelo de cada CLI de suscripción (misma nomenclatura que
# `llm.provider_of`). `claude` no está: un auditor Claude nunca es independiente
# de los autores Claude de la Oficina.
CLI_FAMILY = MappingProxyType({"codex": "openai", "grok": "xai", "agy": "gemini"})
FLAT_BILLING = "flat_subscription"

# Guarda adicional, solo puede endurecer: cuentas de suscripción ya conocidas
# (`.ag/config/ai_accounts.yaml` de Apps, 2026-12-17), todas del pool del broker
# o personales de Diego. Ninguna puede ser el principal propio de un auditor.
SHARED_ACCOUNT_IDS = frozenset({
    "chatgpt_personal", "chatgpt_profesional", "claude_max_personal",
    "claude_team_profesional", "cursor_login", "gemini_ultra", "grok_ultra",
})
# Nombres de variable de claves de pago por uso: su mención en una vía de
# suscripción la convierte en API de pago.
PAID_API_ENV = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY",
                "GEMINI_API_KEY", "GOOGLE_AI_API_KEY", "XAI_API_KEY")
# Ventana máxima de validez de una atestación y tolerancia de reloj.
MAX_VALIDITY = timedelta(hours=24)
CLOCK_SKEW = timedelta(minutes=5)

_REF_RE = re.compile(r"^[0-9a-f]{16}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")

_REJECT_SELF = frozenset({"mismo-actor", "misma-familia", "misma-credencial"})
_REJECT = frozenset({
    "familia-claude", "familia-incoherente", "identidad-compartida", "cuenta-pool-o-personal",
    "credencial-de-otro-actor", "api-de-pago", "firma-invalida", "repeticion",
    "fecha-invalida", "caducada", "sociedad-no-coincide", "sociedad-denegada",
    "fuente-no-coincide", "dictamen-no-coincide", "identidad-no-coincide",
})

SignatureVerifier = Callable[[str, bytes, str], bool]


@dataclass(frozen=True)
class SubscriptionAuditDecision:
    outcome: str
    reasons: tuple[str, ...]
    route_fingerprint: str | None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _mentions_paid_key(obj: Any) -> bool:
    if isinstance(obj, str):
        return any(env in obj for env in PAID_API_ENV)
    if isinstance(obj, Mapping):
        return any(_mentions_paid_key(k) or _mentions_paid_key(v) for k, v in obj.items())
    if isinstance(obj, (list, tuple)):
        return any(_mentions_paid_key(v) for v in obj)
    return False


def _parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        ts = datetime.fromisoformat(value)
    except ValueError:
        return None
    return ts if ts.tzinfo is not None else None


def attestation_payload(attestation: Mapping[str, Any]) -> bytes:
    """Bytes firmados: JSON canónico de la atestación sin el campo `signature`."""
    body = {k: v for k, v in attestation.items() if k != "signature"}
    return fingerprint(body).encode("ascii")


def _route_reasons(route: Any, other_actor_refs: Container[str]) -> tuple[list[str], str | None]:
    """Motivos del contrato de vía y su huella (None si no es un contrato legible)."""
    if not isinstance(route, Mapping) or route.get("schema_version") != SCHEMA_VERSION:
        return ["faltan-datos"], None
    try:
        route_fp = fingerprint(dict(route))
    except (TypeError, ValueError):
        return ["faltan-datos"], None
    reasons: list[str] = []
    channel = route.get("channel") if isinstance(route.get("channel"), Mapping) else {}
    principal = route.get("principal") if isinstance(route.get("principal"), Mapping) else {}
    route_id = _text(route.get("route_id"))
    cli = _text(channel.get("cli"))
    actor = _text(principal.get("actor"))
    family = _text(principal.get("family"))
    ref = _text(principal.get("credential_ref"))
    if not (route_id and cli and actor and family and _REF_RE.match(ref)
            and _text(principal.get("account_id")) and _text(principal.get("signer_key_id"))):
        reasons.append("faltan-datos")
    if _mentions_paid_key(route) or channel.get("billing") != FLAT_BILLING:
        reasons.append("api-de-pago")
    if cli == "claude" or family == "anthropic":
        reasons.append("familia-claude")
    elif cli and CLI_FAMILY.get(cli) != family:
        reasons.append("familia-incoherente")
    if principal.get("pool") is not False or _text(principal.get("dedicated_to")) != actor or not actor:
        reasons.append("identidad-compartida")
    if _text(principal.get("account_id")) in SHARED_ACCOUNT_IDS:
        reasons.append("cuenta-pool-o-personal")
    if ref and ref in other_actor_refs:
        reasons.append("credencial-de-otro-actor")
    if not (_text(channel.get("terms_ref")) and _text(channel.get("terms_admitted_ref"))):
        reasons.append("terminos-no-admitidos")
    if AUTHORIZED_SUBSCRIPTION_ROUTES.get(route_id) != route_fp:
        reasons.append("via-no-autorizada")
    return reasons, route_fp


def _independence_reasons(route: Mapping[str, Any], author: Any) -> list[str]:
    principal = route.get("principal") if isinstance(route.get("principal"), Mapping) else {}
    if not isinstance(author, AuthorProvenance):
        return ["procedencia-autor-desconocida"]
    a_family, a_actor, a_ref = _text(author.family), _text(author.actor), _text(author.credential_ref)
    if a_family not in ("anthropic", "openai", "gemini", "xai") or not a_actor or not a_ref:
        return ["procedencia-autor-desconocida"]
    reasons = []
    if a_actor == _text(principal.get("actor")):
        reasons.append("mismo-actor")
    if a_family == _text(principal.get("family")):
        reasons.append("misma-familia")
    if a_ref == _text(principal.get("credential_ref")):
        reasons.append("misma-credencial")
    return reasons


def _attestation_reasons(
    route: Mapping[str, Any], att: Any, *, company_id: Any, primary_source_digests: Iterable[str],
    dictamen: Any, now: datetime, seen_nonces: Container[str],
    verify_signature: SignatureVerifier | None,
) -> list[str]:
    principal = route.get("principal") if isinstance(route.get("principal"), Mapping) else {}
    if not isinstance(att, Mapping) or att.get("schema_version") != ATTESTATION_VERSION:
        return ["faltan-datos"]
    reasons: list[str] = []
    sources = att.get("source_digests")
    nonce = _text(att.get("nonce"))
    issued, expires = _parse_ts(att.get("issued_at")), _parse_ts(att.get("expires_at"))
    expected_sources = {d for d in primary_source_digests if isinstance(d, str) and _DIGEST_RE.match(d)}
    if not (isinstance(sources, list) and sources and expected_sources and nonce
            and _text(att.get("signature")) and _text(att.get("dictamen_digest"))
            and isinstance(att.get("company_id"), int) and issued and expires):
        return ["faltan-datos"]
    if not (isinstance(company_id, int) and not isinstance(company_id, bool) and company_id > 0):
        reasons.append("faltan-datos")
    elif company_id in DENIED_COMPANY_IDS:
        reasons.append("sociedad-denegada")
    elif att.get("company_id") != company_id or isinstance(att.get("company_id"), bool):
        reasons.append("sociedad-no-coincide")
    if not all(isinstance(d, str) and _DIGEST_RE.match(d) for d in sources) or set(sources) != expected_sources:
        reasons.append("fuente-no-coincide")
    try:
        dictamen_fp = fingerprint(dictamen)
    except (TypeError, ValueError):
        dictamen_fp = None
    if dictamen is None or att.get("dictamen_digest") != dictamen_fp:
        reasons.append("dictamen-no-coincide")
    if (_text(att.get("actor")) != _text(principal.get("actor"))
            or _text(att.get("credential_ref")) != _text(principal.get("credential_ref"))
            or _text(att.get("signer_key_id")) != _text(principal.get("signer_key_id"))
            or _text(att.get("route_id")) != _text(route.get("route_id"))):
        reasons.append("identidad-no-coincide")
    if nonce in seen_nonces:
        reasons.append("repeticion")
    if now.tzinfo is None or expires <= issued or expires - issued > MAX_VALIDITY or issued > now + CLOCK_SKEW:
        reasons.append("fecha-invalida")
    elif now > expires:
        reasons.append("caducada")
    if verify_signature is None:
        reasons.append("sin-verificador-de-firma")
    else:
        try:
            ok = verify_signature(_text(att.get("signer_key_id")), attestation_payload(att),
                                  _text(att.get("signature"))) is True
        except Exception:  # un verificador roto nunca acredita una firma
            ok = False
        if not ok:
            reasons.append("firma-invalida")
    return reasons


def evaluate_subscription_audit(
    route: Any,
    *,
    author: Any,
    attestation: Any,
    company_id: Any,
    primary_source_digests: Iterable[str],
    dictamen: Any,
    now: datetime,
    seen_nonces: Container[str],
    other_actor_credential_refs: Container[str] = frozenset(),
    verify_signature: SignatureVerifier | None = None,
) -> SubscriptionAuditDecision:
    """Decide si un dictamen por suscripción sería auditoría independiente. Nunca lanza.

    - `route`: contrato de la vía (`SCHEMA_VERSION`); `author`: `AuthorProvenance`.
    - `attestation`: atestación firmada del dictamen, ligada a la vía, la sociedad,
      los digests SHA-256 de las fuentes primarias releídas y la huella del dictamen.
    - `seen_nonces` y `other_actor_credential_refs` los aporta el consumidor desde
      su ledger; `verify_signature(key_id, payload, signature)` desde la custodia de
      claves. Sin verificador no se acredita ninguna firma.
    """
    reasons, route_fp = _route_reasons(route, other_actor_credential_refs)
    if route_fp is not None:
        reasons += _independence_reasons(route, author)
        reasons += _attestation_reasons(
            route, attestation, company_id=company_id, primary_source_digests=primary_source_digests,
            dictamen=dictamen, now=now, seen_nonces=seen_nonces, verify_signature=verify_signature,
        )
    unique = tuple(dict.fromkeys(reasons))
    if _REJECT_SELF.intersection(unique):
        outcome = REJECTED_SELF_AUDIT
    elif _REJECT.intersection(unique):
        outcome = REJECTED
    elif unique:
        outcome = AUDIT_PENDING
    else:
        outcome = ELIGIBLE
    return SubscriptionAuditDecision(outcome=outcome, reasons=unique, route_fingerprint=route_fp)


def _validate_authorized(authorized: Mapping[str, str]) -> None:
    for route_id, route_fp in authorized.items():
        if not _text(route_id) or not (isinstance(route_fp, str) and _DIGEST_RE.match(route_fp)):
            raise ValueError("AUTHORIZED_SUBSCRIPTION_ROUTES: entrada mal formada")


_validate_authorized(AUTHORIZED_SUBSCRIPTION_ROUTES)
