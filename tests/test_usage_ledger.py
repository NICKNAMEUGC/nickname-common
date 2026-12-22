"""UsageLedger: libro persistente de intentos LLM (S0.2a). Todo offline y en tmp_path.

Importes e identidades son ficticios. Los procesos hijos son intérpretes reales
sobre el mismo fichero; las caídas son `os._exit` justo antes o después del COMMIT.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from nickname_common import llm, usage_ledger
from nickname_common.budget import BudgetBlockedReason, BudgetExhausted, BudgetGuard, BudgetStore
from nickname_common.fingerprint import fingerprint
from nickname_common.models import CostSource, LLMOutcome, LLMUsageEventV1
from nickname_common.usage_ledger import AttemptState, UnresolvedAttempt, UsageLedger, UsageLedgerError

REPO = Path(__file__).resolve().parents[1]
SERVICE = "servicio-prueba"
PROVIDER = "openrouter:google"
RUN = uuid.UUID(int=1).hex
JAN = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
FEB = datetime(2027, 2, 1, tzinfo=timezone.utc)


def attempt_id(n: int) -> str:
    return uuid.UUID(int=1000 + n).hex


def event(cost=41, **changes) -> LLMUsageEventV1:
    fields = {
        "service": SERVICE, "job_id": "job", "run_id": RUN, "reason": "prueba",
        "provider": PROVIDER, "requested_model": "modelo-prueba", "outcome": LLMOutcome.SERVED,
        "input_tokens": 10, "output_tokens": 5, "cost_micros": cost,
        "cost_source": CostSource.UNAVAILABLE if cost is None else CostSource.PROVIDER_RESPONSE,
    }
    return LLMUsageEventV1(**{**fields, **changes})


@pytest.fixture
def path(tmp_path):
    return tmp_path / "uso.sqlite3"


@pytest.fixture
def ledger(path):
    return UsageLedger.create(path, service=SERVICE, currency="USD", first_period="2027-01")


def reopen(ledger, **changes) -> UsageLedger:
    fields = {"ledger_id": ledger.ledger_id, "service": SERVICE, "currency": "USD"}
    return UsageLedger(ledger._path, **{**fields, **changes})


def reserve(ledger, n=1, *, at=JAN, provider=PROVIDER, run_id=RUN) -> str:
    ledger.reserve(attempt_id(n), run_id=run_id, provider=provider, at=at)
    return attempt_id(n)


def rejected(code, function, *args, **kwargs) -> UsageLedgerError:
    with pytest.raises(UsageLedgerError) as info:
        function(*args, **kwargs)
    assert info.value.code == code
    assert str(info.value) == code
    assert info.value.__cause__ is None and info.value.__context__ is None
    return info.value


# --- Doble conteo -----------------------------------------------------------


def test_dos_llamadas_del_mismo_ciclo_suman_y_repetir_una_confirmacion_no(ledger):
    ledger.settle(reserve(ledger, 1), event(41))
    for _ in range(2):  # misma confirmación tras reabrir: sigue siendo una llamada
        again = reopen(ledger)
        assert again.settle(attempt_id(1), event(41)) is AttemptState.COST_KNOWN
        assert again.month_used_micros(JAN) == 41

    other = reopen(ledger)  # mismo run_id e importe, otro intento: otra llamada
    other.settle(reserve(other, 2), event(41))
    assert reopen(ledger).month_used_micros(JAN) == 82


@pytest.mark.parametrize("changed", [
    event(42), event(0), event(None), event(41, cost_source=CostSource.CATALOG),
    event(41, outcome=LLMOutcome.CONTENT_ERROR), event(41, output_tokens=6),
    event(41, requested_model="otro"), event(41, provider="google-direct"),
    event(41, run_id=uuid.UUID(int=2).hex),
])
def test_confirmacion_distinta_se_rechaza_y_conserva_la_original(ledger, changed):
    ledger.settle(reserve(ledger), event(41))
    rejected("attempt_conflict", ledger.settle, attempt_id(1), changed)
    assert ledger.settle(attempt_id(1), event(41)) is AttemptState.COST_KNOWN
    assert ledger.month_used_micros(JAN) == 41


def test_una_identidad_reservada_no_autoriza_otra_llamada(ledger):
    reserve(ledger)
    rejected("attempt_already_reserved", reserve, reopen(ledger))
    rejected("attempt_conflict", reserve, ledger, at=FEB)
    rejected("attempt_conflict", reserve, ledger, provider="google-direct")
    rejected("attempt_conflict", reserve, ledger, run_id=uuid.UUID(int=2).hex)
    assert ledger.month_usage(JAN).pending == 1


def test_un_importe_suelto_o_sin_reserva_no_entra(ledger):
    rejected("attempt_not_reserved", ledger.settle, attempt_id(1), event())
    reserve(ledger)
    for amount in (41, None, {"cost_micros": 41}):
        rejected("invalid_event", ledger.settle, attempt_id(1), amount)
    assert ledger.month_usage(JAN).pending == 1


# --- Certeza ----------------------------------------------------------------


def test_un_mes_sin_eventos_no_es_un_cero_acreditado(ledger):
    empty = ledger.month_usage(JAN)
    assert (empty.used_micros, empty.cost_known, empty.pending) == (None, 0, 0)
    rejected("month_without_events", ledger.month_used_micros, JAN)

    ledger.settle(reserve(ledger), event(0))
    zero = ledger.month_usage(JAN)
    assert (zero.used_micros, zero.cost_known) == (0, 1)
    assert ledger.month_used_micros(JAN) == 0
    assert ledger.unresolved() == ()


def test_el_cero_de_enero_no_acredita_febrero(ledger):
    ledger.settle(reserve(ledger, 1), event(0))
    rejected("month_without_events", ledger.month_used_micros, FEB)
    reserve(ledger, 2, at=FEB)  # primer intento del mes: deja de estar vacío, pero no es cierto
    rejected("reconciliation_required", ledger.month_used_micros, FEB)
    ledger.settle(attempt_id(2), event(5))
    assert (ledger.month_used_micros(JAN), ledger.month_used_micros(FEB)) == (0, 5)


@pytest.mark.parametrize("closing, state", [
    (None, AttemptState.PENDING),
    (event(None), AttemptState.COST_UNKNOWN),
    (event(None, outcome=LLMOutcome.CONTENT_ERROR), AttemptState.COST_UNKNOWN),
    (event(None, outcome=LLMOutcome.TIMEOUT), AttemptState.OUTCOME_UNCERTAIN),
    (event(None, outcome=LLMOutcome.TRANSPORT_ERROR), AttemptState.OUTCOME_UNCERTAIN),
    (event(7, outcome=LLMOutcome.TIMEOUT), AttemptState.OUTCOME_UNCERTAIN),
])
def test_lo_incierto_persiste_y_bloquea_su_mes(ledger, closing, state):
    ledger.settle(reserve(ledger, 1), event(41))
    reserve(ledger, 2)
    if closing is not None:
        assert ledger.settle(attempt_id(2), closing) is state
    again = reopen(ledger)
    usage = again.month_usage(JAN)
    assert usage.used_micros is None  # el parcial conocido no se ofrece como total
    assert (usage.cost_known, getattr(usage, state.value)) == (1, 1)
    rejected("reconciliation_required", again.month_used_micros, JAN)
    assert again.unresolved() == (UnresolvedAttempt(attempt_id(2), "2027-01", state),)
    again.settle(reserve(again, 3, at=FEB), event(5))
    assert again.month_used_micros(FEB) == 5  # lo incierto de enero no bloquea febrero


def test_bloqueo_presupuestario_no_es_una_llamada(ledger):
    reserve(ledger)
    blocked = LLMUsageEventV1.budget_blocked(
        service=SERVICE, job_id="job", run_id=RUN, reason="prueba", requested_model="modelo")
    rejected("call_not_made", ledger.settle, attempt_id(1), blocked)
    assert ledger.month_usage(JAN).pending == 1


# --- Evento mutado durante el cierre ----------------------------------------


@pytest.mark.parametrize("changes", [
    {"cost_micros": True},
    {"cost_micros": 42},
    {"outcome": LLMOutcome.BUDGET_BLOCKED},
    {"cost_source": CostSource.CATALOG},
    {"cost_source": CostSource.UNAVAILABLE, "cost_micros": None},
    {"run_id": uuid.UUID(int=2).hex},
    {"provider": "google-direct"},
    {"service": "otro", "cost_currency": "EUR", "schema_version": 2},
    {"requested_model": "otro", "response_model": "otro", "input_tokens": 1,
     "cached_input_tokens": 1, "output_tokens": 1},
])
def test_se_guarda_lo_validado_aunque_el_evento_cambie_durante_la_huella(ledger, path, monkeypatch, changes):
    reserve(ledger)
    live = event(41)
    calculated = []

    def mutating(value):
        for name, new in changes.items():
            setattr(live, name, new)
        calculated.append(fingerprint(value))
        return calculated[-1]

    with monkeypatch.context() as patch:
        patch.setattr(usage_ledger, "fingerprint", mutating)
        assert ledger.settle(attempt_id(1), live) is AttemptState.COST_KNOWN
    assert len(calculated) == 1
    assert all(getattr(live, name) == new for name, new in changes.items())  # no se toca el original

    conn = sqlite3.connect(path)
    row = conn.execute("SELECT run_id, provider, outcome, cost_source, cost_micros, detail_digest FROM attempt")
    assert row.fetchall() == [(RUN, PROVIDER, "served", "provider_response", 41, calculated[0])]
    conn.close()
    again = reopen(ledger)
    assert again.month_used_micros(JAN) == 41
    assert again.settle(attempt_id(1), event(41)) is AttemptState.COST_KNOWN  # la original sigue siendo idéntica
    with pytest.raises(UsageLedgerError):
        again.settle(attempt_id(1), live)  # la mutada, no
    assert again.month_used_micros(JAN) == 41


def test_un_evento_valido_corregido_antes_del_cierre_usa_sus_valores_actuales(ledger):
    live = event(None)
    live.cost_micros, live.cost_source = 7, CostSource.CATALOG
    assert ledger.settle(reserve(ledger), live) is AttemptState.COST_KNOWN
    live.cost_micros = 99  # mutarlo después no altera lo guardado
    assert ledger.month_used_micros(JAN) == 7
    rejected("attempt_conflict", ledger.settle, attempt_id(1), live)


# --- Importes, ámbito y periodo ---------------------------------------------


@pytest.mark.parametrize("cost", [True, False, 1.25, 41.0, "41", -1, 2**63, None])
def test_importe_no_estricto_se_rechaza_sin_normalizar(ledger, cost):
    reserve(ledger)
    altered = event(41)
    altered.cost_micros = cost  # el evento es mutable: el libro no confía en su constructor
    rejected("invalid_cost", ledger.settle, attempt_id(1), altered)
    assert ledger.month_usage(JAN).pending == 1


def test_no_disponible_con_importe_y_tokens_no_enteros_se_rechazan(ledger):
    reserve(ledger)
    altered = event(None)
    altered.cost_micros = 0
    rejected("invalid_cost", ledger.settle, attempt_id(1), altered)
    rejected("invalid_tokens", ledger.settle, attempt_id(1), event(41, input_tokens=True))


def test_el_total_no_desborda(ledger):
    for n in (1, 2):
        ledger.settle(reserve(ledger, n), event(2**63 - 1))
    assert ledger.month_used_micros(JAN) == 2 * (2**63 - 1)


def test_cruce_de_servicio_y_moneda(ledger):
    reserve(ledger)
    rejected("event_scope_mismatch", ledger.settle, attempt_id(1), event(service="otro"))
    rejected("event_scope_mismatch", ledger.settle, attempt_id(1), event(cost_currency="EUR"))
    rejected("ledger_mismatch", reopen, ledger, service="otro")
    rejected("ledger_mismatch", reopen, ledger, currency="EUR")
    assert ledger.month_usage(JAN).pending == 1


def test_el_mes_es_el_utc_de_la_reserva(ledger):
    madrid = timezone(timedelta(hours=1))
    # 00:30 del 1 de febrero en Madrid es todavía enero en UTC.
    ledger.settle(reserve(ledger, 1, at=datetime(2027, 2, 1, 0, 30, tzinfo=madrid)), event(41))
    ledger.settle(reserve(ledger, 2, at=FEB), event(5))
    assert (ledger.month_used_micros(JAN), ledger.month_used_micros(FEB)) == (41, 5)
    rejected("invalid_at", reserve, ledger, 3, at=datetime(2027, 1, 1))
    rejected("invalid_at", ledger.month_usage, None)


def test_un_mes_no_cubierto_no_se_lee_como_cero(ledger):
    december = datetime(2026, 12, 31, tzinfo=timezone.utc)
    rejected("period_not_covered", ledger.month_used_micros, december)
    rejected("period_not_covered", ledger.month_usage, december)
    rejected("period_not_covered", reserve, ledger, at=december)


# --- Fichero ----------------------------------------------------------------


def test_alta_expresa_y_reapertura_son_distintas(tmp_path, path):
    rejected("ledger_unavailable", UsageLedger, path, ledger_id=RUN, service=SERVICE, currency="USD")
    assert not path.exists()
    fields = {"service": SERVICE, "currency": "USD", "first_period": "2027-01"}
    created = UsageLedger.create(path, **fields)
    created.settle(reserve(created), event(41))
    assert path.stat().st_mode & 0o777 == 0o600
    rejected("ledger_exists", UsageLedger.create, path, **fields)
    assert reopen(created).month_used_micros(JAN) == 41
    rejected("invalid_path", UsageLedger.create, "uso.sqlite3", **fields)
    for period in ("", "2027-13", "2027-00", "2027-1", "0000-01", None):
        rejected("invalid_first_period", UsageLedger.create, tmp_path / "b", **{**fields, "first_period": period})
    assert not (tmp_path / "b").exists()


def test_fichero_perdido_no_se_recrea(ledger, path):
    path.unlink()
    rejected("ledger_unavailable", ledger.month_used_micros, JAN)
    rejected("ledger_unavailable", reserve, ledger)
    rejected("ledger_unavailable", reopen, ledger)
    assert not path.exists()


def test_fichero_perdido_entre_la_comprobacion_y_la_conexion(ledger, path, monkeypatch):
    connect = sqlite3.connect

    def connect_late(*args, **kwargs):
        path.unlink()
        return connect(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", connect_late)
        rejected("ledger_unavailable", ledger.month_used_micros, JAN)
    assert not path.exists()


def test_fichero_reemplazado_por_otro_libro(ledger, path):
    ledger.settle(reserve(ledger), event(41))
    path.unlink()
    UsageLedger.create(path, service=SERVICE, currency="USD", first_period="2027-01")
    rejected("ledger_mismatch", ledger.month_used_micros, JAN)
    rejected("ledger_mismatch", reopen, ledger)


def test_reemplazo_durante_la_operacion(ledger, path, monkeypatch):
    class Swapper(sqlite3.Connection):
        def execute(self, sql, *args):
            cursor = super().execute(sql, *args)
            if sql == "COMMIT":
                content = path.read_bytes()
                path.rename(path.with_suffix(".viejo"))
                path.write_bytes(content)
                path.chmod(0o600)
            return cursor

    connect = sqlite3.connect
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, factory=Swapper, **k))
        rejected("ledger_replaced", reserve, ledger)


@pytest.mark.parametrize("content", [b"", b"esto no es una base de datos" * 200])
def test_fichero_incoherente(ledger, path, content):
    path.write_bytes(content)
    rejected("ledger_invalid", ledger.month_used_micros, JAN)


def test_pagina_danada(ledger, path):
    ledger.settle(reserve(ledger), event(41))
    data = bytearray(path.read_bytes())
    data[-4096:] = b"\xff" * 4096
    path.write_bytes(data)
    rejected("ledger_invalid", ledger.month_used_micros, JAN)


@pytest.mark.parametrize("damage", [
    "UPDATE attempt SET cost_micros = NULL",      # registro sin importe
    "UPDATE attempt SET cost_micros = -1",
    "UPDATE attempt SET period = '2027-13'",      # mes imposible
    "UPDATE attempt SET period = ''",             # mes ausente
    "UPDATE attempt SET outcome = 'inventado'",
    "UPDATE attempt SET cost_source = 'inventado'",
    "UPDATE ledger SET first_period = '2026-00'",
    "DELETE FROM ledger",
    "DROP TABLE attempt",
    "CREATE TABLE extra (x)",
])
def test_contenido_incoherente_no_se_lee_como_cero(ledger, path, damage):
    ledger.settle(reserve(ledger), event(41))
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA ignore_check_constraints=ON")
    conn.execute(damage)
    conn.commit()
    conn.close()
    rejected("ledger_invalid", ledger.month_used_micros, JAN)
    rejected("ledger_invalid", ledger.month_usage, JAN)


DECEMBER = datetime(2026, 12, 10, tzinfo=timezone.utc)


@pytest.fixture
def december(path):
    """Libro de diciembre: 41 en diciembre y 5 en enero, ambos ciertos."""
    ledger = UsageLedger.create(path, service=SERVICE, currency="USD", first_period="2026-12")
    ledger.settle(reserve(ledger, 1, at=DECEMBER), event(41))
    ledger.settle(reserve(ledger, 2, at=JAN), event(5))
    return ledger


def edit(path, statement):
    """Edita el fichero con los CHECK activos: el daño es válido para SQLite."""
    conn = sqlite3.connect(path)
    assert conn.execute(statement).rowcount == 1
    conn.commit()
    assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    conn.close()


@pytest.mark.parametrize("damage", [
    "provider = 'openrouter google'",
    "provider = ''",
    "attempt_id = ''",
    "attempt_id = upper(attempt_id)",
    "attempt_id = '00000000-0000-0000-0000-0000000003e9'",
    "run_id = ''",
    "run_id = 'ciclo'",
    "detail_digest = ''",
    "detail_digest = upper(detail_digest)",
    "detail_digest = substr(detail_digest, 2)",
    "outcome = 'budget_blocked', cost_source = 'unavailable', cost_micros = NULL",
    "outcome = 'budget_blocked'",
    "outcome = 'inventado'",
    "cost_source = 'inventado'",
    "period = '2026-11'",
    "period = '2026-13'",
    "period = '0000-01'",
    "period = '2026-12 '",
    "period = ''",
])
def test_una_fila_semanticamente_invalida_inutiliza_todo_el_libro(december, path, damage):
    reserve(december, 3, at=JAN)
    edit(path, f"UPDATE attempt SET {damage} WHERE cost_micros = 41")
    rejected("ledger_invalid", reopen, december)
    for at in (DECEMBER, JAN, FEB):  # también los meses que no contienen la fila dañada
        rejected("ledger_invalid", december.month_usage, at)
        rejected("ledger_invalid", december.month_used_micros, at)
        rejected("ledger_invalid", reserve, december, 4, at=at)
    rejected("ledger_invalid", december.settle, attempt_id(3), event(5))
    rejected("ledger_invalid", december.unresolved)
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT count(*), count(outcome) FROM attempt").fetchone() == (3, 2)
    conn.close()


def test_indice_desordenado_con_filas_validas(december, path):
    # Todas las filas pasan la validación, pero una búsqueda por identidad podría
    # no encontrar un intento ya reservado: solo lo ve integrity_check.
    data = path.read_bytes()
    assert data.count(attempt_id(1).encode()) == 1
    path.write_bytes(data.replace(attempt_id(1).encode(), b"f" * 32))
    rejected("ledger_invalid", december.month_used_micros, DECEMBER)
    rejected("ledger_invalid", reserve, december, 3)


@pytest.mark.parametrize("first_period", ["2027-01", "2026-13", "0000-01", ""])
def test_cobertura_incoherente_con_los_intentos_guardados(december, path, first_period):
    edit(path, f"UPDATE ledger SET first_period = '{first_period}'")
    rejected("ledger_invalid", reopen, december)
    rejected("ledger_invalid", december.month_used_micros, JAN)
    rejected("ledger_invalid", reserve, december, 3, at=JAN)


def test_el_libro_integro_reabre_con_todos_los_estados(december):
    for n, closing in enumerate((
        event(0), event(None), event(None, outcome=LLMOutcome.TIMEOUT),
        event(7, outcome=LLMOutcome.TRANSPORT_ERROR), event(3, cost_source=CostSource.CATALOG),
        event(None, outcome=LLMOutcome.CONTENT_ERROR),
    ), start=3):
        december.settle(reserve(december, n, at=FEB), closing)
    reserve(december, 9, at=FEB)
    again = reopen(december)
    usage = again.month_usage(FEB)
    assert (usage.cost_known, usage.cost_unknown, usage.outcome_uncertain, usage.pending) == (2, 2, 2, 1)
    assert (again.month_used_micros(DECEMBER), again.month_used_micros(JAN)) == (41, 5)


def test_ni_nulo_ni_decimal_caben_en_el_esquema(ledger, path):
    ledger.settle(reserve(ledger), event(41))
    conn = sqlite3.connect(path)
    for damage in ("period = NULL", "cost_micros = 1.25", "cost_micros = 'x'"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"UPDATE attempt SET {damage}")
    conn.close()
    assert ledger.month_used_micros(JAN) == 41


def test_el_fichero_debe_ser_privado(ledger, path, tmp_path):
    path.chmod(0o640)
    rejected("ledger_not_private", ledger.month_used_micros, JAN)
    path.chmod(0o600)
    tmp_path.chmod(0o770)
    rejected("ledger_not_private", ledger.month_used_micros, JAN)
    tmp_path.chmod(0o700)
    real = path.rename(tmp_path / "real")
    path.symlink_to(real)
    rejected("ledger_not_private", ledger.month_used_micros, JAN)


def test_ni_el_fichero_ni_los_errores_llevan_texto_del_llamante(ledger, path):
    private = "persona@example.com"
    for field in ("attempt_id", "run_id", "provider"):
        fields = {"attempt_id": attempt_id(1), "run_id": RUN, "provider": PROVIDER, field: private}
        rejected(f"invalid_{field}", ledger.reserve, fields.pop("attempt_id"), at=JAN, **fields)
    reserve(ledger)
    rejected("event_scope_mismatch", ledger.settle, attempt_id(1), event(service=private))
    ledger.settle(attempt_id(1), event(reason=private, job_id=private, requested_model=private))
    assert private.encode() not in path.read_bytes()


# --- Procesos ---------------------------------------------------------------

CHILD = """
import json, os, sqlite3, sys
from datetime import datetime
from nickname_common.models import LLMUsageEventV1
from nickname_common.usage_ledger import UsageLedger, UsageLedgerError

