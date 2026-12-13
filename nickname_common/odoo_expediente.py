"""
Lecturas de expedientes de servicios centrales en Odoo 18, aisladas por compañía.

Adaptador OPT-IN sobre ``OdooService``: no cambia su API, su semántica ni sus
variables (``ODOO_COMPANY_ID`` y ``self.company_id`` siguen igual para los
callers legacy). Cada RPC pasa por ``OdooService.execute`` (circuit breaker,
lock, XML-RPC) y además:

- Parte del ``company_id`` del expediente, explícito en cada llamada: entero
  real positivo y miembro de la lista permitida que fija el runtime. No hay
  compañía por defecto, y ROOM SERVICE (company 8) y PBS (company 14) se
  deniegan siempre, aunque figuren en la lista permitida.
- Fuerza el dominio ``['&', ['company_id', '=', cid], <dominio del llamante>]``
  y el context ``{'allowed_company_ids': [cid]}``, nuevos en cada llamada. El
  dominio del llamante se valida como UNA expresión completa, así que ni un OR
  ni un operador colgante pueden relajar la restricción de compañía.
- Solo ``search_read``. La lectura por IDs es un ``search_read`` con dominio
  de IDs y compañía. El llamante no elige método, context ni sudo.
- Modelos, campos y relaciones salen de un catálogo fijado por el runtime
  (configuración de confianza), nunca del payload del caso.
- Cada registro devuelto lleva solo ``id`` y los campos autorizados pedidos (se
  descartan columnas añadidas por el servidor), sin IDs
  duplicados, y ``company_id`` igual al del expediente. Cada Many2one / x2many
  del catálogo se comprueba contra su modelo destino con el mismo dominio y
  context. Una referencia cruzada, omitida, ajena o no verificable falla
  cerrado con ``ExpedienteScopeError``.

Los errores llevan razones estáticas y nombres de modelo/campo del catálogo;
nunca valores de dominio, de respuesta, IDs ni la entrada del llamante. Los
fallos de Odoo o de red salen por ``OdooService.execute_read_safe`` (mismo lock
y breaker, sin texto del servidor en logs, ``_last_error`` ni excepciones).

Fuera de esta versión, sin atestación: modelos sin ``company_id``, registros
compartidos (``company_id=False``) y relaciones a modelos globales. Se
rechazan; nunca se tratan como compartidos.

Identidades: solo se acepta la identidad ``monitor`` de la celda ``joquetey_shared``,
de solo lectura. La preparación de borradores usa una identidad Odoo distinta
(canal de borradores existente y E4) que no pasa por aquí. El runtime inyecta
el ``OdooService`` ya construido con la credencial del monitor; este módulo no
lee credenciales del entorno ni provisiona o rota nada.

Uso:
    from nickname_common.odoo_expediente import (
        ExpedienteCatalog, ExpedienteReader, ModelSpec, OdooReadIdentity,
        JOQUETEY_SHARED, ROLE_MONITOR,
    )
    catalog = ExpedienteCatalog({
        "account.move": ModelSpec(("name", "line_ids"), x2many={"line_ids": "account.move.line"}),
        "account.move.line": ModelSpec(("name", "move_id"), many2one={"move_id": "account.move"}),
    })
    reader = ExpedienteReader(
        odoo_monitor,  # OdooService inyectado por el runtime
        identity=OdooReadIdentity(JOQUETEY_SHARED, ROLE_MONITOR),
        catalog=catalog,
        allowed_company_ids=[2, 12],
    )
    facturas = reader.search_read(12, "account.move", [["name", "ilike", "F/2026"]])
"""

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Dict, Iterable, List, Mapping, Optional

from nickname_common.odoo_client import OdooService

JOQUETEY_SHARED = "joquetey_shared"  # slug canónico de la celda compartida
ROLE_MONITOR = "monitor"

# Celdas con aislamiento propio: nunca usan este adaptador compartido.
DENIED_CELLS = frozenset({"pbs", "room_service"})
# Sus compañías, denegadas siempre: ROOM SERVICE PIZZERIAS SL. = 8
# (.ag/odoo_reference.md §2) y PBS = 14 (organization_map.yaml, Apps Config @36576999).
DENIED_COMPANY_IDS = frozenset({8, 14})

# Modelos sin company_id: fuera de esta versión sin atestación.
_GLOBAL_MODELS = frozenset({
    "res.company", "res.currency", "res.country", "res.country.state",
    "res.lang", "res.groups", "uom.uom",
})

# Comparaciones sobre el propio registro. Fuera any / not any / child_of /
# parent_of, que recorren otros registros.
_LEAF_OPERATORS = frozenset({
    "=", "!=", ">", ">=", "<", "<=", "=?", "like", "not like", "ilike",
    "not ilike", "=like", "=ilike", "in", "not in",
})


class ExpedienteScopeError(ValueError):
    """Petición o respuesta fuera del perímetro del expediente: falla cerrado."""


@dataclass(frozen=True)
class OdooReadIdentity:
    cell: str
    role: str


