"""Tests para nickname_common.odoo_expediente — aislamiento por compañía, sin red.

El doble sustituye solo el proxy XML-RPC (`execute_kw`), así que cada lectura
pasa por el `OdooService.execute` real (lock + circuit breaker). Evalúa el
dominio prefijo sobre registros en memoria para probar la semántica, no solo
la forma del dominio enviado.
"""

import copy
import logging
import threading
import xmlrpc.client
from concurrent.futures import ThreadPoolExecutor

import pytest

from nickname_common import odoo_client
from nickname_common.odoo_client import OdooSafeReadError, OdooService
from nickname_common.odoo_expediente import (
    ROLE_MONITOR,
    JOQUETEY_SHARED,
    ExpedienteCatalog,
    ExpedienteReader,
    ExpedienteScopeError,
    ModelSpec,
    OdooReadIdentity,
)

M2O = {"company_id", "move_id", "partner_id"}

RECORDS = {
    "account.move": [
        {"id": 1, "company_id": 2, "name": "F1", "line_ids": [11], "partner_id": None},
        {"id": 2, "company_id": 12, "name": "F2", "line_ids": [12], "partner_id": None},
        {"id": 3, "company_id": 2, "name": "F3", "line_ids": [13], "partner_id": None},   # línea de co12
        {"id": 4, "company_id": 2, "name": "F4", "line_ids": [], "partner_id": 50},       # partner compartido
        {"id": 5, "company_id": 2, "name": "F5", "line_ids": [14], "partner_id": None},   # línea archivada co2
        {"id": 6, "company_id": 2, "name": "F6", "line_ids": [15], "partner_id": None},   # línea archivada co12
    ],
    "account.move.line": [
        {"id": 11, "company_id": 2, "name": "L1", "move_id": 1},
        {"id": 12, "company_id": 12, "name": "L2", "move_id": 2},
        {"id": 13, "company_id": 12, "name": "L3", "move_id": 3},
        {"id": 14, "company_id": 2, "name": "L4", "move_id": 5, "active": False},
        {"id": 15, "company_id": 12, "name": "L5", "move_id": 6, "active": False},
    ],
    "res.partner": [
        {"id": 50, "company_id": None, "name": "Compartido"},
    ],
}

CATALOG = ExpedienteCatalog({
    "account.move": ModelSpec(
        ("name", "line_ids", "partner_id"),
        many2one={"partner_id": "res.partner"},
        x2many={"line_ids": "account.move.line"},
    ),
    "account.move.line": ModelSpec(("name", "move_id"), many2one={"move_id": "account.move"}),
    "res.partner": ModelSpec(("name",)),
})


def _match(domain, rec, leak_company):
    def ev(i):
        term = domain[i]
        if term in ("&", "|"):
            a, i = ev(i + 1)
            b, i = ev(i)
            return (a and b) if term == "&" else (a or b), i
        if term == "!":
            a, i = ev(i + 1)
            return not a, i
        fname, op, value = term
        if leak_company and fname == "company_id":
            return True, i + 1
        x = rec.get(fname)
        if op == "in":
            return x in value, i + 1
        return (x == value) if op == "=" else (x != value), i + 1

    ok, i = True, 0
    while i < len(domain):
        r, i = ev(i)
        ok = ok and r
    return ok


