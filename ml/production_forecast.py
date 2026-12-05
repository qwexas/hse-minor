"""Inference for the packaged MVP milk-yield model."""

import json
from math import isfinite
from pathlib import Path

import pandas as pd


def _read_model() -> tuple[str, float, float]:
    model_path = Path(__file__).with_name("production_model.json")
    try:
        artifact = json.loads(model_path.read_text(encoding="utf-8"))
        version = str(artifact["version"])
        feature = artifact["feature"]
        slope = float(artifact["slope"])
        intercept = float(artifact["intercept"])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Invalid forecast model: {model_path}") from error
    if feature != "milk_kg_day" or not isfinite(slope) or not isfinite(intercept):
        raise ValueError(f"Invalid forecast model: {model_path}")
    return version, slope, intercept


MODEL_VERSION: str
MODEL_VERSION, _SLOPE, _INTERCEPT = _read_model()


def predict_milk_yield(observed: pd.Series) -> pd.Series:
    """Predict next-day milk yield in kilograms from validated current yields."""
    return (observed * _SLOPE + _INTERCEPT).clip(lower=0)
