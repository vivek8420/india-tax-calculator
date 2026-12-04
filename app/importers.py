"""
Statement importers for Fidelity (NetBenefits / Stock Plan Services) and
Morgan Stanley Shareworks exports.

Brokers change their export layouts often, so the importer does not rely on one
fixed format. Instead it:
  1. finds the header row and guesses what kind of data the file holds
     (vests/releases, sales, dividends, or an account "activity" history);
  2. maps columns using a synonym list, and lets you correct the mapping in the UI;
  3. normalises rows into records you review and edit before anything is saved.

PDF parsing (release / trade confirmations) is best-effort text extraction:
always review the extracted rows.
"""
import csv
import io
import re
from datetime import date, datetime, timedelta

FIELDS = {
    "vests": {
        "vest_date": ["vest date", "vesting date", "release date", "date acquired", "acquisition date", "deposit date",
                      "settlement date", "award release date", "distribution date", "lapse date", "purchase date"],
        "shares": ["shares vested", "quantity vested", "shares released", "quantity released", "vested shares",
                   "number of shares released", "gross shares released", "number of shares",
                   "released shares", "gross shares", "units vested", "total shares", "shares purchased",
                   "quantity", "shares", "units"],
        "fmv_usd": ["fmv per share", "vest fmv", "release fmv", "fair market value per share", "market value per share",
                    "fair market value", "fmv", "release price", "vest price", "award price", "market price",
                    "price per share", "purchase date fmv", "price"],
        "value_usd": ["total value", "gross value", "release value", "vest value", "total fmv", "taxable gain",
                      "market value", "taxable income"],
        "shares_withheld": ["shares withheld for taxes", "shares withheld", "shares sold for taxes", "shares traded for taxes",
                            "withheld shares", "shares sold to cover", "sell to cover shares", "tax shares",
                            "shares sold", "withholding shares"],
        "purchase_price_usd": ["purchase price", "grant price", "exercise price", "offering price", "cost per share"],
        "grant_id": ["grant id", "grant number", "award id", "award number", "grant", "award"],
        "symbol": ["symbol", "ticker", "stock symbol"],
        "kind": ["plan type", "award type", "plan", "type"],
    },
    "sales": {
        "sale_date": ["date sold", "sale date", "sold date", "date of sale", "trade date", "execution date",
                      "transaction date"],
        "shares": ["quantity sold", "shares sold", "units sold", "quantity", "shares", "units"],
        "price_usd": ["sale price per share", "sale price", "sales price", "execution price", "price per share", "price"],
        "proceeds_usd": ["gross proceeds", "total proceeds", "sale proceeds", "proceeds", "gross amount", "amount"],
        "acq_date": ["date acquired", "acquisition date", "acquired date", "vest date", "release date",
                     "purchase date", "acquired"],
        "cost_basis_usd": ["adjusted cost basis", "total cost basis", "cost basis", "cost"],
        "fees_usd": ["fees and commissions", "fees", "fee", "sec fee"],
        "commission_usd": ["commissions", "commission", "brokerage"],
        "symbol": ["symbol", "ticker", "stock symbol"],
    },
    "dividends": {
        "pay_date": ["pay date", "payment date", "dividend date", "run date", "transaction date", "date"],
        "gross_usd": ["gross dividend", "dividend amount", "gross amount", "dividend", "amount"],
        "tax_withheld_usd": ["tax withheld", "withholding tax", "foreign tax", "non resident tax", "nra tax", "tax"],
        "symbol": ["symbol", "ticker"],
    },
    "activity": {
        "date": ["run date", "transaction date", "trade date", "activity date", "date", "settlement date"],
        "action": ["action", "transaction type", "activity type", "activity", "transaction", "description", "type"],
        "symbol": ["symbol", "ticker"],
        "quantity": ["quantity", "number of shares", "no of shares", "shares", "units"],
        "price": ["price per share", "share price", "market price", "fair market value", "fmv", "price"],
        "amount": ["net amount", "amount", "total"],
        "fees": ["fees", "fee"],
        "commission": ["commission", "commissions"],
    },
}

