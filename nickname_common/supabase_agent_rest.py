"""
Wrapper de aplicación Supabase REST (PostgREST) para agentes de la cohorte E11.

OPT-IN y solo stdlib: nada lo importa por defecto. WI-ARQ-Y2-V3-20261222-S01CO.
Contrato y configuración por nombre: ``docs/supabase-agent-rest.md``.

- Identidad fija por el runtime al construir: una de las 23 de ``COHORT_E11``.
  La columna S/SR del inventario histórico es configuración heredada, nunca
  autoridad: este módulo no la lee ni la reproduce.
- Política cerrada (``ServicePolicy``) fijada por el runtime, nunca por el
  payload: el llamante elige una operación por nombre; tabla, columnas, filtros
  admitidos, operadores y tope de filas salen de la política. No hay rutas,
  tablas, ``select`` ni filtros libres.
- Ámbito: una única sociedad entera de ``BASE_COMPANY_IDS`` (1, 2, 3, 4, 12, 13)
  incluida en la política, o un ámbito con nombre permitido expresamente por la
  política. Las sociedades 8 (ROOM SERVICE) y 14 (PBS) se deniegan siempre.
- Credencial segregada por rol: un JWT propio por identidad
  (``NK_SUPABASE_ROLE_JWT_<IDENTIDAD>``), sin fallback a claves compartidas
  (``SUPABASE_KEY``, ``SUPABASE_ANON_KEY``, ``SUPABASE_SERVICE_ROLE_KEY``…), que
  no se leen. Antes de transportar se comprueban sus claims contra la política
  (rol derivado de la identidad, identidad, ámbitos, caducidad): nunca se fía
  del ámbito que pide el llamante. ``service_role``, ``anon`` y cualquier otro
  rol no derivado se rechazan. El JWT sale solo del resolver del runtime, nunca
  de argumentos del llamante, y esta comprobación local no lo autentica: es
  Supabase (PostgREST) quien verifica su firma antes de servir datos. La cabecera
  ``apikey`` solo admite la clave pública de la pasarela (publicable o ``anon``
  legada), que la identifica y no autoriza nada; una secreta o ``service_role``
  se rechaza. Este módulo no afirma qué permisos SQL, RLS o BYPASSRLS tiene el
  rol en la base.
- Lecturas: solo ``GET``, sin redirecciones, con el filtro de ámbito forzado y
  cada fila comprobada a la vuelta. Cambios de negocio: solo ``PENDING_E4``,
  un sobre con antes, después, reversión y firma humana individual requerida
  que nunca se transporta; si falta una pieza, se deniega.
- Falta de configuración → ``WAITING_FOR_EXTERNAL_CONFIG`` sin tocar la red.
- Ni el token ni valores de la petición o la respuesta van a logs, ``repr`` o
  excepciones: razones estáticas y nombres de la política.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Mapping

from nickname_common.fingerprint import fingerprint
from nickname_common.odoo_expediente import DENIED_COMPANY_IDS

OK = "OK"
WAITING_FOR_EXTERNAL_CONFIG = "WAITING_FOR_EXTERNAL_CONFIG"
PENDING_E4 = "PENDING_E4"

# Inventario E11 (23 identidades), normalizado sin espacios alrededor de "/".
COHORT_E11 = frozenset({
    "nickname-nightwatch",
    "nickname-onne-sales-cx-dept",
    "nickname-onne-sales-agent",
    "nickname-onne-ops",
    "nickname-dashboard",
    "nickname-facturas-agent/worker",
    "overflowing-heart/web",
    "nickname-odoo-agent/nickname-odoo-sync",
    "nickname-onne-bestsellers",
    "nickname-onne-sync",
    "nickname-nightwatch/nickname-review-fixer",
    "nickname-eval-harness",
    "nickname-finance-dept",
    "nickname-financing-dept",
    "nickname-people-dept",
    "nickname-bi-dept",
    "nickname-marketing-dept",
    "nickname-onne-ecommerce-dept",
    "nickname-nightwatch/agt-pr-done",
    "nickname-support-dept",
    "nickname-onne-ops/nickname-onne-logistics-dept",
    "loving-compassion/nickname-claude-brain",
    "nickname-contratos-agent/contratos",
})

BASE_COMPANY_IDS = frozenset({1, 2, 3, 4, 12, 13})

ENV_URL = "NK_SUPABASE_URL"
ENV_GATEWAY_KEY = "NK_SUPABASE_GATEWAY_KEY"
ENV_ROLE_JWT_PREFIX = "NK_SUPABASE_ROLE_JWT_"
PUBLISHABLE_KEY_PREFIX = "sb_publishable_"
HUMAN_INDIVIDUAL_SIGNATURE = "human_individual"

_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
# Ámbito con nombre: empieza por letra, así nunca se confunde con una sociedad numérica.
_NAMED_SCOPE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_URL = re.compile(r"^https://[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
_FILTER_OPS = frozenset({"eq", "neq", "gt", "gte", "lt", "lte"})


class SupabaseScopeError(ValueError):
    """Petición, credencial o respuesta fuera de la política: falla cerrado."""


class SupabaseTransportError(RuntimeError):
    """Fallo HTTP o de red. Un timeout no prueba que la lectura fallara en origen."""

    def __init__(self, reason: str, status: int | None = None):
        super().__init__(reason if status is None else f"{reason} (HTTP {status})")
        self.reason = reason
        self.status = status


def role_for(identity: str) -> str:
    """Rol Postgres esperado para una identidad: uno por identidad, nunca compartido."""
    return "nk_agent_" + identity.replace("/", "__").replace("-", "_")


def env_name_for(identity: str) -> str:
    return ENV_ROLE_JWT_PREFIX + identity.replace("/", "__").replace("-", "_").upper()


@dataclass(frozen=True)
class ReadSpec:
    table: str
    columns: tuple
    filters: Mapping[str, frozenset] = field(default_factory=dict)  # columna → operadores admitidos
    max_rows: int = 100
    scope_column: str = "company_id"


@dataclass(frozen=True)
class ChangeSpec:
    table: str
    columns: tuple
    scope_column: str = "company_id"


@dataclass(frozen=True)
class ServicePolicy:
    identity: str
    company_ids: frozenset = frozenset()
    named_scopes: frozenset = frozenset()
    reads: Mapping[str, ReadSpec] = field(default_factory=dict)
    changes: Mapping[str, ChangeSpec] = field(default_factory=dict)


@dataclass(frozen=True)
class RoleCredential:
    url: str
    gateway_key: str = field(repr=False)
    role_jwt: str = field(repr=False)


@dataclass(frozen=True)
class SupabaseOutcome:
    status: str
    reason: str = ""
    rows: tuple = ()
    pending: Mapping | None = None


def _check_columns(where: str, columns, scope_column: str) -> None:
    if not isinstance(columns, tuple) or not columns or len(set(columns)) != len(columns):
        raise SupabaseScopeError(f"{where}: columnas malformadas")
    for col in (*columns, scope_column):
        if not isinstance(col, str) or not _IDENT.match(col):
            raise SupabaseScopeError(f"{where}: identificador no admitido")


def _validate_policy(policy: ServicePolicy) -> None:
    if not isinstance(policy, ServicePolicy) or policy.identity not in COHORT_E11:
        raise SupabaseScopeError("identidad fuera de la cohorte E11")
    for cid in policy.company_ids:
        if type(cid) is not int or cid in DENIED_COMPANY_IDS or cid not in BASE_COMPANY_IDS:
            raise SupabaseScopeError("sociedad no admitida en la política")
    for scope in policy.named_scopes:
        if not isinstance(scope, str) or not _NAMED_SCOPE.match(scope):
            raise SupabaseScopeError("ámbito con nombre malformado")
    for name, spec in policy.reads.items():
        if not isinstance(spec, ReadSpec) or not _IDENT.match(spec.table):
            raise SupabaseScopeError("lectura malformada")
        _check_columns(name, spec.columns, spec.scope_column)
        if type(spec.max_rows) is not int or not 0 < spec.max_rows <= 1000:
            raise SupabaseScopeError(f"{name}: tope de filas no admitido")
        for col, ops in spec.filters.items():
            if col not in spec.columns or col == spec.scope_column:
                raise SupabaseScopeError(f"{name}: filtro fuera de las columnas o sobre el ámbito")
            if not ops or not set(ops) <= _FILTER_OPS:
                raise SupabaseScopeError(f"{name}: operador de filtro no admitido")
    for name, spec in policy.changes.items():
        if not isinstance(spec, ChangeSpec) or not _IDENT.match(spec.table):
            raise SupabaseScopeError("cambio malformado")
        _check_columns(name, spec.columns, spec.scope_column)
        if spec.scope_column in spec.columns:
            raise SupabaseScopeError(f"{name}: el ámbito no es una columna editable")


def _jwt_claims(token: str) -> dict | None:
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        raw = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        claims = json.loads(raw)
    except (binascii.Error, ValueError):
        return None
    return claims if isinstance(claims, dict) else None


def _is_public_gateway_key(key) -> bool:
    """Solo identifica la clave pública de la pasarela; no autoriza nada ni decide el rol.

    Admite la publicable (``sb_publishable_…``) o la ``anon`` legada (JWT con ``role=anon``).
    Una secreta (``sb_secret_…``), ``service_role`` o cualquier otra se rechaza."""
    if not isinstance(key, str):
        return False
    if key.startswith(PUBLISHABLE_KEY_PREFIX):
        return len(key) > len(PUBLISHABLE_KEY_PREFIX)
    claims = _jwt_claims(key)
    return claims is not None and claims.get("role") == "anon"


def env_credentials(environ: Mapping[str, str] | None = None) -> Callable[[str], RoleCredential | None]:
    """Resolver por nombre de variable. Solo lee las tres variables del contrato."""
    env = os.environ if environ is None else environ

    def resolve(identity: str) -> RoleCredential | None:
        url, gateway, jwt = env.get(ENV_URL), env.get(ENV_GATEWAY_KEY), env.get(env_name_for(identity))
        if not url or not gateway or not jwt:
            return None
        return RoleCredential(url=url, gateway_key=gateway, role_jwt=jwt)

    return resolve


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # una redirección llevaría el token a otro destino


def _urllib_get(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(urllib.request.Request(url, headers=dict(headers), method="GET"), timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except TimeoutError:
        raise SupabaseTransportError("timeout") from None
    except (urllib.error.URLError, OSError):
        raise SupabaseTransportError("red") from None


class SupabaseAgentClient:
    """Cliente de una identidad de la cohorte, atado a su política cerrada."""

    def __init__(self, policy: ServicePolicy, *, credentials: Callable[[str], RoleCredential | None],
                 http_get: Callable[[str, Mapping[str, str], float], tuple[int, bytes]] | None = None,
                 timeout: float = 20, clock: Callable[[], float] = time.time):
        _validate_policy(policy)
        self._policy = policy
        self._role = role_for(policy.identity)
        self._credentials = credentials
        self._http_get = http_get or _urllib_get
        self._timeout = timeout
        self._clock = clock

    def __repr__(self) -> str:
        return f"SupabaseAgentClient({self._policy.identity!r})"

    def _check_scope(self, scope) -> None:
        if type(scope) is int:
            if scope in DENIED_COMPANY_IDS or scope not in self._policy.company_ids:
                raise SupabaseScopeError("sociedad fuera de la política")
        elif not isinstance(scope, str) or scope not in self._policy.named_scopes:
            raise SupabaseScopeError("ámbito fuera de la política")

    def _authenticate(self, scope) -> RoleCredential | str:
        """Credencial válida para el ámbito, o el motivo de WAITING_FOR_EXTERNAL_CONFIG."""
        cred = self._credentials(self._policy.identity)
        if cred is None:
            return "configuración ausente"
        if not isinstance(cred, RoleCredential) or not _URL.match(cred.url or ""):
            return "URL de Supabase no admitida"
        if not _is_public_gateway_key(cred.gateway_key):
            raise SupabaseScopeError("la clave de pasarela no es una clave pública identificable")
        claims = _jwt_claims(cred.role_jwt or "")
        if claims is None:
            return "credencial ilegible"
        exp = claims.get("exp")
        if type(exp) is not int or exp <= self._clock():
            return "credencial caducada o sin caducidad"
        if claims.get("role") != self._role:
            raise SupabaseScopeError("la credencial no es del rol de esta identidad")
        if claims.get("nk_identity") != self._policy.identity:
            raise SupabaseScopeError("la credencial no es de esta identidad")
        scopes = claims.get("nk_scopes")
        if not isinstance(scopes, list) or not any(type(s) is type(scope) and s == scope for s in scopes):
            raise SupabaseScopeError("la credencial no cubre el ámbito")
        return cred

    def read(self, operation: str, scope, filters: Mapping[str, tuple] | None = None) -> SupabaseOutcome:
        spec = self._policy.reads.get(operation)
        if spec is None:
            raise SupabaseScopeError("operación de lectura fuera de la política")
        self._check_scope(scope)
        params = [("select", ",".join(spec.columns)), (spec.scope_column, f"eq.{scope}")]
        for col, cond in (filters or {}).items():
            if col not in spec.filters or not isinstance(cond, tuple) or len(cond) != 2:
                raise SupabaseScopeError(f"{operation}: filtro no admitido")
            op, value = cond
            if op not in spec.filters[col] or not (type(value) is int or isinstance(value, str)):
                raise SupabaseScopeError(f"{operation}.{col}: operador o valor no admitido")
            params.append((col, f"{op}.{value}"))
        params.append(("limit", str(spec.max_rows)))

        cred = self._authenticate(scope)
        if isinstance(cred, str):
            return SupabaseOutcome(WAITING_FOR_EXTERNAL_CONFIG, reason=cred)
        url = f"{cred.url}/rest/v1/{spec.table}?{urllib.parse.urlencode(params)}"
        headers = {"apikey": cred.gateway_key, "Authorization": f"Bearer {cred.role_jwt}",
                   "Accept": "application/json"}
        status, body = self._http_get(url, headers, self._timeout)
        if status != 200:
            raise SupabaseTransportError("respuesta no satisfactoria", status)
        try:
            rows = json.loads(body)
        except ValueError:
            raise SupabaseScopeError(f"{operation}: respuesta ilegible") from None
        if not isinstance(rows, list) or len(rows) > spec.max_rows:
            raise SupabaseScopeError(f"{operation}: respuesta fuera del contrato")
        out = []
        for row in rows:
            if not isinstance(row, dict) or type(row.get(spec.scope_column)) is not type(scope) \
                    or row.get(spec.scope_column) != scope:
                raise SupabaseScopeError(f"{operation}: fila fuera del ámbito")
            if not set(spec.columns) <= row.keys():
                raise SupabaseScopeError(f"{operation}: fila sin las columnas pedidas")
            out.append({col: row[col] for col in spec.columns})
        return SupabaseOutcome(OK, rows=tuple(out))

    def propose_change(self, operation: str, scope, *, before: Mapping, after: Mapping,
                       signer: str) -> SupabaseOutcome:
        """Cambio de negocio: sobre ``PENDING_E4`` completo o denegado. Nunca se transporta ni se ejecuta.

        Exige el estado anterior y el posterior de las mismas columnas y la persona que debe
        firmarlo; el paso de reversión (volver a ``before``) y el requisito de firma humana
        individual, ligado a la huella del contenido, se completan aquí. Sin firma no hay E4."""
        spec = self._policy.changes.get(operation)
        if spec is None:
            raise SupabaseScopeError("operación de cambio fuera de la política")
        self._check_scope(scope)
        for part in (before, after):
            if not isinstance(part, Mapping) or not part or not set(part) <= set(spec.columns):
                raise SupabaseScopeError(f"{operation}: antes o después ausente o con columnas no admitidas")
        if set(before) != set(after) or dict(before) == dict(after):
            raise SupabaseScopeError(f"{operation}: antes y después no describen un cambio")
        if not isinstance(signer, str) or not signer.strip() or signer in COHORT_E11 \
                or signer.startswith("nk_agent_"):
            raise SupabaseScopeError(f"{operation}: falta la persona firmante individual")
        content = {"identity": self._policy.identity, "operation": operation, "table": spec.table,
                   "scope_column": spec.scope_column, "scope": scope,
                   "before": dict(before), "after": dict(after),
                   "rollback": {"operation": operation, "scope": scope, "values": dict(before)},
                   "signer": signer}
        content_fp = fingerprint(content)
        pending = content | {
            "fingerprint": content_fp,
            "signature": {"required": HUMAN_INDIVIDUAL_SIGNATURE, "signer": signer,
                          "content_fingerprint": content_fp, "status": "UNSIGNED"},
            "executed": False,
        }
        return SupabaseOutcome(PENDING_E4, reason="cambio de negocio pendiente de firma y E4", pending=pending)