class FakeOdoo:
    """`execute_kw` en memoria.

    `leak_company` simula un servidor que ignora la compañía; `tamper(model, out)`
    altera la respuesta ya formada (campos omitidos, duplicados, IDs ajenos).
    """

    def __init__(self, leak_company=False, tamper=None, raises=None):
        self.leak_company = leak_company
        self.tamper = tamper
        self.raises = raises
        self.calls = []
        self._lock = threading.Lock()

    def execute_kw(self, db, uid, key, model, method, args, kwargs):
        with self._lock:
            self.calls.append((model, method, copy.deepcopy(args), copy.deepcopy(kwargs)))
        assert method == "search_read"
        if self.raises:
            raise self.raises
        # Como Odoo: sin active_test=False se omiten los registros archivados.
        archived_ok = kwargs.get("context", {}).get("active_test") is False
        rows = [r for r in RECORDS[model]
                if _match(args[0], r, self.leak_company) and (archived_ok or r.get("active", True))]
        out = []
        for r in rows[: kwargs.get("limit")]:
            rec = {"id": r["id"]}
            for f in kwargs["fields"]:
                v = r[f]
                rec[f] = ([v, f"#{v}"] if v else False) if f in M2O else v
            out.append(rec)
        return self.tamper(model, out) if self.tamper else out


def _service(fake):
    svc = OdooService(url="https://fake-odoo.example.com", db="fakedb", username="monitor",
                      api_key="fake-key", company_id=2)
    svc._uid = 7
    svc._models = fake
    return svc


def _reader(fake, allowed=(2, 12)):
    return ExpedienteReader(
        _service(fake),
        identity=OdooReadIdentity(JOQUETEY_SHARED, ROLE_MONITOR),
        catalog=CATALOG,
        allowed_company_ids=allowed,
    )


def _drop(field):
    return lambda model, out: [{k: v for k, v in r.items() if k != field} for r in out]


def _only(target, fn):
    return lambda model, out: fn(out) if model == target else out


def test_fuerza_dominio_y_context_de_compania():
    fake = FakeOdoo()
    recs = _reader(fake).search_read(2, "account.move", [["name", "=", "F1"]], fields=["name"])

    assert [r["id"] for r in recs] == [1]
    _, method, args, kwargs = fake.calls[0]
    assert method == "search_read"
    assert args[0] == ["&", ["company_id", "=", 2], ["name", "=", "F1"]]
    assert kwargs["context"] == {"allowed_company_ids": [2]}
    assert "company_id" in kwargs["fields"]


def test_resultado_de_otra_compania_falla_cerrado():
    with pytest.raises(ExpedienteScopeError, match="company_id devuelto distinto del expediente"):
        _reader(FakeOdoo(leak_company=True)).search_read(2, "account.move", [["name", "=", "F2"]], fields=["name"])


@pytest.mark.parametrize("domain", [
    ["|", ["name", "=", "F1"], ["name", "=", "F2"]],
    ["|", ["id", "in", [1, 2]], ["company_id", "=", 12]],
    [["name", "!=", "x"], "|", ["name", "=", "F2"], ["id", "=", 1]],
])
def test_filtro_or_no_relaja_la_compania(domain):
    fake = FakeOdoo()
    recs = _reader(fake).search_read(2, "account.move", domain, fields=["name"])

    assert [r["id"] for r in recs] == [1]
    sent = fake.calls[0][2][0]
    assert sent[:2] == ["&", ["company_id", "=", 2]]


@pytest.mark.parametrize("domain", [
    ["|", ["name", "=", "F2"]],                  # operador colgante que se tragaría la compañía
    [["name", "=", "F1"], "|"],
    ["|", "!", ["name", "=", "F2"]],
    ["name", "=", "F1"],                         # hoja sin envolver
    [["partner_id.company_id", "=", 12]],        # recorrido a otro modelo
    [["line_ids", "any", [["company_id", "=", 12]]]],
    [["x_secreto", "=", 1]],                     # campo fuera del catálogo
    [[["name"], "=", "F1"]],                     # campo de la hoja como lista (no hashable)
    [["name", ["="], "F1"]],                     # operador de la hoja como lista (no hashable)
    "[('company_id','=',12)]",
])
def test_dominio_malformado_o_fuera_de_catalogo_se_rechaza_sin_rpc(domain):
    fake = FakeOdoo()
    with pytest.raises(ExpedienteScopeError):
        _reader(fake).search_read(2, "account.move", domain)
    assert fake.calls == []


