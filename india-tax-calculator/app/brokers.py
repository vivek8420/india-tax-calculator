"""
Statements from Indian brokers (Zerodha Console tax P&L, Upstox P&L, Groww capital-gains report)
and Interactive Brokers (IBKR activity statement).

Indian broker files are read trade by trade (buy date, sell date, quantity, buy value, sell value) so the
tax type of every trade can be worked out and shown: Sec 111A / 112A for listed equity & equity mutual funds,
slab / Sec 112 for other assets, and intraday / F&O as business income.

IBKR files become the same vests (purchases) / sales / dividends records used for RSUs, so foreign
shares bought with cash are handled by the same lot-matching and SBI-rate logic.
"""
import csv
import io
import re
from datetime import date

from .importers import norm, parse_date, parse_num

# ---------------------------------------------------------------- detection
BROKERS = (("zerodha", r"zerodha|kite|console\.zerodha|p&l statement for (equity|f&o|mutual)|other debits and credits for eq|"
                       r"tradewise exits"), ("upstox", r"upstox|rksv"), ("groww", r"groww|nextbillion"),
           ("angel one", r"angel\s*(one|broking)"), ("icici direct", r"icici\s*(direct|securities)"),
           ("hdfc securities", r"hdfc\s*securities"), ("kotak", r"kotak\s*securities"), ("dhan", r"\bdhan\b"))


def detect_broker(text):
    t = text.lower()
    for name, pat in BROKERS:
        if re.search(pat, t):
            return name
    return None


def looks_like_pnl(text):
    t = text.lower()
    has_cols = bool(re.search(r"\bisin\b", t)) and bool(
        re.search(r"exit date|sell date|redeem|redemption|sale date|date of sale|sold date", t))
    broker = detect_broker(t)
    words = re.search(r"p\s*&\s*l|profit\s*(and|&)\s*loss|capital\s*gains?|tradewise|realised|realized|tax\s*p&l", t)
    indian = re.search(r"\bin[ef][a-z0-9]{9}\b", t)
    return bool(has_cols or ((broker or indian) and words and re.search(r"sell\s*(value|amt|amount)|redeem", t)))


def looks_like_dividends(text):
    t = text.lower()
    return bool(re.search(r"dividend", t) and re.search(r"\bin[ef][a-z0-9]{9}\b", t) and
                re.search(r"dividend\s*per\s*share|net\s*dividend|dividend\s*amount|record\s*date|ex[\s\-]?date", t))


DIV_COLS = {
    "name": ["scrip name", "stock name", "company name", "security name", "symbol", "scrip", "stock", "name"],
    "isin": ["isin", "isin code"],
    "date": ["payment date", "pay date", "credit date", "paid on", "record date", "ex date", "ex-date", "dividend date", "date"],
    "qty": ["quantity", "qty", "shares", "no of shares", "holding"],
    "dps": ["dividend per share", "dps", "rate per share", "dividend rate"],
    "amount": ["net dividend amount", "dividend amount", "gross dividend", "net amount", "amount", "dividend"],
    "tds": ["tds", "tax deducted", "tds amount", "tax"],
}


def parse_dividend_tables(sheets, broker=None):
    rows_out = []
    for sh in sheets:
        mapping = None
        for row in sh["rows"]:
            nh = [norm(c) for c in row]
            m, used = {}, set()
            for f, syns in DIV_COLS.items():
                for rank, syn in enumerate(syns):
                    hit = next((i for i, h in enumerate(nh) if i not in used and h == syn), None)
                    if hit is None:
                        hit = next((i for i, h in enumerate(nh) if i not in used and len(syn) > 4 and syn in h), None)
                    if hit is not None:
                        m[f] = hit
                        used.add(hit)
                        break
            if "amount" in m and ("date" in m or "isin" in m) and len(m) >= 3:
                mapping = m
                mapping["_net"] = "net" in nh[m["amount"]]
                continue
            if not mapping:
                continue
            g = lambda f: row[mapping[f]] if f in mapping and mapping[f] < len(row) else None
            amt = parse_num(g("amount"))
            d = parse_date(g("date"), "IN")
            if not amt or not d:
                continue
            amt, tds = abs(amt), abs(parse_num(g("tds")) or 0)
            qty, dps = parse_num(g("qty")), parse_num(g("dps"))
            # Dividends are taxed on the gross amount. If the column is a net (after-TDS) figure, add the TDS back;
            # if shares × rate is larger than the amount, the difference is TDS.
            gross_calc = (qty or 0) * (dps or 0)
            if gross_calc and gross_calc > amt + 1 and gross_calc < amt * 1.25:
                tds = tds or round(gross_calc - amt, 2)
                amt = round(gross_calc, 2)
            elif tds and mapping.get("_net"):
                amt = round(amt + tds, 2)
            rows_out.append({"kind": "dividend", "broker": broker, "name": (g("name") or "").strip()[:80],
                             "isin": (g("isin") or "").strip()[:20], "date": d, "amount": amt,
                             "tds": tds, "qty": qty, "dps": dps})
    return rows_out