@dataclass(frozen=True)
class ModelSpec:
    fields: tuple
    many2one: Mapping[str, str] = field(default_factory=dict)
    x2many: Mapping[str, str] = field(default_factory=dict)


def _is_id(value) -> bool:
    return type(value) is int and value > 0


def _check_ids(ids, what: str, allow_empty: bool = False) -> set:
    """``what`` es un nombre del catálogo: los IDs no se citan en el error."""
    if isinstance(ids, (str, bytes)) or not isinstance(ids, (list, tuple)):
        raise ExpedienteScopeError(f"{what}: se esperaba una lista de IDs")
    if not ids and not allow_empty:
        raise ExpedienteScopeError(f"{what}: lista de IDs vacía")
    if not all(_is_id(i) for i in ids):
        raise ExpedienteScopeError(f"{what}: IDs malformados")
    return set(ids)


def _m2o_id(value) -> Optional[int]:
    """Id de un Many2one tal como lo devuelve search_read (``[id, nombre]``)."""
    if isinstance(value, (list, tuple)) and len(value) == 2 and _is_id(value[0]):
        return value[0]
    return None


class ExpedienteCatalog:
    """Modelos, campos y relaciones legibles. Lo construye el runtime."""

    def __init__(self, models: Mapping[str, ModelSpec]):
        if not models:
            raise ExpedienteScopeError("catálogo vacío")
        specs = {}
        for name, spec in models.items():
            if not isinstance(name, str) or not name or name.startswith("ir.") or name in _GLOBAL_MODELS:
                raise ExpedienteScopeError("modelo global, sin company_id o malformado: fuera de esta versión")
            fields = tuple(spec.fields)
            if not all(isinstance(f, str) and f and "." not in f for f in fields):
                raise ExpedienteScopeError(f"{name}: campos malformados")
            relations = {**spec.many2one, **spec.x2many}
            if len(relations) != len(spec.many2one) + len(spec.x2many) or "company_id" in relations:
                raise ExpedienteScopeError(f"{name}: relaciones duplicadas o sobre company_id")
            for rel, target in relations.items():
                if rel not in fields:
                    raise ExpedienteScopeError(f"{name}: relación no declarada en fields")
                if target not in models:
                    raise ExpedienteScopeError(f"{name}.{rel}: modelo destino sin atestar en el catálogo")
            specs[name] = ModelSpec(fields, MappingProxyType(dict(spec.many2one)), MappingProxyType(dict(spec.x2many)))
        self._models = MappingProxyType(specs)

    def spec(self, model: str) -> ModelSpec:
        if not isinstance(model, str) or model not in self._models:
            raise ExpedienteScopeError("modelo fuera del catálogo")
        return self._models[model]


def _single_expression(domain, spec: ModelSpec) -> list:
    """Valida el dominio del llamante y lo devuelve como UNA expresión prefija."""
    if isinstance(domain, (str, bytes)) or not isinstance(domain, (list, tuple)):
        raise ExpedienteScopeError("dominio malformado")
    allowed = set(spec.fields) | {"id", "company_id"}
    out, roots, owed = [], 0, 0
    for term in domain:
        if owed == 0:
            roots += 1
            owed = 1
        if isinstance(term, str):
            if term not in ("&", "|", "!"):
                raise ExpedienteScopeError("operador de dominio no admitido")
            owed += term != "!"
            out.append(term)
            continue
        if not isinstance(term, (list, tuple)) or len(term) != 3:
            raise ExpedienteScopeError("hoja de dominio malformada")
        fname, op, value = term
        if not isinstance(fname, str) or not isinstance(op, str) or fname not in allowed or op not in _LEAF_OPERATORS:
            raise ExpedienteScopeError("hoja de dominio fuera del catálogo")
        out.append([fname, op, value])
        owed -= 1
    if owed:
        raise ExpedienteScopeError("dominio incompleto (operador sin operandos)")
    return ["&"] * (roots - 1) + out


