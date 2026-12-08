import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypedDict

import httpx

from .calculation import Calculation
from .csv_data import MAX_PRICE, RANGES, SCHEMAS, Alert, Row
from .storage import database

type ExchangeKind = Literal["prices", "requirement", "anomaly"]
type ExchangeStatus = Literal["pending", "sent", "failed", "disabled"]

ENDPOINTS: dict[ExchangeKind, tuple[str, str]] = {
    "prices": ("GET", "prices"),
    "requirement": ("POST", "requirements"),
    "anomaly": ("POST", "anomalies"),
}
FEED_FIELDS = {
    "ЦенаЗаКг": "price_rub_kg",
    "СухоеВещество": "dm_kg",
    "Энергия": "energy_mj",
    "Протеин": "protein_g",
    "МинимумКг": "min_kg",
    "МаксимумКг": "max_kg",
    "Концентрат": "is_concentrate",
}
FEED_TITLES = {
    "price_rub_kg": "цена",
    "dm_kg": "сухое вещество",
    "energy_mj": "энергия",
    "protein_g": "протеин",
    "min_kg": "минимум, кг",
    "max_kg": "максимум, кг",
    "is_concentrate": "концентрат",
}
DISABLED = "Интеграция с 1С не настроена: задайте переменную окружения ERP_URL."


class Exchange(TypedDict):
    id: int
    created_at: str
    kind: ExchangeKind
    status: ExchangeStatus
    calculation_id: int | None
    document: str | None
    error: str | None


class ErpField(TypedDict):
    name: str
    title: str
    value: str | int | float | bool | None


class ErpError(RuntimeError):
    pass


@dataclass(frozen=True)
class ErpSettings:
    url: str | None = None
    user: str | None = None
    password: str | None = None
    timeout: float = 10.0

    @classmethod
    def from_env(cls) -> "ErpSettings":
        return cls(
            url=os.environ.get("ERP_URL") or None,
            user=os.environ.get("ERP_USER") or None,
            password=os.environ.get("ERP_PASSWORD") or None,
            timeout=float(os.environ.get("ERP_TIMEOUT") or 10),
        )

    @property
    def enabled(self) -> bool:
        return self.url is not None


def requirement(calculation: Calculation) -> dict[str, Any]:
    groups = []
    totals: dict[str, float] = {}
    for group in calculation["groups"]:
        if group["status"] != "ok" or not group["cow_count"]:
            continue
        feeds = []
        for item in group["ration"]:
            kg = item["optimized_kg"] or 0.0
            if kg < 0.0005:
                continue
            total = round(kg * group["cow_count"], 2)
            feeds.append({"feed_name": item["feed_name"], "kg_per_cow": round(kg, 3), "kg_total": total})
            totals[item["feed_name"]] = round(totals.get(item["feed_name"], 0.0) + total, 2)
        groups.append({"group": group["group"], "cow_count": group["cow_count"], "feeds": feeds})
    if not groups:
        raise ErpError("В расчёте нет допустимых рационов для передачи в 1С.")
    return {
        "calculation_id": calculation["id"],
        "reference_date": calculation["reference_date"],
        "groups": groups,
        "totals": [{"feed_name": name, "kg": kg} for name, kg in totals.items()],
    }


def anomaly(source: str, alerts: list[Alert], calculation_id: int | None = None) -> dict[str, Any]:
    return {
        "source": source,
        "detected_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "calculation_id": calculation_id,
        "alerts": [dict(alert) for alert in alerts],
    }


def parse_fields(name: str, items: Any) -> list[ErpField]:
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > 100:
        raise ErpError(f"Некорректный список реквизитов корма «{name}» в ответе 1С.")
    fields: list[ErpField] = []
    for item in items:
        key = item.get("name") if isinstance(item, dict) else None
        if not isinstance(key, str) or not key:
            raise ErpError(f"У реквизита корма «{name}» в ответе 1С нет имени.")
        title = item.get("title")
        value = item.get("value")
        if isinstance(value, float) and value != value:
            value = None
        if isinstance(value, str):
            value = value[:500]
        elif value is not None and not isinstance(value, bool | int | float):
            value = str(value)[:500]
        fields.append({"name": key, "title": title if isinstance(title, str) and title else key, "value": value})
    return fields


