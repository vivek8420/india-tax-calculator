import csv
import io
import json
import os
import tempfile
import unittest
import zipfile

os.environ.setdefault("TAXCALC_DATA_DIR", tempfile.mkdtemp(prefix="taxcalc_test_"))

from app import db  # noqa: E402
from app.server import app  # noqa: E402

FY = "2025-26"      # the year the bundled official schema is for
DETAILS = {
    "first_name": "Asha", "last_name": "Rao", "father_name": "Ravi Rao", "aadhaar": "123412341234", "mobile": "9876543210",
    "email": "asha@example.com", "flat": "12", "building": "Lake View", "area": "Indiranagar", "city": "Bengaluru",
    "state": "Karnataka", "pin": "560038", "place": "Bengaluru", "employer_name": "ACME INDIA PRIVATE LIMITED",
    "employer_tan": "BLRA01234A", "employer_address": "MG Road", "employer_city": "Bengaluru", "employer_state": "Karnataka",
    "employer_pin": "560001", "bank_ifsc": "SBIN0001234", "bank_name": "State Bank of India", "bank_account": "12345678901",
    "bank_type": "SB",
}


class ItrExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init()
        cls.c = app.test_client()

    def _person(self, name):
        pid = self.c.post("/api/people", json={"name": name}).get_json()["id"]
        return {"X-Profile": str(pid)}

    def _setup(self, h, intraday=False):
        c = self.c
        p = c.get(f"/api/profile/{FY}", headers=h).get_json()
        p["salary"].update(gross=2400000, basic=1000000, hra_received=400000, professional_tax=2500)
        p["taxes"]["tds_salary_till_date"] = 450000
        p["other"]["savings_interest"] = 12000
        c.put(f"/api/profile/{FY}", json=p, headers=h)
        trades = [
            {"broker": "zerodha", "segment": "equity", "listed": 1, "name": "HDFC BANK", "isin": "INE040A01034", "buy_date": "2017-06-01",
             "sell_date": "2025-07-15", "qty": 100, "buy_value": 80000, "sell_value": 170000, "expenses": 0, "fmv_value": 95000},
            {"broker": "zerodha", "segment": "equity", "listed": 1, "name": "INFY", "isin": "INE009A01021", "buy_date": "2025-01-03",
             "sell_date": "2025-06-10", "qty": 20, "buy_value": 30000, "sell_value": 33000, "expenses": 0},
            {"broker": "groww", "segment": "equity", "listed": 1, "name": "TCS", "isin": "INE467B01029", "buy_date": "2023-01-10",
             "sell_date": "2025-09-01", "qty": 3, "buy_value": 9500.5, "sell_value": 12345.6, "expenses": 0},
        ]
        if intraday:
            trades.append({"broker": "zerodha", "segment": "intraday", "listed": 1, "name": "SBIN", "isin": "INE062A01020",
                           "buy_date": "2025-08-05", "sell_date": "2025-08-05", "qty": 50, "buy_value": 40000, "sell_value": 41000, "expenses": 0})
        for t in trades:
            c.post("/api/records/trades", json=t, headers=h)
        c.post("/api/records/payments", json={"fy": FY, "pay_date": "2025-12-12", "amount": 50000, "kind": "advance",
                                              "reference": "05103082025121200123", "source": "manual"}, headers=h)
        c.put("/api/itr/details", json={"details": DETAILS, "pan": "ABCPR1234F", "dob": "01011990"}, headers=h)

    def test_itr2_valid_against_official_schema(self):
        h = self._person("ITR2 person")
        self._setup(h)
        r = self.c.get(f"/api/itr/{FY}", headers=h).get_json()
        self.assertEqual(r["form"], "ITR-2")
        v = r["validation"]
        self.assertTrue(v["available"])
        self.assertEqual(v["errors"], [], v["errors"][:5])
        self.assertTrue(v["software_id_blank"])
        self.assertIsNone(r["year_note"])
        doc = json.loads(self.c.get(f"/api/itr/{FY}/json", headers=h).data)
        body = doc["ITR"]["ITR2"]
        self.assertEqual(body["CreationInfo"]["SWCreatedBy"], "")          # never a borrowed software ID
        row = next(x for x in body["Schedule112A"]["Schedule112ADtls"] if x["ShareUnitName"] == "HDFC BANK")
        self.assertEqual(row["ShareOnOrBefore"], "BE")
        self.assertEqual(row["CostAcqWithoutIndx"], 95000)                  # grandfathered: higher of cost and min(FMV, sale)
        self.assertEqual(row["Balance"], 75000)
        self.assertEqual(body["ScheduleIT"]["TaxPayment"][0]["BSRCode"], "0510308")
        self.assertEqual(body["ScheduleIT"]["TaxPayment"][0]["SrlNoOfChaln"], 123)
        z = zipfile.ZipFile(io.BytesIO(self.c.get(f"/api/itr/{FY}/csv.zip", headers=h).data))
        self.assertIn("CSV_112A.csv", z.namelist())
        rows = list(csv.reader(io.StringIO(z.read("CSV_112A.csv").decode())))
        self.assertTrue(rows[0][0].startswith("Share/Unit acquired"))
        self.assertEqual(len(rows), 3)                                       # header + 2 long-term rows
        it = list(csv.reader(io.StringIO(z.read("CSV_IT.csv").decode())))
        self.assertEqual(it[1], ["0510308", "12/12/2025", "00123", "50000"])

    def test_itr3_for_intraday(self):
        h = self._person("ITR3 person")
        self._setup(h, intraday=True)
        r = self.c.get(f"/api/itr/{FY}", headers=h).get_json()
        self.assertEqual(r["form"], "ITR-3")
        self.assertEqual(r["validation"]["errors"], [], r["validation"]["errors"][:5])

    def test_missing_details_are_listed(self):
        h = self._person("Empty person")
        p = self.c.get(f"/api/profile/{FY}", headers=h).get_json()
        p["salary"]["gross"] = 1500000
        self.c.put(f"/api/profile/{FY}", json=p, headers=h)
        v = self.c.get(f"/api/itr/{FY}", headers=h).get_json()["validation"]
        self.assertFalse(v["ok"])
        self.assertIn("Your name (Filing details)", v["groups"])


