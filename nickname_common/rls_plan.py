"""
Plan versionado de RLS por sociedad para tablas operativas con ``company_id`` (V3 §E, punto 10).

OPT-IN y solo stdlib. Este módulo NO conecta a ninguna base ni aplica nada: genera el SQL de
subida y de bajada de cada migración a partir de una lista EXPLÍCITA de contratos
(``CONTRACTS_V1``). El consumidor lo copia a su migración versionada (Alembic) y la aplica como
paso de despliegue revisado, nunca al arrancar. Contrato y exclusiones: ``docs/rls-company-plan.md``.

Por tabla:
- ``ENABLE`` y ``FORCE ROW LEVEL SECURITY`` (FORCE somete también al propietario).
- Un rol segregado por sociedad (``company_role(consumidor, sociedad)``): cada rol acredita UNA
  sola sociedad en todo el plan, así que variar ``nk.company_id`` nunca da acceso a otra. Por rol,
  una política PERMISSIVE y otra RESTRICTIVE ``FOR ALL TO <rol>`` con el mismo predicado en
  ``USING`` y ``WITH CHECK``: la fila es de la sociedad del rol, fijada por el propietario en la
  propia política, Y coincide con ``nk.company_id`` de la sesión (comprobación de coherencia; sin
  parámetro no se ve nada). La RESTRICTIVE impide que otra política permisiva lo amplíe.
- Antes de tocar nada, un bloque de guarda falla cerrado si la tabla o la columna (entera, NOT
  NULL) no existen, si el estado RLS previo no es el declarado, o si un rol no existe, es
  superusuario, tiene BYPASSRLS, pertenece a un rol que los tenga o pertenece al propietario
  (que podría desactivar la RLS).
- No hay ``GRANT``, ``REVOKE`` ni ``CREATE``/``ALTER ROLE``: crear roles y conceder privilegios
  queda fuera del plan. Sin rol que cumpla, la guarda aborta la migración.
- La bajada borra las políticas del plan y restaura exactamente el estado RLS previo declarado.

Sociedades: solo enteros de ``BASE_COMPANY_IDS`` (1, 2, 3, 4, 12, 13); 8 y 14 nunca.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from nickname_common.fingerprint import fingerprint
from nickname_common.odoo_expediente import DENIED_COMPANY_IDS
from nickname_common.supabase_agent_rest import BASE_COMPANY_IDS, role_for

SESSION_COMPANY_SETTING = "nk.company_id"
PLAN_VERSION = "nk_rls_company_v1"

_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
# Esquemas de sistema, de Supabase o compartidos: nunca entran en este plan.
_DENIED_SCHEMAS = frozenset({"pg_catalog", "information_schema", "pg_toast", "auth", "storage",
                             "realtime", "extensions", "graphql", "vault", "net", "supabase_functions"})
_DENIED_ROLES = frozenset({"postgres", "service_role", "supabase_admin", "authenticator", "anon",
                           "authenticated", "pg_database_owner", "public"})


class RlsContractError(ValueError):
    """Contrato ausente o incompleto: no se genera ninguna migración."""


@dataclass(frozen=True)
class RoleScope:
    role: str
    company_id: int


def company_role(consumer: str, company_id: int) -> str:
    """Nombre de contrato del rol de un consumidor para UNA sociedad. No afirma que exista."""
    return f"{role_for(consumer)}__c{company_id}"


@dataclass(frozen=True)
class TableContract:
    consumer: str
    schema: str
    table: str
    roles: tuple
    source: str  # migración del consumidor que define la tabla
    company_column: str = "company_id"
    prior_rls_enabled: bool = False
    prior_rls_forced: bool = False


def _roles(consumer: str, company_ids: tuple) -> tuple:
    return tuple(RoleScope(company_role(consumer, c), c) for c in company_ids)


_ONNE_SALES = "nickname-onne-sales-agent"

# Lista explícita. Solo tablas operativas leídas en los esquemas locales de los agentes (git show),
# con `company_id` entero NOT NULL y sociedades declaradas por el propio agente. Las excluidas y su
# motivo están en docs/rls-company-plan.md; añadir una exige su contrato completo.
CONTRACTS_V1: tuple = (
    TableContract(
        consumer="nickname-finance-dept",
        schema="public",
        table="aprobacion",
        # finanzas/vendor/odoo_mastery/cfo/config.py COMPANIES, sin la 8.
        roles=_roles("nickname-finance-dept", (1, 2, 3, 4, 12, 13)),
        source="nickname-finance-dept alembic/versions/0004_aprobaciones.py",
    ),
    *(TableContract(
        consumer=_ONNE_SALES,
        schema="public",
        table=table,
        roles=_roles(_ONNE_SALES, (1,)),  # CHECK (company_id = 1) de su migración: ONNE EFFICIENCY
        source=f"{_ONNE_SALES} @031917f migrations/{migration}.sql",
    ) for table, migration in (
        ("collab_payment_link_command", "104_collab_payment_link_effect"),
        ("collab_supplier_invoice_command", "105_collab_supplier_invoice_effect"),
        ("collab_campaign_command", "108_collab_campaign_effect"),
        ("collab_master_data_handoff_command", "109_collab_master_data_handoff"),
    )),
)


def _ident(value: object, what: str) -> str:
    if not isinstance(value, str) or not _IDENT.match(value):
        raise RlsContractError(f"{what}: identificador ausente o no admitido")
    return value


def _validate(contract: TableContract) -> None:
    if not isinstance(contract, TableContract) or not isinstance(contract.consumer, str) \
            or not contract.consumer or not isinstance(contract.source, str) or not contract.source:
        raise RlsContractError("contrato ausente o sin consumidor y origen")
    if _ident(contract.schema, "esquema") in _DENIED_SCHEMAS:
        raise RlsContractError("esquema de sistema o compartido")
    _ident(contract.table, "tabla")
    _ident(contract.company_column, "columna de sociedad")
    if type(contract.prior_rls_enabled) is not bool or type(contract.prior_rls_forced) is not bool \
            or (contract.prior_rls_forced and not contract.prior_rls_enabled):
        raise RlsContractError("estado RLS previo no declarado")
    if not isinstance(contract.roles, tuple) or not contract.roles:
        raise RlsContractError("sin rol segregado")
    roles = [s.role if isinstance(s, RoleScope) else None for s in contract.roles]
    if len(set(roles)) != len(roles):
        raise RlsContractError("rol repetido")
    for scope in contract.roles:
        if not isinstance(scope, RoleScope) or _ident(scope.role, "rol") in _DENIED_ROLES \
                or scope.role.startswith("pg_"):
            raise RlsContractError("rol reservado o malformado")
        cid = scope.company_id
        if type(cid) is not int or cid in DENIED_COMPANY_IDS or cid not in BASE_COMPANY_IDS:
            raise RlsContractError("sociedad no acreditable")


def _q(ident: str) -> str:
    return f'"{ident}"'


def _lit(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _policy(kind: str, role: str) -> str:
    return f"nk_rls_{kind}_{fingerprint(role)[:16]}"


def _predicate(column: str, company_id: int) -> str:
    return (f"({_q(column)} = {company_id} AND {_q(column)} = "
            f"nullif(current_setting({_lit(SESSION_COMPANY_SETTING)}, true), '')::integer)")


def upgrade_sql(contract: TableContract) -> str:
    _validate(contract)
    s, t, col = contract.schema, contract.table, contract.company_column
    rel = f"{_q(s)}.{_q(t)}"
    where_rel = f"n.nspname = {_lit(s)} AND c.relname = {_lit(t)} AND c.relkind IN ('r', 'p')"
    guards = [f"""  PERFORM 1 FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
   WHERE {where_rel} AND a.attname = {_lit(col)} AND NOT a.attisdropped AND a.attnotnull
     AND a.atttypid IN ('int2'::regtype, 'int4'::regtype, 'int8'::regtype);
  IF NOT FOUND THEN RAISE EXCEPTION 'nk_rls: tabla o columna de sociedad fuera de contrato'; END IF;
  PERFORM 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
   WHERE {where_rel} AND c.relrowsecurity = {str(contract.prior_rls_enabled).lower()}
     AND c.relforcerowsecurity = {str(contract.prior_rls_forced).lower()};
  IF NOT FOUND THEN RAISE EXCEPTION 'nk_rls: estado RLS previo distinto del declarado'; END IF;"""]
    for scope in contract.roles:
        r = _lit(scope.role)
        guards.append(f"""  PERFORM 1 FROM pg_roles WHERE rolname = {r} AND NOT rolsuper AND NOT rolbypassrls;
  IF NOT FOUND THEN RAISE EXCEPTION 'nk_rls: rol segregado ausente, superusuario o con BYPASSRLS'; END IF;
  PERFORM 1 FROM pg_roles x WHERE (x.rolsuper OR x.rolbypassrls) AND pg_has_role({r}, x.oid, 'MEMBER');
  IF FOUND THEN RAISE EXCEPTION 'nk_rls: rol segregado miembro de un rol que elude RLS'; END IF;
  PERFORM 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
   WHERE {where_rel} AND pg_has_role({r}, c.relowner, 'MEMBER');
  IF FOUND THEN RAISE EXCEPTION 'nk_rls: rol segregado miembro del propietario'; END IF;""")
    lines = [f"-- {PLAN_VERSION} · {contract.consumer} · {s}.{t} · origen: {contract.source}",
             "DO $nk_rls$\nBEGIN\n" + "\n".join(guards) + "\nEND\n$nk_rls$;",
             f"ALTER TABLE {rel} ENABLE ROW LEVEL SECURITY;",
             f"ALTER TABLE {rel} FORCE ROW LEVEL SECURITY;"]
    for scope in contract.roles:
        pred = _predicate(col, scope.company_id)
        for kind, mode in (("p", "PERMISSIVE"), ("r", "RESTRICTIVE")):
            lines.append(f"CREATE POLICY {_policy(kind, scope.role)} ON {rel} AS {mode} FOR ALL "
                         f"TO {_q(scope.role)} USING {pred} WITH CHECK {pred};")
    return "\n".join(lines) + "\n"


def downgrade_sql(contract: TableContract) -> str:
    _validate(contract)
    rel = f"{_q(contract.schema)}.{_q(contract.table)}"
    lines = [f"-- {PLAN_VERSION} (bajada) · {contract.consumer} · {contract.schema}.{contract.table}"]
    for scope in contract.roles:
        lines += [f"DROP POLICY {_policy(kind, scope.role)} ON {rel};" for kind in ("r", "p")]
    if not contract.prior_rls_forced:
        lines.append(f"ALTER TABLE {rel} NO FORCE ROW LEVEL SECURITY;")
    if not contract.prior_rls_enabled:
        lines.append(f"ALTER TABLE {rel} DISABLE ROW LEVEL SECURITY;")
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class MigrationStep:
    version: str
    consumer: str
    upgrade: str
    downgrade: str
    digest: str


def plan(contracts: tuple = CONTRACTS_V1) -> tuple:
    """Pasos versionados del plan, uno por tabla. Lista vacía o contrato incompleto → error."""
    if not isinstance(contracts, tuple) or not contracts:
        raise RlsContractError("sin contratos: no hay plan")
    steps, seen, role_company = [], set(), {}
    for c in contracts:
        for scope in getattr(c, "roles", ()) or ():
            if isinstance(scope, RoleScope) and role_company.setdefault(scope.role, scope.company_id) \
                    != scope.company_id:
                raise RlsContractError("un rol acredita una sola sociedad en todo el plan")
        up, down = upgrade_sql(c), downgrade_sql(c)
        key = (c.consumer, c.schema, c.table)
        if key in seen:
            raise RlsContractError("tabla repetida en el plan")
        seen.add(key)
        steps.append(MigrationStep(f"{PLAN_VERSION}__{c.schema}__{c.table}", c.consumer, up, down,
                                   fingerprint({"upgrade": up, "downgrade": down})))
    return tuple(steps)