FIELD_LABELS = {
    "vest_date": "Vest / release / purchase date", "shares": "Shares", "fmv_usd": "FMV per share (USD)",
    "value_usd": "Total value (USD) – used if FMV/share missing", "shares_withheld": "Shares withheld for tax",
    "purchase_price_usd": "Price paid per share (ESPP)", "grant_id": "Grant / award ID", "symbol": "Symbol",
    "kind": "Plan type (RSU/ESPP)", "sale_date": "Sale date", "price_usd": "Sale price per share (USD)",
    "proceeds_usd": "Total proceeds (USD) – used if price missing", "acq_date": "Acquisition (vest) date",
    "cost_basis_usd": "Cost basis total (USD)", "fees_usd": "Fees (USD)", "commission_usd": "Commission (USD)",
    "commission": "Commission", "pay_date": "Payment date",
    "gross_usd": "Gross dividend (USD)", "tax_withheld_usd": "Tax withheld (USD)", "date": "Date",
    "action": "Action / description", "quantity": "Quantity", "price": "Price", "amount": "Amount (USD)",
    "fees": "Fees",
}

REQUIRED = {"vests": ["vest_date", "shares"], "sales": ["sale_date", "shares"], "dividends": ["pay_date", "gross_usd"],
            "activity": ["date", "action"]}


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


# ---------------------------------------------------------------- values
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_date(v, fmt="US"):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v).strip()
    if not s:
        return None
    if re.fullmatch(r"\d{5}(\.0+)?", s):   # Excel serial
        n = int(float(s))
        if 20000 < n < 80000:
            return (date(1899, 12, 30) + timedelta(days=n)).isoformat()
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
        except ValueError:
            return None
    m = re.match(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})", s)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        if y < 100:
            y += 2000
        mo, d = (a, b) if fmt == "US" else (b, a)
        if mo > 12 and d <= 12:
            mo, d = d, mo
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            return None
    m = re.match(r"^(\d{1,2})[\s\-]([A-Za-z]{3,9})[\s\-,]+(\d{2,4})", s)
    if m and m[2][:3].lower() in MONTHS:
        y = int(m[3]); y = y + 2000 if y < 100 else y
        try:
            return date(y, MONTHS[m[2][:3].lower()], int(m[1])).isoformat()
        except ValueError:
            return None
    m = re.match(r"^([A-Za-z]{3,9})\.?[\s\-](\d{1,2}),?[\s\-](\d{4})", s)
    if m and m[1][:3].lower() in MONTHS:
        try:
            return date(int(m[3]), MONTHS[m[1][:3].lower()], int(m[2])).isoformat()
        except ValueError:
            return None
    return None


def parse_num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if not s or s in ("-", "--", "n/a", "N/A"):
        return None
    neg = s.startswith("(") and s.endswith(")") or s.startswith("-")
    s = re.sub(r"[^\d.]", "", s)
    if not s or s == ".":
        return None
    try:
        x = float(s)
    except ValueError:
        return None
    return -x if neg else x


# ---------------------------------------------------------------- tables
def _cell(v):
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def read_tables(path, ext):
    """Return list of {name, rows: [[str]]}."""
    ext = ext.lower()
    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            # read_only mode trusts the sheet's stored size, which many broker exports get wrong (only row 1 is seen)
            wb = openpyxl.load_workbook(path, read_only=False, data_only=True)
        sheets = []
        for ws in wb.worksheets:
            rws = [[_cell(c) for c in r] for r in ws.iter_rows(values_only=True)]
            rws = [r for r in rws if any(x for x in r)]
            if rws:
                sheets.append({"name": ws.title, "rows": rws})
        wb.close()
        return sheets
    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig", "utf-16", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    try:
        dialect = csv.Sniffer().sniff(text[:5000], delimiters=",\t;|")
        delim = dialect.delimiter
    except csv.Error:
        delim = ","
    rws = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delim)]
    rws = [r for r in rws if any(x for x in r)]
    return [{"name": "CSV", "rows": rws}]


_ALL_SYNONYMS = {s for t in FIELDS.values() for f in t.values() for s in f}


def find_header(rows):
    best, best_i = -1, 0
    for i, r in enumerate(rows[:40]):
        cells = [norm(c) for c in r if c]
        score = sum(1 for c in cells if c in _ALL_SYNONYMS) * 2 + sum(
            1 for c in cells if any(s in c for s in _ALL_SYNONYMS if len(s) > 4))
        if len(cells) >= 2 and score > best:
            best, best_i = score, i
    return best_i


def guess_type(headers):
    h = " | ".join(norm(x) for x in headers)
    if re.search(r"\baction\b", h) and ("amount" in h or "run date" in h):
        return "activity"
    if any(k in h for k in ("date sold", "sale date", "sold date", "proceeds", "sale price", "quantity sold")):
        return "sales"
    if "dividend" in h and not any(k in h for k in ("vest", "release")):
        return "dividends"
    if any(k in h for k in ("vest", "release", "fmv", "fair market", "award", "grant")):
        return "vests"
    if "transaction type" in h or "description" in h:
        return "activity"
    return "vests"