if __name__ == "__main__":
    unittest.main()


class ItrForeignShares(unittest.TestCase):
    def test_rsu_schedules_valid(self):
        from datetime import date, timedelta
        db.init()
        c = app.test_client()
        h = {"X-Profile": str(c.post("/api/people", json={"name": "RSU person"}).get_json()["id"])}
        d, rates = date(2022, 1, 1), []
        while d <= date(2026, 4, 30):
            rates.append({"date": d.isoformat(), "rate": 83.0})
            d += timedelta(days=1)
        c.post("/api/fx", json=rates)
        p = c.get(f"/api/profile/{FY}", headers=h).get_json()
        p["salary"].update(gross=3000000, basic=1200000)
        p["taxes"]["tds_salary_till_date"] = 800000
        c.put(f"/api/profile/{FY}", json=p, headers=h)
        c.post("/api/records/vests", json={"kind": "RSU", "symbol": "ACME", "vest_date": "2022-05-15", "shares": 40, "fmv_usd": 100}, headers=h)
        c.post("/api/records/vests", json={"kind": "RSU", "symbol": "ACME", "vest_date": "2025-05-15", "shares": 20, "fmv_usd": 150}, headers=h)
        c.post("/api/records/sales", json={"symbol": "ACME", "sale_date": "2025-08-20", "shares": 30, "price_usd": 160, "fees_usd": 1}, headers=h)
        c.post("/api/records/dividends", json={"symbol": "ACME", "pay_date": "2025-09-10", "gross_usd": 50, "tax_withheld_usd": 12.5}, headers=h)
        c.put("/api/itr/details", json={"details": {**DETAILS, "broker_name": "Fidelity", "broker_address": "245 Summer St Boston MA",
                                                    "broker_zip": "02210", "broker_account": "Z12345678", "broker_open_date": "2022-04-01"},
                                        "pan": "ABCPR1234F", "dob": "01011990"}, headers=h)
        c.put("/api/fa/2025", json={"ACME": {"entity_name": "ACME INC", "entity_address": "1 Main St San Francisco CA 94105",
                                             "peak_price_usd": 170, "peak_date": "2025-07-01", "closing_price_usd": 165}}, headers=h)
        r = c.get(f"/api/itr/{FY}", headers=h).get_json()
        self.assertEqual(r["validation"]["errors"], [], r["validation"]["errors"][:5])
        body = json.loads(c.get(f"/api/itr/{FY}/json", headers=h).data)["ITR"]["ITR2"]
        self.assertIn("DtlsForeignEquityDebtInterest", body["ScheduleFA"])
        self.assertGreater(body["PartB_TTI"]["ComputationOfTaxLiability"]["TaxRelief"]["Section90"], 0)
        self.assertEqual(body["ScheduleTR1"]["ScheduleTR"][0]["CountryCodeExcludingIndia"], "2")
