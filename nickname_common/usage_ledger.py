"""
UsageLedger — libro persistente y OPTATIVO de eventos de uso LLM (SQLite, stdlib).

Nadie lo importa ni lo usa por defecto. Guarda una fila por INTENTO de red y
proyecta el gasto del mes desde esas filas: no existe un acumulado al que se
pueda sumar un importe suelto.

    alta (una vez, a mano)   UsageLedger.create(ruta, service=..., currency=..., first_period=...)
    reapertura (el servicio) UsageLedger(ruta, ledger_id=..., service=..., currency=...)
    antes de cada intento    ledger.reserve(attempt_id, run_id=..., provider=..., at=...)
      o, con tope atómico    ledger.reserve_within_limit(attempt_id, ..., month_limit_micros=..., max_cost_micros=...)
    con el evento completo   ledger.settle(attempt_id, evento)
    gasto cierto del mes     ledger.month_used_micros(at)   # lanza si está vacío o sin conciliar

Decisiones:
  - La reapertura NUNCA crea el fichero. `ledger_id` nace en el alta y se guarda
    FUERA del fichero: si este falta o es otro, se falla en cerrado. Una ruta no
    acredita que haya un volumen persistente detrás.
  - `attempt_id` es la identidad (UUID por intento). `run_id` se comprueba, pero
    no identifica: un mismo ciclo puede hacer varias llamadas.
  - El periodo es el mes UTC de la reserva; un cierre posterior no lo mueve.
  - Toda operación valida antes TODAS las filas: una inválida, aunque sea de otro
    mes, impide leer un saldo y reservar.
  - Un mes sin eventos no acredita gasto cero. Autorizar su primer intento es
    ajeno al libro, que no autoriza ni guarda topes. `reserve` no comprueba
    ninguno; `reserve_within_limit` comprueba el que recibe en cada llamada.
  - Un cierre idéntico no cambia nada; uno distinto se rechaza y queda el original.
  - No se guardan `reason`, `job_id` ni modelos (de estos y de los tokens, solo una
    huella para detectar discrepancias). Los errores llevan un código fijo, sin
    valores, rutas ni la excepción original.

NO es un `BudgetStore`: ver «Libro de uso persistente» en CLAUDE.md.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sqlite3
import stat
import uuid
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from enum import Enum
from pathlib import Path
from typing import TypeVar

from nickname_common.fingerprint import fingerprint
from nickname_common.models.llm_usage import CostSource, LLMOutcome, LLMUsageEventV1

_T = TypeVar("_T")

_BUSY_TIMEOUT_S = 10.0
_MAX_INTEGER = 2**63 - 1  # entero máximo de SQLite

_UUID = re.compile(r"[0-9a-f]{8}(-?)[0-9a-f]{4}\1[0-9a-f]{4}\1[0-9a-f]{4}\1[0-9a-f]{12}")
_SERVICE = re.compile(r"(?=.{1,64}\Z)[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*")
# Etiquetas de LLMResult.provider («openrouter:google», «anthropic-direct»). Sin
# dígitos ni «@»: no cabe una clave, un teléfono ni una dirección.
_PROVIDER = re.compile(r"(?=.{1,40}\Z)[a-z]+(?:[:-][a-z]+)*")
_CURRENCY = re.compile(r"[A-Z]{3}")
_PERIOD = re.compile(r"(?!0000)[0-9]{4}-(?:0[1-9]|1[0-2])")
_STORED_ID = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")

# El esquema se compara literalmente al abrir: hace también de versión. Sus CHECK
# son un mínimo; la validez de cada fila la decide `_check_attempt`.
_SCHEMA = {
    "ledger": """CREATE TABLE ledger (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    ledger_id TEXT NOT NULL,
    service TEXT NOT NULL,
    currency TEXT NOT NULL,
    first_period TEXT NOT NULL
) STRICT""",
    "attempt": """CREATE TABLE attempt (
    attempt_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    period TEXT NOT NULL,
    outcome TEXT,
    cost_source TEXT,
    cost_micros INTEGER CHECK (cost_micros >= 0),
    detail_digest TEXT,
    CHECK ((outcome IS NULL) = (cost_source IS NULL)),
    CHECK ((outcome IS NULL) = (detail_digest IS NULL)),
    CHECK ((cost_source IS NULL OR cost_source = 'unavailable') = (cost_micros IS NULL))
) STRICT, WITHOUT ROWID""",
}


class UsageLedgerError(RuntimeError):
    """Operación rechazada o libro no fiable. `code` es una constante del módulo.

    Libro: `ledger_exists`, `ledger_unavailable` (falta, ocupado o ilegible),
    `ledger_not_private`, `ledger_invalid`, `ledger_mismatch` (otro libro,
    servicio o moneda), `ledger_replaced` (cambió durante la operación).
    Entrada: `invalid_<campo>`, `call_not_made`, `event_scope_mismatch`.
    Intento: `attempt_already_reserved`, `attempt_not_reserved`, `attempt_conflict`.
    Lectura: `period_not_covered`, `month_without_events`, `reconciliation_required`.
    Margen (`reserve_within_limit`, además de los anteriores): `period_mismatch`,
    `currency_mismatch`, `opening_mismatch`, `month_already_opened`, `month_limit_exceeded`.
    """

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class AttemptState(str, Enum):
    PENDING = "pending"  # reservado sin evento: en curso o caído, el libro no lo distingue
    COST_KNOWN = "cost_known"  # incluye un coste 0 informado
    COST_UNKNOWN = "cost_unknown"  # hubo respuesta, sin coste ni precio
    OUTCOME_UNCERTAIN = "outcome_uncertain"  # timeout o transporte: pudo facturarse


@dataclass(frozen=True)
class MonthUsage:
    """Intentos REGISTRADOS del mes. `used_micros` es None si no hay ninguno o si
    alguno no tiene coste cierto; 0 solo si hay intentos y todos acreditan 0."""

    period: str
    currency: str
    used_micros: int | None
    cost_known: int
    cost_unknown: int
    outcome_uncertain: int
    pending: int


@dataclass(frozen=True)
class UnresolvedAttempt:
    attempt_id: str
    period: str
    state: AttemptState


def _match(pattern: re.Pattern[str], value: object, code: str) -> str:
    if type(value) is not str or pattern.fullmatch(value) is None:
        raise UsageLedgerError(code)
    return value


def _opaque_id(value: object, code: str) -> str:
    return _match(_UUID, value, code).replace("-", "")


def _utc_period(at: object) -> str:
    if not isinstance(at, datetime) or at.utcoffset() is None:
        raise UsageLedgerError("invalid_at")
    utc = at.astimezone(timezone.utc)
    return f"{utc.year:04d}-{utc.month:02d}"


def _fixed_utc_period(at: object) -> str:
    """`_utc_period` con una sola lectura del desfase: un tzinfo puede responder
    distinto cada vez. Solo para `reserve_within_limit`; las demás vías no cambian."""
    offset = at.utcoffset() if isinstance(at, datetime) else None
    if offset is None:
        raise UsageLedgerError("invalid_at")
    return _utc_period(at.replace(tzinfo=timezone(offset)))


def _is_amount(value: object) -> bool:
    return type(value) is int and 0 <= value <= _MAX_INTEGER  # type() excluye bool


def _cost_matches(source: CostSource, cost: object) -> bool:
    return cost is None if source is CostSource.UNAVAILABLE else _is_amount(cost)


def _check_attempt(row: tuple, first_period: str) -> None:
    """Exige a una fila guardada lo mismo que `reserve` y `settle` exigen al escribirla."""
    attempt_id, run_id, provider, period, *closing = row
    _match(_STORED_ID, attempt_id, "ledger_invalid")
    _match(_STORED_ID, run_id, "ledger_invalid")
    _match(_PROVIDER, provider, "ledger_invalid")
    _match(_PERIOD, period, "ledger_invalid")
    if period < first_period:
        raise UsageLedgerError("ledger_invalid")
    if closing == [None] * 4:
        return
    outcome, source, cost, digest = closing
    _match(_DIGEST, digest, "ledger_invalid")
    # Un valor fuera de los enum es ValueError, que `_guarded` traduce a ledger_invalid.
    if LLMOutcome(outcome) is LLMOutcome.BUDGET_BLOCKED or not _cost_matches(CostSource(source), cost):
        raise UsageLedgerError("ledger_invalid")


def _state(outcome: str | None, cost_source: str | None) -> AttemptState:
    if outcome is None:
        return AttemptState.PENDING
    if LLMOutcome(outcome) in (LLMOutcome.TIMEOUT, LLMOutcome.TRANSPORT_ERROR):
        return AttemptState.OUTCOME_UNCERTAIN
    if CostSource(cost_source) is CostSource.UNAVAILABLE:
        return AttemptState.COST_UNKNOWN
    return AttemptState.COST_KNOWN


def _guarded(operation: Callable[[], _T]) -> _T:
    """Traduce los fallos a un código. Relanza fuera del `except` para que ni
    `__context__` conserve la excepción original (puede llevar la ruta)."""
    try:
        return operation()
    except UsageLedgerError as exc:
        code = exc.code
    except FileExistsError:
        code = "ledger_exists"
    except (OSError, sqlite3.OperationalError):
        code = "ledger_unavailable"
    except (sqlite3.Error, ValueError):
        code = "ledger_invalid"
    raise UsageLedgerError(code)


def _check_private_directory(path: Path) -> None:
    if stat.S_IMODE(os.stat(path.parent).st_mode) & 0o022:
        raise UsageLedgerError("ledger_not_private")


def _file_identity(path: Path) -> tuple[int, int]:
    _check_private_directory(path)
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise UsageLedgerError("ledger_not_private")
    return info.st_dev, info.st_ino


def _connect(path: Path) -> sqlite3.Connection:
    # mode=rw: SQLite no crea el fichero si falta.
    conn = sqlite3.connect(
        f"{path.as_uri()}?mode=rw", uri=True, timeout=_BUSY_TIMEOUT_S, isolation_level=None
    )
    conn.execute("PRAGMA synchronous=EXTRA")
    return conn


class UsageLedger:
    """Libro de UN servicio en UNA moneda. El constructor solo reabre."""

    def __init__(self, path: str | Path, *, ledger_id: str, service: str, currency: str) -> None:
        self._path = Path(path)
        if not self._path.is_absolute():
            raise UsageLedgerError("invalid_path")
        self.ledger_id = _opaque_id(ledger_id, "invalid_ledger_id")
        self.service = _match(_SERVICE, service, "invalid_service")
        self.currency = _match(_CURRENCY, currency, "invalid_currency")
        self._transaction(lambda conn, first_period: None)

    @classmethod
    def create(
        cls, path: str | Path, *, service: str, currency: str, first_period: str
    ) -> UsageLedger:
        """Alta expresa, una sola vez; falla si la ruta ya existe. No llamarla al arrancar.

        `first_period` («AAAA-MM») es el primer mes que el libro cubre ENTERO: en
        un servicio que ya gastó este mes, el siguiente. Guardar `ledger_id`
        fuera del fichero. Un alta interrumpida deja un fichero inválido que no
        se abre ni se pisa.
        """
        target = Path(path)
        if not target.is_absolute():
            raise UsageLedgerError("invalid_path")
        row = (
            1,
            uuid.uuid4().hex,
            _match(_SERVICE, service, "invalid_service"),
            _match(_CURRENCY, currency, "invalid_currency"),
            _match(_PERIOD, first_period, "invalid_first_period"),
        )

        def build() -> None:
            _check_private_directory(target)
            os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
            with closing(_connect(target)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                for statement in _SCHEMA.values():
                    conn.execute(statement)
                conn.execute("INSERT INTO ledger VALUES (?, ?, ?, ?, ?)", row)
                conn.execute("COMMIT")

        _guarded(build)
        return cls(target, ledger_id=row[1], service=service, currency=currency)

    def reserve(self, attempt_id: str, *, run_id: str, provider: str, at: datetime) -> None:
        """Registra la identidad ANTES de salir a la red. Si lanza, no se llama.

        Una identidad ya reservada lanza siempre: otro proceso, o este antes de
        caer, pudo haber hecho ya la llamada.
        """
        attempt = _opaque_id(attempt_id, "invalid_attempt_id")
        run = _opaque_id(run_id, "invalid_run_id")
        _match(_PROVIDER, provider, "invalid_provider")
        self._insert_attempt(attempt, run, provider, _utc_period(at))

    def reserve_within_limit(
        self,
        attempt_id: str,
        *,
        run_id: str,
        provider: str,
        at: datetime,
        period: str,
        currency: str,
        month_limit_micros: int,
        max_cost_micros: int,
        opening_attempt_id: str | None = None,
    ) -> None:
        """Como `reserve`, pero comprueba el margen en la MISMA transacción. Si lanza, no se llama.

        Admite si el gasto cierto del mes más `max_cost_micros` no supera
        `month_limit_micros` (igualdad permitida). Exige que TODO el libro, no solo
        el mes, esté conciliado: hay como mucho un intento en curso. `period`
        («AAAA-MM») y `currency` deben coincidir con `at` y con el libro.

        `opening_attempt_id` es la referencia externa al primer intento de un mes
        vacío: debe ser este mismo intento y solo sirve mientras el mes siga vacío.
        El libro no acredita su autoridad ni su vigencia, ni que el máximo sea real.
        """
        attempt = _opaque_id(attempt_id, "invalid_attempt_id")
        if _match(_PERIOD, period, "invalid_period") != _fixed_utc_period(at):
            raise UsageLedgerError("period_mismatch")
        if _match(_CURRENCY, currency, "invalid_currency") != self.currency:
            raise UsageLedgerError("currency_mismatch")
        if not _is_amount(month_limit_micros) or month_limit_micros == 0:
            raise UsageLedgerError("invalid_month_limit")
        if not _is_amount(max_cost_micros) or max_cost_micros == 0:
            raise UsageLedgerError("invalid_max_cost")
        opening = opening_attempt_id is not None
        if opening and _opaque_id(opening_attempt_id, "invalid_opening_attempt_id") != attempt:
            raise UsageLedgerError("opening_mismatch")
        run = _opaque_id(run_id, "invalid_run_id")
        _match(_PROVIDER, provider, "invalid_provider")

        def admit(conn: sqlite3.Connection) -> None:
            rows = conn.execute(
                "SELECT period, outcome, cost_source, cost_micros FROM attempt"
            ).fetchall()
            if any(_state(o, s) is not AttemptState.COST_KNOWN for _, o, s, _ in rows):
                raise UsageLedgerError("reconciliation_required")
            costs = [cost for saved_period, _, _, cost in rows if saved_period == period]
            if opening and costs:
                raise UsageLedgerError("month_already_opened")
            if not opening and not costs:
                raise UsageLedgerError("month_without_events")
            if sum(costs) + max_cost_micros > month_limit_micros:
                raise UsageLedgerError("month_limit_exceeded")

        self._insert_attempt(attempt, run, provider, period, admit)

    def _insert_attempt(
        self,
        attempt: str,
        run: str,
        provider: str,
        period: str,
        admit: Callable[[sqlite3.Connection], None] | None = None,
    ) -> None:
        """Recibe valores ya validados; no los recalcula, para registrar lo mismo que se admitió."""

        def insert(conn: sqlite3.Connection, first_period: str) -> None:
            if period < first_period:
                raise UsageLedgerError("period_not_covered")
            saved = conn.execute(
                "SELECT run_id, provider, period FROM attempt WHERE attempt_id = ?", (attempt,)
            ).fetchone()
            if saved is not None:
                same = saved == (run, provider, period)
                raise UsageLedgerError("attempt_already_reserved" if same else "attempt_conflict")
            if admit is not None:
                admit(conn)
            conn.execute(
                "INSERT INTO attempt (attempt_id, run_id, provider, period) VALUES (?, ?, ?, ?)",
                (attempt, run, provider, period),
            )

        self._transaction(insert)

    def settle(self, attempt_id: str, event: LLMUsageEventV1) -> AttemptState:
        """Cierra un intento reservado con su evento completo. Repetirlo idéntico es inocuo."""
        attempt = _opaque_id(attempt_id, "invalid_attempt_id")
        run, provider, settled = self._accounting(event)

        def update(conn: sqlite3.Connection, first_period: str) -> AttemptState:
            saved = conn.execute(
                "SELECT run_id, provider, outcome, cost_source, cost_micros, detail_digest "
                "FROM attempt WHERE attempt_id = ?",
                (attempt,),
            ).fetchone()
            if saved is None:
                raise UsageLedgerError("attempt_not_reserved")
            if saved[:2] != (run, provider):
                raise UsageLedgerError("attempt_conflict")
            if saved[2] is None:
                conn.execute(
                    "UPDATE attempt SET outcome = ?, cost_source = ?, cost_micros = ?, "
                    "detail_digest = ? WHERE attempt_id = ?",
                    (*settled, attempt),
                )
            elif saved[2:] != settled:
                raise UsageLedgerError("attempt_conflict")
            return _state(settled[0], settled[1])

        return self._transaction(update)

    def month_usage(self, at: datetime) -> MonthUsage:
        """Diagnóstico del mes UTC de `at`; no lanza porque haya intentos sin conciliar."""
        period = _utc_period(at)

        def read(conn: sqlite3.Connection, first_period: str) -> MonthUsage:
            if period < first_period:
                raise UsageLedgerError("period_not_covered")
            rows = conn.execute(
                "SELECT outcome, cost_source, cost_micros FROM attempt WHERE period = ?", (period,)
            ).fetchall()
            states = [_state(outcome, source) for outcome, source, _ in rows]
            counts = {state.value: states.count(state) for state in AttemptState}
            certain = counts["cost_known"] == len(rows) > 0
            return MonthUsage(
                period=period,
                currency=self.currency,
                used_micros=sum(cost for _, _, cost in rows) if certain else None,
                **counts,
            )

        return self._transaction(read)

    def month_used_micros(self, at: datetime) -> int:
        """Gasto registrado y cierto del mes; si no lo hay, lanza.

        `month_without_events`: el libro no contiene nada de ese mes, y eso no
        acredita gasto cero. `reconciliation_required`: hay intentos sin coste cierto.
        """
        usage = self.month_usage(at)
        if usage.used_micros is not None:
            return usage.used_micros
        unresolved = usage.pending + usage.cost_unknown + usage.outcome_uncertain
        raise UsageLedgerError("reconciliation_required" if unresolved else "month_without_events")

    def unresolved(self) -> tuple[UnresolvedAttempt, ...]:
        """Intentos de cualquier mes sin coste cierto. No prueba que su proceso haya muerto."""

        def read(conn: sqlite3.Connection, first_period: str) -> tuple[UnresolvedAttempt, ...]:
            rows = conn.execute(
                "SELECT attempt_id, period, outcome, cost_source FROM attempt "
                "ORDER BY period, attempt_id"
            )
            entries = (UnresolvedAttempt(a, p, _state(o, s)) for a, p, o, s in rows)
            return tuple(e for e in entries if e.state is not AttemptState.COST_KNOWN)

        return self._transaction(read)

    def _accounting(
        self, event: LLMUsageEventV1
    ) -> tuple[str, str, tuple[str, str, int | None, str]]:
        """Revalida el evento: es mutable y su constructor admite bool y fracciones.

        Todo se lee de una copia privada, así que se guarda justo lo validado
        aunque el llamante cambie su objeto entretanto. La copia no es una foto
        atómica: si otro hilo lo muta mientras se copia, puede mezclar valores.
        """
        if type(event) is not LLMUsageEventV1:
            raise UsageLedgerError("invalid_event")
        event = copy.copy(event)  # superficial: los campos válidos son inmutables
        if (
            type(event.schema_version) is not int
            or event.schema_version != 1
            or type(event.outcome) is not LLMOutcome
            or type(event.cost_source) is not CostSource
        ):
            raise UsageLedgerError("invalid_event")
        if event.outcome is LLMOutcome.BUDGET_BLOCKED:
            raise UsageLedgerError("call_not_made")
        if event.service != self.service or event.cost_currency != self.currency:
            raise UsageLedgerError("event_scope_mismatch")
        if not _cost_matches(event.cost_source, event.cost_micros):
            raise UsageLedgerError("invalid_cost")
        tokens = (event.input_tokens, event.cached_input_tokens, event.output_tokens)
        if any(value is not None and not _is_amount(value) for value in tokens):
            raise UsageLedgerError("invalid_tokens")
        models = (event.requested_model, event.response_model)
        if type(models[0]) is not str or type(models[1]) not in (str, type(None)):
            raise UsageLedgerError("invalid_model")
        digest = fingerprint([*models, *tokens])
        return (
            _opaque_id(event.run_id, "invalid_run_id"),
            _match(_PROVIDER, event.provider, "invalid_provider"),
            (event.outcome.value, event.cost_source.value, event.cost_micros, digest),
        )

    def _transaction(self, operation: Callable[[sqlite3.Connection, str], _T]) -> _T:
        """Una conexión y una transacción exclusiva de escritura por operación.

        shortcut: valida el fichero entero y todas sus filas cada vez; bien para
        miles de intentos, revisar si un libro crece mucho más.
        """

        def run() -> _T:
            identity = _file_identity(self._path)
            with closing(_connect(self._path)) as conn:  # cerrar sin COMMIT revierte
                conn.execute("BEGIN IMMEDIATE")
                result = operation(conn, self._verified_first_period(conn))
                conn.execute("COMMIT")
            if _file_identity(self._path) != identity:
                raise UsageLedgerError("ledger_replaced")
            return result

        return _guarded(run)

    def _verified_first_period(self, conn: sqlite3.Connection) -> str:
        schema = dict(conn.execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
        if schema != _SCHEMA or conn.execute("PRAGMA integrity_check(1)").fetchall() != [("ok",)]:
            raise UsageLedgerError("ledger_invalid")
        rows = conn.execute(
            "SELECT ledger_id, service, currency, first_period FROM ledger"
        ).fetchall()
        if len(rows) != 1:
            raise UsageLedgerError("ledger_invalid")
        if rows[0][:3] != (self.ledger_id, self.service, self.currency):
            raise UsageLedgerError("ledger_mismatch")
        first_period = _match(_PERIOD, rows[0][3], "ledger_invalid")
        for row in conn.execute(
            "SELECT attempt_id, run_id, provider, period, "
            "outcome, cost_source, cost_micros, detail_digest FROM attempt"
        ):
            _check_attempt(row, first_period)
        return first_period


# --- Prueba de precio de un intento OpenRouter (S0.2a, optativa) ---------------
# Nadie la llama por defecto y no cambia `complete_for`, `settle` ni el cálculo de
# `llm._result_cost`. El consumidor captura la respuesta CRUDA de su `http_post`
# (estado y texto) del intento servido y la pasa con el evento antes de `settle`.

_MICROS = Decimal(1_000_000)
# Cargos adicionales conocidos de Chat. No se convierten, suman ni atribuyen: como la
# respuesta no acredita si `cost` ya los incluye, uno positivo deja el precio sin probar.
_EXTRA_CHARGES = ("server_tool_cost", "upstream_inference_request_cost")


class _Unproven(Exception):
    """Respuesta que no prueba el precio completo: `confirmed_event` devuelve None."""


def _strict_object(pairs: list[tuple[str, object]]) -> dict:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise _Unproven  # clave repetida: desglose contradictorio
    return data


def _no_constant(_name: str) -> object:
    raise _Unproven  # NaN / Infinity


def _usd(value: object) -> Decimal:
    """Importe USD del cuerpo, sin floats: entero o decimal JSON, finito y no negativo."""
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise _Unproven
    amount = Decimal(value)
    if not amount.is_finite() or amount < 0:
        raise _Unproven
    return amount


def _check_currency_and_extras(*parts: object) -> None:
    for part in parts:
        if part is None:
            continue
        if not isinstance(part, dict):
            raise _Unproven
        if "currency" in part and part["currency"] != "USD":
            raise _Unproven  # moneda explícita contradictoria con el contrato USD
        for key in _EXTRA_CHARGES:
            if part.get(key) is not None and _usd(part[key]) != 0:
                raise _Unproven  # cargo adicional sin inclusión acreditada


def confirmed_event(event: LLMUsageEventV1, status: int, text: str) -> LLMUsageEventV1 | None:
    """Devuelve `event` tal cual SOLO si la respuesta cruda prueba el precio completo del intento.

    `status` y `text` son los dos valores crudos que devolvió el `http_post` del intento
    servido. Exige: HTTP 200; evento servido de OpenRouter (`provider` «openrouter:…»), en
    USD y con `cost_source=provider_response` (nunca catálogo); `usage.is_byok` booleano
    explícito; `usage.cost` válido y, con BYOK, también
    `usage.cost_details.upstream_inference_cost`. Sin BYOK, un upstream distinto de cero que
    no repita `cost` es contradictorio. El total (cost + upstream con BYOK, cost sin él) se
    suma en `Decimal` y se redondea UNA vez a micros (mitad al par); debe coincidir con
    `event.cost_micros`. Una `currency` explícita distinta de «USD» en la respuesta, `usage` o
    `cost_details`, o un `server_tool_cost` / `upstream_inference_request_cost` positivo o no
    válido en `usage` o `cost_details` (no se suma ni se atribuye: la inclusión no consta), y
    cualquier error decimal → None. Cualquier otra cosa → None: el precio no está probado.
    No registra el cuerpo, no muta el evento ni el texto y no inventa gasto.
    """
    if not isinstance(event, LLMUsageEventV1) or type(status) is not int or status != 200:
        return None
    if (event.outcome is not LLMOutcome.SERVED or event.cost_source is not CostSource.PROVIDER_RESPONSE
            or event.cost_currency != "USD" or not event.provider.startswith("openrouter:")
            or type(event.cost_micros) is not int or event.cost_micros < 0 or not isinstance(text, str)):
        return None
    try:
        payload = json.loads(text, parse_float=Decimal, parse_constant=_no_constant,
                             object_pairs_hook=_strict_object)
        usage = payload["usage"]
        byok = usage["is_byok"]
        if type(byok) is not bool:
            return None
        cost = _usd(usage["cost"])
        details = usage.get("cost_details")
        _check_currency_and_extras(payload, usage, details)
        upstream_raw = None if details is None else details.get("upstream_inference_cost")
        if byok:
            total = cost + _usd(upstream_raw)
        else:
            if upstream_raw is not None:
                upstream = _usd(upstream_raw)
                if upstream != 0 and upstream != cost:
                    return None
            total = cost
        micros = (total * _MICROS).to_integral_value(rounding=ROUND_HALF_EVEN)
    except (_Unproven, ArithmeticError, ValueError, TypeError, KeyError, RecursionError):
        return None  # incluye cualquier error decimal (InvalidOperation, Overflow…)
    return event if micros == event.cost_micros else None