job = json.loads(sys.argv[1])
ledger = UsageLedger(job["path"], ledger_id=job["ledger_id"], service=job["service"], currency="USD")

class Crash(sqlite3.Connection):
    def execute(self, sql, *args):
        if sql == "COMMIT":
            if job["crash"] == "after":
                super().execute(sql)
            os._exit(9)
        return super().execute(sql, *args)

if job.get("crash"):
    connect = sqlite3.connect
    sqlite3.connect = lambda *a, **k: connect(*a, factory=Crash, **k)

print("listo", flush=True)
sys.stdin.readline()
codes = []
for step in job["steps"]:
    try:
        if "event" in step:
            ledger.settle(step["id"], LLMUsageEventV1(**step["event"]))
        else:
            ledger.reserve(step["id"], run_id=step["run_id"], provider=step["provider"],
                           at=datetime.fromisoformat(step["at"]))
        codes.append("ok")
    except UsageLedgerError as exc:
        codes.append(exc.code)
print(json.dumps(codes), flush=True)
"""


def reserve_step(n):
    return {"id": attempt_id(n), "run_id": RUN, "provider": PROVIDER, "at": JAN.isoformat()}


def settle_step(n, cost=41):
    return {"id": attempt_id(n), "event": event(cost).to_dict()}


def run_children(ledger, *jobs, crash=None):
    """Lanza un proceso por lista de pasos y les da la salida a la vez."""
    children = []
    try:
        for steps in jobs:
            job = {"path": str(ledger._path), "ledger_id": ledger.ledger_id, "service": SERVICE,
                   "steps": steps, "crash": crash}
            children.append(subprocess.Popen(
                [sys.executable, "-c", CHILD, json.dumps(job)], cwd=REPO, text=True,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                env={**os.environ, "PYTHONPATH": str(REPO)}))
        for child in children:
            assert child.stdout.readline() == "listo\n"
        for child in children:
            child.stdin.write("ya\n")
            child.stdin.flush()
        outputs = [child.communicate(timeout=60)[0] for child in children]
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
    if crash:
        assert [child.returncode for child in children] == [9] * len(children)
        return []
    assert [child.returncode for child in children] == [0] * len(children)
    return [json.loads(output) for output in outputs]


def test_dos_procesos_no_pierden_ni_duplican(ledger):
    first = [step for n in range(20) for step in (reserve_step(n), settle_step(n))]
    second = [step for n in range(20, 40) for step in (reserve_step(n), settle_step(n))]
    assert run_children(ledger, first, second) == [["ok"] * 40] * 2
    assert ledger.month_usage(JAN).cost_known == 40
    assert ledger.month_used_micros(JAN) == 40 * 41


def test_dos_procesos_compiten_por_los_mismos_intentos(ledger):
    steps = [reserve_step(n) for n in range(20)]
    one, two = run_children(ledger, steps, steps)
    # Cada identidad la gana exactamente uno: solo ese puede llamar.
    assert all(sorted(pair) == ["attempt_already_reserved", "ok"] for pair in zip(one, two))

    one, two = run_children(ledger, *[[settle_step(n, cost) for n in range(20)] for cost in (41, 43)])
    assert all(sorted(pair) == ["attempt_conflict", "ok"] for pair in zip(one, two))
    assert ledger.month_used_micros(JAN) == sum(41 if code == "ok" else 43 for code in one)


def test_caida_al_reservar(ledger):
    run_children(ledger, [reserve_step(1)], crash="before")
    assert ledger.month_usage(JAN).pending == 0  # no consta: aún no se había llamado
    run_children(ledger, [reserve_step(1)], crash="after")
    rejected("attempt_already_reserved", reserve, reopen(ledger))
    rejected("reconciliation_required", ledger.month_used_micros, JAN)


@pytest.mark.parametrize("crash, pending", [("before", 1), ("after", 0)])
def test_caida_al_confirmar_se_recupera_repitiendo_el_evento(ledger, crash, pending):
    reserve(ledger)
    run_children(ledger, [settle_step(1)], crash=crash)
    again = reopen(ledger)
    assert again.month_usage(JAN).pending == pending
    assert len(again.unresolved()) == pending
    again.settle(attempt_id(1), event(41))
    assert again.month_used_micros(JAN) == 41


# --- Relación con lo existente ----------------------------------------------


def test_no_es_un_budget_store_y_el_guard_falla_en_cerrado(ledger):
    assert not isinstance(ledger, BudgetStore)
    guard = BudgetGuard(store=ledger, month_limit_micros=1_000)
    with pytest.raises(BudgetExhausted) as info:
        guard.check_before_call()
    assert info.value.reason is BudgetBlockedReason.STORE_UNAVAILABLE


def test_el_ejemplo_de_claude_md_funciona_y_no_se_autoriza_a_si_mismo(tmp_path, monkeypatch):
    section = (REPO / "CLAUDE.md").read_text(encoding="utf-8").split("## Libro de uso persistente", 1)[1]
    example = section.split("```python\n", 1)[1].split("```", 1)[0]
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    names = {}
    exec(compile(example, "CLAUDE.md", "exec"), names)
    book, check, january = names["ledger"], names["comprobar_margen"], names["enero"]
    february = datetime(2027, 2, 1, tzinfo=timezone.utc)
    assert book.month_used_micros(january) == 82
    rejected("month_without_events", check, "otro", february, None)
    rejected("month_without_events", check, "otro", february, "intento-autorizado")
    check("autorizado", february, "autorizado")
    with pytest.raises(RuntimeError, match="tope"):  # con gasto cierto, la autorización no exime
        monkeypatch.setitem(names, "TOPE_MICROS", book.month_used_micros(january))
        check("autorizado", january, "autorizado")


def test_nada_lo_importa_por_defecto():
    code = (
        "import sys, nickname_common, nickname_common.budget, nickname_common.llm, nickname_common.models;"
        "assert 'nickname_common.usage_ledger' not in sys.modules and 'sqlite3' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], cwd=REPO, check=True)


def _complete(monkeypatch, http_post):
    for name in list(os.environ):
        if name.startswith("NK_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv(llm.ROUTER_KEY_ENV, "doble")
    monkeypatch.setenv(llm.GEMINI_KEY_ENV, "doble")
    return llm.complete_for(
        "clasificacion_masiva", [{"role": "user", "content": "x"}], guard=None,
        budget_exempt="prueba-offline", http_post=http_post, service=SERVICE, run_id=RUN,
    ).usage_event


def test_evento_real_de_complete_for_sirve_si_hubo_un_solo_intento(ledger, monkeypatch):
    def google(url, headers, body, timeout):
        return 200, json.dumps({
            "candidates": [{"content": {"parts": [{"text": "ok"}]}}],
            "usageMetadata": {"promptTokenCount": 700, "candidatesTokenCount": 300}})

    usage = _complete(monkeypatch, google)
    ledger.settle(reserve(ledger, provider="google-direct"), usage)
    assert ledger.month_used_micros(JAN) == usage.cost_micros > 0


def test_limite_el_evento_de_una_cascada_no_cubre_el_intento_fallido(ledger, monkeypatch):
    def google_down(url, headers, body, timeout):
        if "googleapis" in url:
            raise TimeoutError
        return 200, json.dumps({"choices": [{"message": {"content": "ok"}}], "usage": {"cost": 0.000041}})

    usage = _complete(monkeypatch, google_down)
    assert (usage.provider, usage.cost_micros) == (PROVIDER, 41)
    reserve(ledger, provider="google-direct")
    rejected("attempt_conflict", ledger.settle, attempt_id(1), usage)
    rejected("reconciliation_required", ledger.month_used_micros, JAN)