@pytest.mark.parametrize("company_id", [True, 2.0, "2", 0, -2, None, [2], 3, 8, 14])
def test_compania_malformada_o_no_permitida(company_id):
    fake = FakeOdoo()
    reader = _reader(fake)
    with pytest.raises(ExpedienteScopeError):
        reader.search_read(company_id, "account.move")
    with pytest.raises(ExpedienteScopeError):
        reader.read(company_id, "account.move", [1])
    assert fake.calls == []


@pytest.mark.parametrize("company_id", [8, 14])
def test_room_service_y_pbs_denegadas_aunque_figuren_como_permitidas(company_id):
    with pytest.raises(ExpedienteScopeError, match="compañías denegadas"):
        _reader(FakeOdoo(), allowed=[2, company_id])

    fake = FakeOdoo()
    reader = _reader(fake)
    reader._allowed = frozenset({2, 8, 14})  # aunque la lista se manipule tras construir
    with pytest.raises(ExpedienteScopeError, match="no permitido"):
        reader.search_read(company_id, "account.move")
    with pytest.raises(ExpedienteScopeError, match="no permitido"):
        reader.read(company_id, "account.move", [1])
    assert fake.calls == []


def test_relacion_x2many_cruzada_falla_cerrado():
    with pytest.raises(ExpedienteScopeError, match="relación hacia account.move.line"):
        _reader(FakeOdoo()).read(2, "account.move", [3])


def test_relacion_many2one_compartida_no_se_trata_como_compartida():
    with pytest.raises(ExpedienteScopeError, match="relación hacia res.partner"):
        _reader(FakeOdoo()).read(2, "account.move", [4])


def test_relacion_valida_se_verifica_con_mismo_dominio_y_context():
    fake = FakeOdoo()
    recs = _reader(fake).read(2, "account.move", [1])

    assert recs[0]["line_ids"] == [11]
    model, _, args, kwargs = fake.calls[1]
    assert model == "account.move.line"
    assert args[0] == ["&", ["company_id", "=", 2], ["id", "in", [11]]]
    assert kwargs == {"fields": ["company_id"],
                      "context": {"allowed_company_ids": [2], "active_test": False}}
    # La lectura principal no cambia: sin active_test y con el mismo dominio exacto.
    assert fake.calls[0][3]["context"] == {"allowed_company_ids": [2]}


def test_relacion_archivada_de_la_misma_sociedad_no_rechaza_el_expediente():
    fake = FakeOdoo()
    recs = _reader(fake).read(2, "account.move", [5], fields=["line_ids"])

    assert recs[0]["line_ids"] == [14]
    assert fake.calls[1][2][0] == ["&", ["company_id", "=", 2], ["id", "in", [14]]]
    assert fake.calls[1][3]["fields"] == ["company_id"]


def test_relacion_archivada_de_otra_sociedad_sigue_ausente_por_dominio():
    # La línea 15 es de co12, archivada: el dominio de compañía la excluye aunque
    # active_test=False, y el expediente de co2 falla cerrado.
    with pytest.raises(ExpedienteScopeError, match="relación hacia account.move.line"):
        _reader(FakeOdoo()).read(2, "account.move", [6])


def test_active_test_no_llega_a_la_lectura_principal_ni_al_llamante():
    fake = FakeOdoo()
    _reader(fake).search_read(2, "account.move.line", [["name", "=", "L4"]], fields=["name"])
    assert fake.calls[0][3]["context"] == {"allowed_company_ids": [2]}


@pytest.mark.parametrize("dropped", ["name", "line_ids", "company_id"])
def test_campo_pedido_omitido_en_respuesta_falla_cerrado(dropped):
    with pytest.raises(ExpedienteScopeError, match=f"account.move.{dropped}: campo pedido y omitido"):
        _reader(FakeOdoo(tamper=_drop(dropped))).read(2, "account.move", [1])


