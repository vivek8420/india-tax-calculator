"""Form 16 PDFs in the official layout (fake data, made by fixtures/form16/generate.py): TRACES Part A with the
challan table, Part B (Annexure) with wrapped labels and amounts on the first / middle / last line, Indian digit
grouping, Part B without the 'Form No. 16' heading, and a last employer's Form 16 that reports item 1(e)."""
import json
import os
import tempfile
import unittest

os.environ.setdefault("TAXCALC_DATA_DIR", tempfile.mkdtemp(prefix="taxcalc_test_"))

from app import db, salary  # noqa: E402
from app.extractors import classify, parse_form16, pdf_lines, pdf_texts  # noqa: E402
from app.server import app  # noqa: E402

DIR = os.path.join(os.path.dirname(__file__), "fixtures", "form16")
FY = "2025-26"
ACME = {"salary_17_1": 1834560, "perq_17_2": 412300.5, "profits_17_3": 0, "gross_total": 2246860.5, "std_deduction": 75000,
        "pt": 2500, "income_salaries": 2169360.5, "employer_nps": 96000, "taxable_income": 2073360.5}


def read(name):
    path = os.path.join(DIR, name)
    plain, layout = pdf_texts(path)
    return plain, parse_form16(plain, layout, pdf_lines(path))


class Reading(unittest.TestCase):
    def test_full_form16_each_layout(self):
        for name in ("acme_full_middle.pdf", "acme_full_bottom_indian.pdf"):
            plain, d = read(name)
            self.assertEqual(classify(plain), "form16", name)          # not a 'challan' because Part A lists challans
            for k, v in ACME.items():
                self.assertAlmostEqual(d[k], v, places=2, msg=f"{name} {k}")
            self.assertEqual(d["tds_total"], 322400)
            self.assertEqual(d["tds_source"], "part_a")
            self.assertEqual(d["part"], "AB")
            self.assertEqual(d["employer"], "ACME TECHNOLOGIES PRIVATE LIMITED")
            self.assertEqual(d["tan"], "BLRA01234A")
            self.assertEqual((d["period_from"], d["period_to"]), ("2025-04-01", "2026-03-31"))
            self.assertEqual(d["fy"], FY)
            self.assertEqual(d["employer_regime"], "new")
            self.assertEqual(d["warnings"], [])

    def test_part_a_only(self):
        plain, d = read("acme_partA.pdf")
        self.assertEqual(classify(plain), "form16")
        self.assertEqual(d["part"], "A")
        self.assertEqual((d["amount_paid"], d["tds_total"]), (2246860.5, 322400))
        self.assertEqual(d["fy"], FY)

    def test_part_b_without_heading(self):
        plain, d = read("acme_partB_noheading.pdf")
        self.assertEqual(classify(plain), "form16")
        self.assertEqual(d["part"], "B")
        self.assertAlmostEqual(d["gross_total"], 2246860.5)

    def test_item_1e(self):
        _, d = read("beta_full_with_1e.pdf")
        self.assertEqual(d["gross_total"], 975000)
        self.assertAlmostEqual(d["other_employer_salary"], 2246860.5)
        self.assertEqual(d["exemptions_10"], 180000)
        self.assertEqual(d["tds_total"], 98000)
        self.assertEqual(d["employer_regime"], "old")
        self.assertEqual(d["employer"], "BETA SOFTWARE SOLUTIONS PVT. LTD.")


class Totals(unittest.TestCase):
    def docs(self, *names):
        out = []
        for i, n in enumerate(names, 1):
            d = read(n)[1]
            d["id"] = i
            out.append(d)
        return out

    def test_part_a_plus_part_b(self):
        certs, notes, _ = salary.combine_form16(self.docs("acme_partA.pdf", "acme_partB_noheading.pdf"))
        self.assertEqual(len(certs), 1)
        self.assertAlmostEqual(certs[0]["gross_incl_perq"], 2246860.5)
        self.assertEqual(certs[0]["tds_total"], 322400)

    def test_1e_alone_is_added(self):
        certs, _, warns = salary.combine_form16(self.docs("beta_full_with_1e.pdf"))
        self.assertAlmostEqual(sum(c["gross_incl_perq"] for c in certs), 975000 + 2246860.5)
        self.assertTrue(any("item 1(e)" in w for w in warns))

    def test_1e_not_doubled_when_both_uploaded(self):
        certs, notes, warns = salary.combine_form16(self.docs("acme_full_middle.pdf", "beta_full_with_1e.pdf", "acme_full_middle.pdf"))
        self.assertEqual(len(certs), 2)
        self.assertAlmostEqual(sum(c["gross_incl_perq"] for c in certs), 975000 + 2246860.5)
        self.assertEqual(sum(c["tds_total"] for c in certs), 322400 + 98000)
        self.assertFalse(any("item 1(e)" in w for w in warns))

    def test_correction(self):
        docs = self.docs("acme_full_middle.pdf")
        key = salary.cert_key(docs[0])
        certs, _, _ = salary.combine_form16(docs, {key: {"gross_total": 2300000, "tds_total": 330000}})
        self.assertEqual(certs[0]["gross_incl_perq"], 2300000)
        self.assertEqual(certs[0]["tds_total"], 330000)
        self.assertEqual(certs[0]["fixed"], ["gross_total", "tds_total"])


class Upload(unittest.TestCase):
    def test_upload_through_salary(self):
        db.init()
        c = app.test_client()
        h = {"X-Profile": str(c.post("/api/people", json={"name": "Form 16 uploads"}).get_json()["id"])}
        types = []
        for n in ("acme_full_middle.pdf", "beta_full_with_1e.pdf", "acme_full_middle.pdf"):
            with open(os.path.join(DIR, n), "rb") as fh:
                r = c.post("/api/upload", data={"files": (fh, n), "fy": "2026-27", "doc_type": "salary"},
                           content_type="multipart/form-data", headers=h).get_json()["results"][0]
            types.append((r["type"], r["status"], r["fy"]))
        self.assertEqual(types, [("form16", "ok", FY), ("form16", "ok", FY), ("form16", "duplicate", FY)])
        comp = c.get(f"/api/compute/{FY}", headers=h).get_json()
        a = comp["salary"]["annual"]
        self.assertEqual(comp["salary"]["source"], "form16")
        self.assertAlmostEqual(a["gross_incl_rsu"], 975000 + 2246860.5)
        self.assertEqual(a["tds_so_far"], 322400 + 98000)
        self.assertEqual(len(comp["employers"]), 2)
        lines = {l["label"]: l["amount"] for l in comp["results"]["new"]["lines"]}
        self.assertAlmostEqual(lines["Salary u/s 17(1) + 17(3), from Form 16"] + lines["Perquisites u/s 17(2) (RSU / ESPP etc.), from Form 16"],
                               975000 + 2246860.5, places=0)
        key = comp["employers"][0]["key"]
        self.assertEqual(c.put("/api/form16/fix", json={"key": key, "values": {"tds_total": "3,30,000"}}, headers=h).status_code, 200)
        comp = c.get(f"/api/compute/{FY}", headers=h).get_json()
        self.assertEqual(comp["salary"]["annual"]["tds_so_far"], 330000 + 98000)
        self.assertEqual(c.put("/api/form16/fix", json={"key": key, "values": {"tds_total": "abc"}}, headers=h).status_code, 400)


if __name__ == "__main__":
    unittest.main()