def parse_dividend_text(text, broker=None):
    out = []
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        isin = re.search(r"\b(IN[EF][A-Z0-9]{9})\b", line)
        d = re.search(_D, line)
        if not (isin and d):
            continue
        nums = [parse_num(x) for x in re.findall(_N, re.sub(_D, " ", line.replace(isin.group(1), " ")))]
        nums = [x for x in nums if x]
        amt = None
        for i, q in enumerate(nums):
            for j, r in enumerate(nums):
                for k, a in enumerate(nums):
                    if len({i, j, k}) == 3 and abs(q * r - a) <= max(0.5, 0.002 * a):
                        amt = a
        amt = amt or (nums[-1] if nums else None)
        if amt:
            out.append({"kind": "dividend", "broker": broker, "name": line[:isin.start()].strip()[:80], "isin": isin.group(1),
                        "date": parse_date(d.group(1), "IN"), "amount": abs(amt), "tds": 0, "qty": None, "dps": None})
    return out


def looks_like_ibkr(text):
    t = text.lower()
    return bool(re.search(r"interactive\s*brokers|\bibkr\b|^statement,header", t, re.M) or
                (re.search(r"^trades,header", t, re.M)))


def text_of_tables(sheets, limit=80):
    return "\n".join(f"[{sh['name']}] " + "\n".join(" | ".join(r) for r in sh["rows"][:limit]) for sh in sheets)


# ---------------------------------------------------------------- Indian broker P&L (tables)
COLS = {
    "name": ["symbol", "scrip name", "stock name", "scheme name", "security name", "instrument", "scrip", "script name",
             "company name", "stock", "security", "fund name", "name"],
    "isin": ["isin", "isin code", "scrip code isin", "scheme code", "isin no"],
    "buy_date": ["entry date", "buy date", "purchase date", "date of purchase", "acquisition date", "date of acquisition",
                 "buy trade date", "bought on", "date acquired"],
    "sell_date": ["exit date", "sell date", "sale date", "date of sale", "redeem date", "redemption date", "sold on",
                  "date sold", "sell trade date", "transfer date"],
    "qty": ["quantity", "qty", "sell qty", "matched quantity", "units", "no of shares", "sold quantity", "redeemed units",
            "shares"],
    "buy_value": ["buy value", "buy amount", "buy amt", "purchase value", "purchase amount", "total buy value", "cost of acquisition",
                  "buy cost", "acquisition cost", "invested value", "cost"],
    "sell_value": ["sell value", "sell amount", "sell amt", "sale value", "redeem value", "redemption value", "redeemed value",
                   "full value of consideration", "total sell value", "sale consideration", "sale amount"],
    "buy_price": ["buy price", "buy rate", "purchase price", "purchase nav", "avg buy price", "buy avg", "purchase rate"],
    "sell_price": ["sell price", "sell rate", "redeem price", "redemption nav", "sale price", "sell avg", "redeem nav"],
    "pnl": ["realised p l", "realized p l", "realised pnl", "realized pnl", "total pl", "total p l", "profit", "p l", "pnl", "gain loss",
            "profit loss", "net p l", "realised gain", "capital gain"],
    "stcg": ["short term capital gain", "stcg", "short term"],
    "ltcg": ["long term capital gain", "ltcg", "long term"],
    "fmv": ["fair market value", "fmv", "grandfathered value", "fmv as on 31 01 2018", "grandfathered price",
            "grandfathered nav", "fmv on 31st jan 2018", "value as on 31 jan 2018"],
    "expenses": ["transfer expenses", "brokerage", "charges", "expenses"],
    "category": ["category", "asset type", "asset class", "segment", "instrument type", "scrip opt", "type"],
    "spec": ["speculation", "speculative", "intraday p l", "intraday"],
    "term": ["period of holding", "holding period", "term", "st lt", "gain type", "capital gain type"],
}
KEY_FIELDS = ("sell_date", "buy_date", "sell_value", "buy_value", "qty", "isin", "name", "pnl")