def test_ids_duplicados_en_respuesta_fallan_cerrado():
    fake = FakeOdoo(tamper=lambda model, out: out + out[:1])
    with pytest.raises(ExpedienteScopeError, match="account.move: IDs duplicados"):
        _reader(fake).search_read(2, "account.move", [["name", "=", "F1"]], fields=["name"])


@pytest.mark.parametrize("tamper, motivo", [
    (_only("account.move.line", lambda out: out + out[:1]), "account.move.line: IDs duplicados"),
    (_only("account.move.line", lambda out: out + [{"id": 99, "company_id": [2, "#2"]}]), "relación hacia"),
])
def test_busqueda_de_relacion_con_ids_duplicados_o_ajenos_falla_cerrado(tamper, motivo):
    with pytest.raises(ExpedienteScopeError, match=motivo):
        _reader(FakeOdoo(tamper=tamper)).read(2, "account.move", [1])


def test_read_por_ids_es_search_read_con_ids_y_compania():
    fake = FakeOdoo()
    recs = _reader(fake).read(12, "account.move.line", [12], fields=["name"])

    assert recs == [{"id": 12, "name": "L2", "company_id": [12, "#12"]}]
    _, method, args, kwargs = fake.calls[0]
    assert method == "search_read"
    assert args[0] == ["&", ["company_id", "=", 12], ["id", "in", [12]]]
    assert kwargs["context"] == {"allowed_company_ids": [12]}


def test_read_por_ids_con_id_de_otra_compania_falla_cerrado():
    with pytest.raises(ExpedienteScopeError, match="account.move: IDs ajenos"):
        _reader(FakeOdoo()).read(2, "account.move", [1, 2], fields=["name"])


@pytest.mark.parametrize("ids", [[], [True], ["1"], [-1], 1, "1"])
def test_read_por_ids_malformados(ids):
    with pytest.raises(ExpedienteScopeError):
        _reader(FakeOdoo()).read(2, "account.move", ids)


SENTINEL = "SECRETO-7731"


@pytest.mark.parametrize("provoca", [
    lambda r: r.search_read(2, "account.move", ["|", ["name", "=", SENTINEL]]),
    lambda r: r.search_read(2, "account.move", [[SENTINEL, "=", 1]]),
    lambda r: r.search_read(2, "account.move", fields=[SENTINEL]),
    lambda r: r.search_read(SENTINEL, "account.move"),
    lambda r: r.search_read(2, SENTINEL),
    lambda r: r.read(2, "account.move", [SENTINEL]),
    lambda r: r.read(2, "account.move", [7731]),
    lambda r: ExpedienteReader(r._service, identity=OdooReadIdentity(SENTINEL, ROLE_MONITOR),
                               catalog=CATALOG, allowed_company_ids=[2]),
])
def test_errores_de_entrada_no_citan_valores(provoca):
    with pytest.raises(ExpedienteScopeError) as exc:
        provoca(_reader(FakeOdoo()))
    assert SENTINEL not in str(exc.value) and "7731" not in str(exc.value)


@pytest.mark.parametrize("tamper", [
    lambda model, out: [{**r, "company_id": [12, SENTINEL]} for r in out],
    _only("account.move", lambda out: [{**r, "partner_id": [SENTINEL]} for r in out]),
])
def test_errores_de_respuesta_no_citan_valores(tamper):
    with pytest.raises(ExpedienteScopeError) as exc:
        _reader(FakeOdoo(tamper=tamper)).read(2, "account.move", [1])
    assert SENTINEL not in str(exc.value) and "12" not in str(exc.value)


def test_relacion_cruzada_no_cita_ids_ni_compania():
    with pytest.raises(ExpedienteScopeError) as exc:
        _reader(FakeOdoo()).read(2, "account.move", [3])
    assert not any(ch.isdigit() for ch in str(exc.value))


