from datetime import UTC, date, datetime, timedelta
from typing import Literal, NotRequired, TypedDict

import pandas as pd

from ml.optimizer import optimize_ration

from .csv_data import (
    GROUP_LABELS,
    GROUPS,
    SCHEMAS,
    Alert,
    InputError,
    Kind,
    Row,
    observations,
    yield_groups,
)


class HerdGroup(TypedDict):
    group: str
    cow_count: int
    avg_milk_kg_day: float | None


class Herd(TypedDict):
    cow_count: int
    record_count: int
    date_min: str
    date_max: str
    groups: list[HerdGroup]


class Costs(TypedDict):
    baseline_cost_rub: float
    optimized_cost_rub: float | None
    savings_rub: float | None
    savings_pct: float | None


class RationItem(TypedDict):
    feed_name: str
    price_rub_kg: float
    baseline_kg: float
    optimized_kg: float | None


class Nutrients(TypedDict):
    energy_mj: float
    protein_g: float
    dm_kg: float
    conc_share: float


class GroupCalculation(HerdGroup, Costs):
    status: Literal["ok", "infeasible"]
    baseline_cost_per_cow_rub: float
    optimized_cost_per_cow_rub: float | None
    ration: list[RationItem]
    cows: list[Row]
    baseline_nutrients: Nutrients
    optimized_nutrients: Nutrients | None
    norm: NotRequired[dict[str, float]]


type GroupBy = Literal["observed", "forecast"]


class ForecastMetadata(TypedDict):
    group_by: GroupBy
    forecasted_cow_count: int
    forecast_date: str | None
    model_version: str | None


OBSERVED_METADATA: ForecastMetadata = {
    "group_by": "observed",
    "forecasted_cow_count": 0,
    "forecast_date": None,
    "model_version": None,
}


class ForecastUnavailable(RuntimeError):
    """The packaged model cannot be used."""


class CalculationSummary(Costs, ForecastMetadata):
    id: int
    created_at: str
    reference_date: str
    cow_count: int
    status: Literal["ok", "infeasible"]


class Calculation(CalculationSummary):
    groups: list[GroupCalculation]
    alerts: list[Alert]


def herd_group(cows: pd.DataFrame, group: str) -> HerdGroup:
    return {
        "group": group,
        "cow_count": len(cows),
        "avg_milk_kg_day": round(float(cows["milk_kg_day"].mean()), 2) if len(cows) else None,
    }


def herd(rows: list[Row]) -> Herd:
    date_min = min(str(row["date"]) for row in rows)
    date_max = max(str(row["date"]) for row in rows)
    cows = observations(rows, date_max)
    return {
        "cow_count": len(cows),
        "record_count": len(rows),
        "date_min": date_min,
        "date_max": date_max,
        "groups": [herd_group(cows.loc[cows["group"] == group], group) for group in GROUPS],
    }


def costs(baseline: float, optimized: float | None) -> Costs:
    baseline = round(baseline, 2)
    if optimized is None:
        return {
            "baseline_cost_rub": baseline,
            "optimized_cost_rub": None,
            "savings_rub": None,
            "savings_pct": None,
        }
    optimized = round(optimized, 2)
    savings = round(baseline - optimized, 2)
    return {
        "baseline_cost_rub": baseline,
        "optimized_cost_rub": optimized,
        "savings_rub": savings,
        "savings_pct": round(savings / baseline * 100, 2) if baseline else None,
    }


def nutrients(feeds: pd.DataFrame, quantities: pd.Series) -> Nutrients:
    dry = quantities * feeds["dm_kg"]
    dm = float(dry.sum())
    return {
        "energy_mj": float((quantities * feeds["energy_mj"]).sum()),
        "protein_g": float((quantities * feeds["protein_g"]).sum()),
        "dm_kg": dm,
        "conc_share": float((dry * feeds["is_concentrate"]).sum()) / dm if dm else 0.0,
    }


def baseline_violations(
    feeds: pd.DataFrame, norm: pd.Series, amounts: pd.Series, totals: Nutrients,
) -> list[str]:
    problems = []
    tolerance = 1e-8
    if totals["energy_mj"] < float(norm["energy_min"]) - tolerance:
        problems.append("энергия")
    if totals["protein_g"] < float(norm["protein_min"]) - tolerance:
        problems.append("протеин")
    if not float(norm["dm_min"]) - tolerance <= totals["dm_kg"] <= float(norm["dm_max"]) + tolerance:
        problems.append("сухое вещество")
    if totals["conc_share"] > float(norm["conc_share_max"]) + tolerance:
        problems.append("доля концентратов")
    if ((amounts < feeds["min_kg"] - tolerance) | (amounts > feeds["max_kg"] + tolerance)).any():
        problems.append("допустимое количество корма")
    return problems


def cow_records(cows: pd.DataFrame) -> list[Row]:
    records = cows.drop(columns=["group", "forecast_milk_kg_day"], errors="ignore").to_dict(orient="records")
    if "forecast_milk_kg_day" in cows:
        for row, prediction in zip(records, cows["forecast_milk_kg_day"], strict=True):
            if pd.notna(prediction):
                row["forecast_milk_kg_day"] = float(prediction)
    return records


