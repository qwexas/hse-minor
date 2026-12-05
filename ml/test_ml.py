import json
import unittest
from pathlib import Path

import pandas as pd

from ml.forecast import adjacent_days, train_production
from ml.optimizer import optimize_ration
from ml.production_forecast import MODEL_VERSION, predict_milk_yield


DATASET = Path(__file__).resolve().parents[1] / "dataset_scenario_3"


class OptimizerTest(unittest.TestCase):
    def test_demo_groups_optimize_and_reject_impossible_energy(self) -> None:
        feeds = pd.read_csv(DATASET / "feeds.csv")
        norms = pd.read_csv(DATASET / "norms.csv").set_index("group")
        baseline = pd.read_csv(DATASET / "base_rations.csv")
        prices = feeds.set_index("feed_name")["price_rub_kg"]

        for group, norm in norms.iterrows():
            with self.subTest(group=group):
                result = optimize_ration(feeds, norm)
                assert result is not None
                self.assertEqual(set(result), set(feeds["feed_name"]))
                quantity = feeds["feed_name"].map(result)
                dry_matter = quantity * feeds["dm_kg"]
                total_dry_matter = dry_matter.sum()
                concentrate_share = dry_matter[feeds["is_concentrate"].eq(1)].sum() / total_dry_matter
                baseline_group = baseline.loc[baseline["group"].eq(group)]
                baseline_cost = (baseline_group["kg"] * baseline_group["feed_name"].map(prices)).sum()

                self.assertTrue(quantity.ge(feeds["min_kg"] - 1e-8).all())
                self.assertTrue(quantity.le(feeds["max_kg"] + 1e-8).all())
                self.assertGreaterEqual((quantity * feeds["energy_mj"]).sum() + 1e-8, norm["energy_min"])
                self.assertGreaterEqual((quantity * feeds["protein_g"]).sum() + 1e-8, norm["protein_min"])
                self.assertGreaterEqual(total_dry_matter + 1e-8, norm["dm_min"])
                self.assertLessEqual(total_dry_matter - 1e-8, norm["dm_max"])
                self.assertLessEqual(concentrate_share - 1e-8, norm["conc_share_max"])
                self.assertLess((quantity * feeds["price_rub_kg"]).sum(), baseline_cost)

                changed_feeds = feeds.copy()
                changed_feeds.loc[
                    changed_feeds["feed_name"].eq("Шрот подсолнечный"), "price_rub_kg"
                ] *= 2
                self.assertNotEqual(optimize_ration(changed_feeds, norm), result)
                impossible = norm.copy()
                impossible["energy_min"] = 9_999
                self.assertIsNone(optimize_ration(feeds, impossible))


class ForecastTest(unittest.TestCase):
    def test_pairs_do_not_bridge_missing_days_or_lactations(self) -> None:
        observations = pd.DataFrame(
            {
                "cow_id": ["cow"] * 4,
                "lactation_number": [1, 1, 1, 2],
                "date": pd.to_datetime(["2022-01-01", "2022-01-02", "2022-01-04", "2022-01-05"]),
                "days_in_milk": [10, 11, 13, 14],
                "milk_kg_day": [11, 12, 14, 15],
            }
        )
        self.assertEqual(adjacent_days(observations)["target_kg"].tolist(), [12])

    def test_packaged_model_predicts_in_input_order_and_clips_at_zero(self) -> None:
        observed = pd.Series([30.0, -10.0, 40.0], index=["c3", "c1", "c2"])
        predicted = predict_milk_yield(observed)
        pd.testing.assert_index_equal(predicted.index, observed.index)
        self.assertAlmostEqual(predicted["c3"], 30.043877407188)
        self.assertEqual(predicted["c1"], 0.0)
        self.assertGreater(predicted["c2"], predicted["c3"])

    def test_packaged_model_reproduces_from_measured_training_data(self) -> None:
        model_path = Path(__file__).with_name("production_model.json")
        artifact = json.loads(model_path.read_text(encoding="utf-8"))
        trained = train_production(DATASET / "cows.csv")
        self.assertEqual(artifact["version"], MODEL_VERSION)
        for field in ("dataset_sha256", "first_test_target_date", "train_pairs", "test_pairs"):
            self.assertEqual(trained[field], artifact[field])
        for field in ("slope", "intercept", "baseline_mae_kg", "ridge_mae_kg", "ridge_rmse_kg"):
            self.assertAlmostEqual(trained[field], artifact[field], places=7)
        self.assertLess(float(trained["ridge_mae_kg"]), float(trained["baseline_mae_kg"]))
