import os
import tempfile
import unittest

# Keep the end-to-end test away from the real data folder (must be set before app.db is imported)
os.environ.setdefault("TAXCALC_DATA_DIR", tempfile.mkdtemp(prefix="taxcalc_test_"))

from app import advisor, brokers, reconcile  # noqa: E402
from app.extractors import classify, parse_ais_tis  # noqa: E402
from app.rules import get_rules  # noqa: E402
from app.tax_engine import compute  # noqa: E402

AIS = """Annual Information Statement (AIS)
PAN ABCDE1234F Financial Year 2026-27 Assessment Year 2027-28
Part B1 - Information relating to TDS/TCS
SR. NO. INFORMATION CODE INFORMATION DESCRIPTION INFORMATION SOURCE COUNT AMOUNT
1 TDS-192 Salary received (Section 192) ACME INDIA PRIVATE LIMITED (BLRA01234A) 8 44,21,095.00
SR. NO. QUARTER DATE OF PAYMENT/CREDIT AMOUNT PAID/CREDITED TDS DEDUCTED TDS DEPOSITED STATUS
1 Q1(Apr-Jun) 30/04/2026 4,00,000.00 1,00,000.00 1,00,000.00 Active
2 Q1(Apr-Jun) 31/05/2026 4,21,095.00 1,70,901.00 1,70,901.00 Active
3 Q2(Jul-Sep) 30/09/2026 36,00,000.00 10,00,000.00 10,00,000.00 Active
2 TDS-194 Dividend (Section 194) INFOSYS LIMITED (MUMI12345B) 1 6,000.00
1 Q1(Apr-Jun) 15/06/2026 6,000.00 600.00 600.00 Active
Part B2 - SFT information
3 SFT-016(SB) Interest income STATE BANK OF INDIA (MUMS12345C) 1 2,345.00
4 SFT-017 Sale of securities and units of mutual fund ZERODHA BROKING LIMITED (BLRZ12345D) 3 1,25,000.00
5 SFT-015 Dividend income UPSTOX (MUMU12345E) 4 1,467.00
Part B3 - Information relating to payment of taxes
1 2027-28 Advance Tax (100) 0510308 15/09/2026 12345 50,000.00
"""

TIS = """Taxpayer Information Summary (TIS)
Financial Year 2026-27
SR. NO. INFORMATION CATEGORY PROCESSED VALUE ACCEPTED VALUE DERIVED VALUE
1 Salary 44,21,095 44,21,095 44,21,095
2 Interest from savings bank 2,345 2,345 2,345
3 Dividend 7,467 7,467 7,467
4 Sale of securities and units of mutual fund 1,25,000 1,25,000 1,25,000
"""


def base_profile():
    return {"age": "below60", "city": "Bengaluru", "salary": {"gross": 3000000, "basic": 1200000, "hra_received": 600000,
            "professional_tax": 2500}, "deductions": {}, "house": {}, "other": {}, "taxes": {}, "dated": []}


