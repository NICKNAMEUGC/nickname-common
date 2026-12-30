"""Tests para nickname_common.hubspot_client — cap de 10.000 de Search API y fecha de modificación por objeto."""

import copy
import inspect
from unittest.mock import patch

import pytest

from nickname_common.hubspot_client import HubSpotService


def _make_service():
    return HubSpotService(token="fake-token")


class TestSearchAllCapDetection:
    """Escenario del hallazgo: la Search API de HubSpot deja de paginar tras
    10.000 resultados totales (no devuelve mas 'paging.next.after'), aunque
    la busqueda real tenga mas registros. search_all debe detectar esto y
    advertir/exponerlo explicitamente en vez de devolver una lista 'completa'
    truncada en silencio.
    """

    def test_search_all_warns_when_hitting_10000_cap(self, caplog):
        service = _make_service()

        # 100 paginas de 100 resultados = exactamente 10.000 (el cap real de HubSpot).
        # La API deja de mandar 'paging.next.after' al llegar al cap, aunque
        # en realidad haya mas registros modificados en la ventana.
        pages = []
        for i in range(100):
            page = {"results": [{"id": str(i * 100 + j)} for j in range(100)]}
            if i < 99:
                page["paging"] = {"next": {"after": str((i + 1) * 100)}}
            pages.append(page)

        with patch.object(HubSpotService, "post", side_effect=pages):
            with caplog.at_level("WARNING"):
                results = service.search_all("deals", {"properties": ["dealname"]})

        assert len(results) == 10000
        assert any(
            "10000" in record.message or "10.000" in record.message
            for record in caplog.records
        ), "search_all debe loguear un warning explicito al tocar el cap de 10k"

    def test_search_all_no_warning_when_under_cap(self, caplog):
        """Caso normal (sin tocar el cap): no debe haber warning de truncado."""
        service = _make_service()

        pages = [
            {"results": [{"id": "1"}], "paging": {"next": {"after": "1"}}},
            {"results": [{"id": "2"}]},
        ]

        with patch.object(HubSpotService, "post", side_effect=pages):
            with caplog.at_level("WARNING"):
                results = service.search_all("deals", {"properties": ["dealname"]})

        assert len(results) == 2
        assert not any("10000" in record.message or "10.000" in record.message for record in caplog.records)


SINCE_MS = 1798348200000

# Lo que pide hoy el sincronizador de IG (scripts/sync_nkg.py, CONTACT_PROPERTIES).
IG_CONTACT_PROPERTIES = [
    "email", "firstname", "lastname", "company",
    "hs_lastmodifieddate", "associatedcompanyid",
    "hs_additional_emails",
]


class _FakeHubSpot:
    """Doble de HubSpotService.post: guarda cada petición y devuelve páginas fijas."""

    def __init__(self, *pages):
        self.pages = list(pages) or [{"results": []}]
        self.calls = []

    def __call__(self, path, body):
        self.calls.append((path, copy.deepcopy(body)))
        return self.pages[len(self.calls) - 1]


@pytest.fixture(autouse=True)
def _sin_red(monkeypatch):
    def _prohibido(*args, **kwargs):
        raise AssertionError("un test de hubspot_client ha intentado salir a la red")

    monkeypatch.setattr("nickname_common.hubspot_client.urllib.request.urlopen", _prohibido)


def _search(object_type, since_ms, properties, *pages, **kwargs):
    fake = _FakeHubSpot(*pages)
    with patch.object(HubSpotService, "post", side_effect=fake):
        results = _make_service().search_modified(object_type, since_ms, properties, **kwargs)
    return results, fake.calls