def _map_header(cells):
    nh = [norm(c) for c in cells]
    cands = []
    for field, syns in COLS.items():
        for ci, h in enumerate(nh):
            if not h:
                continue
            for rank, s in enumerate(syns):
                if h == s:
                    cands.append((3, rank, field, ci))
                elif len(s) > 3 and re.search(r"\b" + re.escape(s) + r"\b", h):
                    cands.append((2, rank, field, ci))
    cands.sort(key=lambda x: (-x[0], x[1]))
    m, used = {}, set()
    for _, _, f, ci in cands:
        if f in m or ci in used:
            continue
        m[f] = ci
        used.add(ci)
    return m


def _is_header(m):
    return ("sell_date" in m or "sell_value" in m) and sum(1 for k in KEY_FIELDS if k in m) >= 4


def _segment_from(text):
    t = text.lower()
    if re.search(r"intraday|speculat", t):
        return "intraday"
    if re.search(r"\bf\s*&\s*o\b|\bfno\b|futures|options|derivative", t):
        return "fno"
    if re.search(r"non[\s\-]?equity|debt|hybrid|gold|silver|bond|commodit", t):
        return "non_equity"
    if re.search(r"mutual\s*fund|\bmf\b|scheme", t):
        return "mf"
    if re.search(r"equity|stock|share", t):
        return "equity"
    return None


DEBT_WORDS = (r"liquid|debt|gilt|bond|money\s*market|overnight|corporate|banking\s*(&|and)\s*psu|short\s*duration|"
              r"ultra\s*short|low\s*duration|credit\s*risk|dynamic\s*bond|floater|treasury|income\s*fund|fixed\s*maturity|"
              r"\bfmp\b|savings\s*fund|arbitrage\s*fund")
NON_EQ_WORDS = DEBT_WORDS + (r"|gold|silver|international|global|nasdaq|s&p|\bus\b|overseas|fund\s*of\s*funds?|\bfof\b|"
                             r"conservative\s*hybrid")


def _asset(name, isin, segment):
    """Return (asset, listed). asset: equity | equity_mf | debt_mf | other_mf | other."""
    n = (name or "").lower()
    i = (isin or "").upper()
    etf = bool(re.search(r"\betf\b|bees|exchange\s*traded", n))
    if segment in ("intraday", "fno"):
        return segment, True
    if i.startswith("INE") and not re.search(r"bond|ncd|debenture|\bsgb\b|gold\s*bond", n):
        return "equity", True
    if i.startswith("INF") or segment in ("mf", "non_equity") or "fund" in n or etf:
        if re.search(DEBT_WORDS, n):
            return "debt_mf", etf
        if re.search(NON_EQ_WORDS, n) or segment == "non_equity":
            return "other_mf", etf
        return "equity_mf", etf
    if segment == "non_equity" or re.search(r"bond|ncd|debenture|\bsgb\b", n):
        return "other", True
    return "equity", True


def _period_end(sheets):
    for sh in sheets:
        for row in sh["rows"][:15]:
            m = re.search(r"\bto\s+(\d{4}-\d{2}-\d{2}|\d{1,2}[/\-]\d{1,2}[/\-]\d{4})", " ".join(row), re.I)
            if m:
                return parse_date(m.group(1), "IN")
    return None


def _sale_dates_from_charges(sheets):
    """Zerodha 'Other Debits and Credits': 'DP Charges for Sale of TATATECH on 2026-11-20' -> {TATATECH: date}."""
    out = {}
    for sh in sheets:
        for row in sh["rows"]:
            m = re.search(r"sale\s+of\s+([A-Z0-9&\-]+)\s+on\s+(\S+)", " ".join(row), re.I)
            if m and parse_date(m.group(2), "IN"):
                out.setdefault(m.group(1).upper(), []).append(parse_date(m.group(2), "IN"))
    return out


