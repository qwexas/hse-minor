"""Minimum-cost group rations under the scenario 3 nutrition constraints."""

import numpy as np
import pandas as pd
from scipy.optimize import linprog


def optimize_ration(feeds: pd.DataFrame, norm: pd.Series) -> dict[str, float] | None:
    """Solve for kg per cow per day using the validated feed catalog and group norm."""
    dry_matter = feeds["dm_kg"].to_numpy(dtype=float)
    energy = feeds["energy_mj"].to_numpy(dtype=float)
    protein = feeds["protein_g"].to_numpy(dtype=float)
    concentrate = feeds["is_concentrate"].to_numpy(dtype=float)
    max_concentrate = float(norm["conc_share_max"])

    # Dividing by total dry matter is unnecessary after moving both terms to the left.
    coefficients = np.stack(
        [-energy, -protein, -dry_matter, dry_matter, dry_matter * (concentrate - max_concentrate)]
    )
    limits = [
        -float(norm["energy_min"]),
        -float(norm["protein_min"]),
        -float(norm["dm_min"]),
        float(norm["dm_max"]),
        0.0,
    ]
    bounds = list(zip(feeds["min_kg"], feeds["max_kg"], strict=True))
    result = linprog(
        feeds["price_rub_kg"].to_numpy(dtype=float),
        A_ub=coefficients,
        b_ub=limits,
        bounds=bounds,
        method="highs",
    )
    if result.status == 2:
        return None
    if not result.success:
        raise RuntimeError(f"Ошибка решателя линейной оптимизации: {result.message}")
    return {
        name: float(quantity)
        for name, quantity in zip(feeds["feed_name"], result.x, strict=True)
    }
