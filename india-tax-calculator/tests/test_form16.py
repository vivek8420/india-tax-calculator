"""Several Form 16s in one year (two employers, Part A + Part B, re-uploads) and Form 16A from a freelance client."""
import json
import os
import tempfile
import unittest

os.environ.setdefault("TAXCALC_DATA_DIR", tempfile.mkdtemp(prefix="taxcalc_test_"))

from app import db, pipeline, salary, server  # noqa: E402
from app.extractors import classify, parse_form16, parse_form16a  # noqa: E402
from app.rules import get_rules  # noqa: E402
from app.server import app  # noqa: E402

FY = "2025-26"

PART_A = """FORM NO. 16
[See rule 31(1)(a)]
PART A
Certificate under Section 203 of the Income-tax Act, 1961 for tax deducted at source on salary
Certificate No. QWERTY1   Last updated on 10-Jun-2026
Name and address of the Employer   Name and address of the Employee
ACME TECHNOLOGIES PRIVATE LIMITED ASHA RAO
PAN of the Deductor TAN of the Deductor PAN of the Employee
AAACA1234B BLRA01234A ABCPR1234F
CIT (TDS) Assessment Year Period with the Employer
Bengaluru 2026-27 From 01-Apr-2025 To 30-Sep-2025
Summary of amount paid/credited and tax deducted at source thereon in respect of the employee
Quarter(s) Receipt Numbers of original quarterly statements Amount paid/credited Amount of tax deducted Amount of tax deposited
Q1 QQAB1234 300000.00 30000.00 30000.00
Q2 QQAB1235 300000.00 30000.00 30000.00
Total (Rs.) 600000.00 60000.00 60000.00
"""

PART_B = """FORM NO. 16
PART B
Details of Salary Paid and any other income and tax deducted
Name and address of the Employer
ACME TECHNOLOGIES PRIVATE LIMITED
TAN of the Deductor BLRA01234A
Assessment Year 2026-27 Period with the Employer From 01-Apr-2025 To 30-Sep-2025
1. Gross Salary
(a) Salary as per provisions contained in section 17(1) 580000.00
(b) Value of perquisites under section 17(2) (as per Form No. 12BA, wherever applicable) 20000.00
(c) Profits in lieu of salary under section 17(3) 0.00
Tax on employment under section 16(iii) 1250.00
Total taxable income 520000.00
Tax on total income 15000.00
Net tax payable 59000.00
"""

FORM_16A = """FORM NO. 16A
[See rule 31(1)(b)]
Certificate under section 203 of the Income-tax Act, 1961 for tax deducted at source
Certificate No. ZXCVB99   Last updated on 05-Jun-2026
Name and address of the Deductor   Name and address of the Deductee
BRIGHT PIXEL STUDIOS LLP ASHA RAO
PAN of the Deductor TAN of the Deductor PAN of the Deductee
AAFFB1234C MUMB09876D ABCPR1234F
Assessment Year 2026-27 Period From 01-Apr-2025 To 31-Mar-2026
Summary of payment
1 400000.00 194J 15/07/2025
2 400000.00 194J 15/01/2026
Total (Rs.) 800000.00 80000.00 80000.00
"""


def f16(**kw):
    d = {"salary_17_1": 1000000, "perq_17_2": 0, "tds_total": 100000, "pt": 2500}
    d.update(kw)
    return d