def parse_pnl_tables(sheets, broker=None):
    trades, skipped, ignored = [], [], {}
    period_end = _period_end(sheets)
    charge_dates = _sale_dates_from_charges(sheets)
    for sh in sheets:
        seg_sheet = _segment_from(sh["name"])
        mapping, segment = None, seg_sheet
        for ri, row in enumerate(sh["rows"]):
            cells = [c for c in row if c]
            m = _map_header(row)
            if _is_header(m):
                mapping = m
                continue
            if len(cells) <= 2 and cells and not any(parse_date(c) for c in cells):
                s = _segment_from(" ".join(cells))
                if s:
                    segment = s                       # section title row, e.g. "Equity - Short Term"
                continue
            if not mapping:
                continue
            g = lambda f: row[mapping[f]] if f in mapping and mapping[f] < len(row) else None
            sd = parse_date(g("sell_date"), "IN")
            bd = parse_date(g("buy_date"), "IN")
            qty = parse_num(g("qty"))
            name = (g("name") or "").strip()
            date_note = None
            if not sd and "sell_date" not in mapping and qty and (parse_num(g("sell_value")) or 0) > 0:
                ds = charge_dates.get(name.upper())
                if ds:
                    sd, date_note = max(ds), "sell date taken from the DP-charge line for this sale"
                elif period_end:
                    sd, date_note = period_end, "sell date not in statement: period end used"
            if not sd or not (qty or g("sell_value")):
                if any(cells) and re.search(r"total", " ".join(cells).lower()):
                    continue
                if cells and (sd or bd):
                    skipped.append({"sheet": sh["name"], "row": ri + 1, "raw": cells[:8]})
                continue
            qty = abs(qty or 0)
            bv = parse_num(g("buy_value"))
            sv = parse_num(g("sell_value"))
            if bv is None and parse_num(g("buy_price")) is not None:
                bv = parse_num(g("buy_price")) * qty
            if sv is None and parse_num(g("sell_price")) is not None:
                sv = parse_num(g("sell_price")) * qty
            pnl = parse_num(g("pnl"))
            if pnl is None and (parse_num(g("stcg")) is not None or parse_num(g("ltcg")) is not None):
                pnl = (parse_num(g("stcg")) or 0) + (parse_num(g("ltcg")) or 0)
            if bv is None and sv is not None and pnl is not None:
                bv = sv - pnl
            if sv is None and bv is not None and pnl is not None:
                sv = bv + pnl
            if bv is None or sv is None:
                skipped.append({"sheet": sh["name"], "row": ri + 1, "raw": cells[:8], "reason": "buy/sell value missing"})
                continue
            fmv = parse_num(g("fmv"))
            if fmv and fmv < abs(bv) / max(qty, 1) * 5 and qty > 1 and fmv * qty > abs(bv) * 0.2:
                fmv = fmv * qty                        # per-unit grandfathered price -> total
            seg = _segment_from(str(g("category") or "")) or segment or _segment_from(name) or "equity"
            if parse_num(g("spec")):
                seg = "intraday"
            asset, listed = _asset(name, g("isin"), seg)
            t = {"broker": broker, "segment": asset, "listed": listed, "name": name[:80], "isin": (g("isin") or "").strip()[:20],
                 "buy_date": bd, "sell_date": sd, "qty": qty, "buy_value": abs(bv), "sell_value": abs(sv),
                 "expenses": abs(parse_num(g("expenses")) or 0), "fmv_value": fmv or None,
                 "reported_pnl": pnl, "reported_term": (g("term") or "").strip()[:30] or None,
                 "notes": (date_note + "; buy date unknown, so treated as short-term: upload the trade-wise Tax P&L for exact dates")
                 if date_note else None}
            if asset in ("intraday", "fno"):
                ignored[asset] = ignored.get(asset, 0) + 1
            trades.append(t)
    return {"trades": trades, "skipped": skipped, "business_rows": ignored}


# ---------------------------------------------------------------- Indian broker P&L (PDF text)
_D = r"(\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}|\d{4}-\d{2}-\d{2}|\d{1,2}[\s\-][A-Za-z]{3}[\s\-]\d{2,4}|[A-Za-z]{3}\s\d{1,2},?\s\d{4})"
_N = r"-?\(?[\d,]+(?:\.\d+)?\)?"