class AisTis(unittest.TestCase):
    def test_ais_entries(self):
        self.assertEqual(classify(AIS), "ais")
        d = parse_ais_tis(AIS, "ais")
        self.assertEqual(d["fy"], "2026-27")
        self.assertEqual(d["pan"], "ABCDE1234F")
        self.assertEqual(d["salary"], 4421095)
        self.assertEqual(d["tds_salary"], 1270901)
        self.assertEqual(d["tds_other"], 600)
        self.assertEqual(d["dividends"], 7467)
        self.assertEqual(d["savings_interest"], 2345)
        self.assertEqual(d["securities_sale"], 125000)
        self.assertEqual(d["tax_payments"], [{"kind": "advance", "date": "2026-09-15", "amount": 50000.0}])
        self.assertEqual(d["items"][0]["source"], "ACME INDIA PRIVATE LIMITED")

    def test_tis_rows(self):
        self.assertEqual(classify(TIS), "tis")
        d = parse_ais_tis(TIS, "tis")
        self.assertEqual(d["salary"], 4421095)
        self.assertEqual(d["dividends"], 7467)
        self.assertEqual(d["securities_sale"], 125000)

    def test_reconcile_only_validates(self):
        ais = {**parse_ais_tis(AIS, "ais"), "kind": "ais", "doc_id": 1}
        profile = base_profile()
        manual = base_profile()
        inr = [{"amount": 1467, "tds": 0}]
        reconcile.own_tax_credits(profile, manual, inr)
        self.assertEqual(profile["taxes"]["tds_other"], 0)            # AIS TDS is not copied in
        self.assertEqual(profile["taxes"]["tcs"], 0)
        trades = [{"sell_value": 100000}]
        r = reconcile.reconcile([ais], None, profile, manual, inr, trades, [])
        st = {x["key"]: x["status"] for x in r["rows"]}
        self.assertEqual(st["dividends"], "missing")                 # 7,467 in AIS vs 1,467 uploaded
        self.assertEqual(st["securities_sale"], "missing")           # 1.25L in AIS vs 1L in P&L
        self.assertEqual(st["payment"], "missing")                   # challan not uploaded
        self.assertEqual(st["savings_interest"], "missing")          # in AIS, not entered by you
        self.assertEqual(st["tds_other"], "missing")
        self.assertNotIn("used", st.values())

    def test_own_documents_win(self):
        profile, manual = base_profile(), base_profile()
        manual["taxes"] = {"tds_other": 900, "tcs": 5000}
        reconcile.own_tax_credits(profile, manual, [{"amount": 10000, "tds": 1000}])
        self.assertEqual(profile["taxes"]["tds_other"], 900)          # typed in
        self.assertEqual(profile["taxes"]["tcs"], 5000)
        profile, manual = base_profile(), base_profile()
        reconcile.own_tax_credits(profile, manual, [{"amount": 10000, "tds": 1000}])
        self.assertEqual(profile["taxes"]["tds_other"], 1000)         # from the dividend report

    def test_ais_upload_changes_nothing(self):
        from app import db, salary
        from app.server import app
        db.init()
        c = app.test_client()
        h = {"X-Profile": str(c.post("/api/people", json={"name": "AIS check"}).get_json()["id"])}
        before = c.get("/api/compute/2026-27", headers=h).get_json()
        import json
        from app import server
        with app.test_request_context(headers=h):
            server._select_profile()
            db.execute("INSERT INTO tax_docs(doc_id,fy,kind,data,created_at) VALUES(?,?,?,?,?)",
                       (None, "2026-27", "ais", json.dumps(parse_ais_tis(AIS, "ais")), "2026-11-30"))
        after = c.get("/api/compute/2026-27", headers=h).get_json()
        for k in ("new", "old"):
            self.assertEqual(before["results"][k]["net_tax"], after["results"][k]["net_tax"])
        self.assertIsNotNone(after["reconcile"])
        self.assertGreater(after["reconcile"]["attention"], 0)
        p = salary.apply(base_profile(), None, [{**parse_ais_tis(AIS, "ais"), "kind": "ais"}])
        self.assertEqual(p["other"], {})
        self.assertEqual(p["dated"], [])


class EducationLoan(unittest.TestCase):
    def test_80e_old_regime_only(self):
        rules = get_rules("2026-27")
        p = base_profile()
        base = {k: compute(p, {"perquisite_inr": 0, "dated_entries": []}, rules, k) for k in ("new", "old")}
        p["deductions"] = {"80E": 240000}                             # no upper limit
        withe = {k: compute(p, {"perquisite_inr": 0, "dated_entries": []}, rules, k) for k in ("new", "old")}
        self.assertEqual(withe["old"]["deductions"] - base["old"]["deductions"], 240000)
        self.assertEqual(withe["new"]["net_tax"], base["new"]["net_tax"])
        self.assertTrue(any(l["label"].startswith("80E") and l["amount"] == -240000 for l in withe["old"]["lines"]))


class HraPlan(unittest.TestCase):
    def test_max_rent(self):
        rules = get_rules("2026-27")
        p = base_profile()
        res = {k: compute(p, {"perquisite_inr": 0, "dated_entries": []}, rules, k) for k in ("new", "old")}
        h = advisor.hra_plan(p, {"perquisite_inr": 0, "dated_entries": []}, rules, res)
        self.assertTrue(h["available"])
        self.assertTrue(h["is50"])                                   # Bengaluru is a 50% city from FY 2026-27
        self.assertEqual(h["max_exemption"], 600000)                 # min(HRA 6L, 50% of 12L)
        self.assertEqual(h["rent_for_max_year"], 720000)             # 6L + 10% of basic
        self.assertEqual(h["rent_for_max_month"], 60000)
        mx = next(o for o in h["options"] if o["is_max"])
        self.assertEqual(mx["exemption"], 600000)


