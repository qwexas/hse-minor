import csv
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from io import StringIO
from math import isfinite
from typing import Literal, Protocol, TypedDict

import pandas as pd

type Kind = Literal["cows", "feeds", "norms", "base_rations"]
type Value = str | int | float
type Row = dict[str, Value]
GROUPS = ("low", "mid", "high")
GROUP_LABELS = {"low": "Низкая", "mid": "Средняя", "high": "Высокая"}
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_PRICE = 1_000_000
SCHEMAS: dict[Kind, tuple[str, ...]] = {
    "cows": ("cow_id", "date", "milk_kg_day", "fat_pct", "protein_pct"),
    "feeds": (
        "feed_name", "price_rub_kg", "dm_kg", "energy_mj", "protein_g",
        "min_kg", "max_kg", "is_concentrate",
    ),
    "norms": (
        "group", "energy_min", "protein_min", "dm_min", "dm_max", "conc_share_max",
    ),
    "base_rations": ("group", "feed_name", "kg"),
}
KEYS: dict[Kind, tuple[str, ...]] = {
    "cows": ("cow_id", "date"),
    "feeds": ("feed_name",),
    "norms": ("group",),
    "base_rations": ("group", "feed_name"),
}
RANGES = {
    "milk_kg_day": (0, 100),
    "fat_pct": (0, 15),
    "protein_pct": (0, 15),
    "price_rub_kg": (0, MAX_PRICE),
    "dm_kg": (0.001, 1),
    "energy_mj": (0, 100),
    "protein_g": (0, 1000),
    "min_kg": (0, 1000),
    "max_kg": (0, 1000),
    "energy_min": (0, 1_000_000),
    "protein_min": (0, 1_000_000),
    "dm_min": (0, 1000),
    "dm_max": (0.001, 1000),
    "conc_share_max": (0, 1),
    "kg": (0, 1000),
}


class Alert(TypedDict, total=False):
    level: Literal["error", "warning"]
    message: str
    row: int
    group: str


class CsvRows(Protocol):
    @property
    def line_num(self) -> int: ...

    def __iter__(self) -> Iterator[list[str]]: ...

    def __next__(self) -> list[str]: ...


class InputError(ValueError):
    def __init__(self, message: str, alerts: list[Alert] | None = None):
        super().__init__(message)
        self.alerts = alerts or []


@dataclass
class ImportData:
    rows: list[Row]
    alerts: list[Alert]


