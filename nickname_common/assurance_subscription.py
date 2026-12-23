"""Vía de auditoría ejecutiva por suscripción plana: validación de contrato, deny-by-default.

SPEC-OFICINA-EJECUTIVA-CHAT-20261214 §6 y `assurance_binding_v1.yaml` (Apps) →
`subscription_route: NOT_ADMITTED`. Este módulo NO ejecuta nada: no lanza CLIs
ni modelos, no lee credenciales ni toca la red. Solo decide si un contrato de
vía y la atestación de un dictamen bastarían para dar por independiente una
auditoría hecha por suscripción. Solo una vía cuya huella exacta esté en
`AUTHORIZED_SUBSCRIPTION_ROUTES` puede salir `ELIGIBLE`, y siempre dentro de su
ámbito fijo de `ROUTE_BINDINGS` (sociedades y autor exactos); cualquier otra
queda como mucho en `AUDIT_PENDING`: ningún contrato se autoriza a sí mismo.

Modalidades de vía: `flat_subscription` (plan plano de pago) o `included_free`
(plan incluido sin pago, solo CLI `codex`). Declarar `included_free` no afirma
una suscripción de pago, y tenerlo verificado en el CLI no habilita el servicio:
eso solo lo hace la huella exacta de la vía en la allowlist del código.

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
# v2 (2026-12-23): la atestación liga además el digest del objeto auditado
# (`target_digest`) y la procedencia exacta del autor (`author`). Una v1 no vale.
ATTESTATION_VERSION = "assurance_subscription_attestation/v2"

ELIGIBLE = "ELIGIBLE"
AUDIT_PENDING = "AUDIT_PENDING"
REJECTED_SELF_AUDIT = "REJECTED_SELF_AUDIT"
REJECTED = "REJECTED"

# Vías autorizadas: route_id → huella (`fingerprint`) del contrato exacto aprobado.
# Solo cambia con un SHA nuevo de Common, revisado, y con la decisión de Diego
# citada en el comentario de cada entrada. Cada una exige su ámbito en ROUTE_BINDINGS.
AUTHORIZED_SUBSCRIPTION_ROUTES: Mapping[str, str] = MappingProxyType({
    # WI-E4-CESAR-DICTAMEN-INDEPENDIENTE-20261223: Diego autoriza un único informe técnico
    # nuevo de Óscar para Management y su relectura independiente por César, sin datos
    # financieros ni gasto. Cuenta Codex Free exclusiva (`included_free`); la huella cubre
    # la `credential_ref` real, que no vive en este repo.
    "cesar-free-management": "50b69a938efbd41b62b11f07ba2d131408aec5d037970ad0b187b0c9479cf97b",
    # WI-E4-CESAR-DICTAMEN-SIETE-20261223: Diego extiende el mismo dictamen independiente, una
    # sociedad por vía, a las demás sociedades del grupo (mismo contrato que el piloto salvo
    # `route_id` y `terms_admitted_ref`). Huellas derivadas del Mini; sin `credential_ref` en Git.
    "cesar-free-nickname-media": "7c7928290ecfe1a677dd07be9ec6370b7ab5321d7b44473812be63253008c18a",
    "cesar-free-onne-efficiency": "82568701d26f0edf558ee9ac69d928ba4e9fc9512393aefd1656866b7a23b843",
    "cesar-free-hawkx-group": "35d6dd3fef75796def66e9d7070b8ae9644c4c9a1d1538315d2f4c41501f4435",
    "cesar-free-lenker-auto": "108216899514cab5099f7fb7383fbfd649a71301565bb1f54a11d718f3624a3b",
    "cesar-free-nickname-capital": "4828715e63e535089d73f434399b49c05ce9384e18d54d281d6aa85f69c95760",
    "cesar-free-prospera-biotech": "1a642800b53ab30a66d02ac03fecc1085657ea91e94366f6c174ce45e683b351",
})


@dataclass(frozen=True)
class RouteBinding:
    """Ámbito inmutable de una vía autorizada; se comprueba siempre, también con firma
    válida y huella coincidente. `signer_public_key_sha256` es el SHA-256 de la clave
    pública Ed25519 en bruto (32 bytes) del firmante: el verificador del consumidor debe
    resolver `signer_key_id` a una clave con ese pin."""

    company_ids: frozenset[int | str]
    author_family: str
    author_actor: str
    signer_public_key_sha256: str


# Ámbito de Próspera: no es una sociedad Odoo acreditada, así que NO es un entero y no entra en
# CESAR_COMPANY_IDS. Solo la vía `cesar-free-prospera-biotech` lo admite, como este str literal
# exacto (invocación, binding y atestación firmada); en cualquier otra vía queda denegado.
PROSPERA_SCOPE = "prospera_biotech"
PROSPERA_ROUTE_ID = "cesar-free-prospera-biotech"
# SHA-256 de la clave pública Ed25519 en bruto de César (mismo pin que el piloto).
_PIN_CESAR = "ddc75dcb2c5967fe9505dc2f1e4411f95fcba748437a84ca9cbc9224444a63c9"

ROUTE_BINDINGS: Mapping[str, RouteBinding] = MappingProxyType({
    "cesar-free-management": RouteBinding(
        company_ids=frozenset({2}),  # nickname_management, en exclusiva
        author_family="anthropic",
        author_actor="cto_ai_ops",
        signer_public_key_sha256="ddc75dcb2c5967fe9505dc2f1e4411f95fcba748437a84ca9cbc9224444a63c9",
    ),
    # Una sociedad exacta por vía. El objeto técnico auditado en las cuatro últimas es limitado:
    # `cfo_finance_grc` (Pedro) solo disponibilidad de parte, referencia y corte, sin cifras ni
    # importes; `cso_regulatory_safety_prospera` (Antonio) solo disponibilidad de la sonda técnica
    # en su ámbito, sin ciencia.
    "cesar-free-nickname-media": RouteBinding(
        company_ids=frozenset({12}), author_family="anthropic", author_actor="cto_ai_ops",
        signer_public_key_sha256=_PIN_CESAR),
    "cesar-free-onne-efficiency": RouteBinding(
        company_ids=frozenset({1}), author_family="anthropic", author_actor="cto_ai_ops",
        signer_public_key_sha256=_PIN_CESAR),
    "cesar-free-hawkx-group": RouteBinding(
        company_ids=frozenset({4}), author_family="anthropic", author_actor="cfo_finance_grc",
        signer_public_key_sha256=_PIN_CESAR),
    "cesar-free-lenker-auto": RouteBinding(
        company_ids=frozenset({3}), author_family="anthropic", author_actor="cfo_finance_grc",
        signer_public_key_sha256=_PIN_CESAR),
    "cesar-free-nickname-capital": RouteBinding(
        company_ids=frozenset({13}), author_family="anthropic", author_actor="cfo_finance_grc",
        signer_public_key_sha256=_PIN_CESAR),
    "cesar-free-prospera-biotech": RouteBinding(
        company_ids=frozenset({PROSPERA_SCOPE}), author_family="anthropic",
        author_actor="cso_regulatory_safety_prospera", signer_public_key_sha256=_PIN_CESAR),
})

# Familia de modelo de cada CLI de suscripción (misma nomenclatura que
# `llm.provider_of`). `claude` no está: un auditor Claude nunca es independiente
# de los autores Claude de la Oficina.
CLI_FAMILY = MappingProxyType({"codex": "openai", "grok": "xai", "agy": "gemini"})
AUTHOR_FAMILIES = frozenset({"anthropic", "openai", "gemini", "xai"})
FLAT_BILLING = "flat_subscription"
# Modalidad incluida sin pago (plan Free de ChatGPT/Codex), declarada como tal:
# no es una suscripción plana de pago. Solo la cuenta y el actor nominales que
# Diego aprobó (2026-12-23, cuenta Codex Free exclusiva de César, sin gasto),
# con CLI `codex` y familia `openai`, y como toda vía solo con su huella exacta
# en AUTHORIZED_SUBSCRIPTION_ROUTES (cerrada mientras falte el contrato productivo).
INCLUDED_FREE = "included_free"
INCLUDED_FREE_CLI = "codex"
INCLUDED_FREE_FAMILY = "openai"
INCLUDED_FREE_ACCOUNT_ID = "chatgpt_assurance_cesar"
INCLUDED_FREE_ACTOR = "assurance_supervisor"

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
# Sociedades Odoo en el ámbito de esta vía (César): `.ag/joquetey/organization_map.yaml`
# de Apps@ed20b788 y `contratos/odoo_companies_v1.json` de Oficina@f684b235. Cualquier
# otro entero, aunque coincida con la atestación, queda fuera. DENIED_COMPANY_IDS
# (8 ROOM SERVICE, 14 PBS) sigue denegado siempre. Próspera no tiene sociedad Odoo
# acreditada: nunca entra aquí (ni vía PBS ni con un entero supuesto); solo `PROSPERA_SCOPE`
# en su vía específica.
CESAR_COMPANY_IDS = frozenset({1, 2, 3, 4, 12, 13})
# Ventana máxima de validez de una atestación y tolerancia de reloj.
MAX_VALIDITY = timedelta(hours=24)
CLOCK_SKEW = timedelta(minutes=5)

# Formas canónicas exactas (fullmatch, sin recortar): un alias con mayúsculas,
# espacios o salto de línea no es el mismo identificador y no se normaliza.
_REF_RE = re.compile(r"[0-9a-f]{16}")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_NONCE_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_SIGNATURE_RE = re.compile(r"[A-Za-z0-9+/=_.:-]{1,1024}")

_COLLECTIONS = (set, frozenset, list, tuple)

_REJECT_SELF = frozenset({"mismo-actor", "misma-familia", "misma-credencial"})
_REJECT = frozenset({
    "familia-claude", "familia-incoherente", "identidad-compartida", "cuenta-pool-o-personal",
    "credencial-de-otro-actor", "api-de-pago", "modalidad-no-admitida", "firma-invalida", "repeticion",
    "fecha-invalida", "caducada", "sociedad-no-coincide", "sociedad-denegada",
    "fuente-no-coincide", "dictamen-no-coincide", "identidad-no-coincide",
    "objetivo-no-coincide", "autor-no-coincide", "autor-no-autorizado",
})

SignatureVerifier = Callable[[str, bytes, str], bool]


@dataclass(frozen=True)
class SubscriptionAuditDecision:
    outcome: str
    reasons: tuple[str, ...]
    route_fingerprint: str | None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _exact(regex: re.Pattern[str], value: Any) -> str:
    """El valor tal cual si es texto en forma canónica; si no, ''."""
    return value if isinstance(value, str) and regex.fullmatch(value) else ""


def _norm(value: Any) -> str:
    """Forma laxa SOLO para detectar autoauditoría: un alias nunca la esquiva."""
    return _text(value).lower()


def _is_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _exact_set(value: Any, regex: re.Pattern[str]) -> frozenset[str] | None:
    """Colección del consumidor con todas sus entradas exactas; si no, None (nunca un vacío supuesto)."""
    if not isinstance(value, _COLLECTIONS) or not all(_exact(regex, v) for v in value):
        return None
    return frozenset(value)


def _author_fields(author: Any) -> dict[str, str] | None:
    """Procedencia del autor en forma canónica, o None si no es exacta y conocida."""
    if not isinstance(author, AuthorProvenance):
        return None
    family = author.family if isinstance(author.family, str) and author.family in AUTHOR_FAMILIES else ""
    actor, ref = _exact(_SLUG_RE, author.actor), _exact(_REF_RE, author.credential_ref)
    if not (family and actor and ref):
        return None
    return {"family": family, "actor": actor, "credential_ref": ref}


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


def _route_reasons(route: Any, other_actor_refs: frozenset[str] | None) -> tuple[list[str], str | None]:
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
    route_id = _exact(_SLUG_RE, route.get("route_id"))
    cli = _exact(_SLUG_RE, channel.get("cli"))
    actor = _exact(_SLUG_RE, principal.get("actor"))
    raw_family = principal.get("family")
    family = raw_family if isinstance(raw_family, str) and raw_family in AUTHOR_FAMILIES else ""
    ref = _exact(_REF_RE, principal.get("credential_ref"))
    if not (route_id and cli and actor and family and ref
            and _exact(_SLUG_RE, principal.get("account_id")) and _exact(_SLUG_RE, principal.get("signer_key_id"))):
        reasons.append("faltan-datos")
    billing = channel.get("billing")
    if _mentions_paid_key(route) or billing not in (FLAT_BILLING, INCLUDED_FREE):
        reasons.append("api-de-pago")
    elif billing == INCLUDED_FREE and (
            cli != INCLUDED_FREE_CLI or family != INCLUDED_FREE_FAMILY or actor != INCLUDED_FREE_ACTOR
            or principal.get("account_id") != INCLUDED_FREE_ACCOUNT_ID):
        reasons.append("modalidad-no-admitida")
    if cli == "claude" or family == "anthropic":
        reasons.append("familia-claude")
    elif cli and CLI_FAMILY.get(cli) != family:
        reasons.append("familia-incoherente")
    if principal.get("pool") is not False or principal.get("dedicated_to") != actor or not actor:
        reasons.append("identidad-compartida")
    if _norm(principal.get("account_id")) in SHARED_ACCOUNT_IDS:
        reasons.append("cuenta-pool-o-personal")
    # Sin inventario de credenciales de otros actores (omitido, vacío o con una
    # referencia no exacta) no se puede descartar una credencial ajena: pendiente.
    if not other_actor_refs:
        reasons.append("inventario-otros-actores-desconocido")
    elif _norm(principal.get("credential_ref")) in other_actor_refs:
        reasons.append("credencial-de-otro-actor")
    if not (_text(channel.get("terms_ref")) and _text(channel.get("terms_admitted_ref"))):
        reasons.append("terminos-no-admitidos")
    if AUTHORIZED_SUBSCRIPTION_ROUTES.get(route_id) != route_fp:
        reasons.append("via-no-autorizada")
    return reasons, route_fp


def _independence_reasons(route: Mapping[str, Any], author: Any) -> list[str]:
    principal = route.get("principal") if isinstance(route.get("principal"), Mapping) else {}
    # Cada coincidencia conocida con el auditor cuenta por sí sola, en forma laxa
    # (un alias no la esquiva) y aunque otro dato del autor falte o esté mal formado.
    reasons = []
    for field, reason in (("actor", "mismo-actor"), ("family", "misma-familia"),
                          ("credential_ref", "misma-credencial")):
        value = _norm(author.get(field) if isinstance(author, Mapping) else getattr(author, field, None))
        if value and value == _norm(principal.get(field)):
            reasons.append(reason)
    # Procedencia del modelo autor (actor, credencial opaca, familia conocida); un
    # login humano, un correo o una familia `human`/`unknown` no la sustituyen.
    if _author_fields(author) is None:
        reasons.append("procedencia-autor-desconocida")
    return reasons


def _is_prospera_scope(route: Mapping[str, Any], company_id: Any) -> bool:
    """Caso exacto de Próspera: el str literal sobre la vía cuyo binding lo contiene."""
    if not (isinstance(company_id, str) and company_id == PROSPERA_SCOPE):
        return False
    route_id = route.get("route_id")
    if not (isinstance(route_id, str) and route_id in AUTHORIZED_SUBSCRIPTION_ROUTES):
        return False
    binding = ROUTE_BINDINGS.get(route_id)
    return binding is not None and PROSPERA_SCOPE in binding.company_ids


def _attestation_reasons(
    route: Mapping[str, Any], att: Any, *, author: Any, target_digest: Any, company_id: Any,
    primary_source_digests: Iterable[str], dictamen: Any, now: Any, seen_nonces: frozenset[str] | None,
    verify_signature: SignatureVerifier | None,
) -> list[str]:
    principal = route.get("principal") if isinstance(route.get("principal"), Mapping) else {}
    if not isinstance(att, Mapping) or att.get("schema_version") != ATTESTATION_VERSION:
        return ["faltan-datos"]
    # Valores de confianza del consumidor: cualquiera defectuoso (digest inválido o
    # repetido, objetivo sin digest, reloj sin fecha) bloquea; nada se filtra en silencio.
    expected = (tuple(primary_source_digests)
                if isinstance(primary_source_digests, (list, tuple, set, frozenset)) else ())
    if not (expected and all(_exact(_DIGEST_RE, d) for d in expected) and len(set(expected)) == len(expected)
            and _exact(_DIGEST_RE, target_digest) and isinstance(now, datetime)):
        return ["faltan-datos"]
    reasons: list[str] = []
    sources = att.get("source_digests")
    nonce = _exact(_NONCE_RE, att.get("nonce"))
    signature = _exact(_SIGNATURE_RE, att.get("signature"))
    issued, expires = _parse_ts(att.get("issued_at")), _parse_ts(att.get("expires_at"))
    if not (isinstance(sources, list) and sources and nonce and signature and _text(att.get("dictamen_digest"))
            and "company_id" in att and isinstance(att.get("author"), Mapping)
            and _exact(_DIGEST_RE, att.get("target_digest")) and issued and expires):
        return ["faltan-datos"]
    if _is_prospera_scope(route, company_id):
        if att.get("company_id") != company_id:
            reasons.append("sociedad-no-coincide")
    elif not _is_id(company_id):
        reasons.append("faltan-datos")
    elif company_id in DENIED_COMPANY_IDS or company_id not in CESAR_COMPANY_IDS:
        reasons.append("sociedad-denegada")
    elif not (_is_id(att.get("company_id")) and att.get("company_id") == company_id):
        reasons.append("sociedad-no-coincide")
    if (not all(_exact(_DIGEST_RE, d) for d in sources) or len(set(sources)) != len(sources)
            or set(sources) != set(expected)):
        reasons.append("fuente-no-coincide")
    if att.get("target_digest") != target_digest:
        reasons.append("objetivo-no-coincide")
    trusted_author = _author_fields(author)  # sin procedencia válida ya queda pendiente
    if trusted_author is not None and dict(att.get("author")) != trusted_author:
        reasons.append("autor-no-coincide")
    try:
        dictamen_fp = fingerprint(dictamen)
    except (TypeError, ValueError):
        dictamen_fp = None
    if dictamen is None or att.get("dictamen_digest") != dictamen_fp:
        reasons.append("dictamen-no-coincide")
    if any(att.get(k) != principal.get(k) for k in ("actor", "credential_ref", "signer_key_id")) \
            or att.get("route_id") != route.get("route_id"):
        reasons.append("identidad-no-coincide")
    if seen_nonces is None:  # ledger ausente, de otro tipo o con entradas no exactas
        reasons.append("ledger-nonces-invalido")
    elif nonce in seen_nonces:
        reasons.append("repeticion")
    if now.tzinfo is None or expires <= issued or expires - issued > MAX_VALIDITY or issued > now + CLOCK_SKEW:
        reasons.append("fecha-invalida")
    elif now >= expires:  # en el instante exacto de expiración ya no vale
        reasons.append("caducada")
    if verify_signature is None:
        reasons.append("sin-verificador-de-firma")
    else:
        try:
            ok = verify_signature(principal.get("signer_key_id"), attestation_payload(att), signature) is True
        except Exception:  # un verificador roto nunca acredita una firma
            ok = False
        if not ok:
            reasons.append("firma-invalida")
    return reasons


def _binding_reasons(route: Mapping[str, Any], *, author: Any, company_id: Any) -> list[str]:
    """Ámbito fijo de una vía autorizada: sociedad y autor exactos, sea cual sea la firma."""
    route_id = route.get("route_id")
    if not (isinstance(route_id, str) and route_id in AUTHORIZED_SUBSCRIPTION_ROUTES):
        return []  # una vía fuera de la allowlist ya queda como mucho pendiente
    binding = ROUTE_BINDINGS.get(route_id)
    if binding is None:
        return ["via-no-autorizada"]
    reasons = []
    if _is_id(company_id) and company_id not in binding.company_ids:
        reasons.append("sociedad-denegada")
    elif isinstance(company_id, str) and company_id == PROSPERA_SCOPE and PROSPERA_SCOPE not in binding.company_ids:
        reasons.append("sociedad-denegada")
    a = _author_fields(author)  # sin procedencia válida ya queda pendiente
    if a is not None and (a["family"], a["actor"]) != (binding.author_family, binding.author_actor):
        reasons.append("autor-no-autorizado")
    return reasons


def evaluate_subscription_audit(
    route: Any,
    *,
    author: Any,
    attestation: Any,
    target_digest: Any,
    company_id: Any,
    primary_source_digests: Iterable[str],
    dictamen: Any,
    now: datetime,
    seen_nonces: Container[str],
    other_actor_credential_refs: Container[str] | None = None,
    verify_signature: SignatureVerifier | None = None,
) -> SubscriptionAuditDecision:
    """Decide si un dictamen por suscripción sería auditoría independiente. Nunca lanza.

    - `route`: contrato de la vía (`SCHEMA_VERSION`); `author`: `AuthorProvenance`
      exacta del autor (familia conocida, actor canónico, credencial opaca de 16 hex).
    - `attestation`: atestación firmada del dictamen (`ATTESTATION_VERSION`), ligada a
      la vía, la sociedad, el autor exacto, el digest del objeto auditado, los digests
      SHA-256 de las fuentes primarias releídas y la huella del dictamen.
    - `target_digest`, `author`, `company_id` y `primary_source_digests` son valores de
      confianza del consumidor (su propia relectura), nunca copiados de la atestación.
    - `seen_nonces` (set/frozenset/list/tuple de nonces exactos; puede estar vacío) y
      `other_actor_credential_refs` (misma forma, referencias de 16 hex, nunca vacío:
      omitirlo no equivale a «ningún otro actor») los aporta el consumidor desde su
      ledger e inventario; `verify_signature(key_id, payload, signature)` desde la
      custodia de claves. Sin verificador no se acredita ninguna firma.
    """
    reasons, route_fp = _route_reasons(route, _exact_set(other_actor_credential_refs, _REF_RE))
    if route_fp is not None:
        reasons += _independence_reasons(route, author)
        reasons += _attestation_reasons(
            route, attestation, author=author, target_digest=target_digest, company_id=company_id,
            primary_source_digests=primary_source_digests,
            dictamen=dictamen, now=now, seen_nonces=_exact_set(seen_nonces, _NONCE_RE),
            verify_signature=verify_signature,
        )
        reasons += _binding_reasons(route, author=author, company_id=company_id)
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


def _validate_authorized(authorized: Mapping[str, str], bindings: Mapping[str, RouteBinding] | None = None) -> None:
    bindings = ROUTE_BINDINGS if bindings is None else bindings
    for route_id, route_fp in authorized.items():
        if not _exact(_SLUG_RE, route_id) or not _exact(_DIGEST_RE, route_fp):
            raise ValueError("AUTHORIZED_SUBSCRIPTION_ROUTES: entrada mal formada")
        b = bindings.get(route_id)
        # El singleton str solo puede ser la vía de Próspera y esa vía solo puede tenerlo; el resto
        # (cualquier route_id, también los genéricos de prueba) son enteros de CESAR_COMPANY_IDS.
        if not (isinstance(b, RouteBinding) and isinstance(b.company_ids, frozenset) and b.company_ids
                and (b.company_ids == frozenset({PROSPERA_SCOPE}) if route_id == PROSPERA_ROUTE_ID
                     else all(_is_id(c) for c in b.company_ids) and b.company_ids <= CESAR_COMPANY_IDS)
                and b.author_family in AUTHOR_FAMILIES and _exact(_SLUG_RE, b.author_actor)
                and _exact(_DIGEST_RE, b.signer_public_key_sha256)):
            raise ValueError("ROUTE_BINDINGS: vía autorizada sin ámbito válido")


_validate_authorized(AUTHORIZED_SUBSCRIPTION_ROUTES)
if CESAR_COMPANY_IDS & DENIED_COMPANY_IDS:
    raise ValueError("CESAR_COMPANY_IDS incluye una sociedad denegada")