class Parse(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(classify(FORM_16A), "form16a")
        self.assertEqual(classify(PART_A), "form16")
        self.assertEqual(classify(PART_B), "form16")

    def test_part_a(self):
        a = parse_form16(PART_A)
        self.assertEqual(a["tan"], "BLRA01234A")
        self.assertEqual((a["period_from"], a["period_to"]), ("2025-04-01", "2025-09-30"))
        self.assertEqual(a["fy"], "2025-26")
        self.assertEqual(a["part"], "A")
        self.assertEqual(a["amount_paid"], 600000)
        self.assertEqual(a["tds_total"], 60000)
        self.assertEqual(a["cert_no"], "QWERTY1")
        self.assertEqual(a["employer"], "ACME TECHNOLOGIES PRIVATE LIMITED")

    def test_part_b(self):
        b = parse_form16(PART_B)
        self.assertEqual(b["part"], "B")
        self.assertEqual(b["salary_17_1"], 580000)
        self.assertEqual(b["perq_17_2"], 20000)
        self.assertEqual(b["tan"], "BLRA01234A")

    def test_form16a(self):
        d = parse_form16a(FORM_16A)
        self.assertEqual(d["tan"], "MUMB09876D")
        self.assertEqual(d["section"], "194J")
        self.assertEqual(d["section_code"], "94J-B")
        self.assertEqual(d["amount_paid"], 800000)
        self.assertEqual(d["tds_total"], 80000)
        self.assertEqual(d["employer"], "BRIGHT PIXEL STUDIOS LLP")


class Combine(unittest.TestCase):
    def test_two_employers_are_added(self):
        certs, _, _ = salary.combine_form16([
            f16(id=1, tan="BLRA01234A", employer="ACME", period_from="2025-04-01", period_to="2025-09-30", salary_17_1=600000, tds_total=60000),
            f16(id=2, tan="MUMB01234B", employer="BETA", period_from="2025-10-01", period_to="2026-03-31", salary_17_1=900000, tds_total=110000)])
        self.assertEqual(len(certs), 2)
        d = salary.derive([], certs and [
            f16(id=1, tan="BLRA01234A", period_from="2025-04-01", period_to="2025-09-30", salary_17_1=600000, tds_total=60000),
            f16(id=2, tan="MUMB01234B", period_from="2025-10-01", period_to="2026-03-31", salary_17_1=900000, tds_total=110000)],
            get_rules(FY), None)
        self.assertEqual(d["source"], "form16")
        self.assertEqual(d["annual"]["gross_incl_rsu"], 1500000)
        self.assertEqual(d["annual"]["tds_so_far"], 170000)
        self.assertEqual(d["annual"]["pt"], 5000)
        self.assertEqual(len(d["employers"]), 2)

    def test_duplicate_is_counted_once(self):
        a = f16(id=1, tan="BLRA01234A", period_from="2025-04-01", period_to="2026-03-31")
        certs, notes, _ = salary.combine_form16([a, {**a, "id": 2}])
        self.assertEqual(len(certs), 1)
        self.assertTrue(any("ignored" in n for n in notes))
        self.assertTrue(pipeline.same_certificate(a, {**a, "id": 2}))

    def test_part_a_and_b_are_merged(self):
        a, b = parse_form16(PART_A), parse_form16(PART_B)
        a.update(id=1)
        b.update(id=2)
        certs, notes, _ = salary.combine_form16([a, b])
        self.assertEqual(len(certs), 1)
        c = certs[0]
        self.assertEqual(c["part"], "AB")
        self.assertEqual(c["tds_total"], 60000)                 # Part A's deposited TDS wins over Part B's figure
        self.assertEqual(c["gross_incl_perq"], 600000)
        self.assertFalse(pipeline.same_certificate(a, b))       # both are stored
        self.assertTrue(any("combined" in n for n in notes))

    def test_revised_form16_replaces(self):
        a = f16(id=1, tan="BLRA01234A", period_from="2025-04-01", period_to="2026-03-31", salary_17_1=1000000)
        b = f16(id=2, tan="BLRA01234A", period_from="2025-04-01", period_to="2026-03-31", salary_17_1=1100000)
        certs, _, warns = salary.combine_form16([a, b])
        self.assertEqual(len(certs), 1)
        self.assertEqual(certs[0]["salary_17_1"], 1100000)
        self.assertTrue(any("revised" in w for w in warns))

    def test_same_employer_two_periods_are_added(self):
        a = f16(id=1, tan="BLRA01234A", period_from="2025-04-01", period_to="2025-06-30", salary_17_1=300000)
        b = f16(id=2, tan="BLRA01234A", period_from="2025-09-01", period_to="2026-03-31", salary_17_1=700000)
        certs, _, _ = salary.combine_form16([a, b])
        self.assertEqual(len(certs), 2)

    def test_form16_then_payslips(self):
        cert = f16(id=1, tan="BLRA01234A", employer="OLD CO", period_from="2025-04-01", period_to="2025-09-30", salary_17_1=600000, tds_total=60000, pt=1250)
        slips = [{"id": i, "month": m, "gross": 100000, "gross_excl_rsu": 100000, "basic": 40000, "tds": 10000, "pt": 200, "pf": 4800,
                  "confidence": "high"} for i, m in enumerate(["2025-10", "2025-11"], 1)]
        d = salary.derive(slips, [cert], get_rules(FY), None)
        self.assertEqual(d["source"], "mixed")
        a = d["annual"]
        self.assertEqual(a["gross"], 600000 + 100000 * 6)       # Oct-Nov payslips + Dec-Mar projected
        self.assertEqual(a["tds_so_far"], 60000 + 20000)
        self.assertFalse(any("No payslips for" in w for w in d["warnings"]))
        self.assertEqual([m["kind"] for m in d["months"]][:6], ["form16"] * 6)


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init()
        cls.c = app.test_client()

    def person(self, name, docs, **prof):
        h = {"X-Profile": str(self.c.post("/api/people", json={"name": name}).get_json()["id"])}
        p = self.c.get(f"/api/profile/{FY}", headers=h).get_json()
        p.update(prof)
        self.c.put(f"/api/profile/{FY}", json=p, headers=h)
        with app.test_request_context(headers=h):
            server._select_profile()
            for kind, d in docs:
                db.execute("INSERT INTO tax_docs(doc_id,fy,kind,data,created_at) VALUES(?,?,?,?,?)", (None, FY, kind, json.dumps(d), "2026-06-20"))
        self.c.put("/api/itr/details", json={"details": {"employer_name": "ACME TECHNOLOGIES PRIVATE LIMITED", "employer_tan": "BLRA01234A",
                                                         "employer_address": "MG Road", "employer_city": "Bengaluru", "employer_state": "Karnataka",
                                                         "employer2_address": "BKC", "employer2_city": "Mumbai", "employer2_state": "Maharashtra"},
                                             "pan": "ABCPR1234F", "dob": "01011990"}, headers=h)
        return h

    def three_certs(self):
        a = parse_form16(PART_A + PART_B)                               # one employer, combined Part A + B PDF
        b = f16(tan="MUMB01234B", employer="BETA SOFTWARE PRIVATE LIMITED", period_from="2025-10-01", period_to="2026-03-31",
                salary_17_1=900000, tds_total=110000, part="AB")
        return [("form16", a), ("form16", b), ("form16", dict(a)), ("form16a", parse_form16a(FORM_16A))]

    def test_three_form16_use_case(self):
        h = self.person("Three Form 16s", self.three_certs())
        c = self.c.get(f"/api/compute/{FY}", headers=h).get_json()
        self.assertEqual(c["salary"]["source"], "form16")
        self.assertEqual(c["salary"]["annual"]["gross_incl_rsu"], 600000 + 900000)     # the repeated certificate is not added twice
        self.assertEqual(c["salary"]["annual"]["tds_so_far"], 60000 + 110000)
        self.assertEqual(len(c["employers"]), 2)
        self.assertEqual(c["taxes_paid"]["tds_other"], 80000)                          # Form 16A TDS credited
        self.assertEqual(c["freelance"]["receipts"], 800000)
        self.assertTrue(any("Form 16A" in w for w in c["warnings"]))
        ch = c["itr_choice"]
        self.assertEqual(ch["form"], "ITR-3")                                          # fees not yet declared presumptive
        self.assertEqual(ch["due_date"][:4], "2026")
        r = self.c.get(f"/api/itr/{FY}", headers=h).get_json()
        body = json.loads(self.c.get(f"/api/itr/{FY}/json", headers=h).data)["ITR"]["ITR3"]
        sal = body["ScheduleS"]["Salaries"]
        self.assertEqual(len(sal), 2)
        self.assertEqual({s.get("TANofEmployer") for s in sal}, {"BLRA01234A", "MUMB01234B"})
        self.assertEqual(sum(s["Salarys"]["GrossSalary"] for s in sal), 1500000)
        beta = next(s for s in sal if s.get("TANofEmployer") == "MUMB01234B")
        self.assertEqual(beta["AddressDetail"]["CityOrTownOrDistrict"], "Mumbai")      # from 'Other employers'
        tds1 = body["ScheduleTDS1"]["TDSonSalary"]
        self.assertEqual(sorted(t["TotalTDSSal"] for t in tds1), [60000, 110000])
        tds2 = body["ScheduleTDS2"]["TDSOthThanSalaryDtls"]
        self.assertEqual(tds2[0]["TANOfDeductor"], "MUMB09876D")
        self.assertEqual(tds2[0]["HeadOfIncome"], "BP")
        self.assertEqual(r["form"], "ITR-3")

    def test_44ada_takes_receipts_from_16a(self):
        biz = {"kind": "44ADA", "name": "Design work", "code": "16019", "receipts": 0, "receipts_cash": 0, "declared_profit": 0,
               "expenses": 0}
        h = self.person("Freelancer 44ADA", [("form16a", parse_form16a(FORM_16A))], biz=biz)
        c = self.c.get(f"/api/compute/{FY}", headers=h).get_json()
        self.assertEqual(c["itr_choice"]["form"], "ITR-4")
        self.assertEqual(c["itr_choice"]["business"]["income"], 400000)
        self.assertEqual(c["itr_choice"]["due_date"], "2026-08-31")
        self.assertTrue(any("taken from your Form 16A" in a for a in c["salary"]["assumptions"]) if c["salary"] else True)


if __name__ == "__main__":
    unittest.main()
