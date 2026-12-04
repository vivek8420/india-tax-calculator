import json
import os
import tempfile
import unittest

os.environ.setdefault("TAXCALC_DATA_DIR", tempfile.mkdtemp(prefix="taxcalc_test_"))

from app import db  # noqa: E402
from app.rules import get_rules  # noqa: E402
from app.server import app  # noqa: E402
from app.tax_engine import compute  # noqa: E402

RSU0 = {"perquisite_inr": 0, "dated_entries": []}


def prof(**ded):
    # salary income after standard deduction and PT = 6,00,000 - 50,000 - 2,500 = 5,47,500
    return {"age": "below60", "city": "Pune", "salary": {"gross": 600000, "basic": 300000, "hra_received": 0, "rent_paid": 100000,
            "professional_tax": 2500}, "deductions": ded, "house": {}, "other": {}, "taxes": {}, "dated": []}


def ded_lines(p, regime="old"):
    r = compute(p, RSU0, get_rules("2026-27"), regime)
    return {l["label"].split()[0]: -l["amount"] for l in r["lines"] if l["section"] == "Deductions" and l["kind"] == "item"}, r


class Deductions(unittest.TestCase):
    def test_80gg_least_of_three(self):
        d, _ = ded_lines(prof(claim_80gg=True))
        self.assertAlmostEqual(d["80GG"], 100000 - 54750)               # rent - 10% of 5,47,500
        p = prof(claim_80gg=True)
        p["salary"]["rent_paid"] = 300000
        self.assertEqual(ded_lines(p)[0]["80GG"], 60000)                # ₹5,000 a month cap
        p["salary"]["hra_received"] = 100000                             # gets HRA: no 80GG
        d, r = ded_lines(p)
        self.assertNotIn("80GG", d)
        self.assertTrue(any("80GG" in n for n in r["notes"]))
        self.assertNotIn("80GG", ded_lines(prof())[0])                   # not ticked

    def test_80g_qualifying_limit(self):
        d, _ = ded_lines(prof(**{"80G_100": 10000, "80G_50": 100000}))
        self.assertAlmostEqual(d["80G"], 10000 + 0.5 * 54750)           # 50% of min(donation, 10% of 5,47,500)
        d, _ = ded_lines(prof(**{"80G_50": 20000}))
        self.assertAlmostEqual(d["80G"], 10000)

    def test_flat_and_capped_sections(self):
        d, _ = ded_lines(prof(**{"80DD": "severe", "80U": "normal", "80DDB": 60000, "80EEB": 200000, "80EEA": 90000, "80GGC": 5000, "80E": 300000}))
        self.assertEqual(d["80DD"], 125000)
        self.assertEqual(d["80U"], 75000)
        self.assertEqual(d["80DDB"], 40000)
        self.assertEqual(d["80EEB"], 150000)
        self.assertEqual(d["80EEA"], 90000)
        self.assertEqual(d["80GGC"], 5000)
        self.assertEqual(d["80E"], 300000)
        self.assertEqual(ded_lines(prof(**{"80DDB": 60000, "ddb_senior": True}))[0]["80DDB"], 60000)

    def test_new_regime_ignores_them(self):
        a = compute(prof(), RSU0, get_rules("2026-27"), "new")["net_tax"]
        b = compute(prof(claim_80gg=True, **{"80DD": "severe", "80G_100": 50000, "80E": 100000}), RSU0, get_rules("2026-27"), "new")["net_tax"]
        self.assertEqual(a, b)


class PersonalDetails(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init()
        cls.c = app.test_client()

    def test_name_split_merge_and_itr(self):
        from tests.test_itr import DETAILS
        c = self.c
        h = {"X-Profile": str(c.post("/api/people", json={"name": "Details"}).get_json()["id"])}
        base = {k: v for k, v in DETAILS.items() if k not in ("first_name", "last_name")}
        r = c.put("/api/itr/details", json={"details": {**base, "name_as_pan": "asha kumari rao"}, "pan": "abcpr1234f", "dob": "01011990"}, headers=h)
        self.assertEqual(r.status_code, 200)
        c.put("/api/itr/details", json={"details": {"mobile": "9123456789"}}, headers=h)     # partial save keeps the rest
        d = c.get("/api/itr/details", headers=h).get_json()
        self.assertEqual(d["details"]["name_as_pan"], "asha kumari rao")
        self.assertEqual(d["details"]["mobile"], "9123456789")
        self.assertEqual(d["details"]["bank_ifsc"], "SBIN0001234")
        self.assertEqual(d["pan"], "ABCPR1234F")
        self.assertEqual(d["dob"], "01011990")
        p = c.get("/api/profile/2025-26", headers=h).get_json()
        p["regime"] = "old"
        p["salary"].update(gross=1800000, basic=800000, rent_paid=240000, hra_received=0)
        p["taxes"]["tds_salary_till_date"] = 200000
        p["deductions"].update({"80E": 120000, "80G_100": 5000, "80DD": "normal", "80DDB": 30000, "claim_80gg": True})
        c.put("/api/profile/2025-26", json=p, headers=h)
        res = c.get("/api/itr/2025-26", headers=h).get_json()
        self.assertEqual(res["validation"]["errors"], [], res["validation"]["errors"][:5])
        self.assertEqual(res["form"], "ITR-1")                   # salary + deductions only: the simplest form
        body = json.loads(c.get("/api/itr/2025-26/json", headers=h).data)["ITR"]["ITR1"]
        name = body["PersonalInfo"]["AssesseeName"]
        self.assertEqual((name["FirstName"], name["MiddleName"], name["SurNameOrOrgName"]), ("ASHA", "KUMARI", "RAO"))
        self.assertEqual(body["PersonalInfo"]["Address"]["MobileNo"], 9123456789)
        self.assertEqual(body["Verification"]["Declaration"]["AssesseeVerName"], "ASHA KUMARI RAO")
        via = body["ITR1_IncomeDeductions"]["UsrDeductUndChapVIA"]
        self.assertEqual(via["Section80E"], 120000)
        self.assertEqual(via["Section80G"], 5000)
        self.assertEqual(via["Section80DD"], 75000)
        self.assertEqual(via["Section80DDB"], 30000)
        self.assertEqual(via["Section80GG"], 60000)
        self.assertEqual(via["Section80DDBUsrType"], "1")

    def test_bad_values_rejected(self):
        h = {"X-Profile": str(self.c.post("/api/people", json={"name": "Bad"}).get_json()["id"])}
        for body in ({"pan": "ABC123"}, {"details": {"aadhaar": "1234"}}, {"details": {"mobile": "12345"}}, {"details": {"email": "x@"}}):
            self.assertEqual(self.c.put("/api/itr/details", json=body, headers=h).status_code, 400, body)


if __name__ == "__main__":
    unittest.main()