def calculate_group(
    group: str, cows: pd.DataFrame, feeds: pd.DataFrame, norm: pd.Series, baseline: pd.Series,
) -> tuple[GroupCalculation, float, float | None, list[Alert]]:
    group_herd = herd_group(cows, group)
    count = group_herd["cow_count"]
    solution = optimize_ration(feeds.reset_index(), norm)
    optimized = pd.Series(solution).reindex(feeds.index) if solution is not None else None
    baseline_price = float(baseline.dot(feeds["price_rub_kg"]))
    optimized_price = float(optimized.dot(feeds["price_rub_kg"])) if optimized is not None else None
    baseline_all = baseline_price * count
    optimized_all = optimized_price * count if optimized_price is not None else None
    baseline_nutrients = nutrients(feeds, baseline)
    alerts: list[Alert] = []
    violations = baseline_violations(feeds, norm, baseline, baseline_nutrients)
    if violations:
        alerts.append({
            "level": "warning",
            "group": group,
            "message": f"{GROUP_LABELS[group]}: исходный рацион нарушает нормы ({', '.join(violations)}).",
        })
    if optimized is None:
        alerts.append({
            "level": "error",
            "group": group,
            "message": f"{GROUP_LABELS[group]}: при заданных ограничениях допустимый рацион отсутствует.",
        })
    result: GroupCalculation = {
        **group_herd,
        **costs(baseline_all, optimized_all),
        "status": "infeasible" if optimized is None else "ok",
        "baseline_cost_per_cow_rub": round(baseline_price, 2),
        "optimized_cost_per_cow_rub": round(optimized_price, 2) if optimized_price is not None else None,
        "baseline_nutrients": baseline_nutrients,
        "optimized_nutrients": nutrients(feeds, optimized) if optimized is not None else None,
        "norm": {field: float(norm[field]) for field in SCHEMAS["norms"][1:]},
        "ration": [
            {
                "feed_name": name,
                "price_rub_kg": float(feeds.at[name, "price_rub_kg"]),
                "baseline_kg": float(baseline.at[name]),
                "optimized_kg": float(optimized.at[name]) if optimized is not None else None,
            }
            for name in feeds.index
        ],
        "cows": cow_records(cows),
    }
    return result, baseline_all, optimized_all, alerts


def forecast_groups(cows: pd.DataFrame, reference_date: str) -> ForecastMetadata:
    eligible = cows["date"] == reference_date
    if not eligible.any():
        raise InputError("Для прогноза нужны измерения удоя именно на выбранную дату.")
    observed_date = date.fromisoformat(reference_date)
    if observed_date == date.max:
        raise InputError("После выбранной даты невозможно определить календарную дату прогноза.")
    try:
        from ml.production_forecast import MODEL_VERSION, predict_milk_yield

        prediction = predict_milk_yield(cows.loc[eligible, "milk_kg_day"])
    except (OSError, ValueError) as exc:
        raise ForecastUnavailable("Модель прогноза удоя недоступна.") from exc
    cows["forecast_milk_kg_day"] = prediction
    cows["group"] = yield_groups(cows["forecast_milk_kg_day"].fillna(cows["milk_kg_day"]))
    return {
        "group_by": "forecast",
        "forecasted_cow_count": len(prediction),
        "forecast_date": (observed_date + timedelta(days=1)).isoformat(),
        "model_version": MODEL_VERSION,
    }


def calculate(
    inputs: dict[Kind, list[Row]], reference_date: str | None, group_by: GroupBy = "observed",
) -> Calculation:
    reference_date = reference_date or max(str(row["date"]) for row in inputs["cows"])
    cows = observations(inputs["cows"], reference_date)
    if cows.empty:
        raise InputError("К выбранной дате в журнале нет ни одной записи об удое.")
    metadata = forecast_groups(cows, reference_date) if group_by == "forecast" else OBSERVED_METADATA
    feeds = pd.DataFrame(inputs["feeds"]).set_index("feed_name")
    norms = pd.DataFrame(inputs["norms"]).set_index("group")
    base = pd.DataFrame(inputs["base_rations"])
    unknown_feeds = sorted(set(base["feed_name"]) - set(feeds.index))
    if unknown_feeds:
        raise InputError(f"В справочнике отсутствуют корма исходного рациона: {', '.join(unknown_feeds)}.")
    groups: list[GroupCalculation] = []
    alerts: list[Alert] = []
    baseline_total = 0.0
    optimized_total = 0.0
    feasible = True
    for group in GROUPS:
        baseline = base.loc[base["group"] == group].set_index("feed_name")["kg"]
        result, baseline_cost, optimized_cost, group_alerts = calculate_group(
            group,
            cows.loc[cows["group"] == group],
            feeds,
            norms.loc[group],
            baseline.reindex(feeds.index, fill_value=0),
        )
        groups.append(result)
        alerts.extend(group_alerts)
        baseline_total += baseline_cost
        if optimized_cost is not None:
            optimized_total += optimized_cost
        elif result["cow_count"]:
            feasible = False
    return {
        **costs(baseline_total, optimized_total if feasible else None),
        **metadata,
        "id": 0,
        "created_at": datetime.now(UTC).isoformat(),
        "reference_date": reference_date,
        "cow_count": len(cows),
        "status": "ok" if feasible else "infeasible",
        "groups": groups,
        "alerts": alerts,
    }