class ExpedienteReader:
    """Lecturas de solo lectura, acotadas a la compañía del expediente."""

    def __init__(self, service: OdooService, *, identity: OdooReadIdentity,
                 catalog: ExpedienteCatalog, allowed_company_ids: Iterable[int]):
        if not isinstance(service, OdooService):
            raise ExpedienteScopeError("se requiere un OdooService inyectado por el runtime")
        if not isinstance(catalog, ExpedienteCatalog):
            raise ExpedienteScopeError("se requiere un ExpedienteCatalog")
        if not isinstance(identity, OdooReadIdentity):
            raise ExpedienteScopeError("se requiere una OdooReadIdentity")
        if identity.cell in DENIED_CELLS:
            raise ExpedienteScopeError("celda denegada: no usa este adaptador compartido")
        if identity.cell != JOQUETEY_SHARED or identity.role != ROLE_MONITOR:
            raise ExpedienteScopeError(
                "identidad no admitida: solo el monitor (lectura) de la celda joquetey_shared; "
                "los borradores usan su propia identidad"
            )
        allowed = list(allowed_company_ids)
        if not allowed or not all(_is_id(c) for c in allowed):
            raise ExpedienteScopeError("allowed_company_ids vacío o malformado")
        if DENIED_COMPANY_IDS & set(allowed):
            raise ExpedienteScopeError("allowed_company_ids incluye compañías denegadas en este adaptador")
        self._service = service
        self._catalog = catalog
        self._allowed = frozenset(allowed)

    def search_read(self, company_id: int, model: str, domain=(), fields=None,
                    limit: Optional[int] = None) -> List[Dict]:
        cid = self._company(company_id)
        spec = self._catalog.spec(model)
        caller = _single_expression(domain, spec)
        if limit is not None and not _is_id(limit):
            raise ExpedienteScopeError("limit malformado")
        names = self._fields(spec, fields)
        records = self._rpc(cid, model, caller, names, limit)
        self._check_relations(cid, model, spec, names, records)
        return records

    def read(self, company_id: int, model: str, ids, fields=None) -> List[Dict]:
        """Lectura por IDs como search_read con dominio de IDs y compañía."""
        cid = self._company(company_id)
        spec = self._catalog.spec(model)
        wanted = _check_ids(ids, model)
        names = self._fields(spec, fields)
        records = self._rpc(cid, model, [["id", "in", sorted(wanted)]], names)
        if {r["id"] for r in records} != wanted:
            raise ExpedienteScopeError(f"{model}: IDs ajenos, fuera del expediente o inexistentes")
        self._check_relations(cid, model, spec, names, records)
        return records

    def _company(self, company_id) -> int:
        if not _is_id(company_id):
            raise ExpedienteScopeError("company_id de expediente malformado")
        # La denegación no depende de la lista permitida.
        if company_id in DENIED_COMPANY_IDS or company_id not in self._allowed:
            raise ExpedienteScopeError("company_id de expediente no permitido en este adaptador")
        return company_id

    @staticmethod
    def _fields(spec: ModelSpec, fields) -> list:
        if fields is None:
            names = list(spec.fields)
        else:
            if isinstance(fields, (str, bytes)) or not isinstance(fields, (list, tuple)):
                raise ExpedienteScopeError("fields malformado")
            if any(f not in spec.fields and f != "company_id" for f in fields):
                raise ExpedienteScopeError("campos fuera del catálogo")
            names = list(fields)
        # Siempre se pide company_id: con fields=[] Odoo devolvería todos.
        if "company_id" not in names:
            names.append("company_id")
        return names

    def _rpc(self, cid: int, model: str, caller: list, fields: list,
             limit: Optional[int] = None, include_archived: bool = False) -> List[Dict]:
        domain = [["company_id", "=", cid]]
        if caller:
            domain = ["&", domain[0], *caller]
        context = {"allowed_company_ids": [cid]}
        if include_archived:
            # Solo la comprobación interna de relaciones: un registro archivado de la
            # misma sociedad existe y es suyo; el dominio de compañía no se amplía.
            context["active_test"] = False
        kwargs = {"fields": fields, "context": context}
        if limit is not None:
            kwargs["limit"] = limit
        # Ruta segura: ningún texto del servidor o de la red llega a logs ni excepciones.
        records = self._service.execute_read_safe(model, [domain], kwargs)
        if not isinstance(records, list):
            raise ExpedienteScopeError(f"{model}: respuesta no verificable")
        seen = set()
        for i, rec in enumerate(records):
            if not isinstance(rec, dict) or not _is_id(rec.get("id")):
                raise ExpedienteScopeError(f"{model}: registro sin id verificable")
            # Solo id y los campos autorizados pedidos: el servidor puede añadir columnas.
            rec = records[i] = {k: v for k, v in rec.items() if k == "id" or k in fields}
            if rec["id"] in seen:
                raise ExpedienteScopeError(f"{model}: IDs duplicados en la respuesta")
            seen.add(rec["id"])
            for fname in fields:
                if fname not in rec:
                    raise ExpedienteScopeError(f"{model}.{fname}: campo pedido y omitido en la respuesta")
            if _m2o_id(rec["company_id"]) != cid:
                raise ExpedienteScopeError(f"{model}: company_id devuelto distinto del expediente")
        return records

    def _check_relations(self, cid: int, model: str, spec: ModelSpec, fields: list,
                         records: List[Dict]) -> None:
        pending: Dict[str, set] = {}
        for rec in records:
            for fname in fields:
                target = spec.many2one.get(fname) or spec.x2many.get(fname)
                if target is None:
                    continue
                value = rec[fname]  # presencia garantizada por _rpc
                if fname in spec.x2many:
                    ids = _check_ids(value, f"{model}.{fname}", allow_empty=True)
                elif value is False:
                    continue
                elif _m2o_id(value) is None:
                    raise ExpedienteScopeError(f"{model}.{fname}: Many2one no verificable")
                else:
                    ids = {_m2o_id(value)}
                pending.setdefault(target, set()).update(ids)
        for target, ids in pending.items():
            if not ids:
                continue
            found = self._rpc(cid, target, [["id", "in", sorted(ids)]], ["company_id"],
                              include_archived=True)
            if {r["id"] for r in found} != ids:
                raise ExpedienteScopeError(
                    f"{model}: relación hacia {target} ajena, fuera del expediente o no verificable"
                )
