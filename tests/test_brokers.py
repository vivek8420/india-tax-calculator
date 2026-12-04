import os
import tempfile
import unittest

from app import brokers as B
from app import importers as I


def xlsx(sheets):
    import openpyxl
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    f = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    wb.save(f.name)
    return f.name


class IndianBrokers(unittest.TestCase):
    def test_zerodha_tradewise(self):
        path = xlsx({"Tradewise Exits from 2026-04-01": [
            ["Zerodha Broking Ltd", None], ["Client ID", "AB1234"],
            ["Equity - Intraday"],
            ["Symbol", "ISIN", "Entry Date", "Exit Date", "Quantity", "Buy Value", "Sell Value", "Profit", "Period of Holding",
             "Fair Market Value", "Taxable Profit"],
            ["TCS", "INE467B01029", "2026-05-02", "2026-05-02", 10, 35000, 35500, 500, 0, None, 500],
            ["Equity - Short Term"],
            ["Symbol", "ISIN", "Entry Date", "Exit Date", "Quantity", "Buy Value", "Sell Value", "Profit", "Period of Holding",
             "Fair Market Value", "Taxable Profit"],
            ["INFY", "INE009A01021", "2025-11-03", "2026-06-10", 20, 30000, 33000, 3000, 219, None, 3000],
            ["Equity - Long Term"],
            ["Symbol", "ISIN", "Entry Date", "Exit Date", "Quantity", "Buy Value", "Sell Value", "Profit", "Period of Holding",
             "Fair Market Value", "Taxable Profit"],
            ["HDFCBANK", "INE040A01034", "2017-06-01", "2026-07-15", 100, 80000, 170000, 90000, 3331, 95000, 75000],
            ["NIFTYBEES", "INF204KB14I2", "2024-01-10", "2026-08-01", 50, 11000, 14000, 3000, 934, None, 3000],
            ["Total", None, None, None, None, 156000, 252500],
        ]})
        sheets = I.read_tables(path, ".xlsx")
        self.assertTrue(B.looks_like_pnl(B.text_of_tables(sheets)))
        self.assertEqual(B.detect_broker(B.text_of_tables(sheets)), "zerodha")
        r = B.parse_pnl_tables(sheets, "zerodha")
        os.unlink(path)
        self.assertEqual(len(r["trades"]), 4)
        c = {t["name"]: B.classify_trade(t) for t in r["trades"]}
        self.assertEqual(c["TCS"]["type"], "business_spec")
        self.assertEqual(c["INFY"]["type"], "stcg_111a")
        h = c["HDFCBANK"]
        self.assertEqual(h["type"], "ltcg_112a")
        self.assertEqual(h["cost"], 95000)                    # grandfathered
        self.assertEqual(h["gain"], 75000)
        self.assertEqual(c["NIFTYBEES"]["type"], "ltcg_112a")  # equity ETF, held > 12 months

    def test_groww_mf_and_upstox_csv(self):
        path = xlsx({"Mutual Funds": [
            ["Groww Capital Gains Report"],
            ["Scheme Name", "ISIN", "Folio Number", "Matched Quantity", "Purchase Date", "Purchase Value", "Redeem Date",
             "Redeem Value", "Short Term Capital Gain", "Long Term Capital Gain"],
            ["Parag Parikh Flexi Cap Fund Direct Growth", "INF879O01027", "123", 100.5, "15-03-2024", 7000, "20-06-2026", 9500, 0, 2500],
            ["HDFC Liquid Fund Direct Growth", "INF179K01VQ8", "456", 2, "10-05-2025", 9800, "12-09-2026", 10300, 500, 0],
        ]})
        r = B.parse_pnl_tables(I.read_tables(path, ".xlsx"), "groww")
        os.unlink(path)
        c = {t["name"][:4]: B.classify_trade(t) for t in r["trades"]}
        self.assertEqual(c["Para"]["type"], "ltcg_112a")
        self.assertEqual(c["Para"]["gain"], 2500)
        self.assertEqual(c["HDFC"]["type"], "stcg_slab")       # debt fund bought after Apr-2023 (Sec 50AA)

        f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False)
        f.write("Upstox P&L Statement\nScrip Name,ISIN,Buy Date,Sell Date,Qty,Buy Rate,Sell Rate,Buy Amount,Sell Amount,Realised P&L\n"
                "RELIANCE,INE002A01018,02-01-2026,10-10-2026,10,1400,1300,14000,13000,-1000\n")
        f.close()
        sheets = I.read_tables(f.name, ".csv")
        os.unlink(f.name)
        r = B.parse_pnl_tables(sheets, B.detect_broker(B.text_of_tables(sheets)))
        t = B.classify_trade(r["trades"][0])
        self.assertEqual((t["broker"], t["type"], t["gain"]), ("upstox", "stcg_111a", -1000))

    def test_pdf_text(self):
        txt = """Groww - Capital Gains Statement
Equity Short Term
ITC LTD INE154A01025 10-01-2026 15-07-2026 100 41,000.00 45,500.00 4,500.00
"""
        r = B.parse_pnl_text(txt, "groww")
        t = B.classify_trade(r["trades"][0])
        self.assertEqual((t["buy_date"], t["sell_date"], t["qty"], t["type"], t["gain"]),
                         ("2026-01-10", "2026-07-15", 100, "stcg_111a", 4500))


