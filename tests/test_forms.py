import json
import os
import tempfile
import unittest

os.environ.setdefault("TAXCALC_DATA_DIR", tempfile.mkdtemp(prefix="taxcalc_test_"))

from app import db  # noqa: E402
from app.extractors import parse_ais_tis  # noqa: E402
from app.rules import get_rules  # noqa: E402
from app.server import app  # noqa: E402
from app.tax_engine import compute, own_business  # noqa: E402

FY = "2025-26"
BASE = {
    "name_as_pan": "ASHA KUMARI RAO", "father_name": "RAVI RAO", "aadhaar": "123412341234", "mobile": "9876543210",
    "email": "asha@example.com", "flat": "12", "building": "Lake View", "area": "Indiranagar", "city": "Bengaluru",
    "state": "Karnataka", "pin": "560038", "place": "Bengaluru", "employer_name": "ACME INDIA PRIVATE LIMITED",
    "employer_tan": "BLRA01234A", "employer_type": "OTH", "employer_address": "MG Road", "employer_city": "Bengaluru",
    "employer_state": "Karnataka", "employer_pin": "560001", "bank_ifsc": "SBIN0001234", "bank_name": "State Bank of India",
    "bank_account": "12345678901", "bank_type": "SB", "bank2_ifsc": "HDFC0000123", "bank2_name": "HDFC Bank", "bank2_account": "50100012345",
    "hp1_address": "12 Lake View, Indiranagar", "hp1_city": "Bengaluru", "hp1_state": "Karnataka", "hp1_pin": "560038",
    "hp1_lender": "SBI Home Loans", "hp1_loan_account": "HL12345", "hp1_loan_date": "2021-04-01", "hp1_loan_amount": "5000000",
    "hp1_loan_outstanding": "3800000", "el_lender": "Canara Bank", "el_account": "EL998877", "el_date": "2022-06-01",
    "el_amount": "1500000", "el_outstanding": "900000",
}