def parse_date(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("date: ожидается календарная дата в формате ГГГГ-ММ-ДД") from exc
    if parsed.isoformat() != value:
        raise ValueError("date: ожидается дата в формате ГГГГ-ММ-ДД")
    return value


def parse_number(column: str, value: str, decimal_comma: bool) -> float:
    try:
        number = float(value.replace(",", ".") if decimal_comma else value)
    except ValueError as exc:
        raise ValueError(f"{column}: ожидается число") from exc
    low, high = RANGES[column]
    if not isfinite(number) or not low <= number <= high:
        raise ValueError(f"{column}: число вне диапазона {low}–{high}")
    return number


def parse_value(column: str, value: str, decimal_comma: bool) -> Value:
    if not value:
        raise ValueError(f"{column}: отсутствует значение")
    if column == "date":
        return parse_date(value)
    if column == "group":
        if value not in GROUPS:
            raise ValueError("group: допустимы только low, mid и high")
        return value
    if column == "is_concentrate":
        if value not in ("0", "1"):
            raise ValueError("is_concentrate: ожидается 0 или 1")
        return int(value)
    if column in RANGES:
        return parse_number(column, value, decimal_comma)
    if len(value) > 160 or any(ord(char) < 32 for char in value):
        raise ValueError(f"{column}: недопустимый идентификатор или название")
    return value


def parse_csv(kind: Kind, payload: bytes) -> ImportData:
    if len(payload) > MAX_UPLOAD_BYTES:
        raise InputError("Размер CSV превышает 5 МБ.")
    try:
        content = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InputError("Сохраните CSV в кодировке UTF-8.") from exc
    if not content.strip():
        raise InputError("Файл CSV пуст.")
    first_line = content.splitlines()[0]
    separator = ";" if ";" in first_line else ","
    reader = csv.reader(StringIO(content, newline=""), delimiter=separator, strict=True)
    try:
        imported = parse_rows(kind, reader, decimal_comma=separator == ";")
    except csv.Error as exc:
        raise InputError(f"Некорректный CSV около строки {reader.line_num}.") from exc
    if kind in ("norms", "base_rations") and {row["group"] for row in imported.rows} != set(GROUPS):
        raise InputError("Добавьте данные для всех трёх групп: low, mid и high.")
    return imported


def header_positions(kind: Kind, columns: list[str]) -> dict[str, int]:
    required = SCHEMAS[kind]
    missing = set(required) - set(columns)
    if missing:
        raise InputError(f"Нет обязательных столбцов: {', '.join(sorted(missing))}.")
    if len(set(columns)) != len(columns) or "" in columns:
        raise InputError("Заголовок CSV содержит пустые или повторяющиеся имена.")
    return {column: columns.index(column) for column in required}


def parse_rows(kind: Kind, reader: CsvRows, *, decimal_comma: bool) -> ImportData:
    columns = [column.strip() for column in next(reader)]
    positions = header_positions(kind, columns)
    rows: list[Row] = []
    errors: list[Alert] = []
    alerts: list[Alert] = []
    seen: set[tuple[Value, ...]] = set()
    row_limit = 100_000 if kind == "cows" else 500
    for fields in reader:
        if not fields:
            continue
        try:
            row = parse_row(kind, fields, positions, len(columns), decimal_comma)
            key = tuple(row[column] for column in KEYS[kind])
            if key in seen:
                raise ValueError(f"Повтор записи по ключу {', '.join(KEYS[kind])}.")
        except ValueError as exc:
            errors.append({"level": "error", "message": str(exc), "row": reader.line_num})
            if len(errors) == 10:
                break
            continue
        seen.add(key)
        rows.append(row)
        if len(rows) > row_limit:
            raise InputError(f"В таблице допустимо до {row_limit} строк.")
        if kind == "cows" and len(alerts) < 10 and float(row["milk_kg_day"]) > 65:
            alerts.append({
                "level": "warning",
                "message": "Удой выше 65 кг/сутки, проверьте значение.",
                "row": reader.line_num,
            })
    if errors:
        raise InputError("Исправьте ошибки в CSV и загрузите файл снова.", errors)
    if not rows:
        raise InputError("В CSV нет записей.")
    return ImportData(rows, alerts)


def parse_row(
    kind: Kind, fields: list[str], positions: dict[str, int], width: int, decimal_comma: bool,
) -> Row:
    if len(fields) != width:
        raise ValueError("Количество значений отличается от заголовка.")
    row = {
        column: parse_value(column, fields[index].strip(), decimal_comma)
        for column, index in positions.items()
    }
    if kind == "feeds" and float(row["min_kg"]) > float(row["max_kg"]):
        raise ValueError("min_kg превышает max_kg.")
    if kind == "norms" and float(row["dm_min"]) > float(row["dm_max"]):
        raise ValueError("dm_min превышает dm_max.")
    return row


def yield_groups(milk: pd.Series) -> pd.Series:
    return pd.cut(milk, bins=[-float("inf"), 28, 35, float("inf")], labels=GROUPS, right=False)


def observations(rows: list[Row], reference_date: str) -> pd.DataFrame:
    cows = pd.DataFrame.from_records(rows, columns=SCHEMAS["cows"])
    cows = cows.loc[cows["date"] <= reference_date].sort_values("date")
    cows = cows.drop_duplicates("cow_id", keep="last").sort_values("cow_id")
    cows["group"] = yield_groups(cows["milk_kg_day"])
    return cows
