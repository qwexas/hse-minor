"""Offline, chronological evaluation of a one-day milk-yield forecast."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, root_mean_squared_error
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler


MEASURED_SOURCE = "zenodo_7924864_measured"
MEASURED_COLUMNS = [
    "cow_id", "date", "breed", "days_in_milk", "lactation_number", "milk_kg_day", "yield_source",
]
NUMERIC_FEATURES = ["days_in_milk", "lactation_number", "milk_kg_day"]


def adjacent_days(measurements: pd.DataFrame) -> pd.DataFrame:
    """Pair same-lactation measurements on immediately adjacent calendar days."""
    keys = ["cow_id", "lactation_number"]
    pairs = measurements.sort_values([*keys, "date"]).copy()
    lactations = pairs.groupby(keys, sort=False)
    pairs["target_date"] = lactations["date"].shift(-1)
    pairs["target_kg"] = lactations["milk_kg_day"].shift(-1)
    days_in_milk_change = lactations["days_in_milk"].shift(-1) - pairs["days_in_milk"]
    next_day = (pairs["target_date"] - pairs["date"]).dt.days.eq(1)
    return pairs.loc[next_day & days_in_milk_change.eq(1)]


def paired_mae_interval(
    test: pd.DataFrame, forecast: np.ndarray
) -> tuple[float, float]:
    """Bootstrap MAE gain by cow, preserving each cow's repeated measurements."""
    truth = test["target_kg"].to_numpy()
    gain = np.abs(truth - test["milk_kg_day"].to_numpy()) - np.abs(truth - forecast)
    by_cow = pd.Series(gain).groupby(test["cow_id"].to_numpy()).agg(["sum", "count"])
    size = len(by_cow)
    draws = np.random.default_rng(42).integers(size, size=(2_000, size))
    simulated_gain = (
        by_cow["sum"].to_numpy()[draws].sum(axis=1)
        / by_cow["count"].to_numpy()[draws].sum(axis=1)
    )
    lower, upper = np.quantile(simulated_gain, [0.025, 0.975])
    return float(lower), float(upper)


def chronological_split(path: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    measurements = pd.read_csv(path, usecols=MEASURED_COLUMNS)
    measurements = measurements.loc[measurements["yield_source"].eq(MEASURED_SOURCE)].copy()
    measurements["date"] = pd.to_datetime(measurements["date"], format="%Y-%m-%d")
    if (
        measurements.isna().any().any()
        or measurements.duplicated(["cow_id", "date"]).any()
        or not np.isfinite(measurements[NUMERIC_FEATURES].to_numpy(dtype=float)).all()
    ):
        raise ValueError("Measured observations must be finite and unique by cow and date.")

    pairs = adjacent_days(measurements)
    target_dates = pairs["target_date"].drop_duplicates().sort_values().reset_index(drop=True)
    if len(target_dates) < 2:
        raise ValueError("The chronological split needs target observations on at least two dates.")
    cutoff = target_dates.iloc[int(len(target_dates) * 0.8)]
    return pairs.loc[pairs["target_date"].lt(cutoff)], pairs.loc[pairs["target_date"].ge(cutoff)]


def train_production(path: Path) -> dict[str, str | int | float]:
    """Train the MVP model using the current yield field shared by all cattle imports."""
    train, test = chronological_split(path)
    feature = ["milk_kg_day"]
    model = Ridge(alpha=1.0).fit(train[feature], train["target_kg"])
    slope = round(float(model.coef_[0]), 12)
    intercept = round(float(model.intercept_), 12)
    observed = test["milk_kg_day"]
    predicted = (observed * slope + intercept).clip(lower=0)
    expected = test["target_kg"]

    artifact = {
        "feature": "milk_kg_day",
        "alpha": 1.0,
        "slope": slope,
        "intercept": intercept,
        "dataset_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "first_test_target_date": test["target_date"].min().strftime("%Y-%m-%d"),
        "train_pairs": len(train),
        "test_pairs": len(test),
        "baseline_mae_kg": round(float(mean_absolute_error(expected, observed)), 9),
        "baseline_rmse_kg": round(float(root_mean_squared_error(expected, observed)), 9),
        "ridge_mae_kg": round(float(mean_absolute_error(expected, predicted)), 9),
        "ridge_rmse_kg": round(float(root_mean_squared_error(expected, predicted)), 9),
    }
    fingerprint = hashlib.sha256(json.dumps(artifact, sort_keys=True).encode()).hexdigest()[:12]
    return {"version": f"ridge-milk-kg-v1-{fingerprint}", **artifact}


def evaluate(path: Path) -> dict[str, str | int | float]:
    train, test = chronological_split(path)

    preprocess = ColumnTransformer(
        [
            ("numeric", StandardScaler(), NUMERIC_FEATURES),
            ("breed", OneHotEncoder(handle_unknown="ignore"), ["breed"]),
        ]
    )
    model = make_pipeline(preprocess, Ridge(alpha=1.0))
    features = [*NUMERIC_FEATURES, "breed"]
    model.fit(train[features], train["target_kg"])
    expected = test["target_kg"]
    baseline = test["milk_kg_day"]
    forecast = model.predict(test[features])
    gain_lower, gain_upper = paired_mae_interval(test, forecast)

    return {
        "dataset_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "first_test_target_date": test["target_date"].min().strftime("%Y-%m-%d"),
        "train_pairs": len(train),
        "test_pairs": len(test),
        "test_cows": int(test["cow_id"].nunique()),
        "baseline_mae_kg": float(mean_absolute_error(expected, baseline)),
        "baseline_rmse_kg": float(root_mean_squared_error(expected, baseline)),
        "ridge_mae_kg": float(mean_absolute_error(expected, forecast)),
        "ridge_rmse_kg": float(root_mean_squared_error(expected, forecast)),
        "mae_gain_ci95_lower_kg": gain_lower,
        "mae_gain_ci95_upper_kg": gain_upper,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path, help="Path to the scenario 3 cows.csv")
    parser.add_argument("--write-production-model", type=Path, metavar="JSON")
    args = parser.parse_args()
    if args.write_production_model:
        artifact = train_production(args.csv)
        payload = json.dumps(artifact, indent=2, allow_nan=False)
        args.write_production_model.write_text(payload + "\n", encoding="utf-8")
        print(payload)
    else:
        print(json.dumps(evaluate(args.csv), indent=2))