def parse_pnl_text(text, broker=None):
    trades, segment = [], None
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if not line:
            continue
        ds = re.findall(_D, line)
        if len(ds) < 2:
            s = _segment_from(line) if len(line) < 60 else None
            if s:
                segment = s
            continue
        isin = re.search(r"\b(IN[EF][A-Z0-9]{9})\b", line)
        first = re.search(_D, line)
        name = line[:first.start()].strip(" -|")
        if isin:
            name = name.replace(isin.group(1), "").strip(" -|")
        rest = re.sub(_D, " ", line[first.start():])
        if isin:
            rest = rest.replace(isin.group(1), " ")
        nums = [parse_num(x) for x in re.findall(_N, rest)]
        nums = [x for x in nums if x is not None]
        found = None
        for i in range(len(nums)):
            for j in range(len(nums)):
                if i == j:
                    continue
                b, s_ = abs(nums[i]), abs(nums[j])
                for k in range(len(nums)):
                    if k in (i, j):
                        continue
                    p = nums[k]
                    if b > 0 and s_ > 0 and abs((s_ - b) - p) <= max(1.0, 0.0005 * s_) and abs(p) > 0:
                        found = (b, s_, p, [x for xi, x in enumerate(nums) if xi not in (i, j, k)])
                        break
                if found:
                    break
            if found:
                break
        if not found:
            continue
        b, s_, p, others = found
        qty = next((abs(x) for x in others if x and abs(x) < 1e7), 0)
        dts = sorted(x for x in (parse_date(y, "IN") for y in ds) if x)
        if len(dts) < 2:
            continue
        d1, d2 = dts[0], dts[-1]
        seg = segment or "equity"
        asset, listed = _asset(name, isin.group(1) if isin else "", seg)
        trades.append({"broker": broker, "segment": asset, "listed": listed, "name": name[:80],
                       "isin": isin.group(1) if isin else "", "buy_date": d1, "sell_date": d2, "qty": qty,
                       "buy_value": b, "sell_value": s_, "expenses": 0, "fmv_value": None, "reported_pnl": p,
                       "reported_term": None})
    return {"trades": trades, "skipped": [], "business_rows": {}}


# ---------------------------------------------------------------- classification of a trade
def _months_between(a, b):
    return (b.year - a.year) * 12 + (b.month - a.month) - (1 if b.day < a.day else 0)


def _more_than_months(buy, sell, months):
    y, m = buy.year, buy.month + months
    y += (m - 1) // 12
    m = (m - 1) % 12 + 1
    import calendar
    d = min(buy.day, calendar.monthrange(y, m)[1])
    return sell > date(y, m, d)


def classify_trade(t):
    """Adds type / gain / explanation to a trade dict (does not modify the input)."""
    out = dict(t)
    seg = t.get("segment") or "equity"
    sv, bv, ex = float(t.get("sell_value") or 0), float(t.get("buy_value") or 0), float(t.get("expenses") or 0)
    bd = date.fromisoformat(t["buy_date"]) if t.get("buy_date") else None
    sd = date.fromisoformat(t["sell_date"])
    out["months_held"] = _months_between(bd, sd) if bd else None
    cost, cost_note = bv, None
    if seg in ("intraday", "fno"):
        out.update(type="business_spec" if seg == "intraday" else "business_nonspec", cost=bv, gain=sv - bv - ex,
                   rule="Intraday equity = speculative business income (slab rate)" if seg == "intraday"
                   else "F&O = non-speculative business income (slab rate, ITR-3)")
        return out
    if t.get("type_override"):
        typ, rule = t["type_override"], "Type set by you"
    elif seg in ("equity", "equity_mf"):
        lt = bool(bd) and _more_than_months(bd, sd, 12)
        typ = "ltcg_112a" if lt else "stcg_111a"
        what = "listed equity share" if seg == "equity" else "equity mutual fund"
        rule = (f"{what} held more than 12 months → LTCG u/s 112A (12.5% above ₹1.25L)" if lt
                else f"{what} held 12 months or less → STCG u/s 111A (20%)")
        if not bd:
            rule += " (buy date missing: treated as short-term)"
        if lt and bd and bd < date(2018, 2, 1) and t.get("fmv_value"):
            fmv = float(t["fmv_value"])
            cost = max(bv, min(fmv, sv))
            cost_note = (f"Grandfathered cost = higher of actual cost ₹{bv:,.0f} and lower of (31-Jan-2018 value ₹{fmv:,.0f}, "
                         f"sale value ₹{sv:,.0f}) = ₹{cost:,.0f}")
    elif seg == "debt_mf" and bd and bd >= date(2023, 4, 1):
        typ, rule = "stcg_slab", "Debt mutual fund bought on/after 1-Apr-2023 → always short-term at slab rate (Sec 50AA)"
    else:
        listed = bool(t.get("listed"))
        need = 12 if listed else 24
        lt = bool(bd) and _more_than_months(bd, sd, need)
        typ = "ltcg_112" if lt else "stcg_slab"
        kind = "listed security" if listed else "unlisted / non-equity fund"
        rule = (f"{kind} held more than {need} months → LTCG u/s 112 (12.5%)" if lt
                else f"{kind} held {need} months or less → STCG at slab rate")
    out.update(type=typ, cost=cost, cost_note=cost_note, gain=sv - cost - ex, rule=rule)
    return out


