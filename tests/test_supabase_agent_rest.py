"""Wrapper Supabase REST de la cohorte E11: caso real y regresiones con dobles simples, sin red."""

import base64
import json
from pathlib import Path

import pytest

from nickname_common.supabase_agent_rest import (
    COHORT_E11,
    OK,
    PENDING_E4,
    WAITING_FOR_EXTERNAL_CONFIG,
    ChangeSpec,
    ReadSpec,
    RoleCredential,
    ServicePolicy,
    SupabaseAgentClient,
    SupabaseScopeError,
    SupabaseTransportError,
    _NoRedirect,
    env_credentials,
    env_name_for,
    role_for,
)

IDENTITY = "nickname-facturas-agent/worker"
NOW = 1_800_000_000
URL = "https://proyecto.supabase.co"
GATEWAY = "sb_publishable_sintetica"
COHORT_FILE = Path("/Users/diegomoreno/.local/state/nickname/arq-y2-v3/ensayos/e4-s01co-1/cohorte")


def jwt(**claims):
    body = {"role": role_for(IDENTITY), "nk_identity": IDENTITY, "nk_scopes": [12], "exp": NOW + 60} | claims
    seg = base64.urlsafe_b64encode(json.dumps(body).encode()).rstrip(b"=").decode()
    return f"cabecera.{seg}.firma-sintetica"


def anon_key():
    seg = base64.urlsafe_b64encode(json.dumps({"role": "anon"}).encode()).rstrip(b"=").decode()
    return f"cabecera.{seg}.firma-sintetica"


POLICY = ServicePolicy(
    identity=IDENTITY,
    company_ids=frozenset({12}),
    reads={"facturas_abiertas": ReadSpec("facturas", ("id", "numero", "estado", "company_id"),
                                         filters={"estado": frozenset({"eq"})}, max_rows=50)},
    changes={"marcar_revisada": ChangeSpec("facturas", ("estado",))},
)


class Http:
    def __init__(self, status=200, body=b"[]"):
        self.status, self.body, self.calls = status, body, []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, headers))
        return self.status, self.body


def client(http=None, token=None, policy=POLICY):
    cred = RoleCredential(URL, GATEWAY, token or jwt())
    return SupabaseAgentClient(policy, credentials=lambda identity: cred, http_get=http or Http(),
                               clock=lambda: NOW)


def test_caso_real_lectura_facturas_de_una_sociedad():
    rows = [{"id": 7, "numero": "F/1", "estado": "abierta", "company_id": 12, "extra": "x"}]
    http = Http(body=json.dumps(rows).encode())
    out = client(http).read("facturas_abiertas", 12, {"estado": ("eq", "abierta")})
    assert out.status == OK
    assert out.rows == ({"id": 7, "numero": "F/1", "estado": "abierta", "company_id": 12},)
    url, headers = http.calls[0]
    assert url == (f"{URL}/rest/v1/facturas?select=id%2Cnumero%2Cestado%2Ccompany_id"
                   "&company_id=eq.12&estado=eq.abierta&limit=50")
    assert headers["Authorization"] == f"Bearer {jwt()}"
    assert headers["apikey"] == GATEWAY


def test_cohorte_e11_son_23_identidades_con_rol_y_variable_propios():
    assert len(COHORT_E11) == 23
    assert len({role_for(i) for i in COHORT_E11}) == 23
    assert len({env_name_for(i) for i in COHORT_E11}) == 23
    assert max(len(role_for(i)) for i in COHORT_E11) <= 63  # identificador Postgres
    assert env_name_for(IDENTITY) == "NK_SUPABASE_ROLE_JWT_NICKNAME_FACTURAS_AGENT__WORKER"


@pytest.mark.skipif(not COHORT_FILE.exists(), reason="inventario E11 solo en el ensayo local")
def test_cohorte_coincide_con_el_inventario_sin_usar_s_sr():
    names = {line.rsplit(None, 1)[0].replace(" / ", "/").strip()
             for line in COHORT_FILE.read_text().splitlines() if line.strip()}
    assert names == COHORT_E11


def test_room_service_y_pbs_denegadas_incluso_en_la_politica():
    for cid in (8, 14):
        with pytest.raises(SupabaseScopeError):
            client(policy=ServicePolicy(IDENTITY, company_ids=frozenset({cid})))


def test_ambito_fuera_de_politica_bool_o_texto_numerico_no_transporta():
    http = Http()
    c = client(http)
    for scope in (2, True, "12", None):
        with pytest.raises(SupabaseScopeError):
            c.read("facturas_abiertas", scope)
    with pytest.raises(SupabaseScopeError):
        client(policy=ServicePolicy(IDENTITY, named_scopes=frozenset({"8"})))
    assert http.calls == []


def test_ambito_con_nombre_permitido_por_la_politica():
    policy = ServicePolicy(IDENTITY, named_scopes=frozenset({"prospera_biotech"}),
                           reads={"r": ReadSpec("t", ("id",), scope_column="ambito")})
    http = Http(body=b'[{"id": 1, "ambito": "prospera_biotech"}]')
    out = client(http, jwt(nk_scopes=["prospera_biotech"]), policy).read("r", "prospera_biotech")
    assert out.status == OK and "ambito=eq.prospera_biotech" in http.calls[0][0]


def test_falta_configuracion_espera_sin_red():
    http = Http()
    c = SupabaseAgentClient(POLICY, credentials=env_credentials({"NK_SUPABASE_URL": URL,
                                                                 "SUPABASE_SERVICE_ROLE_KEY": jwt(),
                                                                 "SUPABASE_KEY": jwt()}),
                            http_get=http, clock=lambda: NOW)
    out = c.read("facturas_abiertas", 12)
    assert out.status == WAITING_FOR_EXTERNAL_CONFIG and http.calls == []