def guess_mapping(headers, rtype):
    nh = [norm(h) for h in headers]
    cands = []
    for field, syns in FIELDS[rtype].items():
        for ci, h in enumerate(nh):
            if not h:
                continue
            for rank, s in enumerate(syns):
                if h == s:
                    cands.append((3, rank, len(s), field, ci))
                elif re.search(r"\b" + re.escape(s) + r"\b", h):
                    cands.append((2, rank, len(s), field, ci))
    cands.sort(key=lambda x: (-x[0], x[1], -x[2]))
    mapping, used = {}, set()
    for _, _, _, field, ci in cands:
        if field in mapping or ci in used:
            continue
        mapping[field] = ci
        used.add(ci)
    return mapping


def _get(row, mapping, field):
    ci = mapping.get(field)
    if ci is None or ci == "" or int(ci) >= len(row):
        return None
    return row[int(ci)]


def normalize(rows, header_idx, rtype, mapping, date_fmt="US", default_symbol=""):
    """Turn raw rows into records. Returns {vests:[], sales:[], dividends:[], skipped:[]}"""
    mapping = {k: int(v) for k, v in mapping.items() if v not in (None, "", -1, "-1")}
    out = {"vests": [], "sales": [], "dividends": [], "skipped": []}
    data = rows[header_idx + 1:]
    sym_default = (default_symbol or "").upper()
    pending_tax = []

    for ri, r in enumerate(data, start=header_idx + 2):
        g = lambda f: _get(r, mapping, f)
        sym = (str(g("symbol") or "").strip().upper() or sym_default)[:12]
        if rtype == "vests":
            d = parse_date(g("vest_date"), date_fmt)
            sh = parse_num(g("shares"))
            if not d or not sh:
                out["skipped"].append({"row": ri, "reason": "no date/shares", "raw": r[:8]})
                continue
            fmv = parse_num(g("fmv_usd"))
            if not fmv and parse_num(g("value_usd")):
                fmv = parse_num(g("value_usd")) / sh
            kind_raw = str(g("kind") or "").upper()
            kind = "ESPP" if "ESPP" in kind_raw or "PURCHASE PLAN" in kind_raw else "RSU"
            paid = parse_num(g("purchase_price_usd")) or 0
            note = "ESPP: enter the price you paid per share" if kind == "ESPP" and not paid else None
            if not fmv:
                note = "FMV missing – fill from release confirmation"
            out["vests"].append({
                "kind": kind, "_note": note,
                "symbol": sym, "grant_id": str(g("grant_id") or "") or None, "vest_date": d, "shares": abs(sh),
                "fmv_usd": fmv, "purchase_price_usd": paid,
                "shares_withheld": abs(parse_num(g("shares_withheld")) or 0), "_row": ri})
        elif rtype == "sales":
            d = parse_date(g("sale_date"), date_fmt)
            sh = parse_num(g("shares"))
            if not d or not sh:
                out["skipped"].append({"row": ri, "reason": "no date/shares", "raw": r[:8]})
                continue
            sh = abs(sh)
            price = parse_num(g("price_usd"))
            if not price and parse_num(g("proceeds_usd")):
                price = abs(parse_num(g("proceeds_usd"))) / sh
            out["sales"].append({
                "symbol": sym, "sale_date": d, "shares": sh, "price_usd": price,
                "fees_usd": abs(parse_num(g("fees_usd")) or 0) + abs(parse_num(g("commission_usd")) or 0), "acq_date": parse_date(g("acq_date"), date_fmt),
                "cost_basis_usd": abs(parse_num(g("cost_basis_usd")) or 0) or None, "_row": ri})
        elif rtype == "dividends":
            d = parse_date(g("pay_date"), date_fmt)
            amt = parse_num(g("gross_usd"))
            if not d or not amt:
                out["skipped"].append({"row": ri, "reason": "no date/amount", "raw": r[:8]})
                continue
            out["dividends"].append({"symbol": sym, "pay_date": d, "gross_usd": abs(amt),
                                     "tax_withheld_usd": abs(parse_num(g("tax_withheld_usd")) or 0), "_row": ri})
        else:  # activity
            d = parse_date(g("date"), date_fmt)
            action = str(g("action") or "").upper()
            if not d or not action:
                out["skipped"].append({"row": ri, "reason": "no date/action", "raw": r[:8]})
                continue
            qty = parse_num(g("quantity"))
            price = parse_num(g("price"))
            amount = parse_num(g("amount"))
            fees = abs(parse_num(g("fees")) or 0) + abs(parse_num(g("commission")) or 0)
            if "SHARE" in action and qty and re.search(r"WITHH|SOLD FOR TAX|SELL TO COVER|TRADED FOR TAX|FOR TAXES", action):
                v = next((x for x in reversed(out["vests"]) if x["vest_date"] == d and x["symbol"] == sym), None)
                if v:
                    v["shares_withheld"] = round(v["shares_withheld"] + abs(qty), 6)   # Shareworks "Shares withheld for taxes"
                else:
                    out["skipped"].append({"row": ri, "reason": "withheld shares without a release on the same date", "raw": r[:8]})
            elif ("TAX" in action or "WITHHOLD" in action) and amount is not None and "SOLD" not in action:
                pending_tax.append({"symbol": sym, "date": d, "amount": abs(amount), "row": ri})
            elif "REINVEST" in action or "BOUGHT" in action or action.startswith("BUY") or " BUY " in f" {action} ":
                if qty:
                    pp = price or (abs(amount) / abs(qty) if amount else None)
                    out["vests"].append({"kind": "PURCHASE", "symbol": sym, "vest_date": d, "shares": abs(qty),
                                         "fmv_usd": pp, "purchase_price_usd": pp, "shares_withheld": 0, "_row": ri})
            elif "DIVIDEND" in action:
                if amount:
                    out["dividends"].append({"symbol": sym, "pay_date": d, "gross_usd": abs(amount),
                                             "tax_withheld_usd": 0, "_row": ri})
            elif "SOLD" in action or "SELL" in action or "SALE" in action:
                if qty:
                    pr = price or (abs(amount) / abs(qty) if amount else None)
                    out["sales"].append({"symbol": sym, "sale_date": d, "shares": abs(qty), "price_usd": pr,
                                         "fees_usd": fees, "acq_date": None, "cost_basis_usd": None, "_row": ri})
            elif any(k in action for k in ("RELEASE", "VEST", "DEPOSIT", "CONVERSION", "DISTRIBUTION",
                                           "TRANSFER", "RECEIVED", "LAPSE")) and qty and qty > 0:
                out["vests"].append({"kind": "RSU", "symbol": sym, "vest_date": d, "shares": abs(qty),
                                     "fmv_usd": price, "purchase_price_usd": 0, "shares_withheld": 0, "_row": ri,
                                     "_note": None if price else "FMV missing – fill from release confirmation"})
            else:
                out["skipped"].append({"row": ri, "reason": f"action not recognised: {action[:40]}", "raw": r[:8]})

    # attach withholding-tax rows to dividends (same symbol, within 7 days)
    for t in pending_tax:
        td = date.fromisoformat(t["date"])
        best = None
        for dv in out["dividends"]:
            if dv["symbol"] == t["symbol"] and abs((date.fromisoformat(dv["pay_date"]) - td).days) <= 7:
                best = dv
                break
        if best:
            best["tax_withheld_usd"] = round(best["tax_withheld_usd"] + t["amount"], 4)
        else:
            out["dividends"].append({"symbol": t["symbol"], "pay_date": t["date"], "gross_usd": 0,
                                     "tax_withheld_usd": t["amount"], "_row": t["row"],
                                     "_note": "Tax row without matching dividend"})
    return out


