import os
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, TypedDict

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .calculation import (
    Calculation,
    CalculationSummary,
    ForecastUnavailable,
    GroupBy,
    Herd,
    calculate,
    herd,
)
from .csv_data import (
    MAX_PRICE,
    MAX_UPLOAD_BYTES,
    SCHEMAS,
    Alert,
    ImportData,
    InputError,
    Kind,
    Row,
    parse_csv,
)
from .erp import (
    Erp,
    ErpError,
    ErpField,
    ErpSettings,
    Exchange,
    anomaly,
    merge_feeds,
    parse_prices,
    read_feed_fields,
    requirement,
    save_feed_fields,
)
from .storage import (
    ROOT,
    database,
    initialize,
    read_calculation,
    read_history,
    read_input,
    save_calculation,
    save_input,
)

FRONTEND = ROOT / "frontend"
DEFAULT_DB = ROOT / "var" / "scenario_3.sqlite3"


class State(TypedDict):
    herd: Herd
    feeds: list[Row]
    norms: list[Row]
    latest: Calculation | None
    history: list[CalculationSummary]
    erp_enabled: bool
    erp_fields: dict[str, list[ErpField]]


class ImportResult(TypedDict):
    kind: Kind
    rows: int
    alerts: list[Alert]
    erp: Exchange | None


class ErpState(TypedDict):
    enabled: bool
    exchanges: list[Exchange]


class PriceSync(TypedDict):
    feeds: list[Row]
    exchange: Exchange
    added: int
    updated: int
    alerts: list[Alert]


class FeedPrices(TypedDict):
    feeds: list[Row]


class PriceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prices: dict[str, Annotated[float, Field(strict=True, ge=0, le=MAX_PRICE, allow_inf_nan=False)]] = Field(
        min_length=1, max_length=500,
    )


class CalculateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reference_date: date | None = None
    group_by: GroupBy = "observed"


