import unittest

from app import extractors as X

PAYSLIP_SIDE_BY_SIDE = """ACME Technologies India Pvt Ltd
Payslip for the month of October 2026
Employee Name : XXXX            Employee ID : 12345
Paid Days : 31                   LOP Days : 0
EARNINGS                     AMOUNT     DEDUCTIONS                AMOUNT
Basic Salary             1,41,667.00     Provident Fund          1,800.00
House Rent Allowance       70,833.00     Professional Tax          200.00
Special Allowance        1,32,500.00     Income Tax             98,450.00
Employer NPS Contribution  19,833.00     NPS Employer           19,833.00
RSU Perquisite           6,32,448.00     RSU Perquisite Recovery 6,32,448.00
Total Earnings           9,97,281.00     Total Deductions       7,52,731.00
Net Pay : 2,44,550.00
"""

PAYSLIP_YTD = """ACME Technologies India Pvt Ltd
Salary Slip - Sep 2026
                                  Current Month        YTD
Basic                               141667.00       850002.00
HRA                                  70833.00       424998.00
Special Allowance                   132500.00       795000.00
Performance Bonus                   300000.00       300000.00
Gross Earnings                      645000.00      2370000.00
PF                                    1800.00        10800.00
Professional Tax                       200.00         1200.00
Income Tax                          118000.00       520000.00
Total Deductions                    120000.00       532000.00
Net Salary                          525000.00      1838000.00
Income Tax Computation (Projected)
Basic                              1700004.00
"""

CHALLAN = """Challan Receipt
Assessment Year : 2027-28
Major Head : Income Tax (Other than Companies) (0021)
Minor Head : Advance Tax (100)
Amount (in Rs.) : Rs 75,000
CIN : 25121400123456SBIN
Date of Deposit : 14-Dec-2026
BSR code : 0002345
Challan No : 00123
Total (A+B+C+D+E+F) Rs 75,000
"""

FIDELITY = """Fidelity Stock Plan Services   Company: ACME CORP (ACME)
Shares Released
Release Date   Grant Date   Grant ID   Shares Released   Market Value Per Share
  Total Value    Shares Withheld   Net Shares
05/15/2026     03/01/2024   1234567    120.000           $52.3000
  $6,276.00      42.000            78.000
Shares Sold
10/20/2026     05/15/2026      50.000        $70.2500     $3,512.50        $0.12
             $3,512.38
Dividends
09/10/2026     Dividend Received                    $31.20
09/10/2026     Non-Resident Tax Withheld on Dividend   ($7.80)
Unvested Schedule
11/15/2026     120.000
"""


class Payslips(unittest.TestCase):
    def test_side_by_side_with_rsu(self):
        p = X.parse_payslip(PAYSLIP_SIDE_BY_SIDE)
        self.assertEqual(X.find_pay_month(PAYSLIP_SIDE_BY_SIDE), "2026-10")
        self.assertEqual(p["confidence"], "high")
        self.assertEqual(p["basic"], 141667)
        self.assertEqual(p["rsu"], 632448)
        self.assertEqual(p["tds"], 98450)
        self.assertEqual(p["gross_excl_rsu"], 364833)
        self.assertEqual(p["employer_nps"], 19833)

    def test_ytd_columns_take_current_month(self):
        p = X.parse_payslip(PAYSLIP_YTD)
        self.assertEqual(X.find_pay_month(PAYSLIP_YTD), "2026-09")
        self.assertEqual(p["gross"], 645000)
        self.assertEqual(p["bonus"], 300000)
        self.assertEqual(p["tds"], 118000)
        self.assertEqual(p["basic"], 141667)       # worksheet section ignored

    def test_classify(self):
        self.assertEqual(X.classify(PAYSLIP_YTD), "payslip")
        self.assertEqual(X.classify(CHALLAN), "challan")
        self.assertEqual(X.classify(FIDELITY), "rsu")


class Challan(unittest.TestCase):
    def test_parse(self):
        c = X.parse_challan(CHALLAN)
        self.assertEqual((c["amount"], c["date"], c["kind"], c["fy"]), (75000, "2026-12-14", "advance", "2026-27"))


class Fidelity(unittest.TestCase):
    def test_wrapped_rows_and_ids(self):
        r = X.parse_rsu_text(FIDELITY)
        v = r["vests"][0]
        self.assertEqual((v["vest_date"], v["shares"], v["fmv_usd"], v["shares_withheld"], v["symbol"]),
                         ("2026-05-15", 120, 52.3, 42, "ACME"))
        self.assertEqual(len(r["vests"]), 1)          # unvested schedule ignored
        s = r["sales"][0]
        self.assertEqual((s["sale_date"], s["shares"], s["price_usd"], s["fees_usd"], s["acq_date"]),
                         ("2026-10-20", 50, 70.25, 0.12, "2026-05-15"))
        d = r["dividends"][0]
        self.assertEqual((d["gross_usd"], d["tax_withheld_usd"]), (31.2, 7.8))


CUSTOM_SUMMARY = """23/11/2026, 13:18 Custom transaction summary - Fidelity NetBenefits
Nov-23-2026 02:47 AM ET
Detailed breakdown From Apr-01-2026 to Nov-23-2026
Dividend income
Transaction date Transaction type Amount
Jun-11-2026 DIVIDEND RECEIVED $42.45 USD
Sep-10-2026 DIVIDEND RECEIVED $36.99 USD
3 / 7
https://netbenefitsww.fidelity.com/x 3/7
Interest income
Transaction date Transaction type Amount
Jul-01-2026 INTEREST $1.00 USD
Stock sales
These transactions represent profit or loss from the stock you sold throughout your chosen time period.
ABCD: ABCD CORP
Date sold or transferred Date acquired Quantity Cost basis Proceeds Gain/loss Stock source*
Aug-06-2026 Dec-31-2025 3.9533 $1,720.71 $1,976.60 + $255.89 USD SP
Oct-13-2026 Feb-17-2026 20.0000 $8,026.40 $7,500.00 - $526.40 USD DO
*SP: Employee stock purchase plan (ESPP) | RS: Restricted stock units (RSU) | RS: Restricted Stock Award (RSA)
Nonresident alien withholding
Transaction date Transaction type Amount
Jun-11-2026 NON-RESIDENT TAX -$10.61 USD
23/11/2026, 13:18 Custom transaction summary - Fidelity NetBenefits
"""


class FidelityCustomSummary(unittest.TestCase):
    def test_cost_basis_proceeds_and_noise(self):
        r = X.parse_rsu_text(CUSTOM_SUMMARY)
        self.assertEqual(len(r["sales"]), 2)
        a, b = r["sales"]
        self.assertEqual((a["symbol"], a["sale_date"], a["acq_date"], a["cost_basis_usd"]), ("ABCD", "2026-08-06", "2025-12-31", 1720.71))
        self.assertAlmostEqual(a["shares"] * a["price_usd"], 1976.60, places=2)
        self.assertEqual(b["cost_basis_usd"], 8026.40)                 # loss row
        self.assertAlmostEqual(b["shares"] * b["price_usd"], 7500.00, places=2)
        self.assertEqual([d["pay_date"] for d in r["dividends"]], ["2026-06-11", "2026-09-10"])  # no footer/interest rows
        self.assertEqual(r["dividends"][0]["tax_withheld_usd"], 10.61)


if __name__ == "__main__":
    unittest.main()