def test_llamadas_concurrentes_alternadas_no_comparten_compania():
    fake = FakeOdoo()
    reader = _reader(fake)
    service = reader._service
    companies = [2, 12] * 25

    def leer(cid):
        return cid, reader.search_read(cid, "account.move.line", fields=["name"])

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(leer, companies))

    for cid, recs in results:
        assert recs and all(r["company_id"][0] == cid for r in recs)
    for _, _, args, kwargs in fake.calls:
        assert ["company_id", "=", kwargs["context"]["allowed_company_ids"][0]] in args[0][:2]
    assert service.company_id == 2


def test_llamador_no_elige_metodo_ni_context_ni_sudo():
    reader = _reader(FakeOdoo())
    for kw in ({"context": {"allowed_company_ids": [12]}}, {"method": "write"}, {"sudo": True}):
        with pytest.raises(TypeError):
            reader.search_read(2, "account.move", [], **kw)
    assert not hasattr(reader, "execute")


@pytest.mark.parametrize("identity, motivo", [
    (OdooReadIdentity("pbs", ROLE_MONITOR), "celda denegada"),
    (OdooReadIdentity("room_service", ROLE_MONITOR), "celda denegada"),
    (OdooReadIdentity(JOQUETEY_SHARED, "borradores"), "identidad no admitida"),
    (OdooReadIdentity("personal", ROLE_MONITOR), "identidad no admitida"),
])
def test_identidades_ajenas_al_monitor_central_denegadas(identity, motivo):
    with pytest.raises(ExpedienteScopeError, match=motivo):
        ExpedienteReader(_service(FakeOdoo()), identity=identity, catalog=CATALOG, allowed_company_ids=[2])


@pytest.mark.parametrize("allowed", [[], [8], [14], [2, 8], [12, 14], [True], [2.0]])
def test_lista_permitida_sin_defecto_ni_room_service_ni_pbs(allowed):
    with pytest.raises(ExpedienteScopeError):
        _reader(FakeOdoo(), allowed=allowed)


@pytest.mark.parametrize("models", [
    {"res.currency": ModelSpec(("name",))},
    {"ir.attachment": ModelSpec(("name",))},
    {"account.move": ModelSpec(("partner_id",), many2one={"partner_id": "res.partner"})},  # destino sin atestar
    {"account.move": ModelSpec(("name",), many2one={"partner_id": "account.move"})},        # relación fuera de fields
    {"account.move": ModelSpec(("company_id",), many2one={"company_id": "account.move"})},
    {"account.move": ModelSpec(("partner_id.name",))},
])
def test_catalogo_rechaza_modelos_globales_y_relaciones_sin_atestar(models):
    with pytest.raises(ExpedienteScopeError):
        ExpedienteCatalog(models)


def test_modelo_o_campo_fuera_del_catalogo():
    fake = FakeOdoo()
    reader = _reader(fake)
    with pytest.raises(ExpedienteScopeError):
        reader.search_read(2, "res.users")
    with pytest.raises(ExpedienteScopeError):
        reader.search_read(2, "account.move", fields=["x_secreto"])
    assert fake.calls == []


def test_respuesta_solo_lleva_id_y_campos_autorizados_pedidos():
    def con_columnas_extra(model, out):
        return [{**r, "x_secreto": "z", "create_uid": [1, "admin"]} for r in out]

    recs = _reader(FakeOdoo(tamper=con_columnas_extra)).read(2, "account.move.line", [11], fields=["name"])
    assert recs == [{"id": 11, "name": "L1", "company_id": [2, "#2"]}]
    recs = _reader(FakeOdoo(tamper=con_columnas_extra)).search_read(2, "account.move.line")
    assert set(recs[0]) == {"id", "name", "move_id", "company_id"}


MARKER = "MARCADOR-no-confiable-9042"


