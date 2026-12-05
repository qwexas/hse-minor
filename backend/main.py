import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, TypedDict

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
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


class ImportResult(TypedDict):
    kind: Kind
    rows: int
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


def create_app(db_path: Path | None = None) -> FastAPI:
    path = db_path or Path(os.environ.get("SCENARIO3_DB", DEFAULT_DB))

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        initialize(path)
        yield

    api = FastAPI(title="Оптимизация рационов", lifespan=lifespan)
    api.add_exception_handler(InputError, input_error)
    api.add_exception_handler(RequestValidationError, request_validation_error)
    api.add_exception_handler(ForecastUnavailable, forecast_unavailable)

    @api.get("/api/state")
    def state() -> State:
        with database(path) as connection:
            return {
                "herd": herd(read_input(connection, "cows")),
                "feeds": read_input(connection, "feeds"),
                "norms": read_input(connection, "norms"),
                "latest": read_calculation(connection),
                "history": read_history(connection),
            }

    @api.post("/api/import/{kind}")
    def import_csv(kind: Kind, file: Annotated[UploadFile, File()]) -> ImportResult:
        payload = file.file.read(MAX_UPLOAD_BYTES + 1)
        imported = parse_csv(kind, payload)
        with database(path, write=True) as connection:
            check_feed_references(connection, kind, imported)
            save_input(connection, kind, imported.rows)
        return {"kind": kind, "rows": len(imported.rows), "alerts": imported.alerts}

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
        return result

    @api.get("/api/calculations/{identifier}")
    def calculation_details(identifier: int) -> Calculation:
        with database(path) as connection:
            result = read_calculation(connection, identifier)
        if result is None:
            raise HTTPException(404, "Расчёт не найден.")
        return result

    @api.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(FRONTEND / "index.html")

    api.mount("/assets", StaticFiles(directory=FRONTEND, check_dir=False), name="assets")
    return api


app = create_app()
