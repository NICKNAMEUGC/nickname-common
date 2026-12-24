"""Plan RLS por sociedad: caso real y regresiones puntuales sobre el SQL generado, sin base."""

import dataclasses

import pytest

from nickname_common.rls_plan import (
    CONTRACTS_V1,
    RlsContractError,
    RoleScope,
    TableContract,
    company_role,
    downgrade_sql,
    plan,
    upgrade_sql,
)

FIN = CONTRACTS_V1[0]
ROLE12 = "nk_agent_nickname_finance_dept__c12"


def pred(cid):
    return (f'("company_id" = {cid} AND "company_id" = '
            "nullif(current_setting('nk.company_id', true), '')::integer)")


def test_caso_real_aprobacion_de_finanzas_un_rol_por_sociedad():
    step = plan()[0]
    assert step.version == "nk_rls_company_v1__public__aprobacion" and step.consumer == "nickname-finance-dept"
    up = step.upgrade
    assert 'ALTER TABLE "public"."aprobacion" ENABLE ROW LEVEL SECURITY;' in up
    assert 'ALTER TABLE "public"."aprobacion" FORCE ROW LEVEL SECURITY;' in up
    assert [(s.role, s.company_id) for s in FIN.roles] == [
        (company_role("nickname-finance-dept", c), c) for c in (1, 2, 3, 4, 12, 13)]
    assert up.count("CREATE POLICY") == 12 and "ARRAY[" not in up
    assert up.count(f'TO "{ROLE12}" USING {pred(12)} WITH CHECK {pred(12)};') == 2
    assert "NOT rolbypassrls" in up and "a.attnotnull" in up and "c.relowner" in up
    assert up.index("DO $nk_rls$") < up.index("ENABLE ROW LEVEL SECURITY")  # guarda antes de tocar


def test_ventas_onne_cuatro_tablas_solo_sociedad_1():
    onne = [s for s in plan() if s.consumer == "nickname-onne-sales-agent"]
    assert [s.version.rsplit("__", 1)[1] for s in onne] == [
        "collab_payment_link_command", "collab_supplier_invoice_command",
        "collab_campaign_command", "collab_master_data_handoff_command"]
    for s in onne:
        assert s.upgrade.count('TO "nk_agent_nickname_onne_sales_agent__c1" USING ' + pred(1)) == 2
        assert s.upgrade.count("CREATE POLICY") == 2


def test_variar_la_sesion_no_acredita_otra_sociedad():
    # El rol de 12 solo tiene el predicado de 12: con nk.company_id=2 no casa ninguna fila.
    up = upgrade_sql(FIN)
    role_lines = [line for line in up.splitlines() if f'TO "{ROLE12}"' in line]
    assert role_lines and all(pred(12) in line and pred(2) not in line for line in role_lines)
    other = dataclasses.replace(FIN, table="otra", roles=(RoleScope(ROLE12, 2),))
    with pytest.raises(RlsContractError):
        plan((FIN, other))


def test_plan_no_concede_privilegios_ni_crea_roles():
    for step in plan():
        text = (step.upgrade + step.downgrade).upper()
        for word in ("GRANT", "REVOKE", "CREATE ROLE", "ALTER ROLE", "SET ROLE", "ALTER DEFAULT PRIVILEGES"):
            assert word not in text


def test_bajada_restaura_el_estado_previo_declarado():
    down = plan()[0].downgrade
    assert down.count("DROP POLICY") == 12
    assert "NO FORCE ROW LEVEL SECURITY" in down and "DISABLE ROW LEVEL SECURITY" in down
    ya_activa = dataclasses.replace(FIN, prior_rls_enabled=True)
    assert "DISABLE" not in downgrade_sql(ya_activa)
    assert "c.relrowsecurity = true" in upgrade_sql(ya_activa)


def test_room_service_y_pbs_nunca_se_acreditan():
    for cid in (8, 14):
        with pytest.raises(RlsContractError):
            upgrade_sql(dataclasses.replace(FIN, roles=(RoleScope(company_role("x", cid), cid),)))


def test_sin_contrato_falla_cerrado():
    with pytest.raises(RlsContractError):
        plan(())
    for bad in ({"roles": ()}, {"source": ""}, {"schema": "auth"}, {"roles": (RoleScope("service_role", 2),)},
                {"roles": (RoleScope(ROLE12, True),)}, {"table": 'aprobacion"; DROP TABLE x; --'}):
        with pytest.raises(RlsContractError):
            upgrade_sql(dataclasses.replace(FIN, **bad))


def test_huella_estable_y_tabla_repetida_rechazada():
    assert plan()[0].digest == plan()[0].digest
    with pytest.raises(RlsContractError):
        plan(CONTRACTS_V1 + CONTRACTS_V1[:1])


def test_contrato_de_ejemplo_con_dos_roles():
    c = TableContract("x", "s", "t", (RoleScope("nk_a", 12), RoleScope("nk_b", 2)), "src")
    assert upgrade_sql(c).count("CREATE POLICY") == 4 and downgrade_sql(c).count("DROP POLICY") == 4