class TestSearchModifiedContacts:
    """En contactos, 'hs_lastmodifieddate' viene vacía y filtrar por ella
    devuelve 0 resultados sin error. La fecha buena es 'lastmodifieddate'."""

    def test_incremental_requests_sorts_and_filters_by_lastmodifieddate(self):
        _, calls = _search("contacts", SINCE_MS, ["email"])

        assert calls == [("/crm/v3/objects/contacts/search", {
            "properties": ["email", "lastmodifieddate"],
            "limit": 100,
            "sorts": [{"propertyName": "lastmodifieddate", "direction": "ASCENDING"}],
            "filterGroups": [{"filters": [{
                "propertyName": "lastmodifieddate",
                "operator": "GTE",
                "value": str(SINCE_MS),
            }]}],
        })]

    def test_full_sync_has_no_filter(self):
        _, calls = _search("contacts", 0, ["email"])

        assert calls == [("/crm/v3/objects/contacts/search", {
            "properties": ["email", "lastmodifieddate"],
            "limit": 100,
            "sorts": [{"propertyName": "lastmodifieddate", "direction": "ASCENDING"}],
        })]

    def test_pagination_keeps_filter_and_sort_on_every_page(self):
        results, calls = _search(
            "contacts", SINCE_MS, ["email"],
            {"results": [{"id": "1"}, {"id": "2"}], "paging": {"next": {"after": "2"}}},
            {"results": [{"id": "3"}], "paging": {"next": {"after": "3"}}},
            {"results": [{"id": "4"}]},
        )

        assert [r["id"] for r in results] == ["1", "2", "3", "4"]
        bodies = [body for _, body in calls]
        assert [b.pop("after", None) for b in bodies] == [None, "2", "3"]
        assert bodies[0] == bodies[1] == bodies[2]
        assert bodies[0]["filterGroups"][0]["filters"][0]["propertyName"] == "lastmodifieddate"

    def test_requested_properties_are_kept_and_not_duplicated(self):
        _, calls = _search("contacts", SINCE_MS, ["lastmodifieddate", "email"])

        assert calls[0][1]["properties"] == ["lastmodifieddate", "email"]

    def test_current_ig_caller_keeps_its_properties_and_its_list(self):
        requested = list(IG_CONTACT_PROPERTIES)

        _, calls = _search("contacts", SINCE_MS, requested)

        assert calls[0][1]["properties"] == IG_CONTACT_PROPERTIES + ["lastmodifieddate"]
        assert requested == IG_CONTACT_PROPERTIES, "search_modified no debe mutar la lista recibida"


class TestSearchModifiedOtherObjects:
    """El resto de objetos conserva 'hs_lastmodifieddate', petición idéntica."""

    @pytest.mark.parametrize("object_type", ["companies", "deals", "2-1234567"])
    def test_incremental_is_unchanged(self, object_type):
        requested = ["name"]

        _, calls = _search(object_type, SINCE_MS, requested)

        assert calls == [(f"/crm/v3/objects/{object_type}/search", {
            "properties": ["name", "hs_lastmodifieddate"],
            "limit": 100,
            "sorts": [{"propertyName": "hs_lastmodifieddate", "direction": "ASCENDING"}],
            "filterGroups": [{"filters": [{
                "propertyName": "hs_lastmodifieddate",
                "operator": "GTE",
                "value": str(SINCE_MS),
            }]}],
        })]
        assert requested == ["name"]

    @pytest.mark.parametrize("object_type", ["companies", "deals", "2-1234567"])
    def test_full_sync_is_unchanged(self, object_type):
        _, calls = _search(object_type, 0, ["hs_lastmodifieddate", "name"])

        assert calls == [(f"/crm/v3/objects/{object_type}/search", {
            "properties": ["hs_lastmodifieddate", "name"],
            "limit": 100,
            "sorts": [{"propertyName": "hs_lastmodifieddate", "direction": "ASCENDING"}],
        })]


class TestSearchModifiedContract:
    def test_signature_is_unchanged(self):
        params = inspect.signature(HubSpotService.search_modified).parameters

        assert list(params) == ["self", "object_type", "since_ms", "properties", "limit"]
        assert params["limit"].default == 100

    @pytest.mark.parametrize("object_type", ["contacts", "companies"])
    @pytest.mark.parametrize("limit, sent", [(20, 20), (500, 100)])
    def test_limit_is_still_capped_at_100(self, object_type, limit, sent):
        _, calls = _search(object_type, 0, ["name"], limit=limit)

        assert calls[0][1]["limit"] == sent
