"""Tests para nickname_common.odoo_expediente — aislamiento por compañía, sin red.

El doble sustituye solo el proxy XML-RPC (`execute_kw`), así que cada lectura
pasa por el `OdooService.execute` real (lock + circuit breaker). Evalúa el
dominio prefijo sobre registros en memoria para probar la semántica, no solo
la forma del dominio enviado.
"""

import copy
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from nickname_common.odoo_client import OdooService
from nickname_common.odoo_expediente import (
    ROLE_MONITOR,
    SERVICIOS_CENTRALES,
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
    ],
    "account.move.line": [
        {"id": 11, "company_id": 2, "name": "L1", "move_id": 1},
        {"id": 12, "company_id": 12, "name": "L2", "move_id": 2},
        {"id": 13, "company_id": 12, "name": "L3", "move_id": 3},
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
    """`execute_kw` en memoria; `leak_company` simula un servidor que ignora la compañía."""

    def __init__(self, leak_company=False, drop_fields=()):
        self.leak_company = leak_company
        self.drop_fields = set(drop_fields)
        self.calls = []
        self._lock = threading.Lock()

    def execute_kw(self, db, uid, key, model, method, args, kwargs):
        with self._lock:
            self.calls.append((model, method, copy.deepcopy(args), copy.deepcopy(kwargs)))
        assert method == "search_read"
        rows = [r for r in RECORDS[model] if _match(args[0], r, self.leak_company)]
        out = []
        for r in rows[: kwargs.get("limit")]:
            rec = {"id": r["id"]}
            for f in kwargs["fields"]:
                if f in r and f not in self.drop_fields:
                    v = r[f]
                    rec[f] = ([v, f"#{v}"] if v else False) if f in M2O else v
            out.append(rec)
        return out


def _service(fake):
    svc = OdooService(url="https://fake-odoo.example.com", db="fakedb", username="monitor",
                      api_key="fake-key", company_id=2)
    svc._uid = 7
    svc._models = fake
    return svc


def _reader(fake, allowed=(2, 12)):
    return ExpedienteReader(
        _service(fake),
        identity=OdooReadIdentity(SERVICIOS_CENTRALES, ROLE_MONITOR),
        catalog=CATALOG,
        allowed_company_ids=allowed,
    )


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
    with pytest.raises(ExpedienteScopeError, match="distinto del expediente 2"):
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
    "[('company_id','=',12)]",
])
def test_dominio_malformado_o_fuera_de_catalogo_se_rechaza_sin_rpc(domain):
    fake = FakeOdoo()
    with pytest.raises(ExpedienteScopeError):
        _reader(fake).search_read(2, "account.move", domain)
    assert fake.calls == []


@pytest.mark.parametrize("company_id", [True, 2.0, "2", 0, -2, None, [2], 3, 8])
def test_compania_malformada_o_no_permitida(company_id):
    fake = FakeOdoo()
    reader = _reader(fake)
    with pytest.raises(ExpedienteScopeError):
        reader.search_read(company_id, "account.move")
    with pytest.raises(ExpedienteScopeError):
        reader.read(company_id, "account.move", [1])
    assert fake.calls == []


def test_relacion_x2many_cruzada_falla_cerrado():
    with pytest.raises(ExpedienteScopeError, match="account.move.line fuera del expediente 2"):
        _reader(FakeOdoo()).read(2, "account.move", [3])


def test_relacion_many2one_compartida_no_se_trata_como_compartida():
    with pytest.raises(ExpedienteScopeError, match="res.partner fuera del expediente 2"):
        _reader(FakeOdoo()).read(2, "account.move", [4])


def test_relacion_valida_se_verifica_con_mismo_dominio_y_context():
    fake = FakeOdoo()
    recs = _reader(fake).read(2, "account.move", [1])

    assert recs[0]["line_ids"] == [11]
    model, _, args, kwargs = fake.calls[1]
    assert model == "account.move.line"
    assert args[0] == ["&", ["company_id", "=", 2], ["id", "in", [11]]]
    assert kwargs == {"fields": ["company_id"], "context": {"allowed_company_ids": [2]}}


@pytest.mark.parametrize("dropped", ["line_ids", "company_id"])
def test_relacion_o_compania_omitida_falla_cerrado(dropped):
    with pytest.raises(ExpedienteScopeError, match="omitida|sin company_id"):
        _reader(FakeOdoo(drop_fields=[dropped])).read(2, "account.move", [1])


def test_read_por_ids_es_search_read_con_ids_y_compania():
    fake = FakeOdoo()
    recs = _reader(fake).read(12, "account.move.line", [12], fields=["name"])

    assert recs == [{"id": 12, "name": "L2", "company_id": [12, "#12"]}]
    _, method, args, kwargs = fake.calls[0]
    assert method == "search_read"
    assert args[0] == ["&", ["company_id", "=", 12], ["id", "in", [12]]]
    assert kwargs["context"] == {"allowed_company_ids": [12]}


def test_read_por_ids_con_id_de_otra_compania_falla_cerrado():
    with pytest.raises(ExpedienteScopeError, match=r"IDs fuera del expediente 2 .*\[2\]"):
        _reader(FakeOdoo()).read(2, "account.move", [1, 2], fields=["name"])


@pytest.mark.parametrize("ids", [[], [True], ["1"], [-1], 1, "1"])
def test_read_por_ids_malformados(ids):
    with pytest.raises(ExpedienteScopeError):
        _reader(FakeOdoo()).read(2, "account.move", ids)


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
    (OdooReadIdentity("pbs", ROLE_MONITOR), "no usa este adaptador compartido"),
    (OdooReadIdentity("room_service", ROLE_MONITOR), "no usa este adaptador compartido"),
    (OdooReadIdentity(SERVICIOS_CENTRALES, "borradores"), "solo el monitor"),
    (OdooReadIdentity("personal", ROLE_MONITOR), "solo el monitor"),
])
def test_identidades_ajenas_al_monitor_central_denegadas(identity, motivo):
    with pytest.raises(ExpedienteScopeError, match=motivo):
        ExpedienteReader(_service(FakeOdoo()), identity=identity, catalog=CATALOG, allowed_company_ids=[2])


@pytest.mark.parametrize("allowed", [[], [8], [2, 8], [True], [2.0]])
def test_lista_permitida_sin_defecto_ni_room_service(allowed):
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
