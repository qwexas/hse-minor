import csv
import json
import unittest
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from fastapi.testclient import TestClient
from httpx import Response

from ml.production_forecast import MODEL_VERSION

from .erp import ErpSettings
from .main import create_app
from .storage import database


class BackendTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(TemporaryDirectory())
        self.db_path = Path(directory) / "database.sqlite3"
        self.client = self.enterContext(TestClient(create_app(self.db_path)))

    def import_csv(self, kind: str, csv_text: str) -> Response:
        return self.client.post(
            f"/api/import/{kind}",
            files={"file": (f"{kind}.csv", csv_text.encode("utf-8"), "text/csv")},
        )

    def test_seed_calculation_and_history(self) -> None:
        state = self.client.get("/api/state").json()
        self.assertEqual(state["herd"]["record_count"], 9614)
        self.assertEqual(state["herd"]["cow_count"], 60)
        self.assertIsNone(state["latest"])

        response = self.client.post("/api/calculate", json={})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["alerts"], [])
        self.assertEqual(result["baseline_cost_rub"], 27880.50)
        self.assertEqual(result["optimized_cost_rub"], 25759.60)
        self.assertEqual(result["savings_rub"], 2120.90)
        self.assertEqual(result["savings_pct"], 7.61)
        for group, norm in zip(result["groups"], state["norms"], strict=True):
            self.assertEqual(len(group["cows"]), group["cow_count"])
            self.assertEqual(group["norm"]["energy_min"], norm["energy_min"])
            nutrients = group["optimized_nutrients"]
            self.assertGreaterEqual(nutrients["energy_mj"] + 1e-8, norm["energy_min"])
            self.assertGreaterEqual(nutrients["protein_g"] + 1e-8, norm["protein_min"])
            self.assertGreaterEqual(nutrients["dm_kg"] + 1e-8, norm["dm_min"])
            self.assertLessEqual(nutrients["dm_kg"] - 1e-8, norm["dm_max"])
            self.assertLessEqual(nutrients["conc_share"] - 1e-8, norm["conc_share_max"])

        with TestClient(create_app(self.db_path)) as restarted:
            state = restarted.get("/api/state").json()
            self.assertEqual(state["latest"], result)
            self.assertEqual(state["history"][0]["id"], result["id"])
            self.assertEqual(restarted.get(f'/api/calculations/{result["id"]}').json(), result)

    def test_semicolon_import_and_group_boundaries(self) -> None:
        response = self.import_csv(
            "cows", "\ufeffcow_id;date;milk_kg_day;fat_pct;protein_pct\n"
            "A;2026-10-01;33,2;4,1;3,2\n"
            "A;2026-10-02;27,9;4,1;3,2\n"
            "B;2026-10-02;28,0;4,1;3,2\n"
            "C;2026-10-02;35,0;4,1;3,2\n"
            "D;2026-10-02;71,0;4,1;3,2\n",
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["rows"], 5)
        self.assertEqual(response.json()["alerts"][0]["level"], "warning")
        latest = self.client.post("/api/calculate", json={}).json()
        earlier = self.client.post("/api/calculate", json={"reference_date": "2026-10-01"}).json()
        self.assertEqual([group["cow_count"] for group in latest["groups"]], [1, 1, 2])
        self.assertEqual([group["cow_count"] for group in earlier["groups"]], [0, 1, 0])
        self.assertEqual(latest["groups"][0]["cows"][0]["milk_kg_day"], 27.9)
        self.assertEqual(self.client.post(
            "/api/calculate", json={"reference_date": "2026-09-30"},
        ).status_code, 422)

    def test_invalid_csv_preserves_existing_data(self) -> None:
        original = self.client.get("/api/state").json()["herd"]
        response = self.import_csv(
            "cows", "cow_id,date,milk_kg_day,fat_pct,protein_pct\n"
            "A,2026-10-01,33,4,3\n"
            "A,2026-10-01,34,4,3\n"
            "B,2026-10-01,,4,3\n"
            "C,2026-10-01,900,4,3\n",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual([alert["row"] for alert in response.json()["detail"]["alerts"]], [3, 4, 5])
        self.assertEqual(self.client.get("/api/state").json()["herd"], original)
        self.assertEqual(self.import_csv("feeds", "commodity,price\nA,5\n").status_code, 422)

    def test_price_updates_invalidate_latest_and_change_optimum(self) -> None:
        first = self.client.post("/api/calculate", json={}).json()
        changed = self.client.patch("/api/prices", json={"prices": {"Шрот подсолнечный": 58}})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertIsNone(self.client.get("/api/state").json()["latest"])
        second = self.client.post("/api/calculate", json={}).json()
        self.assertGreater(second["optimized_cost_rub"], first["optimized_cost_rub"])
        self.assertNotEqual(
            [row["optimized_kg"] for row in second["groups"][0]["ration"]],
            [row["optimized_kg"] for row in first["groups"][0]["ration"]],
        )
        self.assertEqual(len(self.client.get("/api/state").json()["history"]), 2)
        self.assertEqual(self.client.patch("/api/prices", json={"prices": {"Несуществующий": 1}}).status_code, 422)
        self.assertEqual(self.client.patch(
            "/api/prices", json={"prices": {"Шрот подсолнечный": -10}},
        ).status_code, 422)
        self.assertEqual(self.client.patch(
            "/api/prices",
            content='{"prices":{"Шрот подсолнечный":NaN}}'.encode(),
            headers={"content-type": "application/json"},
        ).status_code, 422)
        self.assertEqual(self.client.get("/api/state").json()["latest"], second)

    def test_infeasible_norm_returns_an_alert_without_fake_savings(self) -> None:
        norms = self.client.get("/api/state").json()["norms"]
        norms[0]["energy_min"] = 9999
        content = StringIO()
        writer = csv.DictWriter(content, fieldnames=norms[0].keys())
        writer.writeheader()
        writer.writerows(norms)
        self.assertEqual(self.import_csv("norms", content.getvalue()).status_code, 200)

        response = self.client.post("/api/calculate", json={})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["status"], "infeasible")
        self.assertIsNone(result["optimized_cost_rub"])
        self.assertIsNone(result["savings_rub"])
        self.assertEqual(result["groups"][0]["status"], "infeasible")
        self.assertEqual(result["groups"][1]["status"], "ok")
        self.assertTrue(any(
            alert["level"] == "error" and alert["group"] == "low" for alert in result["alerts"]
        ))

    def test_trained_forecast_changes_groups_and_economic_result(self) -> None:
        day = "2021-12-07"
        observed = self.client.post("/api/calculate", json={"reference_date": day}).json()
        response = self.client.post(
            "/api/calculate", json={"reference_date": day, "group_by": "forecast"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        forecast = response.json()
        self.assertEqual(observed["group_by"], "observed")
        self.assertEqual(forecast["group_by"], "forecast")
        self.assertEqual(forecast["forecasted_cow_count"], 11)
        self.assertEqual(forecast["forecast_date"], "2021-12-08")
        self.assertEqual(forecast["model_version"], MODEL_VERSION)
        self.assertEqual([group["cow_count"] for group in observed["groups"]], [37, 16, 7])
        self.assertEqual([group["cow_count"] for group in forecast["groups"]], [36, 18, 6])
        self.assertNotEqual(observed["optimized_cost_rub"], forecast["optimized_cost_rub"])
        observed_groups = {
            cow["cow_id"]: group["group"] for group in observed["groups"] for cow in group["cows"]
        }
        for group in forecast["groups"]:
            measured = [cow["milk_kg_day"] for cow in group["cows"]]
            self.assertAlmostEqual(group["avg_milk_kg_day"], sum(measured) / len(measured), places=2)
            for cow in group["cows"]:
                if cow["date"] == day:
                    self.assertIn("forecast_milk_kg_day", cow)
                else:
                    self.assertNotIn("forecast_milk_kg_day", cow)
                    self.assertEqual(group["group"], observed_groups[cow["cow_id"]])
        history = self.client.get("/api/state").json()["history"]
        self.assertEqual(history[-1]["model_version"], MODEL_VERSION)
        saved = self.client.get(f'/api/calculations/{forecast["id"]}')
        self.assertEqual(saved.json(), forecast)

    def test_forecast_requires_observations_on_reference_date(self) -> None:
        for reference_date in ("2022-07-04", "2014-12-31"):
            with self.subTest(reference_date=reference_date):
                response = self.client.post(
                    "/api/calculate", json={"reference_date": reference_date, "group_by": "forecast"},
                )
                self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get("/api/state").json()["history"], [])

    def test_previous_calculations_default_to_observed(self) -> None:
        result = self.client.post("/api/calculate", json={}).json()
        old_fields = ("$.group_by", "$.forecasted_cow_count", "$.forecast_date", "$.model_version")
        with database(self.db_path, write=True) as connection:
            connection.execute(
                """UPDATE calculations
                SET result = json_remove(result, ?, ?, ?, ?), summary = json_remove(summary, ?, ?, ?, ?)""",
                old_fields * 2,
            )
        state = self.client.get("/api/state").json()
        self.assertEqual(state["latest"], result)
        self.assertEqual(state["history"][-1]["group_by"], "observed")
        self.assertEqual(state["history"][-1]["forecasted_cow_count"], 0)


class ErpTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(TemporaryDirectory())
        self.db_path = Path(directory) / "database.sqlite3"
        self.requests: list[httpx.Request] = []
        self.online = True
        self.prices = {"prices": [
            {"feed_name": "Шрот подсолнечный", "price_rub_kg": 58, "fields": [
                {"name": "ЦенаЗаКг", "title": "Цена за кг", "value": 58},
                {"name": "Поставщик", "title": "Поставщик", "value": "Агроторг"},
                {"name": "Органический", "title": "Органический", "value": True},
                {"name": "ДатаЗакупки", "value": None},
            ]},
            {"feed_name": "Неизвестный корм", "price_rub_kg": 10},
        ]}
        settings = ErpSettings(url="http://onec.test/farm/hs/ration", user="integration", password="secret")
        transport = httpx.MockTransport(self.handle)
        self.client = self.enterContext(TestClient(create_app(self.db_path, settings, transport)))

    def handle(self, request: httpx.Request) -> httpx.Response:
        if not self.online:
            raise httpx.ConnectError("connection refused", request=request)
        self.requests.append(request)
        if request.url.path.endswith("/prices"):
            return httpx.Response(200, json=self.prices)
        return httpx.Response(201, json={"number": f"0000{len(self.requests)}"})

    def test_requirement_is_sent_with_daily_totals(self) -> None:
        result = self.client.post("/api/calculate", json={}).json()
        response = self.client.post(f'/api/calculations/{result["id"]}/requirement')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "sent")
        self.assertEqual(response.json()["document"], "00001")
        sent = self.requests[-1]
        self.assertEqual(sent.url.path, "/farm/hs/ration/requirements")
        self.assertEqual(sent.headers["authorization"], "Basic aW50ZWdyYXRpb246c2VjcmV0")
        payload = json.loads(sent.content)
        self.assertEqual(payload["calculation_id"], result["id"])
        self.assertEqual([group["cow_count"] for group in payload["groups"]],
                         [group["cow_count"] for group in result["groups"]])
        total = sum(item["kg"] for item in payload["totals"])
        expected = sum(feed["kg_total"] for group in payload["groups"] for feed in group["feeds"])
        self.assertAlmostEqual(total, expected, places=1)
        self.assertEqual(self.client.post("/api/calculations/999/requirement").status_code, 404)

    def test_import_anomaly_creates_request_and_failures_can_be_retried(self) -> None:
        self.online = False
        response = self.client.post("/api/import/cows", files={"file": (
            "cows.csv", b"cow_id,date,milk_kg_day,fat_pct,protein_pct\nA,2026-10-01,71,4,3\n", "text/csv",
        )})
        self.assertEqual(response.status_code, 200, response.text)
        exchange = response.json()["erp"]
        self.assertEqual(exchange["status"], "failed")
        self.online = True
        retried = self.client.post(f'/api/erp/exchanges/{exchange["id"]}/retry')
        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertEqual(retried.json()["status"], "sent")
        payload = json.loads(self.requests[-1].content)
        self.assertEqual(payload["source"], "import:cows")
        self.assertEqual(payload["alerts"][0]["row"], 2)
        self.assertEqual(self.client.post(f'/api/erp/exchanges/{exchange["id"]}/retry').status_code, 422)
        log = self.client.get("/api/erp").json()
        self.assertTrue(log["enabled"])
        self.assertEqual([item["id"] for item in log["exchanges"]], [exchange["id"]])

    def test_calculation_alerts_are_sent(self) -> None:
        norms = self.client.get("/api/state").json()["norms"]
        norms[0]["energy_min"] = 9999
        content = StringIO()
        writer = csv.DictWriter(content, fieldnames=norms[0].keys())
        writer.writeheader()
        writer.writerows(norms)
        self.client.post("/api/import/norms", files={"file": ("norms.csv", content.getvalue().encode(), "text/csv")})
        result = self.client.post("/api/calculate", json={}).json()
        payload = json.loads(self.requests[-1].content)
        self.assertEqual(payload["source"], "calculation")
        self.assertEqual(payload["calculation_id"], result["id"])
        self.assertEqual(payload["alerts"], result["alerts"])

    def test_prices_are_loaded_from_erp(self) -> None:
        response = self.client.post("/api/erp/prices")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["updated"], 1)
        self.assertEqual(response.json()["alerts"][0]["level"], "warning")
        feeds = {row["feed_name"]: row["price_rub_kg"] for row in self.client.get("/api/state").json()["feeds"]}
        self.assertEqual(feeds["Шрот подсолнечный"], 58)
        fields = self.client.get("/api/state").json()["erp_fields"]
        self.assertEqual(list(fields), ["Шрот подсолнечный"])
        self.assertEqual([item["name"] for item in fields["Шрот подсолнечный"]],
                         ["ЦенаЗаКг", "Поставщик", "Органический", "ДатаЗакупки"])
        self.assertEqual(fields["Шрот подсолнечный"][1]["value"], "Агроторг")
        self.assertIs(fields["Шрот подсолнечный"][2]["value"], True)
        self.assertEqual(fields["Шрот подсолнечный"][3]["title"], "ДатаЗакупки")
        self.prices = {"prices": [{"feed_name": "Шрот подсолнечный", "price_rub_kg": -1}]}
        self.assertEqual(self.client.post("/api/erp/prices").status_code, 502)
        self.online = False
        self.assertEqual(self.client.post("/api/erp/prices").status_code, 502)

    def test_new_feed_from_erp_is_added_and_used(self) -> None:
        def feed(name: str, price: float, **values: object) -> dict[str, object]:
            return {"feed_name": name, "price_rub_kg": price, "fields": [
                {"name": key, "title": key, "value": value} for key, value in values.items()
            ]}

        complete = {"СухоеВещество": 90, "Энергия": 12.5, "Протеин": 400, "МинимумКг": 0,
                    "МаксимумКг": 4, "Концентрат": True}
        self.prices = {"prices": [
            feed("Шрот соевый", 1, **complete),
            feed("Отруби", 5, СухоеВещество=120, Энергия=9),
            feed("Жом", 3, **{**complete, "СухоеВещество": 0.25}),
            feed("Сено злаковое", 7, Энергия=7.9),
        ]}
        response = self.client.post("/api/erp/prices")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["added"], body["updated"]), (2, 1))
        self.assertEqual(len(body["alerts"]), 1)
        self.assertEqual(body["alerts"][0]["message"],
                         "Корм «Отруби» из 1С не добавлен. сухое вещество: 120, ожидается от 0,1 до 100 %; "
                         "протеин: нет в 1С; минимум, кг: нет в 1С; максимум, кг: нет в 1С; концентрат: нет в 1С.")
        feeds = {row["feed_name"]: row for row in self.client.get("/api/state").json()["feeds"]}
        self.assertNotIn("Отруби", feeds)
        self.assertEqual(feeds["Шрот соевый"], {
            "feed_name": "Шрот соевый", "price_rub_kg": 1.0, "dm_kg": 0.9, "energy_mj": 12.5,
            "protein_g": 400.0, "min_kg": 0.0, "max_kg": 4.0, "is_concentrate": 1,
        })
        self.assertEqual(feeds["Жом"]["dm_kg"], 0.25)
        self.assertEqual((feeds["Сено злаковое"]["price_rub_kg"], feeds["Сено злаковое"]["energy_mj"]), (7.0, 7.9))
        result = self.client.post("/api/calculate", json={}).json()
        soy = [item["optimized_kg"] for group in result["groups"] for item in group["ration"]
               if item["feed_name"] == "Шрот соевый"]
        self.assertEqual(len(soy), 3)
        self.assertGreater(max(soy), 0)
        again = self.client.post("/api/erp/prices").json()
        self.assertEqual((again["added"], again["updated"]), (0, 0))

    def test_disabled_integration_keeps_requests(self) -> None:
        with TestClient(create_app(self.db_path, ErpSettings())) as offline:
            self.assertFalse(offline.get("/api/state").json()["erp_enabled"])
            result = offline.post("/api/calculate", json={}).json()
            response = offline.post(f'/api/calculations/{result["id"]}/requirement')
            self.assertEqual(response.status_code, 502)
            self.assertEqual(offline.post("/api/erp/prices").status_code, 502)
            exchanges = offline.get("/api/erp").json()["exchanges"]
            self.assertEqual([item["status"] for item in exchanges], ["disabled", "disabled"])
        self.assertEqual(self.client.post(f'/api/erp/exchanges/{exchanges[1]["id"]}/retry').json()["status"], "sent")