class Dividends(unittest.TestCase):
    def test_gross_from_shares_times_rate(self):
        sheets = [{"name": "d", "rows": [
            ["Scrip Name", "Symbol", "ISIN", "Nature", "Record Date", "Quantity", "Dividend Per Share", "Net Dividend Amount"],
            ["CDSL", "CDSL", "INE736A01011", "Final", "2026-07-17", "60", "12.75", "765"],
            ["BIGCO", "BIG", "INE000A01011", "Final", "2026-08-01", "1000", "10", "9000"],
        ]}]
        rows = brokers.parse_dividend_tables(sheets, "upstox")
        self.assertEqual(rows[0]["amount"], 765)
        self.assertEqual(rows[1]["amount"], 10000)                   # gross, TDS 1,000 added back
        self.assertEqual(rows[1]["tds"], 1000)


class UploadByType(unittest.TestCase):
    def test_forced_type_and_reprocess(self):
        import openpyxl
        from app import db
        from app.server import app
        db.init()
        wb = openpyxl.Workbook()
        ws = wb.active
        for r in [["Scrip Name", "ISIN", "Record Date", "Quantity", "Dividend Per Share", "Dividend Amount"],
                  ["CDSL", "INE736A01011", "2026-07-17", 60, 12.75, 765]]:
            ws.append(r)
        path = os.path.join(tempfile.mkdtemp(), "report.xlsx")
        wb.save(path)
        c = app.test_client()
        with open(path, "rb") as fh:
            r = c.post("/api/upload", data={"files": (fh, "report.xlsx"), "fy": "2026-27", "doc_type": "inr_dividend"},
                       content_type="multipart/form-data").get_json()["results"][0]
        self.assertEqual(r["type"], "inr_dividend")
        self.assertEqual(r["summary"]["dividends"], 1)
        comp = c.get("/api/compute/2026-27").get_json()
        self.assertEqual(len(comp["inr_income"]), 1)
        self.assertIn("hra_plan", comp)
        r2 = c.post(f"/api/documents/{r['doc_id']}/reprocess", json={"doc_type": "other"}).get_json()
        self.assertEqual(r2["type"], "other")
        self.assertEqual(len(c.get("/api/compute/2026-27").get_json()["inr_income"]), 0)


if __name__ == "__main__":
    unittest.main()


class UploadFromSection(unittest.TestCase):
    def test_family_detection(self):
        from app import pipeline
        self.assertEqual(pipeline._in_family("salary", "form16"), "form16")
        self.assertEqual(pipeline._in_family("salary", "ais"), "payslip")
        self.assertEqual(pipeline._in_family("stock", "ibkr"), "ibkr")
        self.assertEqual(pipeline._in_family("stock", "pnl"), "rsu")
        self.assertEqual(pipeline._in_family("indian", "inr_dividend"), "inr_dividend")
        self.assertEqual(pipeline._in_family("indian", "rsu", "Tradewise P&L realised profit ISIN buy value sell value"), "pnl")

    def test_indian_upload_detects_dividends(self):
        import openpyxl
        from app import db
        from app.server import app
        db.init()
        wb = openpyxl.Workbook()
        for r in [["Scrip Name", "ISIN", "Record Date", "Quantity", "Dividend Per Share", "Dividend Amount"],
                  ["CDSL", "INE736A01011", "2026-07-17", 60, 12.75, 765]]:
            wb.active.append(r)
        path = os.path.join(tempfile.mkdtemp(), "statement.xlsx")
        wb.save(path)
        c = app.test_client()
        h = {"X-Profile": str(c.post("/api/people", json={"name": "Section upload"}).get_json()["id"])}
        with open(path, "rb") as fh:
            r = c.post("/api/upload", data={"files": (fh, "statement.xlsx"), "fy": "2026-27", "doc_type": "indian"},
                       content_type="multipart/form-data", headers=h).get_json()["results"][0]
        self.assertEqual(r["type"], "inr_dividend")
