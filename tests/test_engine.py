import unittest
from datetime import date

from app.rules import get_rules
from app.tax_engine import compute, slab_tax
from app.advance_tax import plan
from app.fx import FxTable
from app import rsu

R = get_rules("2026-27")


def prof(**kw):
    p = {"age": "below60", "salary": {"gross": 0}, "deductions": {}, "taxes": {}, "dated": []}
    for k, v in kw.items():
        if isinstance(v, dict):
            p.setdefault(k, {}).update(v)
        else:
            p[k] = v
    return p


class NewRegime(unittest.TestCase):
    def test_zero_tax_up_to_12_75L_salary(self):
        r = compute(prof(salary={"gross": 1275000}), None, R, "new")
        self.assertEqual(r["total_income"], 1200000)
        self.assertEqual(r["total_tax"], 0)

    def test_20L(self):
        r = compute(prof(salary={"gross": 2075000}), None, R, "new")
        self.assertEqual(r["normal_tax"], 200000)
        self.assertEqual(r["total_tax"], 208000)

    def test_marginal_relief_87a(self):
        r = compute(prof(salary={"gross": 1285000}), None, R, "new")   # taxable 12.10L
        self.assertEqual(r["total_tax"], 10400)                          # 10,000 + 4% cess

    def test_surcharge_10pct(self):
        r = compute(prof(salary={"gross": 6075000}), None, R, "new")   # taxable 60L
        self.assertEqual(r["normal_tax"], 1380000)
        self.assertAlmostEqual(r["surcharge"], 138000)
        self.assertEqual(r["total_tax"], 1578720)

    def test_surcharge_marginal_relief(self):
        r = compute(prof(salary={"gross": 5085000}), None, R, "new")   # taxable 50.10L
        self.assertAlmostEqual(r["surcharge"], 7000)
        self.assertEqual(r["total_tax"], 1133600)

    def test_rebate_not_on_special_rate_gains(self):
        p = prof(salary={"gross": 875000}, dated=[{"type": "stcg_111a", "amount": 200000, "date": "2026-06-01"}])
        r = compute(p, None, R, "new")   # normal 8L (rebate covers 20k), 111A 2L @20% not rebated
        self.assertEqual(r["total_tax"], round(40000 * 1.04))

    def test_ltcg_112a_exemption(self):
        p = prof(salary={"gross": 2475000}, dated=[{"type": "ltcg_112a", "amount": 225000, "date": "2026-06-01"}])
        r = compute(p, None, R, "new")
        normal = slab_tax(2400000, R["new"]["slabs"])
        self.assertEqual(r["total_tax"], round((normal + 100000 * 0.125) * 1.04 / 10) * 10)

    def test_stcl_setoff_against_ltcg(self):
        p = prof(salary={"gross": 2475000}, dated=[
            {"type": "ltcg_112", "amount": 300000, "date": "2026-06-01"},
            {"type": "stcg_slab", "amount": -100000, "date": "2026-07-01"}])
        r = compute(p, None, R, "new")
        self.assertEqual(r["cg"]["ltcg_112"], 200000)


class OldRegime(unittest.TestCase):
    def test_basic_old(self):
        p = prof(salary={"gross": 1050000, "professional_tax": 2500}, deductions={"80C": 200000})
        r = compute(p, None, R, "old")
        self.assertEqual(r["total_income"], 847500)
        self.assertEqual(r["total_tax"], round(82000 * 1.04 / 10) * 10)

    def test_hra_metro8(self):
        p = prof(city="Bengaluru", salary={"gross": 2000000, "basic": 800000, "hra_received": 400000,
                                           "rent_paid": 360000})
        r = compute(p, None, R, "old")
        # least of 4,00,000 / 3,60,000-80,000=2,80,000 / 50% of 8L = 4L  -> 2,80,000
        hra = [l for l in r["lines"] if l["label"].startswith("Less: HRA")][0]
        self.assertEqual(hra["amount"], -280000)

    def test_rebate_old(self):
        r = compute(prof(salary={"gross": 550000}), None, R, "old")   # taxable 5L
        self.assertEqual(r["total_tax"], 0)


class RSU(unittest.TestCase):
    def setUp(self):
        self.fx = FxTable({"2026-04-30": 85.0, "2026-07-31": 86.0, "2028-06-30": 90.0})
        self.lots = [{"id": 1, "kind": "RSU", "symbol": "ABC", "vest_date": "2026-05-10", "shares": 100,
                      "fmv_usd": 50, "shares_withheld": 30}]

    def test_perquisite_and_stcg(self):
        sales = [{"id": 1, "symbol": "ABC", "sale_date": "2026-08-20", "shares": 60, "price_usd": 60, "fees_usd": 5}]
        a = rsu.analyse(self.lots, sales, [], self.fx, {})
        self.assertEqual(a["lots"][0]["perq_inr"], 425000)          # perquisite on all 100 shares
        p = a["pieces"][0]
        self.assertEqual(p["term"], "STCG")
        self.assertAlmostEqual(p["gain_inr"], 60 * 60 * 86 - 5 * 86 - 60 * 50 * 85)
        self.assertAlmostEqual(a["lots"][0]["remaining"], 10)        # 100 - 30 withheld - 60 sold

    def test_ltcg_after_24_months(self):
        sales = [{"id": 1, "symbol": "ABC", "sale_date": "2028-07-15", "shares": 10, "price_usd": 70}]
        a = rsu.analyse(self.lots, sales, [], self.fx, {})
        self.assertEqual(a["pieces"][0]["term"], "LTCG")

    def test_unmatched_sale_warns(self):
        sales = [{"id": 1, "symbol": "ABC", "sale_date": "2026-08-20", "shares": 500, "price_usd": 60}]
        a = rsu.analyse(self.lots, sales, [], self.fx, {})
        self.assertTrue(any("could not be matched" in w for w in a["warnings"]))


class AdvanceTax(unittest.TestCase):
    def test_schedule_and_234c(self):
        # tax 2,08,000 on 20L; TDS 1,08,000 -> liability 1,00,000
        p = prof(salary={"gross": 2075000}, taxes={"tds_salary_till_date": 108000})
        a = plan(p, None, R, "new", [], date(2026, 11, 30))
        self.assertTrue(a["required"])
        inst = a["installments"]
        self.assertEqual(inst[0]["interest_234c"], 450)     # 15,000 x 3%
        self.assertEqual(inst[1]["interest_234c"], 1350)    # 45,000 x 3%
        self.assertEqual(inst[2]["status"], "next")
        self.assertEqual(inst[2]["suggested_payment"], 75000)

    def test_capital_gain_proviso(self):
        p = prof(salary={"gross": 2075000}, taxes={"tds_salary_till_date": 208000},
                 dated=[{"type": "ltcg_112", "amount": 400000, "date": "2026-11-01"}])
        a = plan(p, None, R, "new", [], date(2026, 11, 30))
        inst = a["installments"]
        self.assertEqual(inst[0]["liability_basis"], 0)
        self.assertEqual(inst[1]["interest_234c"], 0)
        self.assertEqual(inst[2]["liability_basis"], 52000)  # 4L x 12.5% x 1.04
        self.assertEqual(inst[2]["suggested_payment"], 39000)

    def test_below_threshold(self):
        p = prof(salary={"gross": 2075000}, taxes={"tds_salary_till_date": 200000})
        a = plan(p, None, R, "new", [], date(2026, 11, 30))
        self.assertFalse(a["required"])


if __name__ == "__main__":
    unittest.main()