# ---------------------------------------------------------------- PDF
DATE_RE = r"(\d{4}-\d{2}-\d{2}|\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}|\d{1,2}[\s\-][A-Za-z]{3,9}[\s\-,]+\d{2,4}|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4})"
NUM_RE = r"(\(?-?\$?\s?\d[\d,]*(?:\.\d+)?\)?)"
GAP = r"[\s:\-–$()A-Za-z]{0,25}?"

PDF_PATTERNS = {
    "vest_date": r"(?:release|vest(?:ing)?|lapse|distribution|award\s+release)\s+date" + GAP + DATE_RE,
    "shares": r"(?:(?:shares|quantity|units)\s+(?:released|vested|issued|distributed|lapsed)|total\s+shares\s+released|"
              r"(?:released|vested)\s+(?:shares|quantity))" + GAP + NUM_RE,
    "fmv_usd": r"(?:fair\s+market\s+value(?:\s+per\s+share)?|\bfmv\b(?:\s+per\s+share)?|market\s+value\s+per\s+share|"
               r"release\s+price|vest(?:ing)?\s+price|market\s+price)" + GAP + NUM_RE,
    "shares_withheld": r"(?:shares\s+(?:withheld|sold|traded)(?:\s+(?:for|to\s+cover)\s+tax(?:es)?)?|"
                       r"withholding\s+shares|tax\s+shares)" + GAP + NUM_RE,
    "grant_id": r"(?:grant|award)\s*(?:id|number|no\.?|#)\s*[:\-]?\s*([A-Z0-9][A-Z0-9\-]{2,})",
    "symbol": r"(?:symbol|ticker)\s*[:\-]?\s*([A-Z]{1,6})\b",
}
PDF_SALE_PATTERNS = {
    "sale_date": r"(?:trade|sale|execution)\s+date" + GAP + DATE_RE,
    "shares": r"(?:quantity|shares)\s*(?:sold)?" + r"[\s:]{0,5}" + NUM_RE,
    "price_usd": r"(?:sale\s+price|execution\s+price|price\s+per\s+share|price)" + GAP + NUM_RE,
    "fees_usd": r"(?:commission|fees?|sec\s+fee)" + GAP + NUM_RE,
    "symbol": r"(?:symbol|ticker)\s*[:\-]?\s*([A-Z]{1,6})\b",
}