def test_env_credentials_lee_solo_las_variables_del_contrato():
    cred = env_credentials({"NK_SUPABASE_URL": URL, "NK_SUPABASE_GATEWAY_KEY": "g",
                            env_name_for(IDENTITY): jwt()})(IDENTITY)
    assert cred.role_jwt == jwt() and jwt() not in repr(cred)


def test_credencial_caducada_o_ilegible_espera_sin_red():
    http = Http()
    for token in (jwt(exp=NOW), "no-es-un-jwt"):
        assert client(http, token).read("facturas_abiertas", 12).status == WAITING_FOR_EXTERNAL_CONFIG
    assert http.calls == []


def test_service_role_otra_identidad_o_ambito_no_cubierto_se_rechazan():
    http = Http()
    for token in (jwt(role="service_role"), jwt(role="anon"), jwt(nk_identity="nickname-dashboard"),
                  jwt(nk_scopes=[2]), jwt(nk_scopes=["12"])):
        with pytest.raises(SupabaseScopeError) as exc:
            client(http, token).read("facturas_abiertas", 12)
        assert token not in str(exc.value)
    assert http.calls == []


def test_ruta_y_filtro_libres_no_se_aceptan():
    c = client()
    with pytest.raises(SupabaseScopeError):
        c.read("facturas", 12)
    with pytest.raises(SupabaseScopeError):
        c.read("facturas_abiertas", 12, {"company_id": ("eq", 8)})
    with pytest.raises(SupabaseScopeError):
        c.read("facturas_abiertas", 12, {"estado": ("in", "(a,b)")})


def test_valor_de_filtro_no_inyecta_parametros():
    http = Http()
    client(http).read("facturas_abiertas", 12, {"estado": ("eq", "x&company_id=eq.8")})
    assert "company_id=eq.12&estado=eq.x%26company_id%3Deq.8&" in http.calls[0][0]


def test_fila_de_otra_sociedad_falla_cerrado():
    http = Http(body=b'[{"id": 1, "numero": "F", "estado": "a", "company_id": 8}]')
    with pytest.raises(SupabaseScopeError):
        client(http).read("facturas_abiertas", 12)


def test_http_no_satisfactorio_no_expone_token():
    with pytest.raises(SupabaseTransportError) as exc:
        client(Http(status=401)).read("facturas_abiertas", 12)
    assert exc.value.status == 401 and jwt() not in str(exc.value)


def test_cambio_de_negocio_sobre_completo_pendiente_e4_sin_transporte():
    http = Http()
    out = client(http).propose_change("marcar_revisada", 12, before={"estado": "abierta"},
                                      after={"estado": "revisada"}, signer="persona.revisora")
    p = out.pending
    assert out.status == PENDING_E4 and http.calls == [] and p["executed"] is False
    assert p["before"] == {"estado": "abierta"} and p["after"] == {"estado": "revisada"}
    assert p["rollback"] == {"operation": "marcar_revisada", "scope": 12, "values": {"estado": "abierta"}}
    assert p["signature"] == {"required": "human_individual", "signer": "persona.revisora",
                              "content_fingerprint": p["fingerprint"], "status": "UNSIGNED"}


def test_cambio_sin_antes_despues_o_firmante_humano_se_deniega():
    c = client()
    ok = {"before": {"estado": "abierta"}, "after": {"estado": "revisada"}, "signer": "persona.revisora"}
    for bad in ({"before": {}}, {"after": {"company_id": 8}}, {"after": {"estado": "abierta"}},
                {"signer": ""}, {"signer": IDENTITY}, {"signer": role_for(IDENTITY)}):
        with pytest.raises(SupabaseScopeError):
            c.propose_change("marcar_revisada", 12, **(ok | bad))
    with pytest.raises(TypeError):
        c.propose_change("marcar_revisada", 12, {"estado": "revisada"})


def test_huella_liga_el_contenido_y_el_firmante():
    c = client()
    a = c.propose_change("marcar_revisada", 12, before={"estado": "abierta"}, after={"estado": "revisada"},
                         signer="persona.a").pending["fingerprint"]
    b = c.propose_change("marcar_revisada", 12, before={"estado": "abierta"}, after={"estado": "revisada"},
                         signer="persona.b").pending["fingerprint"]
    assert a != b


def test_pasarela_solo_admite_clave_publica_identificable():
    http = Http()
    for key in ("sb_secret_sintetica", jwt(role="service_role"), jwt(), "cualquier-cosa", "sb_publishable_"):
        cred = RoleCredential(URL, key, jwt())
        c = SupabaseAgentClient(POLICY, credentials=lambda identity, cred=cred: cred, http_get=http,
                                clock=lambda: NOW)
        with pytest.raises(SupabaseScopeError) as exc:
            c.read("facturas_abiertas", 12)
        assert key not in str(exc.value)
    assert http.calls == []
    anon = RoleCredential(URL, anon_key(), jwt())
    c = SupabaseAgentClient(POLICY, credentials=lambda identity: anon, http_get=http, clock=lambda: NOW)
    assert c.read("facturas_abiertas", 12).status == OK


def test_redirecciones_desactivadas():
    assert _NoRedirect().redirect_request(None, None, 302, "", {}, "https://otro.example") is None


def test_repr_sin_credencial():
    assert jwt() not in repr(client()) and GATEWAY not in repr(client())