# ---------------------------------------------------------------- IBKR
def _sym_from_desc(desc):
    m = re.match(r"\s*([A-Z0-9.\-]{1,12})\s*\(", desc or "")
    return m.group(1) if m else (desc or "").split(" ")[0][:12].upper()


def parse_ibkr_csv(text):
    """IBKR Activity Statement CSV -> {vests (purchases), sales, dividends, warnings}."""
    rows = list(csv.reader(io.StringIO(text)))
    headers = {}
    out = {"vests": [], "sales": [], "dividends": [], "skipped": [], "warnings": []}
    taxes, non_usd = [], set()
    last_sell = None
    for r in rows:
        if len(r) < 3:
            continue
        sec, kind = r[0].strip(), r[1].strip()
        if kind == "Header":
            headers[sec] = [c.strip() for c in r[2:]]
            continue
        if kind != "Data" or sec not in headers:
            continue
        rec = dict(zip(headers[sec], [c.strip() for c in r[2:]]))
        cur = rec.get("Currency", "USD")
        if cur in ("Total", "") and sec in ("Dividends", "Withholding Tax"):
            continue
        if sec == "Trades":
            if rec.get("Asset Category", "Stocks") != "Stocks":
                continue
            if cur != "USD":
                non_usd.add(cur)
                continue
            disc = rec.get("DataDiscriminator", "Order")
            sym = rec.get("Symbol", "").upper()
            d = parse_date((rec.get("Date/Time") or "").split(",")[0], "US")
            q = parse_num(rec.get("Quantity")) or 0
            if disc in ("Order", "Trade", "") and d:
                price = parse_num(rec.get("T. Price")) or 0
                comm = abs(parse_num(rec.get("Comm/Fee")) or 0)
                if q > 0:
                    pp = (q * price + comm) / q
                    out["vests"].append({"kind": "PURCHASE", "symbol": sym, "vest_date": d, "shares": q, "fmv_usd": pp,
                                         "purchase_price_usd": pp, "shares_withheld": 0,
                                         "notes": f"IBKR buy @ ${price:,.4f} + commission ${comm:,.2f}"})
                    last_sell = None
                elif q < 0:
                    last_sell = {"symbol": sym, "sale_date": d, "shares": -q, "price_usd": price, "fees_usd": comm,
                                 "acq_date": None, "cost_basis_usd": abs(parse_num(rec.get("Basis")) or 0) or None,
                                 "_lots": []}
                    out["sales"].append(last_sell)
            elif disc == "ClosedLot" and last_sell is not None and d:
                last_sell["_lots"].append({"acq_date": d, "shares": abs(q), "basis": abs(parse_num(rec.get("Basis")) or 0)})
        elif sec == "Dividends":
            if cur != "USD":
                non_usd.add(cur)
                continue
            d = parse_date(rec.get("Date"), "US")
            amt = parse_num(rec.get("Amount"))
            if d and amt:
                out["dividends"].append({"symbol": _sym_from_desc(rec.get("Description")), "pay_date": d,
                                         "gross_usd": amt, "tax_withheld_usd": 0})
        elif sec == "Withholding Tax":
            if cur != "USD":
                continue
            d = parse_date(rec.get("Date"), "US")
            amt = parse_num(rec.get("Amount"))
            if d and amt:
                taxes.append((d, _sym_from_desc(rec.get("Description")), -amt))
    # split sales into the closed lots IBKR reports (gives exact acquisition dates and cost)
    sales = []
    for s in out["sales"]:
        lots = s.pop("_lots")
        if lots and abs(sum(l["shares"] for l in lots) - s["shares"]) < 1e-6:
            for l in lots:
                k = l["shares"] / s["shares"]
                sales.append({**s, "shares": l["shares"], "fees_usd": s["fees_usd"] * k, "acq_date": l["acq_date"],
                              "cost_basis_usd": l["basis"] or None})
        else:
            sales.append(s)
    out["sales"] = sales
    for d, sym, amt in taxes:
        dv = next((x for x in out["dividends"] if x["symbol"] == sym and
                   abs((date.fromisoformat(x["pay_date"]) - date.fromisoformat(d)).days) <= 7), None)
        if dv:
            dv["tax_withheld_usd"] = round(dv["tax_withheld_usd"] + amt, 4)
        else:
            out["dividends"].append({"symbol": sym, "pay_date": d, "gross_usd": 0, "tax_withheld_usd": amt})
    # dividend reversals (negative amounts) net off against the original
    out["dividends"] = [d for d in out["dividends"] if abs(d["gross_usd"]) > 1e-9 or d["tax_withheld_usd"]]
    if non_usd:
        out["warnings"].append(f"Rows in {', '.join(sorted(non_usd))} were skipped: only USD is supported for now.")
    return out


