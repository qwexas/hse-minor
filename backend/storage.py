import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .calculation import OBSERVED_METADATA, Calculation, CalculationSummary
from .csv_data import SCHEMAS, Kind, Row, parse_csv

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "dataset_scenario_3"
SUMMARY_FIELDS = tuple(CalculationSummary.__annotations__)


@contextmanager
def database(path: Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    # shortcut: one SQLite writer for the local MVP, revisit for a remote multi-user deployment
    with closing(sqlite3.connect(path, timeout=15)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield connection


def initialize(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with database(path, write=True) as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS inputs (
                kind TEXT PRIMARY KEY, records TEXT NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS calculations (
                id INTEGER PRIMARY KEY,
                result TEXT NOT NULL,
                summary TEXT NOT NULL,
                current INTEGER NOT NULL CHECK (current IN (0, 1))
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS erp_exchanges (
                id INTEGER PRIMARY KEY,
                created_at TEXT NOT NULL,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                calculation_id INTEGER,
                payload TEXT,
                document TEXT,
                error TEXT
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS erp_feed_fields (
                feed_name TEXT PRIMARY KEY, fields TEXT NOT NULL
            )
        """)
        for kind in SCHEMAS:
            found = connection.execute(
                "SELECT 1 FROM inputs WHERE kind = ?", (kind,),
            ).fetchone()
            if found is None:
                imported = parse_csv(kind, (SEED / f"{kind}.csv").read_bytes())
                save_input(connection, kind, imported.rows)


def save_input(connection: sqlite3.Connection, kind: Kind, rows: list[Row]) -> None:
    connection.execute("""
        INSERT INTO inputs(kind, records) VALUES (?, ?)
        ON CONFLICT(kind) DO UPDATE SET records = excluded.records
    """, (kind, json.dumps(rows, ensure_ascii=False, allow_nan=False)))
    connection.execute("UPDATE calculations SET current = 0 WHERE current = 1")


def read_input(connection: sqlite3.Connection, kind: Kind) -> list[Row]:
    row = connection.execute(
        "SELECT records FROM inputs WHERE kind = ?", (kind,),
    ).fetchone()
    if row is None:
        raise RuntimeError(f"В базе отсутствует таблица входных данных {kind}.")
    return json.loads(row[0])


def save_calculation(connection: sqlite3.Connection, result: Calculation) -> None:
    connection.execute("UPDATE calculations SET current = 0 WHERE current = 1")
    summary = {key: result[key] for key in SUMMARY_FIELDS}
    inserted = connection.execute(
        "INSERT INTO calculations(result, summary, current) VALUES (?, ?, 1) RETURNING id",
        (json.dumps(result, ensure_ascii=False, allow_nan=False), json.dumps(summary, allow_nan=False)),
    ).fetchone()
    if inserted is None:
        raise RuntimeError("SQLite не вернул идентификатор расчёта.")
    result["id"] = inserted[0]


def read_calculation(connection: sqlite3.Connection, identifier: int | None = None) -> Calculation | None:
    if identifier is None:
        row = connection.execute(
            "SELECT id, result FROM calculations WHERE current = 1",
        ).fetchone()
    else:
        row = connection.execute(
            "SELECT id, result FROM calculations WHERE id = ?", (identifier,),
        ).fetchone()
    if row is None:
        return None
    result: Calculation = {**OBSERVED_METADATA, **json.loads(row[1]), "id": row[0]}
    return result


def read_history(connection: sqlite3.Connection) -> list[CalculationSummary]:
    rows = connection.execute("""
        SELECT id, summary FROM calculations ORDER BY id DESC LIMIT 100
    """).fetchall()
    history = []
    for identifier, payload in reversed(rows):
        result: CalculationSummary = {**OBSERVED_METADATA, **json.loads(payload), "id": identifier}
        history.append(result)
    return history