def parse_prices(response: dict[str, Any]) -> tuple[dict[str, float], dict[str, list[ErpField]]]:
    items = response.get("prices")
    if not isinstance(items, list):
        raise ErpError("Ответ 1С не содержит списка цен.")
    prices: dict[str, float] = {}
    fields: dict[str, list[ErpField]] = {}
    for item in items:
        name = item.get("feed_name") if isinstance(item, dict) else None
        price = item.get("price_rub_kg") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name.strip():
            raise ErpError("В ответе 1С есть цена без наименования корма.")
        if isinstance(price, bool) or not isinstance(price, int | float) or not 0 <= price <= MAX_PRICE:
            raise ErpError(f"Некорректная цена корма «{name}» в ответе 1С.")
        prices[name.strip()] = float(price)
        fields[name.strip()] = parse_fields(name, item.get("fields"))
    if not prices:
        raise ErpError("1С не вернула ни одной цены.")
    return prices, fields


def number_text(value: float) -> str:
    return f"{value:g}".replace(".", ",")


def feed_value(column: str, value: Any) -> float | int:
    title = FEED_TITLES[column]
    if column == "is_concentrate":
        if value in (True, False, 0, 1):
            return int(value)
        raise ValueError(f"{title}: ожидается да или нет")
    if value is None or value == "":
        raise ValueError(f"{title}: не заполнено")
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{title}: ожидается число")
    if column == "dm_kg":
        if not 0 < value <= 100:
            raise ValueError(f"{title}: {number_text(value)}, ожидается от 0,1 до 100 %")
        return round(value / 100, 6) if value > 1 else float(value)
    low, high = RANGES[column]
    if not low <= value <= high:
        raise ValueError(f"{title}: {number_text(value)}, ожидается от {number_text(low)} до {number_text(high)}")
    return float(value)


def merge_feeds(
    feeds: list[Row], prices: dict[str, float], fields: dict[str, list[ErpField]],
) -> tuple[list[Row], int, int, list[Alert]]:
    rows = {str(row["feed_name"]): dict(row) for row in feeds}
    alerts: list[Alert] = []
    added = updated = 0
    for name, price in prices.items():
        current = rows.get(name)
        row: Row = dict(current) if current else {"feed_name": name}
        row["price_rub_kg"] = price
        problems = []
        checked = set()
        for item in fields.get(name, []):
            column = FEED_FIELDS.get(item["name"])
            if column is None or column == "price_rub_kg":
                continue
            checked.add(column)
            try:
                row[column] = feed_value(column, item["value"])
            except ValueError as exc:
                problems.append(str(exc))
        problems += [f"{FEED_TITLES[column]}: нет в 1С" for column in SCHEMAS["feeds"][1:]
                     if column not in row and column not in checked]
        if not problems and float(row["min_kg"]) > float(row["max_kg"]):
            problems.append("минимум на голову больше максимума")
        if problems:
            action = "не обновлён" if current else "не добавлен"
            alerts.append({"level": "warning", "message": f"Корм «{name}» из 1С {action}. {'; '.join(problems)}."})
            continue
        ordered = {column: row[column] for column in SCHEMAS["feeds"]}
        if current is None:
            added += 1
        elif ordered != {column: current.get(column) for column in SCHEMAS["feeds"]}:
            updated += 1
        rows[name] = ordered
    return list(rows.values()), added, updated, alerts


def save_feed_fields(connection: sqlite3.Connection, fields: dict[str, list[ErpField]]) -> None:
    connection.execute("DELETE FROM erp_feed_fields")
    connection.executemany(
        "INSERT INTO erp_feed_fields(feed_name, fields) VALUES (?, ?)",
        [(name, json.dumps(items, ensure_ascii=False)) for name, items in fields.items()],
    )


def read_feed_fields(connection: sqlite3.Connection) -> dict[str, list[ErpField]]:
    rows = connection.execute("SELECT feed_name, fields FROM erp_feed_fields ORDER BY feed_name").fetchall()
    return {name: json.loads(items) for name, items in rows}