def parse_ibkr_text(text):
    """Best-effort IBKR PDF activity statement."""
    out = {"vests": [], "sales": [], "dividends": [], "skipped": [], "warnings": []}
    section = None
    trade_re = re.compile(r"^([A-Z][A-Z0-9.\-]{0,11})\s+(\d{4}-\d{2}-\d{2}),?\s+\d{1,2}:\d{2}(?::\d{2})?\s+(-?[\d,]+(?:\.\d+)?)\s+"
                          r"([\d,]+\.\d+)\s+([\d,]+\.\d+)\s+(-?[\d,]+\.\d+)\s+(-?[\d,]+\.\d+)\s+(-?[\d,]+\.\d+)")
    div_re = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+([A-Z][A-Z0-9.\-]{0,11})\s*\([A-Z0-9]+\)\s+(.*?)\s+(-?[\d,]+\.\d+)\s*$")
    taxes = []
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        low = line.lower()
        if low in ("trades", "dividends", "withholding tax") or low.startswith(("trades ", "dividends ", "withholding tax ")) and len(low) < 40:
            section = low.split(" ")[0] if not low.startswith("withholding") else "withholding"
            continue
        m = trade_re.match(line)
        if m and section == "trades":
            sym, d, q, price, _, proceeds, comm, basis = m.groups()
            q, price, comm = parse_num(q), parse_num(price), abs(parse_num(comm) or 0)
            if q > 0:
                pp = (q * price + comm) / q
                out["vests"].append({"kind": "PURCHASE", "symbol": sym, "vest_date": d, "shares": q, "fmv_usd": pp,
                                     "purchase_price_usd": pp, "shares_withheld": 0})
            elif q < 0:
                out["sales"].append({"symbol": sym, "sale_date": d, "shares": -q, "price_usd": price, "fees_usd": comm,
                                     "acq_date": None, "cost_basis_usd": abs(parse_num(basis) or 0) or None})
            continue
        m = div_re.match(line)
        if m:
            d, sym, desc, amt = m.groups()
            amt = parse_num(amt)
            if section == "withholding" or "tax" in desc.lower():
                taxes.append((d, sym, -amt))
            elif section == "dividends" or "dividend" in desc.lower():
                out["dividends"].append({"symbol": sym, "pay_date": d, "gross_usd": amt, "tax_withheld_usd": 0})
    for d, sym, amt in taxes:
        dv = next((x for x in out["dividends"] if x["symbol"] == sym and x["pay_date"] == d), None)
        if dv:
            dv["tax_withheld_usd"] += amt
    return out