def pdf_text(path):
    from pypdf import PdfReader
    reader = PdfReader(path)
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:
            raise ValueError("PDF is password protected – open it, print/save as an unprotected PDF, then upload.")
    return "\n".join((p.extract_text() or "") for p in reader.pages)


def _segments(text, anchor):
    starts = [m.start() for m in re.finditer(anchor, text, re.I)]
    if not starts:
        return []
    starts.append(len(text))
    return [text[starts[i]:starts[i + 1]] for i in range(len(starts) - 1)]


def _extract(seg, patterns, date_fmt):
    rec = {}
    for f, pat in patterns.items():
        m = re.search(pat, seg, re.I if f not in ("symbol", "grant_id") else re.I)
        if not m:
            continue
        v = m.group(1)
        if f.endswith("_date"):
            rec[f] = parse_date(v, date_fmt)
        elif f in ("symbol", "grant_id"):
            rec[f] = v.strip().upper()
        else:
            rec[f] = parse_num(v)
    return rec


def parse_pdf(path, date_fmt="US", default_symbol=""):
    text = pdf_text(path)
    flat = re.sub(r"[ \t]+", " ", text)
    out = {"vests": [], "sales": [], "dividends": [], "skipped": [], "text_excerpt": flat[:4000]}
    doc_symbol = _extract(flat, {"symbol": PDF_PATTERNS["symbol"]}, date_fmt).get("symbol") or (default_symbol or "").upper()

    segs = _segments(flat, PDF_PATTERNS["vest_date"].split(GAP)[0])
    whole = _extract(flat, PDF_PATTERNS, date_fmt) if len(segs) <= 1 else {}
    for seg in segs:
        r = _extract(seg, PDF_PATTERNS, date_fmt)
        for k, v in whole.items():
            r.setdefault(k, v)
        if r.get("vest_date") and r.get("shares"):
            out["vests"].append({"kind": "ESPP" if re.search(r"\bESPP\b|purchase plan", seg, re.I) else "RSU",
                                 "symbol": r.get("symbol") or doc_symbol, "grant_id": r.get("grant_id"),
                                 "vest_date": r["vest_date"], "shares": abs(r["shares"]), "fmv_usd": r.get("fmv_usd"),
                                 "purchase_price_usd": 0, "shares_withheld": abs(r.get("shares_withheld") or 0),
                                 "_note": "Extracted from PDF – please verify"})
    if not out["vests"]:
        for seg in _segments(flat, PDF_SALE_PATTERNS["sale_date"].split(GAP)[0]):
            r = _extract(seg, PDF_SALE_PATTERNS, date_fmt)
            if r.get("sale_date") and r.get("shares") and re.search(r"\bsold\b|\bsell\b|\bsale\b", seg, re.I):
                out["sales"].append({"symbol": r.get("symbol") or doc_symbol, "sale_date": r["sale_date"],
                                     "shares": abs(r["shares"]), "price_usd": r.get("price_usd"),
                                     "fees_usd": abs(r.get("fees_usd") or 0), "acq_date": None, "cost_basis_usd": None,
                                     "_note": "Extracted from PDF – please verify"})
    if not out["vests"] and not out["sales"]:
        out["skipped"].append({"row": None, "reason": "Could not recognise release/trade details in this PDF. "
                               "Use a CSV/XLSX export, or add rows manually using the text excerpt below."})
    return out