class Forms(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init()
        cls.c = app.test_client()

    def person(self, name, details=None, **prof):
        c = self.c
        h = {"X-Profile": str(c.post("/api/people", json={"name": name}).get_json()["id"])}
        p = c.get(f"/api/profile/{FY}", headers=h).get_json()
        p["salary"].update(gross=1500000, basic=600000, professional_tax=2500)
        p["taxes"]["tds_salary_till_date"] = 150000
        for k, v in prof.items():
            if isinstance(v, dict) and isinstance(p.get(k), dict):
                p[k].update(v)
            else:
                p[k] = v
        c.put(f"/api/profile/{FY}", json=p, headers=h)
        c.put("/api/itr/details", json={"details": {**BASE, **(details or {})}, "pan": "ABCPR1234F", "dob": "01011990"}, headers=h)
        return h

    def itr(self, h):
        r = self.c.get(f"/api/itr/{FY}", headers=h).get_json()
        body = json.loads(self.c.get(f"/api/itr/{FY}/json", headers=h).data)["ITR"]
        return r, body

    def test_itr1_full(self):
        h = self.person("ITR-1 person", regime="old", house={"self_interest": 250000},
                        other={"savings_interest": 12000, "fd_interest": 30000},
                        deductions={"80C": 100000, "80E": 60000},
                        tds_entries=[{"name": "STATE BANK OF INDIA", "tan": "MUMS12345C", "section": "94A", "amount": 30000, "tds": 3000}],
                        donations=[{"name": "HELPAGE INDIA", "pan": "AAATH1234K", "address": "C-14 Qutab Institutional Area", "city": "New Delhi",
                                    "state": "Delhi", "pin": "110016", "kind": "50", "amount": 20000, "cash": 0}])
        r, body = self.itr(h)
        self.assertEqual(r["form"], "ITR-1", r["form_reason"])
        self.assertEqual(r["validation"]["errors"], [], r["validation"]["errors"][:5])
        b = body["ITR1"]
        inc = b["ITR1_IncomeDeductions"]
        self.assertEqual(inc["PropertyDetails"][0]["ifLetOut"], "S")
        self.assertEqual(inc["PropertyDetails"][0]["Rentdetails"]["Section24B"]["Section24BDtls"][0]["BankOrInstnName"], "SBI Home Loans")
        self.assertEqual(inc["TotalIncomeChargeableUnHP"], -200000)                      # self-occupied interest capped at ₹2L
        self.assertEqual(inc["UsrDeductUndChapVIA"]["Section80G"], 10000)               # 50% of 20,000
        self.assertEqual(b["Schedule80G"]["TotalEligibleDonationsUs80G"], 10000)
        self.assertEqual(b["Schedule80E"]["Schedule80EDtls"][0]["BankOrInstnName"], "Canara Bank")
        self.assertEqual(b["TDSonOthThanSals"]["TotalTDSonOthThanSals"], 3000)
        self.assertEqual(b["TaxPaid"]["TaxesPaid"]["TDS"], 153000)
        self.assertEqual(len(b["Refund"]["BankAccountDtls"]["AddtnlBankDetails"]), 2)
        self.assertEqual(b["PersonalInfo"]["EmployerCategory"], "OTH")

    def test_itr4_freelance_44ada(self):
        h = self.person("ITR-4 person", biz={"kind": "44ADA", "name": "Asha Design Studio", "code": "16007", "receipts": 2000000,
                                             "receipts_cash": 0, "cash_in_hand": 5000, "bank_balance": 300000, "debtors": 100000})
        r, body = self.itr(h)
        self.assertEqual(r["form"], "ITR-4", r["form_reason"])
        self.assertEqual(r["validation"]["errors"], [], r["validation"]["errors"][:5])
        b = body["ITR4"]
        self.assertEqual(b["ScheduleBP"]["PersumptiveInc44ADA"]["TotPersumptiveInc44ADA"], 1000000)     # 50% of ₹20L
        self.assertEqual(b["IncomeDeductions"]["IncomeFromBusinessProf"], 1000000)
        self.assertEqual(b["ScheduleBP"]["NatOfBus44ADA"][0]["CodeADA"], "16007")
        self.assertEqual(b["FilingStatus"]["ItrFilingDueDate"][5:], "08-31")

    def test_itr3_freelance_actual_and_override(self):
        h = self.person("ITR-3 person", biz={"kind": "actual", "name": "Asha Consulting", "code": "16013", "receipts": 1800000, "expenses": 300000})
        r, body = self.itr(h)
        self.assertEqual(r["form"], "ITR-3", r["form_reason"])
        self.assertEqual(r["validation"]["errors"], [], r["validation"]["errors"][:5])
        pl = body["ITR3"]["PARTA_PL"]["NoBooksOfAccPL"]
        self.assertEqual(pl["NetProfitPrf"], 1500000)
        self.assertEqual(body["ITR3"]["PartB-TI"]["ProfBusGain"]["TotProfBusGain"], 1500000)
        # presumptive receipts above the limit -> ITR-3 with a warning
        h2 = self.person("Big freelancer", biz={"kind": "44ADA", "receipts": 9000000, "code": "14001"})
        r2, _ = self.itr(h2)
        self.assertEqual(r2["form"], "ITR-3")
        self.assertIn("presumptive", r2["form_reason"])

    def test_form_override(self):
        h = self.person("Override", {"form_override": "ITR-2"})
        r, body = self.itr(h)
        self.assertEqual(r["form"], "ITR-2")
        self.assertIn("ITR2", body)
        self.assertEqual(r["validation"]["errors"], [], r["validation"]["errors"][:5])
        h2 = self.person("Bad override", {"form_override": "ITR-4"})          # no business income: ITR-4 not allowed
        r2, _ = self.itr(h2)
        self.assertEqual(r2["form"], "ITR-1")
        self.assertIn("can't be used", r2["form_reason"])

    def test_director_needs_itr2(self):
        h = self.person("Director", {"director": "Y"})
        r, _ = self.itr(h)
        self.assertEqual(r["form"], "ITR-2")
        self.assertIn("director", r["form_reason"])

    def test_foreign_assets_answer_needs_itr2(self):
        h = self.person("Holds RSUs", {"foreign_assets": "Y"})
        r, _ = self.itr(h)
        self.assertEqual(r["form"], "ITR-2")
        self.assertIn("foreign", r["form_reason"])

    def test_presumptive_engine(self):
        o = own_business({"kind": "44AD", "receipts": 1000000, "receipts_cash": 200000})
        self.assertAlmostEqual(o["income"], 0.06 * 800000 + 0.08 * 200000)
        o = own_business({"kind": "44ADA", "receipts": 1000000, "declared_profit": 700000})
        self.assertEqual(o["income"], 700000)
        p = {"age": "below60", "salary": {}, "deductions": {}, "house": {}, "other": {}, "taxes": {}, "dated": [],
             "biz": {"kind": "44ADA", "receipts": 1600000}}
        r = compute(p, {"perquisite_inr": 0, "dated_entries": []}, get_rules("2026-27"), "new")
        self.assertEqual(r["business_income"], 800000)
        self.assertEqual(r["net_tax"], 0)                     # ₹8L under the new regime: rebate

    def test_tds_entries_replace_typed_total(self):
        h = self.person("TDS rows", taxes={"tds_other": 999},
                        tds_entries=[{"name": "HDFC BANK", "tan": "MUMH03189E", "section": "94A", "amount": 50000, "tds": 5000}])
        comp = self.c.get(f"/api/compute/{FY}", headers=h).get_json()
        self.assertEqual(comp["advance_tax"]["credits"]["tds_other"], 5000)


class AisLayouts(unittest.TestCase):
    CELLS = "\n".join(["Annual Information Statement (AIS)", "Financial Year 2026-27", "Part B1", "1", "TDS-192", "Salary received (Section 192)",
                       "ACME INDIA PRIVATE LIMITED (BLRA01234A)", "2", "8,21,095.00", "SR. NO.", "QUARTER",
                       "1", "Q1(Apr-Jun)", "30/04/2026", "4,00,000.00", "1,00,000.00", "1,00,000.00", "Active",
                       "2", "Q1(Apr-Jun)", "31/05/2026", "4,21,095.00", "1,70,901.00", "1,70,901.00", "Active",
                       "2", "TDS-194A", "Interest other than interest on securities", "STATE BANK OF INDIA (MUMS12345C)", "1", "12,000.00",
                       "1", "Q2(Jul-Sep)", "30/09/2026", "12,000.00", "1,200.00", "1,200.00", "Active"])

    def test_cells_on_separate_lines(self):
        d = parse_ais_tis(self.CELLS, "ais")
        self.assertEqual(d["tds_salary"], 270901)
        self.assertEqual(d["tds_other"], 1200)
        self.assertEqual(d["salary"], 821095)
        self.assertEqual(d["warnings"], [])

    def test_rows_under_wrong_entry_not_counted(self):
        bad = ("Financial Year 2026-27\n1 TDS-194A Interest other than interest on securities STATE BANK OF INDIA (MUMS12345C) 1 12,000.00\n"
               "1 Q1(Apr-Jun) 30/04/2026 40,00,000.00 10,00,000.00 10,00,000.00 Active\n"
               "2 Q2(Jul-Sep) 30/09/2026 60,00,000.00 15,50,089.00 15,50,089.00 Active\n")
        d = parse_ais_tis(bad, "ais")
        self.assertEqual(d["tds_other"], 0)
        self.assertTrue(d["warnings"])


if __name__ == "__main__":
    unittest.main()