async def input_error(_request: Request, exc: InputError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": {"message": str(exc), "alerts": exc.alerts}})


async def forecast_unavailable(_request: Request, exc: ForecastUnavailable) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": {"message": str(exc), "alerts": []}})


async def erp_error(_request: Request, exc: ErpError) -> JSONResponse:
    return JSONResponse(status_code=502, content={"detail": {"message": str(exc), "alerts": []}})


async def request_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = exc.errors()
    alerts = [{"level": "error", "message": f"{'.'.join(map(str, error['loc']))}: {error['msg']}"}
              for error in errors[:10]]
    return JSONResponse(
        status_code=422,
        content={"detail": {"message": "Проверьте параметры запроса.", "alerts": alerts}},
    )


def check_feed_references(connection: sqlite3.Connection, kind: Kind, imported: ImportData) -> None:
    if kind not in ("feeds", "base_rations"):
        return
    feeds = imported.rows if kind == "feeds" else read_input(connection, "feeds")
    base = imported.rows if kind == "base_rations" else read_input(connection, "base_rations")
    missing = {row["feed_name"] for row in base} - {row["feed_name"] for row in feeds}
    if missing:
        names = ", ".join(sorted(str(name) for name in missing))
        message = f"В справочнике отсутствуют корма исходного рациона: {names}."
        if kind == "base_rations":
            raise InputError(message)
        imported.alerts.append({"level": "warning", "message": message})


def store_prices(connection: sqlite3.Connection, prices: dict[str, float]) -> list[Row]:
    feeds = read_input(connection, "feeds")
    unknown = set(prices) - {row["feed_name"] for row in feeds}
    if unknown:
        raise InputError(f"В справочнике нет кормов: {', '.join(sorted(unknown))}.")
    for feed in feeds:
        name = str(feed["feed_name"])
        if name in prices:
            feed["price_rub_kg"] = prices[name]
    save_input(connection, "feeds", feeds)
    return feeds


def create_app(
    db_path: Path | None = None,
    erp_settings: ErpSettings | None = None,
    erp_transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    path = db_path or Path(os.environ.get("SCENARIO3_DB", DEFAULT_DB))
    erp = Erp(path, erp_settings or ErpSettings.from_env(), erp_transport)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        initialize(path)
        yield

    api = FastAPI(title="Оптимизация рационов", lifespan=lifespan)
    api.add_exception_handler(InputError, input_error)
    api.add_exception_handler(RequestValidationError, request_validation_error)
    api.add_exception_handler(ForecastUnavailable, forecast_unavailable)
    api.add_exception_handler(ErpError, erp_error)

    @api.get("/api/state")
    def state() -> State:
        with database(path) as connection:
            return {
                "herd": herd(read_input(connection, "cows")),
                "feeds": read_input(connection, "feeds"),
                "norms": read_input(connection, "norms"),
                "latest": read_calculation(connection),
                "history": read_history(connection),
                "erp_enabled": erp.enabled,
                "erp_fields": read_feed_fields(connection),
            }

    @api.post("/api/import/{kind}")
    def import_csv(kind: Kind, file: Annotated[UploadFile, File()]) -> ImportResult:
        payload = file.file.read(MAX_UPLOAD_BYTES + 1)
        imported = parse_csv(kind, payload)
        with database(path, write=True) as connection:
            check_feed_references(connection, kind, imported)
            save_input(connection, kind, imported.rows)
        warnings = [alert for alert in imported.alerts if alert.get("level") == "warning"]
        exchange = erp.deliver("anomaly", anomaly(f"import:{kind}", warnings))[0] if warnings else None
        return {"kind": kind, "rows": len(imported.rows), "alerts": imported.alerts, "erp": exchange}

    @api.patch("/api/prices")
    def update_prices(request: PriceRequest) -> FeedPrices:
        with database(path, write=True) as connection:
            return {"feeds": store_prices(connection, request.prices)}

    @api.post("/api/calculate")
    def calculate_rations(request: CalculateRequest | None = None) -> Calculation:
        request = request or CalculateRequest()
        reference = request.reference_date.isoformat() if request.reference_date else None
        with database(path, write=True) as connection:
            inputs = {kind: read_input(connection, kind) for kind in SCHEMAS}
            result = calculate(inputs, reference, request.group_by)
            save_calculation(connection, result)
        if result["alerts"]:
            erp.deliver("anomaly", anomaly("calculation", result["alerts"], result["id"]), result["id"])
        return result

    @api.get("/api/calculations/{identifier}")
    def calculation_details(identifier: int) -> Calculation:
        with database(path) as connection:
            result = read_calculation(connection, identifier)
        if result is None:
            raise HTTPException(404, "Расчёт не найден.")
        return result

    @api.post("/api/calculations/{identifier}/requirement")
    def send_requirement(identifier: int) -> Exchange:
        with database(path) as connection:
            result = read_calculation(connection, identifier)
        if result is None:
            raise HTTPException(404, "Расчёт не найден.")
        try:
            payload = requirement(result)
        except ErpError as exc:
            raise InputError(str(exc)) from exc
        exchange, _ = erp.deliver("requirement", payload, identifier)
        if exchange["status"] != "sent":
            raise ErpError(exchange["error"] or "Не удалось передать потребность в 1С.")
        return exchange

    @api.get("/api/erp")
    def erp_state() -> ErpState:
        with database(path) as connection:
            return {"enabled": erp.enabled, "exchanges": erp.history(connection)}

    @api.post("/api/erp/prices")
    def sync_prices() -> PriceSync:
        exchange, response = erp.deliver("prices")
        if exchange["status"] != "sent" or response is None:
            raise ErpError(exchange["error"] or "Не удалось получить цены из 1С.")
        prices, fields = parse_prices(response)
        with database(path, write=True) as connection:
            feeds, added, updated, alerts = merge_feeds(read_input(connection, "feeds"), prices, fields)
            if added or updated:
                save_input(connection, "feeds", feeds)
            known = {str(row["feed_name"]) for row in feeds}
            save_feed_fields(connection, {name: items for name, items in fields.items() if name in known})
        return {"feeds": feeds, "exchange": exchange, "added": added, "updated": updated, "alerts": alerts}

    @api.post("/api/erp/exchanges/{identifier}/retry")
    def retry_exchange(identifier: int) -> Exchange:
        found = erp.find(identifier)
        if found is None:
            raise HTTPException(404, "Запись обмена не найдена.")
        exchange, payload = found
        if exchange["kind"] == "prices" or exchange["status"] == "sent":
            raise InputError("Повторная отправка доступна только для неотправленных заявок.")
        exchange, _ = erp.deliver(exchange["kind"], payload, exchange["calculation_id"], identifier)
        if exchange["status"] != "sent":
            raise ErpError(exchange["error"] or "Не удалось передать данные в 1С.")
        return exchange

    @api.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(FRONTEND / "index.html")

    api.mount("/assets", StaticFiles(directory=FRONTEND, check_dir=False), name="assets")

    @api.middleware("http")
    async def revalidate_frontend(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        response = await call_next(request)
        if not request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    return api


app = create_app()