def to_exchange(row: sqlite3.Row | tuple[Any, ...]) -> Exchange:
    identifier, created_at, kind, status, calculation_id, document, error = row
    return {
        "id": identifier,
        "created_at": created_at,
        "kind": kind,
        "status": status,
        "calculation_id": calculation_id,
        "document": document,
        "error": error,
    }


EXCHANGE_COLUMNS = "id, created_at, kind, status, calculation_id, document, error"


class Erp:
    def __init__(self, path: Path, settings: ErpSettings, transport: httpx.BaseTransport | None = None):
        self.path = path
        self.settings = settings
        self.transport = transport

    @property
    def enabled(self) -> bool:
        return self.settings.enabled

    def history(self, connection: sqlite3.Connection, limit: int = 50) -> list[Exchange]:
        rows = connection.execute(
            f"SELECT {EXCHANGE_COLUMNS} FROM erp_exchanges ORDER BY id DESC LIMIT ?", (limit,),
        ).fetchall()
        return [to_exchange(row) for row in rows]

    def find(self, identifier: int) -> tuple[Exchange, dict[str, Any]] | None:
        with database(self.path) as connection:
            row = connection.execute(
                f"SELECT {EXCHANGE_COLUMNS}, payload FROM erp_exchanges WHERE id = ?", (identifier,),
            ).fetchone()
        if row is None:
            return None
        return to_exchange(row[:-1]), json.loads(row[-1]) if row[-1] else {}

    def call(self, kind: ExchangeKind, payload: dict[str, Any] | None) -> dict[str, Any]:
        if not self.settings.url:
            raise ErpError(DISABLED)
        method, path = ENDPOINTS[kind]
        auth = httpx.BasicAuth(self.settings.user, self.settings.password or "") if self.settings.user else None
        try:
            with httpx.Client(
                base_url=self.settings.url.rstrip("/") + "/",
                auth=auth,
                timeout=self.settings.timeout,
                transport=self.transport,
            ) as client:
                response = client.request(method, path, json=payload)
        except httpx.HTTPError as exc:
            raise ErpError(f"1С недоступна: {exc}") from exc
        if response.status_code >= 400:
            raise ErpError(f"1С вернула код {response.status_code}: {response.text[:300]}")
        try:
            data = response.json()
        except ValueError as exc:
            raise ErpError("1С вернула ответ не в формате JSON.") from exc
        if not isinstance(data, dict):
            raise ErpError("1С вернула неожиданный ответ.")
        return data

    def deliver(
        self,
        kind: ExchangeKind,
        payload: dict[str, Any] | None = None,
        calculation_id: int | None = None,
        identifier: int | None = None,
    ) -> tuple[Exchange, dict[str, Any] | None]:
        created_at = datetime.now(UTC).isoformat(timespec="seconds")
        status: ExchangeStatus = "pending" if self.enabled else "disabled"
        with database(self.path, write=True) as connection:
            if identifier is None:
                identifier = connection.execute(
                    """INSERT INTO erp_exchanges(created_at, kind, status, calculation_id, payload, error)
                    VALUES (?, ?, ?, ?, ?, ?) RETURNING id""",
                    (created_at, kind, status, calculation_id,
                     json.dumps(payload, ensure_ascii=False) if payload is not None else None,
                     None if self.enabled else DISABLED),
                ).fetchone()[0]
            else:
                connection.execute(
                    "UPDATE erp_exchanges SET status = ?, created_at = ?, error = ? WHERE id = ?",
                    (status, created_at, None if self.enabled else DISABLED, identifier),
                )
        response = None
        document = None
        error = None
        if self.enabled:
            try:
                response = self.call(kind, payload)
                status = "sent"
                number = response.get("number")
                document = str(number) if number not in (None, "") else None
            except ErpError as exc:
                status = "failed"
                error = str(exc)
        else:
            error = DISABLED
        with database(self.path, write=True) as connection:
            connection.execute(
                "UPDATE erp_exchanges SET status = ?, document = ?, error = ? WHERE id = ?",
                (status, document, error, identifier),
            )
        return {
            "id": identifier,
            "created_at": created_at,
            "kind": kind,
            "status": status,
            "calculation_id": calculation_id,
            "document": document,
            "error": error,
        }, response