@pytest.fixture
def salida_de_logs():
    """El logger del cliente no propaga (caplog no lo ve): se le engancha un handler."""
    lineas = []

    class _H(logging.Handler):
        def emit(self, record):
            lineas.append(record.getMessage())

    handler = _H()
    odoo_client.log.addHandler(handler)
    yield lineas
    odoo_client.log.removeHandler(handler)


def _sin_rastro(exc, lineas, service):
    assert exc.__cause__ is None and exc.__context__ is None
    assert MARKER not in str(exc) and MARKER not in repr(exc) and MARKER not in repr(exc.args)
    assert all(MARKER not in linea for linea in lineas)
    assert MARKER not in str(service._last_error)


@pytest.mark.parametrize("fault", [
    xmlrpc.client.Fault(2, MARKER),           # rechazo normal
    xmlrpc.client.Fault(1, MARKER),           # fallo de auth: invalida el UID
    xmlrpc.client.Fault(2, "Access Denied " + MARKER),
])
def test_fault_de_odoo_no_filtra_detalle(fault, salida_de_logs):
    reader = _reader(FakeOdoo(raises=fault))
    with pytest.raises(OdooSafeReadError) as exc:
        reader.search_read(2, "account.move")
    _sin_rastro(exc.value, salida_de_logs, reader._service)
    assert reader._service.is_available  # un Fault no abre el breaker


@pytest.mark.parametrize("error", [
    ConnectionError(MARKER), TimeoutError(MARKER), OSError(MARKER),
    xmlrpc.client.ProtocolError(MARKER, 502, MARKER, {}),
    RuntimeError(MARKER),
])
def test_fallo_de_red_no_filtra_detalle_ni_en_la_relectura_del_breaker(error, salida_de_logs):
    fake = FakeOdoo(raises=error)
    reader = _reader(fake)
    service = reader._service
    with pytest.raises(OdooSafeReadError) as exc:
        reader.search_read(2, "account.move")
    _sin_rastro(exc.value, salida_de_logs, service)

    if isinstance(error, RuntimeError):
        return  # error inesperado: no abre el breaker
    assert not service.is_available
    llamadas = len(fake.calls)
    with pytest.raises(OdooSafeReadError, match="circuit breaker abierto") as exc2:  # relectura con breaker abierto
        reader.search_read(2, "account.move")
    _sin_rastro(exc2.value, salida_de_logs, service)
    assert len(fake.calls) == llamadas  # el breaker evita la segunda llamada
    assert MARKER not in str(service.test_connection())


def test_fallo_de_autenticacion_inicial_no_filtra_detalle(salida_de_logs):
    service = _service(FakeOdoo())
    service._uid = None
    proxy = type("P", (), {"authenticate": lambda self, *a: (_ for _ in ()).throw(OSError(MARKER))})()
    reader = ExpedienteReader(service, identity=OdooReadIdentity(JOQUETEY_SHARED, ROLE_MONITOR),
                              catalog=CATALOG, allowed_company_ids=[2])
    original = odoo_client._make_proxy
    odoo_client._make_proxy = lambda url: proxy
    try:
        with pytest.raises(OdooSafeReadError) as exc:
            reader.search_read(2, "account.move")
    finally:
        odoo_client._make_proxy = original
    _sin_rastro(exc.value, salida_de_logs, service)


def test_ruta_legacy_conserva_su_salida():
    service = _service(FakeOdoo(raises=OSError(MARKER)))
    with pytest.raises(OSError, match=MARKER):
        service.execute("account.move", "search_read", [])
    assert MARKER in service._last_error  # legacy sin cambios


def test_slug_canonico_de_identidad():
    assert JOQUETEY_SHARED == "joquetey_shared"
    with pytest.raises(ExpedienteScopeError, match="identidad no admitida"):
        ExpedienteReader(_service(FakeOdoo()), identity=OdooReadIdentity("servicios_centrales", ROLE_MONITOR),
                         catalog=CATALOG, allowed_company_ids=[2])