IBKR_CSV = """Statement,Header,Field Name,Field Value
Statement,Data,BrokerName,Interactive Brokers LLC
Trades,Header,DataDiscriminator,Asset Category,Currency,Symbol,Date/Time,Quantity,T. Price,C. Price,Proceeds,Comm/Fee,Basis,Realized P/L,MTM P/L,Code
Trades,Data,Order,Stocks,USD,AAPL,"2026-05-04, 10:15:00",10,180,181,-1800,-1,1801,0,10,O
Trades,Data,Order,Stocks,USD,AAPL,"2026-09-01, 11:00:00",-6,200,200,1200,-1,-1080.6,118.4,0,C
Trades,Data,ClosedLot,Stocks,USD,AAPL,2026-05-04,6,180.1,,,,1080.6,118.4,,
Trades,SubTotal,,Stocks,USD,AAPL,,4,,,-600,-2,720.4,118.4,10,
Dividends,Header,Currency,Date,Description,Amount
Dividends,Data,USD,2026-08-15,AAPL(US0378331005) Cash Dividend USD 0.25 per Share (Ordinary Dividend),2.5
Dividends,Data,Total,,,2.5
Withholding Tax,Header,Currency,Date,Description,Amount,Code
Withholding Tax,Data,USD,2026-08-15,AAPL(US0378331005) Cash Dividend USD 0.25 per Share - US Tax,-0.63,
"""


class IBKR(unittest.TestCase):
    def test_activity_csv(self):
        self.assertTrue(B.looks_like_ibkr(IBKR_CSV.lower()))
        r = B.parse_ibkr_csv(IBKR_CSV)
        self.assertEqual(len(r["vests"]), 1)
        v = r["vests"][0]
        self.assertEqual((v["kind"], v["vest_date"], v["shares"]), ("PURCHASE", "2026-05-04", 10))
        self.assertAlmostEqual(v["fmv_usd"], 180.1)
        s = r["sales"][0]
        self.assertEqual((s["sale_date"], s["shares"], s["price_usd"], s["acq_date"], s["cost_basis_usd"]),
                         ("2026-09-01", 6, 200, "2026-05-04", 1080.6))
        d = r["dividends"][0]
        self.assertEqual((d["symbol"], d["gross_usd"], d["tax_withheld_usd"]), ("AAPL", 2.5, 0.63))


class Shareworks(unittest.TestCase):
    def test_activity_withheld_shares(self):
        rows = [["Date", "Transaction Type", "Symbol", "Number of Shares", "Share Price", "Amount"],
                ["03/15/2026", "Release", "ABCD", "100", "50.00", "5000"],
                ["03/15/2026", "Shares withheld for taxes", "ABCD", "35", "50.00", "1750"],
                ["06/01/2026", "Sale", "ABCD", "20", "60.00", "1200"]]
        hi = I.find_header(rows)
        mp = I.guess_mapping(rows[hi], "activity")
        n = I.normalize(rows, hi, "activity", mp, "US", "")
        self.assertEqual(len(n["vests"]), 1)
        self.assertEqual((n["vests"][0]["shares"], n["vests"][0]["shares_withheld"], n["vests"][0]["fmv_usd"]), (100, 35, 50))
        self.assertEqual(n["dividends"], [])
        self.assertEqual(n["sales"][0]["shares"], 20)


if __name__ == "__main__":
    unittest.main()
