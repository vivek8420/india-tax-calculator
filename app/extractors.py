"""
Readers that turn uploaded documents into structured data.

  * payslips (any Indian employer format – heuristic, self-checking against totals)
  * income-tax challan receipts (e-Pay Tax / ITNS 280)
  * Form 16 / Form 130 Part B (year end)
  * AIS / TIS (year end)
  * Fidelity / Shareworks transaction summaries & release confirmations (PDF)

Every parser is defensive: it returns what it found plus a confidence level and
warnings. Nothing here talks to the network.
"""
import re
from datetime import date

from .importers import parse_date, parse_num, parse_pdf as parse_release_pdf

# ------------------------------------------------------------------ PDF text
class NeedPassword(Exception):
    pass


def _open_pdf(path, passwords=()):
    from pypdf import PdfReader
    reader = PdfReader(path)
    if reader.is_encrypted:
        for pw in [""] + [p for p in passwords if p]:
            for cand in {pw, pw.upper(), pw.lower()}:
                try:
                    if reader.decrypt(cand):
                        return reader
                except Exception:
                    continue
        raise NeedPassword("This PDF is password protected")
    return reader


def pdf_lines(path, passwords=()):
    """Text rebuilt from each fragment's position on the page: fragments at the same height form one line, ordered
    left to right, with wide gaps kept as spaces. Government forms (TRACES Form 16) often come out scrambled in plain
    extraction, and layout mode can drop whole pages; positions are reliable."""
    try:
        reader = _open_pdf(path, passwords)
    except Exception:
        return ""
    pages = []
    for page in reader.pages:
        frags = []

        def vis(text, cm, tm, fd, fs, frags=frags):
            if text and text.strip():
                x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
                y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
                size = abs((fs or 10) * (tm[3] or 1) * (cm[3] or 1)) or 10
                frags.append((y, x, text.replace("\n", " "), size))
        try:
            page.extract_text(visitor_text=vis)
        except Exception:
            continue
        rows = []
        for y, x, t, size in sorted(frags, key=lambda f: -f[0]):
            tol = max(2.0, min(size, 12) * 0.35)
            row = next((r for r in rows if abs(r["y"] - y) <= tol), None)
            if row is None:
                row = {"y": y, "parts": []}
                rows.append(row)
            row["parts"].append((x, t, size))
        out = []
        for r in sorted(rows, key=lambda r: -r["y"]):
            line, end = "", None
            for x, t, size in sorted(r["parts"], key=lambda p: p[0]):
                t = t.strip()
                if end is not None:
                    gap = x - end
                    line += "   " if gap > size * 1.2 else " "
                line += t
                end = x + len(t) * size * 0.5
            out.append(line)
        pages.append("\n".join(out))
    return "\n".join(pages)


def pdf_texts(path, passwords=()):
    """Return (plain_text, layout_text). Raises NeedPassword."""
    from pypdf import PdfReader
    reader = PdfReader(path)
    if reader.is_encrypted:
        ok = False
        for pw in [""] + [p for p in passwords if p]:
            for cand in {pw, pw.upper(), pw.lower()}:
                try:
                    if reader.decrypt(cand):
                        ok = True
                        break
                except Exception:
                    continue
            if ok:
                break
        if not ok:
            raise NeedPassword("This PDF is password protected")
    plain, layout = [], []
    for p in reader.pages:
        plain.append(p.extract_text() or "")
        try:
            layout.append(p.extract_text(extraction_mode="layout") or "")
        except Exception:
            layout.append(plain[-1])
    return "\n".join(plain), "\n".join(layout)


# ------------------------------------------------------------------ classification
def classify(text: str, filename: str = "") -> str:
    t = (text[:20000] + " " + filename).lower()
    if re.search(r"form\s*no\.?\s*16\s*a\b|form\s*16a\b|form\s*no\.?\s*131\b", t) or (
            re.search(r"rule\s*31\s*\(\s*1\s*\)\s*\(\s*b\s*\)", t) and re.search(r"section\s*203", t)):
        return "form16a"
    if re.search(r"form\s*no\.?\s*16\b|form\s*16\b|form\s*no\.?\s*130\b", t) and re.search(r"part\s*b|section\s*203|salary|deductor", t):
        return "form16"
    if re.search(r"details\s*of\s*salary\s*paid\s*and\s*any\s*other\s*income", t) or (
            re.search(r"salary\s*as\s*per\s*provisions\s*contained\s*in\s*section\s*17\s*\(\s*1\s*\)", t)
            and re.search(r"income\s*chargeable\s*under\s*the\s*head", t)):
        return "form16"
    if re.search(r"challan", t) and re.search(r"minor head|bsr code|\bcin\b|tender date|e-pay tax|itns\s*280|major head", t):
        return "challan"
    if re.search(r"taxpayer\s*information\s*summary", t) or (re.search(r"\btis\b", t) and re.search(r"processed\s*value|derived\s*value|accepted\s*value|information\s*category", t)):
        return "tis"
    if re.search(r"annual\s*information\s*statement", t) or (re.search(r"\bais\b", t) and re.search(r"sft|information\s*code|tds/tcs|tds-19\d", t)) \
            or len(re.findall(r"\b(?:tds-19\d|sft-0\d\d)", t)) >= 2:
        return "ais"
    if re.search(r"form\s*26as|annual tax statement", t):
        return "26as"
    if re.search(r"pay\s*slip|payslip|salary\s*slip|pay\s*advice|salary\s*statement|remuneration statement", t) or (
            re.search(r"earnings", t) and re.search(r"deductions", t) and re.search(r"net\s*(pay|salary)|take\s*home", t)):
        return "payslip"
    from .brokers import looks_like_ibkr, looks_like_pnl
    if looks_like_ibkr(t):
        return "ibkr"
    if re.search(r"zerodha|upstox|groww|rksv|nextbillion|angel\s*one|icici\s*direct|hdfc\s*securities|kotak\s*securities", t) \
            and looks_like_pnl(t):
        return "pnl"
    if re.search(r"fidelity|netbenefits|stock plan services|shareworks|morgan stanley|e\*trade|schwab|release confirmation|"
                 r"shares (released|deposited|vested)|vest(ing)? date|release date|trade confirmation", t):
        return "rsu"
    return "other"


# ------------------------------------------------------------------ payslip
MON_RE = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
MON_IDX = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
AMT = r"\(?-?(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d{1,2})?\)?"
SEG_RE = re.compile(r"([A-Za-z][A-Za-z0-9 .&/()'%+_\-]*?[A-Za-z.)%])\s*[:\-]?\s+((?:" + AMT + r"[ \t]+)*" + AMT + r")(?=\s|$)")
CUT_RE = re.compile(r"income\s*tax\s*(computation|calculation|worksheet|projection|details)|tax\s*(computation|calculation|worksheet)|"
                    r"projected\s*(annual|income|salary)|form\s*12bb|investment\s*declaration|annual\s*taxable", re.I)


def _ym(year, month):
    year = int(year)
    if year < 100:
        year += 2000
    return f"{year}-{int(month):02d}"


def find_pay_month(text):
    head = text[:4000]
    pats = [
        r"(?:month|period|pay\s*slip|payslip|salary\s*slip|pay\s*advice|salary\s*statement|for\s+the\s+month)[^\n]{0,60}?\b"
        + MON_RE + r"\b[\s\-',./]*(\d{4}|\d{2})\b",
        r"\b" + MON_RE + r"\b[\s\-',./]*(20\d{2})\b",
        r"\b" + MON_RE + r"[\-'’](\d{2})\b",
    ]
    for p in pats:
        m = re.search(p, head, re.I)
        if m:
            return _ym(m.group(2), MON_IDX[m.group(1)[:3].lower()])
    m = re.search(r"(\d{1,2})[/\-.](\d{1,2})[/\-.](20\d{2})\s*(?:to|-|–)\s*(\d{1,2})[/\-.](\d{1,2})[/\-.](20\d{2})", head)
    if m:
        return _ym(m.group(6), m.group(5))
    m = re.search(r"\b(0?[1-9]|1[0-2])[/\-](20\d{2})\b", head)
    if m:
        return _ym(m.group(2), m.group(1))
    return None


def classify_label(label):
    l = re.sub(r"[^a-z0-9()]+", " ", label.lower()).strip()
    if re.search(r"\b(ytd|year to date|cumulative)\b", l):
        return None
    if re.search(r"\b(slip|month|period|date|year|days?|pan|uan|id|code|account|a c|bank|ifsc|no|number|designation|"
                 r"department|location|grade|esic no|pf no|employee|emp|name|joining date|doj)\b", l) \
            and not re.search(r"allowance|bonus|deduction|tax|earning|gross|net", l):
        return None
    if re.search(r"\b" + MON_RE + r"\b", l, re.I) and not re.search(r"bonus|arrear|allowance", l):
        return None
    if re.search(r"\b(gross|total)\b.*\b(earning|salary|pay|income|emolument)s?\b", l) or l in ("gross", "total earnings"):
        return ("total", "gross")
    if re.search(r"\btotal\b.*\bdeduction|gross deduction", l):
        return ("total", "deductions")
    if re.search(r"\bnet\b.*\b(pay|salary|amount|payable|transfer)|take home|amount credited|net in hand", l):
        return ("total", "net")
    if re.search(r"(rsu|stock|esop|espp|share|perq|equity)\w*.*\b(recover|adjust|deduct|offset)|\b(recover|adjust)\w*.*(rsu|stock|perq|equity)", l):
        return ("ded", "perq_recovery")
    if re.search(r"\b(income tax|tds|i tax|it deducted|tax deducted|tax on (rsu|perq|stock|espp|esop)|rsu tax|stock tax)\b", l) \
            and "professional" not in l:
        return ("ded", "tds")
    if re.search(r"prof(essional)?\s*tax|\bp\s?tax\b|\bpt\b", l):
        return ("ded", "pt")
    if re.search(r"\bvpf\b|voluntary", l):
        return ("ded", "vpf")
    if re.search(r"employer.*(pf|provident)|(pf|provident).*employer", l):
        return ("info", "employer_pf")
    if re.search(r"\bnps\b|80ccd|national pension", l):
        if "employer" in l or "80ccd(2)" in l or "80ccd 2" in l or "corporate" in l:
            return ("both", "employer_nps")
        return ("ded", "nps_employee")
    if re.search(r"\b(e?pf|provident fund)\b", l):
        return ("ded", "pf")
    if re.search(r"labour welfare|\blwf\b|insurance|loan|recovery|advance|donation|canteen|club|\besic?\b|deduction", l):
        return ("ded", "other_ded")
    if re.search(r"\b(rsu|esop|espp|gsu|psu|stock|equity|shares?)\b", l):
        return ("earn", "rsu")
    if "basic" in l:
        return ("earn", "basic")
    if re.search(r"house rent|\bhra\b", l):
        return ("earn", "hra")
    if re.search(r"\blta\b|leave travel", l):
        return ("earn", "lta")
    if "arrear" in l:
        return ("earn", "arrears")
    if re.search(r"bonus|incentive|variable|performance|ex gratia|joining|sign on|retention|relocation|referral|award|spot|"
                 r"commission|leave encash", l) and "statutory bonus" not in l:
        return ("earn", "bonus")
    if "perq" in l:
        return ("earn", "perq_other")
    if re.search(r"allowance|special|flexi|conveyance|medical|transport|telephone|internet|mobile|meal|food|fuel|\bcar\b|"
                 r"driver|children|education|uniform|shift|overtime|reimburs|attire|books|gadget|wellness|lunch|dearness|"
                 r"\bda\b|city compensatory|\bcca\b|statutory bonus|\bsalary\b|wage", l):
        return ("earn", "allowance")
    return None


EARN_FIELDS = ("basic", "hra", "lta", "allowance", "bonus", "arrears", "perq_other", "rsu")


def _merge_vertical(lines):
    out, i = [], 0
    while i < len(lines):
        ln = lines[i]
        if i + 1 < len(lines) and re.fullmatch(r"\s*[A-Za-z][A-Za-z .&/()'%\-]{2,60}\s*", ln) and \
                re.fullmatch(r"\s*(" + AMT + r"\s*)+", lines[i + 1]):
            out.append(ln.strip() + "  " + lines[i + 1].strip())
            i += 2
            continue
        out.append(ln)
        i += 1
    return out


CURRENCY_RE = re.compile(r"(?i)(?:\brs\.?|\binr\b|₹)\s*(?=[\d(\-])")
DED_SIDE_FIELD = {"rsu": "other_ded", "bonus": "other_ded", "allowance": "other_ded", "basic": "other_ded",
                  "hra": "other_ded", "lta": "other_ded", "arrears": "other_ded", "perq_other": "other_ded"}


def _ded_column(lines):
    """Character position where a right-hand 'Deductions' column starts (side-by-side payslips), else None."""
    for ln in lines[:80]:
        m = re.search(r"\bearnings?\b.*?\s{2,}(deductions?)\b", ln, re.I)
        if m:
            return m.start(1)
    return None


def find_employer_regime(text):
    m = re.search(r"(?:tax\s*)?regime(?:\s*type)?\s*[:\-]?\s*(old|new)\b", text, re.I) or \
        re.search(r"\b(old|new)\s*(?:tax\s*)?regime\b", text, re.I)
    return m.group(1).lower() if m else None


def parse_payslip(text):
    lines = _merge_vertical([CURRENCY_RE.sub("", l) for l in text.splitlines() if l.strip()])
    cut = len(lines)
    for i, ln in enumerate(lines):
        if i > 5 and CUT_RE.search(ln):
            cut = i
            break
    main = lines[:cut]
    has_ytd = bool(re.search(r"\bytd\b|year\s*to\s*date|cumulative", text, re.I))
    dcol = _ded_column(main)
    in_table = False
    segs = []
    for ln in main:
        if dcol is not None and re.search(r"\bearnings?\b.*\bdeductions?\b", ln, re.I):
            in_table = True
        elif in_table and re.search(r"\bnet\s*pay\b|\bperquisites?\b\s{2,}amount", ln, re.I):
            in_table = False
        for m in SEG_RE.finditer(ln):
            label = m.group(1).strip()
            cls = classify_label(label)
            if not cls:
                continue
            if in_table and dcol is not None and m.start() >= dcol - 4 and cls[0] in ("earn", "both"):
                cls = ("ded", DED_SIDE_FIELD.get(cls[1], cls[1]))        # right-hand column = deductions
            nums = [parse_num(x) for x in re.findall(AMT, m.group(2))]
            nums = [n for n in nums if n is not None]
            if nums:
                segs.append((cls, label, nums))

    def pick(nums, strat):
        if strat == "drop_ytd":
            ns = nums[:-1] if len(nums) >= 2 else nums
            return ns[-1]
        return nums[0] if strat == "first" else nums[-1]

    def aggregate(strat):
        f = {k: 0.0 for k in EARN_FIELDS + ("tds", "pt", "pf", "vpf", "nps_employee", "employer_nps", "perq_recovery",
                                             "other_ded", "employer_pf")}
        ytd = {k: 0.0 for k in f}
        totals, totals_ytd, comps = {}, {}, []
        for (kind, field), label, nums in segs:
            raw = pick(nums, strat)
            y = nums[-1] if strat == "drop_ytd" and len(nums) >= 2 else None
            signed = field == "other_ded"            # e.g. "RSU Pre Tax -74,143" credit back on the deduction side
            v = raw if signed else abs(raw)
            if kind == "total":
                totals.setdefault(field, abs(raw))
                if y is not None:
                    totals_ytd.setdefault(field, abs(y))
                continue
            if field == "employer_nps":
                f[field] = max(f[field], v)
            else:
                f[field] += v
            if y is not None:
                ytd[field] += y if signed else abs(y)
            comps.append({"label": label, "field": field, "amount": v, "kind": kind, "ytd": y})
        return f, totals, comps, ytd, totals_ytd

    best = preferred = None
    order = ["drop_ytd", "last", "first"] if has_ytd else ["last", "first", "drop_ytd"]
    for strat in order:
        f, totals, comps, _, _ = aggregate(strat)
        earn_sum = sum(f[k] for k in EARN_FIELDS)
        g = totals.get("gross")
        errs = []
        rsu_in_gross = True
        if g:
            e_with = abs(earn_sum + f["employer_nps"] - g)
            e_with2 = abs(earn_sum - g)
            e_without = abs(earn_sum - f["rsu"] - g)
            e = min(e_with, e_with2, e_without)
            rsu_in_gross = min(e_with, e_with2) <= e_without
            errs.append(e / g)
        if g and totals.get("net") and totals.get("deductions"):
            errs.append(abs(g - totals["deductions"] - totals["net"]) / max(1.0, totals["net"]))
        score = (sum(errs) / len(errs)) if errs else 1.0
        cand = (score, strat, f, totals, comps, rsu_in_gross, errs)
        if best is None or score < best[0] - 1e-9:
            best = cand
        if strat == order[0]:
            preferred = cand
    # prefer the natural column (current month) unless another reading reconciles clearly better
    if preferred[0] <= best[0] + 0.005:
        best = preferred

    score, strat, f, totals, comps, rsu_in_gross, errs = best
    _, _, _, ytd, totals_ytd = aggregate(strat)
    earn_sum = sum(f[k] for k in EARN_FIELDS)
    gross = totals.get("gross") or earn_sum
    gross_excl_rsu = gross - (f["rsu"] if rsu_in_gross else 0.0)
    known = sum(f[k] for k in EARN_FIELDS if k != "rsu")
    residual = gross_excl_rsu - known
    if residual > 1:
        f["allowance"] += residual       # unclassified earnings, e.g. employer NPS shown in earnings
        y_res = None
        if strat == "drop_ytd" and totals_ytd.get("gross"):
            y_res = totals_ytd["gross"] - (ytd["rsu"] if rsu_in_gross else 0.0) - sum(ytd[k] for k in EARN_FIELDS if k != "rsu")
            ytd["allowance"] += max(0.0, y_res)
        comps.append({"label": "Other earnings (not itemised: total earnings − items above)", "field": "allowance",
                      "amount": round(residual, 2), "kind": "earn", "ytd": round(y_res, 2) if y_res else None})
    warnings = []
    if errs and score < 0.01:
        confidence = "high"
    elif totals.get("gross") and score < 0.05:
        confidence = "medium"
    elif f["basic"] and gross:
        confidence = "medium" if not totals.get("gross") else "low"
        warnings.append("Totals on the payslip did not fully reconcile – please verify.")
    else:
        confidence = "low"
        warnings.append("Could not read the earnings table reliably.")
    if not f["tds"]:
        warnings.append("No income-tax (TDS) line found on this payslip.")
    net = totals.get("net")
    if not net and totals.get("gross") and totals.get("deductions"):
        net = totals["gross"] - totals["deductions"]
    ytd_out = None
    if strat == "drop_ytd" and totals_ytd.get("gross"):
        yg = totals_ytd["gross"]
        ytd_out = {k: round(v, 2) for k, v in ytd.items()}
        ytd_out.update(gross=yg, gross_excl_rsu=yg - (ytd["rsu"] if rsu_in_gross else 0.0),
                       deductions=totals_ytd.get("deductions"))
    return {
        "gross": round(gross, 2), "gross_excl_rsu": round(gross_excl_rsu, 2), "net": net,
        "total_deductions": totals.get("deductions"), "ytd": ytd_out, "employer_regime": find_employer_regime(text),
        **{k: round(v, 2) for k, v in f.items()}, "rsu_in_gross": rsu_in_gross,
        "components": comps, "confidence": confidence, "strategy": strat, "warnings": warnings,
    }


# ------------------------------------------------------------------ challan
def parse_challan(text):
    t = re.sub(r"[ \t]+", " ", text)
    out = {"warnings": []}
    m = re.search(r"assessment\s*year\s*[:\-]?\s*(20\d{2})\s*[-–/]\s*(\d{2,4})", t, re.I)
    if m:
        out["ay"] = f"{m.group(1)}-{m.group(2)[-2:]}"
        sy = int(m.group(1)) - 1
        out["fy"] = f"{sy}-{str(sy + 1)[-2:]}"
    m = re.search(r"\((100|300|400|102|106|107)\)", t) or re.search(r"minor\s*head[^\n]{0,60}?(100|300|400)\b", t, re.I)
    code = m.group(1) if m else None
    if not code:
        if re.search(r"advance\s*tax", t, re.I):
            code = "100"
        elif re.search(r"self[\s\-]*assessment", t, re.I):
            code = "300"
    out["minor_head"] = code
    out["kind"] = "advance" if code == "100" else "self_assessment"
    amt = None
    for p in (r"total\s*\(\s*a\s*\+\s*b[^)]*\)\s*[^\d\n]{0,8}([\d,]+(?:\.\d+)?)",
              r"amount\s*\(\s*in\s*rs\.?\s*\)\s*[^\d\n]{0,8}([\d,]+(?:\.\d+)?)",
              r"(?:total\s*amount|amount\s*paid|challan\s*amount|amount)\s*[:\-]?\s*(?:₹|rs\.?|inr|`)?\s*([\d,]+(?:\.\d+)?)"):
        m = re.search(p, t, re.I)
        if m and parse_num(m.group(1)):
            amt = parse_num(m.group(1))
            break
    out["amount"] = amt
    m = re.search(r"(?:date\s*of\s*deposit|tender\s*date|payment\s*date|paid\s*on|transaction\s*date|deposit\s*date|"
                  r"date\s*of\s*payment)\s*[:\-]?\s*(\d{1,2}[\-/ .][A-Za-z0-9]{2,9}[\-/ .,]+\d{2,4})", t, re.I)
    out["date"] = parse_date(m.group(1), "IN") if m else None
    m = re.search(r"bsr\s*code\s*[:\-]?\s*(\d{7})", t, re.I)
    out["bsr"] = m.group(1) if m else None
    m = re.search(r"challan\s*(?:no|number|serial\s*no)\.?\s*[:\-]?\s*(\d{3,})", t, re.I)
    out["challan_no"] = m.group(1) if m else None
    m = re.search(r"\bcin\s*[:\-]?\s*([A-Z0-9]{12,})", t)
    out["cin"] = m.group(1) if m else None
    for k in ("amount", "date", "fy"):
        if not out.get(k):
            out["warnings"].append(f"Could not read the {k} from the challan")
    out["reference"] = " / ".join(x for x in (f"BSR {out['bsr']}" if out.get("bsr") else None,
                                              f"Challan {out['challan_no']}" if out.get("challan_no") else None,
                                              f"CIN {out['cin']}" if out.get("cin") else None) if x)
    return out


# ------------------------------------------------------------------ Form 16 (Part B)
def _after(label_re, text, window=220):
    m = re.search(label_re, text, re.I | re.S)
    if not m:
        return None
    seg = text[m.end(): m.end() + window]
    for n in re.findall(r"(?<![\w/])(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+\.\d{2}|\d{4,}(?:\.\d+)?)(?![\w/])", seg):
        v = parse_num(n)
        if v is not None:
            return v
    return None


_MON = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}
_DATE_RE = r"(?<![\d/-])(\d{1,2})[\-/.]([A-Za-z]{3,9}|\d{1,2})[\-/.](20\d{2})(?!\d)"


def _iso(d, mo, y):
    mo = _MON.get(mo[:3].lower()) if not mo.isdigit() else int(mo)
    if not mo or not 1 <= mo <= 12 or not 1 <= int(d) <= 31:
        return None
    return f"{y}-{mo:02d}-{int(d):02d}"


def _period(src):
    m = re.search(r"period(?:\s*with\s*the\s*(?:employer|deductor))?|period\s*with\s*the", src, re.I)
    if not m:
        return None
    win = src[m.end(): m.end() + 1200]
    ds = [d for d in (_iso(*x) for x in re.findall(_DATE_RE, win)) if d]
    if len(ds) < 2:      # '01-Apr-' / '2025' split over two lines
        parts = re.findall(r"(?<![\d/-])(\d{1,2})[-/.]([A-Za-z]{3,9})[-/.]?(?!\s*20\d{2})", win)
        if len(parts) >= 2:
            after = win[win.index(parts[1][1]) + len(parts[1][1]):]
            years = re.findall(r"(?<![\d-])(20\d{2})(?![\d-])", after)
            if len(years) >= 2:
                ds = [d for d in (_iso(parts[0][0], parts[0][1], years[0]), _iso(parts[1][0], parts[1][1], years[1])) if d]
    if len(ds) >= 2 and ds[0] <= ds[1]:
        return ds[0], ds[1]
    return None


def _cert_common(t, layout=""):
    """Fields shared by Form 16 (salary) and Form 16A (other TDS): FY, deductor, TAN, period, certificate no."""
    out = {}
    m = re.search(r"assessment\s*year[^0-9]{0,80}?(20\d{2})\s*[-–/]\s*(\d{2,4})(?![\-/]\d)", t, re.I)
    if m:
        sy = int(m.group(1)) - 1
        out["fy"] = f"{sy}-{str(sy + 1)[-2:]}"
    m = re.search(r"(?:tax\s*year|financial\s*year)\s*[:\-]?\s*(20\d{2})\s*[-–/]\s*(\d{2,4})", t, re.I)
    if m and "fy" not in out:
        out["fy"] = f"{m.group(1)}-{m.group(2)[-2:]}"
    m = re.search(r"TAN\s*of\s*the\s*(?:deductor|employer)[^A-Z]{0,200}?\b([A-Z]{4}\d{5}[A-Z])\b", t, re.I | re.S) \
        or re.search(r"\b([A-Z]{4}\d{5}[A-Z])\b", t)
    out["tan"] = m.group(1).upper() if m else None
    m = re.search(r"(?i:certificate\s*(?:no\.?|number))\s*[:\-]?\s*([A-Z0-9]{6,12})\b", t)
    out["cert_no"] = m.group(1) if m and not re.fullmatch(r"LAST|DATE", m.group(1)) else None
    src = layout or t
    for src_ in (src, t):
        per = _period(src_)
        if per:
            out["period_from"], out["period_to"] = per
            break
    if "fy" not in out and out.get("period_to"):
        y, mo = int(out["period_to"][:4]), int(out["period_to"][5:7])
        sy = y - 1 if mo <= 3 else y
        out["fy"] = f"{sy}-{str(sy + 1)[-2:]}"
    if "fy" not in out:                      # 'Assessment Year' heading wrapped away from its value: the AY-looking token
        ays = re.findall(r"(?<![\d-])(20\d{2})-(\d{2})(?![\d-])", t)
        ays = [a for a in ays if int(a[1]) == (int(a[0]) + 1) % 100]
        if ays:
            a = max(set(ays), key=ays.count)
            sy = int(a[0]) - 1
            out["fy"] = f"{sy}-{str(sy + 1)[-2:]}"
    out["employer"] = _deductor_name(layout) if layout else None
    out["employer"] = out["employer"] or _deductor_name(t)
    return out


_CO = r"(?:private\s+limited|pvt\.?\s*ltd\.?|limited|ltd\.?|llp|inc\.?|corporation|technologies|solutions|services)"


_HEAD_WORDS = re.compile(r"^(?:[\s/]*(?:bank|specified|senior|citizen|employer|employee|deductor|deductee|name|and|address|of|the))+[\s/]*$", re.I)


def _deductor_name(t):
    """Name of the employer / deductor: the text under (or beside) 'Name and address of the Employer/Deductor'."""
    def clean(cell):
        cell = cell.strip(" ,:-|")
        co = re.match(r"(.+\b" + _CO + r")(?=\s|,|$)", cell, re.I)      # the employee's name may follow on the same line
        cell = co.group(1).strip(" ,") if co else cell
        ok = 3 <= len(cell) <= 120 and re.search(r"[A-Za-z]{3}", cell) and not _HEAD_WORDS.match(cell) \
            and not re.search(r"name\s*and\s*address|\bPAN\b|\bTAN\b|^\+?\d", cell, re.I)
        return cell if ok else None
    m = re.search(r"name\s*and\s*address\s*of\s*the\s*(?:employer|deductor)(?:\s*/\s*specified\s*bank)?([^\n]*)\n((?:[^\n]*\n){0,6})", t, re.I)
    if m:
        same = re.split(r"\s{3,}", m.group(1).strip())[0] if m.group(1).strip() else ""
        if same and not re.match(r"/|name\s*and\s*address", same, re.I) and clean(same):
            return clean(same)
        for ln in m.group(2).splitlines():
            cell = re.split(r"\s{3,}", ln.strip())[0] if ln.strip() else ""
            if cell and clean(cell):
                return clean(cell)
    m = re.search(r"([A-Z][A-Za-z0-9&.'()\- ]{2,80}\b" + _CO + r")(?![A-Za-z])", t)
    return m.group(1).strip(" ,") if m else None


def _total_row(t):
    """'Total (Rs.)  amount paid  tax deducted  tax deposited' row of the Part A / Form 16A quarterly summary."""
    tot = re.findall(r"total\s*\(?\s*rs\.?\s*\)?\s*([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})", t, re.I)
    return tot[0] if tot else None


# ---- Form 16 Part B (Annexure), official layout (Rule 31(1)(a), items 1-19):
#  1 Gross salary: (a) 17(1) (b) 17(2) perquisites (c) 17(3) profits in lieu (d) Total (e) salary from other employer(s)
#  2 Exempt allowances u/s 10 ... (h) total exemption   3 Salary from current employer [1(d)-2(h)]
#  4 Deductions u/s 16: (a) standard deduction (b) entertainment (c) tax on employment   5 total u/s 16
#  6 Income chargeable under "Salaries" [3+1(e)-5]   7/8 other income reported   9 Gross total income
#  10 Chapter VI-A rows (gross / qualifying / deductible columns)   11 aggregate VI-A   12 Total taxable income
#  13 Tax on total income 14 Rebate 87A 15 Surcharge 16 Cess 17 Tax payable 18 Relief u/s 89 19 Net tax payable
_AMT = re.compile(r"(?<![\w/.(\-])(-?(?:\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+\.\d{1,2}|\d{4,}|0))(?![\w/%(]|\.\d)")
_ITEM_START = re.compile(r"^\s*(?:\(\s*[a-z]{1,2}\s*\)|\d{1,2}\s*\.(?!\d)|[ivx]{1,4}\s*\)|Total\s*\(Rs)", re.I)
F16B = [   # (key, label pattern, which amount: -1 = last column)
    ("salary_17_1", r"section\s*17\s*\(\s*1\s*\)", -1),
    ("perq_17_2", r"section\s*17\s*\(\s*2\s*\)", -1),
    ("profits_17_3", r"section\s*17\s*\(\s*3\s*\)", -1),
    ("other_employer_salary", r"salary\s*received\s*from\s*other\s*employer", -1),
    ("lta", r"travel\s*concession", -1),
    ("hra", r"house\s*rent\s*allowance", -1),
    ("exemptions_10", r"total\s*amount\s*of\s*exemption\s*claimed", -1),
    ("salary_current", r"salary\s*received\s*from\s*current\s*employer", -1),
    ("std_deduction", r"standard\s*deduction", -1),
    ("pt", r"tax\s*on\s*employment", -1),
    ("ded_16", r"total\s*amount\s*of\s*deductions\s*under\s*section\s*16", -1),
    ("income_salaries", r"income\s*chargeable\s*under\s*the\s*head\W{0,3}salaries", -1),
    ("other_income_reported", r"total\s*amount\s*of\s*other\s*income\s*reported", -1),
    ("gross_total_income", r"gross\s*total\s*income", -1),
    ("ded_80c", r"total\s*deduction\s*under\s*section\s*80\s*c\b", -1),
    ("ded_80ccd1b", r"80\s*ccd\s*\(\s*1\s*b\s*\)", -1),
    ("employer_nps", r"80\s*ccd\s*\(\s*2\s*\)", -1),
    ("ded_80d", r"health\s*insurance\s*premia", -1),
    ("ded_via", r"aggregate\s*of\s*deductible\s*amount", -1),
    ("taxable_income", r"total\s*taxable\s*income", -1),
    ("tax_on_income", r"tax\s*on\s*total\s*income", -1),
    ("rebate_87a", r"rebate\s*under\s*section\s*87\s*a", -1),
    ("surcharge", r"surcharge", -1),
    ("cess", r"health\s*and\s*education\s*cess", -1),
    ("tax_payable", r"(?<!net\s)(?<!net)\btax\s*payable\s*\(", -1),
    ("relief_89", r"relief\s*under\s*section\s*89", -1),
    ("net_tax_payable", r"net\s*tax\s*payable", -1),
]


_LABELS = re.compile("|".join(p for _, p, _ in F16B), re.I)


_MARK = re.compile(r"^\s*(?:\(\s*[a-z]{1,2}\s*\)|\d{1,2}\s*\.(?!\d)|[ivx]{1,4}\s*\))\s*", re.I)
_OPEN_END = re.compile(r"(?:\b(?:of|to|by|under|in|the|for|and|or|on|from|with)|No\.|[,(/\-+])\s*$", re.I)


def _items(text):
    """Split Form 16 text into items: [{'text': label text, 'amounts': [numbers in reading order]}].
    An item starts on the line where a label's text starts (a capital letter, not continuing an open phrase);
    wrapped lines ('wherever applicable)', 'under section 80C', '[2(a)+2(b)]'), and amounts printed on any
    line of the label, belong to it. Works whether amounts sit on the first, middle or last line of a label."""
    items, cur = [], None
    for raw in text.splitlines():
        line = raw.replace("\u2013", "-").replace("Rs.", " ").replace("₹", " ")
        nums = [parse_num(m.group(1)) for m in _AMT.finditer(line)]
        body = _MARK.sub("", _AMT.sub(" ", line)).strip(" .:-\t")
        if not body and not nums:
            continue
        starts = bool(body) and (cur is None or (body[0].isupper() and not _OPEN_END.search(cur["text"])))
        if starts:
            cur = {"text": body, "amounts": nums}
            items.append(cur)
        elif body:
            cur["text"] += " " + body
            cur["amounts"] += nums
        else:
            cur["amounts"] += nums
    return items


def _part_b(text):
    out = {}
    items = _items(text)
    start = next((i for i, it in enumerate(items) if re.search(r"section\s*17\s*\(\s*1\s*\)", it["text"], re.I)), None)
    if start is None:
        return out
    items = items[start:]
    taken = set()
    for key, pat, col in F16B:
        for i, it in enumerate(items):
            if i in taken or not re.search(pat, it["text"], re.I):
                continue
            nums = [n for n in it["amounts"] if n is not None]
            if nums:
                out[key] = nums[col]
                taken.add(i)
            break
    # 1(d) Total: the first '(d) Total' after the 17(1) row
    for it in items[1:6]:
        if re.match(r"^\(?\s*d\s*\)?\s*total\b", it["text"], re.I) and it["amounts"]:
            out["gross_total"] = it["amounts"][-1]
            break
    return out


def _check_part_b(b, warnings):
    """Make the Part B figures agree with each other (1(d) = a+b+c, 3 = 1(d) - 2(h))."""
    a, q, c = (b.get(k) for k in ("salary_17_1", "perq_17_2", "profits_17_3"))
    d = b.get("gross_total")
    comp = (a or 0) + (q or 0) + (c or 0)
    via3 = (b["salary_current"] + (b.get("exemptions_10") or 0)) if b.get("salary_current") is not None else None
    if d and a is None:
        b["salary_17_1"] = d - (q or 0) - (c or 0)
    elif d and abs(comp - d) > 1:
        if via3 is not None and abs(via3 - comp) <= 1 < abs(via3 - d):
            b["gross_total"] = comp                         # the total was misread
        else:
            b["salary_17_1"] = d - (q or 0) - (c or 0)        # trust the printed total
            warnings.append(f"Form 16 items 1(a)+1(b)+1(c) don't add up to the printed total 1(d) ₹{d:,.0f}: the total is used. "
                            "Check the salary break-up.")
    elif not d and a is not None:
        b["gross_total"] = comp
    if b.get("gross_total") is not None and via3 is not None and abs(via3 - b["gross_total"]) > 1 and b.get("exemptions_10") is not None:
        warnings.append(f"Form 16 item 3 (salary from this employer ₹{b['salary_current']:,.0f}) ≠ total ₹{b['gross_total']:,.0f} − exemptions "
                        f"₹{b['exemptions_10']:,.0f}. Check the figures shown for this Form 16.")
    return b


def _score(b):
    """How complete and self-consistent a Part B reading is."""
    n = len([v for v in b.values() if v is not None])
    d, a = b.get("gross_total"), b.get("salary_17_1")
    if d and a is not None and abs((a or 0) + (b.get("perq_17_2") or 0) + (b.get("profits_17_3") or 0) - d) <= 1:
        n += 10
    if d and b.get("salary_current") is not None and abs(b["salary_current"] + (b.get("exemptions_10") or 0) - d) <= 1:
        n += 5
    return n


def parse_form16(text, layout="", lines=""):
    """Form 16 (Part A and / or Part B). `lines` = text rebuilt from positions (pdf_lines), the most reliable source."""
    t = re.sub(r"[ \t]+", " ", text)
    out = {"warnings": []}
    best_src = lines or layout
    out.update(_cert_common(t, best_src))
    b = {}
    for src in (lines, layout, text):
        if src:
            cand = _part_b(src)
            if _score(cand) > _score(b):
                b = cand
    if not b.get("salary_17_1") and not b.get("gross_total"):        # last resort: number after each label
        b = {"salary_17_1": _after(r"salary\s*as\s*per\s*provisions\s*contained\s*in\s*section\s*17\s*\(1\)", t),
             "perq_17_2": _after(r"value\s*of\s*perquisites\s*under\s*section\s*17\s*\(2\)", t),
             "profits_17_3": _after(r"profits\s*in\s*lieu\s*of\s*salary\s*under\s*section\s*17\s*\(3\)", t),
             "exemptions_10": _after(r"total\s*amount\s*of\s*exemption\s*claimed", t),
             "pt": _after(r"tax\s*on\s*employment", t), "taxable_income": _after(r"total\s*taxable\s*income", t),
             "net_tax_payable": _after(r"net\s*tax\s*payable", t),
             "other_employer_salary": _after(r"salary\s*received\s*from\s*other\s*employer", t)}
        b = {k: v for k, v in b.items() if v is not None}
    for k in ("salary_17_1", "perq_17_2", "profits_17_3", "exemptions_10", "std_deduction", "pt", "employer_nps", "taxable_income",
              "tax_on_income", "other_employer_salary"):
        out[k] = None
    out.update(b)
    if out.get("salary_17_1") is not None or out.get("gross_total"):
        _check_part_b(out, out["warnings"])
    # Part A: quarterly summary 'Total (Rs.) paid / deducted / deposited'
    out["tds_total"] = None
    tot = _total_row(lines) or _total_row(layout) or _total_row(t)
    if tot:
        out["amount_paid"], out["tds_total"], out["tds_source"] = parse_num(tot[0]), parse_num(tot[1]), "part_a"
    else:
        q = re.findall(r"^\s*Q[1-4]\b.*?([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s*$", lines or layout or text, re.M)
        if q:
            out["amount_paid"] = sum(parse_num(x[0]) for x in q)
            out["tds_total"], out["tds_source"] = sum(parse_num(x[1]) for x in q), "part_a"
    if not out["tds_total"] and out.get("net_tax_payable") is not None:
        out["tds_total"], out["tds_source"] = out["net_tax_payable"], "part_b"
    has_a = bool(tot) or out.get("tds_source") == "part_a" or bool(re.search(r"summary\s*of\s*amount\s*paid\s*/?\s*credited", t, re.I))
    has_b = out.get("salary_17_1") is not None or bool(out.get("gross_total"))
    out["part"] = ("A" if has_a else "") + ("B" if has_b else "") or None
    m = re.search(r"opt(?:ing|ed)?\s*(?:out\s*of\s*|for\s*)?taxation\s*u/s\s*115\s*BAC[^\n]{0,400}?\b(yes|no)\b", best_src or t, re.I)
    if m:
        out_of = bool(re.search(r"out\s*of", m.group(0), re.I))
        yes = m.group(1).lower() == "yes"
        out["employer_regime"] = ("old" if yes else "new") if out_of else ("new" if yes else "old")
    if not out.get("gross_total"):
        out["gross_total"] = sum(v or 0 for v in (out["salary_17_1"], out["perq_17_2"], out["profits_17_3"])) or None
    if not has_b:
        out["warnings"].append("Only Part A (TDS) could be read from this Form 16: upload Part B too (it has the salary break-up)."
                               if has_a else "Could not read the salary from this Form 16 – is this Part B of Form 16?")
    return out


TDS_CODE = {"194J": "94J-B", "194JB": "94J-B", "194JA": "94J-A", "194C": "94C", "194H": "4H", "194O": "94O", "194R": "94R",
            "194A": "94A", "193": "193", "194": "194", "194K": "94K", "194DA": "4DA", "192A": "192A"}


def parse_form16a(text, layout="", lines=""):
    """Form 16A / Form 131: TDS certificate for payments other than salary (freelance fees, contracts, interest…)."""
    t = re.sub(r"[ \t]+", " ", text)
    out = {"warnings": []}
    out.update(_cert_common(t, lines or layout))
    secs = re.findall(r"\b(19[2-6][A-Z]{0,2})(?:\s*\(\s*([ab])\s*\))?(?![\w])", t)
    codes = [(c + (b.upper() if c == "194J" and b else "")).upper() for c, b in secs if c not in ("192", "1961")]
    codes = [c for c in codes if c in TDS_CODE] or [c for c in codes if c.startswith("194")]
    sec = max(set(codes), key=codes.count) if codes else None
    out["section"] = sec
    out["section_code"] = TDS_CODE.get(sec or "", "94J-B" if (sec or "").startswith("194J") else None)
    tot = _total_row(lines) or _total_row(t)
    if tot:
        out["amount_paid"], out["tds_total"] = parse_num(tot[0]), parse_num(tot[1])
    else:
        out["amount_paid"] = _after(r"amount\s*paid\s*/?\s*credited", t)
        out["tds_total"] = _after(r"amount\s*of\s*tax\s*deducted", t)
    if not out.get("amount_paid"):
        out["warnings"].append("Could not read the amount paid from this Form 16A. Check it in Incomes → TDS details.")
    if not sec:
        out["warnings"].append("Could not find the TDS section (194J etc.) on this certificate. 194J (professional fees) is assumed.")
        out["section"], out["section_code"] = "194J", "94J-B"
    return out


# ------------------------------------------------------------------ AIS / TIS
AIS_CATEGORIES = [
    # (key, label, code pattern, description pattern)
    ("salary", "Salary", r"TDS-?192\b(?!A)", r"\bsalary\b"),
    ("savings_interest", "Savings bank interest", r"SFT-?016\s*\(?SB\)?", r"interest\s*(from|on)\s*savings|savings\s*(bank|account)\s*interest"),
    ("fd_interest", "Deposit interest (FD / RD)", r"SFT-?016\s*\(?TD\)?|TDS-?194A\b",
     r"interest\s*(from|on)\s*(time\s*|fixed\s*|term\s*)?deposit|interest\s*other\s*than\s*(interest\s*on\s*)?securities"),
    ("refund_interest", "Interest on income-tax refund", r"\bIR-?\d*", r"interest\s*on\s*(income\s*tax\s*)?refund"),
    ("other_interest", "Other interest", r"SFT-?016\s*\(?OT\)?|TDS-?193\b", r"interest\s*(on\s*securities|income|from\s*others)"),
    ("dividends", "Dividends (Indian companies / MFs)", r"SFT-?015\b|TDS-?194\b(?![A-Z])|TDS-?194K\b", r"\bdividend"),
    ("securities_sale", "Sale of shares / mutual funds", r"SFT-?017\b|SFT-?17\b", r"sale\s*of\s*(securities|listed|shares|units|mutual)|redemption"),
    ("securities_purchase", "Purchase of shares / mutual funds", r"SFT-?018\b|SFT-?00[5-8]\b", r"purchase\s*of\s*(securities|shares|units|mutual|debentures|bonds)"),
    ("rent_received", "Rent received", r"TDS-?194I[AB]?\b", r"\brent\b"),
    ("foreign_remittance", "Foreign remittance (LRS / TCS)", r"TCS-?206CQ\b|SFT-?0?11\b", r"foreign\s*remittance|\bLRS\b|overseas\s*tour|remittance\s*out"),
    ("business_receipts", "Business / professional receipts", r"TDS-?194[CJHDOMR]\b|GST", r"business\s*receipt|professional|contract|commission|\bGST\b|turnover"),
    ("lottery", "Winnings", r"TDS-?194B[B]?\b", r"winning|lottery|online\s*game"),
    ("epf_interest", "Taxable PF interest", r"TDS-?194\(?P\)?|EPF", r"provident\s*fund"),
    ("purchase_property", "Purchase / sale of property", r"SFT-?012\b|TDS-?194IA\b", r"immovable\s*property"),
]
AIS_LABEL = {k: l for k, l, _, _ in AIS_CATEGORIES}
_AMT_RE = r"-?\d{1,3}(?:,\d{2,3})*(?:\.\d{1,2})?|-?\d+(?:\.\d{1,2})?"


def _ais_category(code, desc):
    for k, _, cp, dp in AIS_CATEGORIES:
        if code and re.search(cp, code, re.I):
            return k
    for k, _, cp, dp in AIS_CATEGORIES:
        if desc and re.search(dp, desc, re.I):
            return k
    return "other"


def _nums(s):
    out = []
    for x in re.findall(r"(?<![\w/.-])(" + _AMT_RE + r")(?![\w/])", s):
        v = parse_num(x)
        if v is not None:
            out.append(v)
    return out


def parse_ais_tis(text, kind):
    """AIS (Annual Information Statement), TIS (Taxpayer Information Summary) or Form 26AS, from the
    PDF downloaded from incometax.gov.in (or the JSON utility export).

    Returns category totals plus every entry, so the app can compare them with what was uploaded."""
    t = re.sub(r"[ \t]+", " ", text or "")
    out = {"warnings": [], "kind": kind, "items": [], "tax_payments": [], "tds_total": 0.0, "tcs_total": 0.0}
    m = re.search(r"(?:financial\s*year|\bf\.?\s*y\.?)\s*[:\-]?\s*(20\d{2})\s*[-–/]\s*(\d{2,4})", t, re.I)
    if m:
        out["fy"] = f"{m.group(1)}-{m.group(2)[-2:]}"
    else:
        m = re.search(r"assessment\s*year\s*[:\-]?\s*(20\d{2})\s*[-–/]\s*(\d{2,4})", t, re.I)
        if m:
            sy = int(m.group(1)) - 1
            out["fy"] = f"{sy}-{str(sy + 1)[-2:]}"
    m = re.search(r"\b([A-Z]{5}\d{4}[A-Z])\b", t)
    if m:
        out["pan"] = m.group(1)

    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    code_re = re.compile(r"\b((?:TDS|TCS|SFT)\s*-\s*[0-9]{2,3}[A-Z]{0,3}(?:\s*\((?:SB|TD|OT|P)\))?|SFT-?\d{3}(?:\([A-Z]{2}\))?)", re.I)
    cur = None            # current AIS entry (detail rows add their TDS to it)
    in_tis = kind == "tis" or bool(re.search(r"taxpayer\s*information\s*summary", t, re.I))

    def push(code, desc, amount, count=None):
        nonlocal cur
        cat = _ais_category(code, desc)
        src = None
        sm = re.search(r"([A-Z][A-Z0-9 &.,'()\-]{3,}?)\s*\(([A-Z]{4}\d{5}[A-Z]|[A-Z]{5}\d{4}[A-Z])\)", desc or "")
        tan = None
        if sm:
            src = sm.group(1).strip()
            tan = sm.group(2) if re.fullmatch(r"[A-Z]{4}\d{5}[A-Z]", sm.group(2)) else None
        cur = {"code": (code or "").upper().replace(" ", ""), "category": cat, "label": AIS_LABEL.get(cat, "Other"),
               "description": (desc or "").strip()[:160], "source": src, "tan": tan, "amount": amount, "tds": 0.0, "count": count,
               "paid": 0.0, "rows": 0}
        out["items"].append(cur)

    detail_re = re.compile(r"\bQ[1-4]\b|\d{1,2}[/-]\d{1,2}[/-]\d{4}")
    cell_only = re.compile(r"^(?:" + _AMT_RE + r"|\d{1,2}[/-]\d{1,2}[/-]\d{4}|active|inactive|[A-Z]{1,2}|Q[1-4]\s*(?:\([A-Za-z\- ]+\))?)$", re.I)

    used_upto = -1                # lines already consumed as cells of the previous row
    for i, ln in enumerate(lines):
        if i <= used_upto:
            continue
        low = ln.lower()
        # Tax payments (Part B3 of AIS / Part C of 26AS)
        if re.search(r"advance\s*tax|self[\s-]*assessment|\(100\)|\(300\)|minor\s*head\s*:?\s*(100|300)", low) and \
                re.search(r"\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{1,2}-[a-z]{3}-\d{4}", low):
            d = re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", ln)
            body = re.sub(r"\d{1,2}[/-]\d{1,2}[/-]\d{4}", " ", ln)
            fmt = [parse_num(x) for x in re.findall(r"(?<![\w/])(\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+\.\d{2})(?![\w/])", body)]
            amts = [n for n in fmt if n and n >= 1] or [n for n in _nums(body) if n >= 100]
            if d and amts:
                out["tax_payments"].append({"kind": "self_assessment" if re.search(r"self|300", low) else "advance",
                                            "date": f"{d.group(3)}-{int(d.group(2)):02d}-{int(d.group(1)):02d}",
                                            "amount": max(amts)})
            continue
        cm = code_re.search(ln)
        if cm and not in_tis:
            rest = ln[cm.end():]
            nums = _nums(rest)
            # the description may wrap to the next lines; amount is the last number on the entry line
            desc = re.sub(r"(?:\s+(?:" + _AMT_RE + r"))+\s*$", " ", rest).strip()
            j = i + 1
            while j < len(lines) and j <= i + 6 and not code_re.search(lines[j]) and not detail_re.search(lines[j]):
                if nums and not cell_only.match(lines[j]):
                    break
                if re.fullmatch(r"\d{1,3}", lines[j]) and j + 1 < len(lines) and detail_re.search(lines[j + 1]):
                    break                   # serial number of the first detail row
                if not cell_only.match(lines[j]):
                    desc += " " + lines[j]
                    if re.search(r"\(\s*[A-Z]{4}\d{5}[A-Z]\s*\)\s*$", lines[j]):      # source name + (TAN) ends the description
                        nums = []
                else:
                    nums = nums + _nums(lines[j])
                j += 1
            nums = nums or _nums(rest)
            used_upto = j - 1
            if nums:
                amt = nums[-1]
                cnt = int(nums[-2]) if len(nums) >= 2 and nums[-2] == int(nums[-2]) and nums[-2] < 1000 else None
                push(cm.group(1), desc, amt, cnt)
            continue
        # detail rows of a TDS / TCS entry: Q1 ... date  amount paid  tax deducted  tax deposited  status
        if cur and cur["code"].startswith(("TDS", "TCS")) and detail_re.search(ln):
            row = ln
            k = i + 1
            while len(_nums(re.sub(r"\d{1,2}[/-]\d{1,2}[/-]\d{4}|Q[1-4]\s*\([A-Za-z\- ]+\)|\bQ[1-4]\b", " ", row))) < 3 \
                    and k < len(lines) and k <= i + 6 and cell_only.match(lines[k]) and not re.match(r"^Q[1-4]\b", lines[k]):
                row += " " + lines[k]
                k += 1
            used_upto = k - 1
            nums = _nums(re.sub(r"\d{1,2}[/-]\d{1,2}[/-]\d{4}|Q[1-4]\s*\([A-Za-z\- ]+\)|\bQ[1-4]\b", " ", row))
            nums = [n for n in nums if n >= 0]
            if len(nums) >= 3:
                cur["tds"] += nums[-2]
                cur["paid"] += nums[-3]
                cur["rows"] += 1
            elif len(nums) == 2:
                cur["tds"] += nums[-1]
                cur["rows"] += 1
            continue
        # TIS rows: "1 Salary 44,21,095 44,21,095 44,21,095" (processed / accepted / derived value)
        if in_tis:
            m2 = re.match(r"^(?:\d+\s+)?([A-Za-z][A-Za-z ()/&,.\-]{3,80}?)\s+((?:" + _AMT_RE + r")(?:\s+(?:" + _AMT_RE + r")){0,3})\s*$", ln)
            if m2:
                label = m2.group(1).strip()
                if re.search(r"\b(total|sr\.?\s*no|category|value|page|pan|assessment|financial)\b", label, re.I):
                    continue
                cat = _ais_category(None, label)
                if cat == "other" and not re.search(r"income|receipt|interest|sale|purchase|payment|deposit|remittance", label, re.I):
                    continue
                vals = _nums(m2.group(2))
                if vals:
                    cur = {"code": "", "category": cat, "label": AIS_LABEL.get(cat, label), "description": label,
                           "source": None, "amount": vals[-1], "tds": 0.0, "count": None}
                    out["items"].append(cur)

    # de-duplicate TIS rows (category summary + source-wise breakup): keep the larger per category label
    if in_tis:
        best = {}
        for it in out["items"]:
            k = (it["category"], it["description"].lower())
            if k not in best or it["amount"] > best[k]["amount"]:
                best[k] = it
        out["items"] = list(best.values())

    totals = {}
    for it in out["items"]:
        if re.match(r"TDS-?192(?!A)", it["code"]):
            it["category"], it["label"] = "salary", AIS_LABEL["salary"]
        amt = it["amount"] or 0
        # TDS can't be more than what was paid, and the payments listed under an entry add up to its amount.
        # If not, the rows were read under the wrong entry (PDF layout): don't count them, say so.
        if it["tds"] and amt >= 1000 and (it["tds"] > amt * 1.001 or (it["paid"] and it["paid"] > amt * 1.05 + 10)):
            out["warnings"].append(f"TDS rows under {it['code']} {it.get('source') or ''} don't add up to that entry "
                                   f"(₹{it['paid'] or it['tds']:,.0f} against ₹{amt:,.0f}), so they were not counted. Check this entry by hand.")
            it["tds_unmatched"], it["tds"] = it["tds"], 0.0
        totals[it["category"]] = totals.get(it["category"], 0.0) + amt
        if it["code"].startswith("TDS"):
            out["tds_total"] += it["tds"]
        elif it["code"].startswith("TCS"):
            out["tcs_total"] += it["tds"]
    out["totals"] = {k: round(v, 2) for k, v in totals.items()}
    out["tds_salary"] = round(sum(it["tds"] for it in out["items"] if it["category"] == "salary" and it["code"].startswith("TDS")), 2)
    out["tds_other"] = round(out["tds_total"] - out["tds_salary"], 2)
    for k in ("salary", "savings_interest", "fd_interest", "dividends", "securities_sale", "rent_received",
              "foreign_remittance", "other_interest", "refund_interest", "business_receipts"):
        out[k] = round(totals[k], 2) if k in totals else None
    if not out["items"] and not out["tax_payments"]:
        out["warnings"].append("No AIS / TIS entries were recognised. The file is stored; please compare it by hand.")
    return out


def parse_ais_json(raw, kind="ais"):
    """AIS JSON from the AIS utility: walk the tree and turn any objects that look like entries into text lines."""
    import json as _json
    try:
        data = _json.loads(raw)
    except Exception:  # noqa
        return None
    lines = []

    def walk(o):
        if isinstance(o, dict):
            vals = {str(k).lower(): v for k, v in o.items()}
            code = next((v for k, v in vals.items() if "code" in k and isinstance(v, str) and re.search(r"(TDS|TCS|SFT)", v)), None)
            desc = next((v for k, v in vals.items() if re.search(r"desc|category|nature", k) and isinstance(v, str)), "")
            amt = next((v for k, v in vals.items() if re.search(r"amount|value|amt", k) and isinstance(v, (int, float, str))
                        and re.fullmatch(r"-?[\d,]+(\.\d+)?", str(v))), None)
            if (code or desc) and amt is not None:
                lines.append(f"{code or ''} {desc} {amt}")
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(data)
    fy = re.search(r'"(?:fy|financialYear|finYear)"\s*:\s*"(20\d{2})-?(\d{2,4})"', raw)
    head = f"Financial Year {fy.group(1)}-{fy.group(2)[-2:]}\n" if fy else ""
    return parse_ais_tis(head + "\n".join(lines), kind)


# ------------------------------------------------------------------ RSU statements (PDF)
DATE_ANY = r"(\d{1,2}/\d{1,2}/\d{2,4}|\d{4}-\d{2}-\d{2}|[A-Za-z]{3,9}\.?[\s\-]\d{1,2},?[\s\-]\d{4}|\d{1,2}[\s\-][A-Za-z]{3,9}[\s\-]\d{2,4})"
NUM_TOKEN = r"\(?-?\$?\s?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\)?"


def _close(a, b, tol=0.012):
    return abs(a - b) <= max(0.02, tol * max(abs(a), abs(b)))


def _vest_from_nums(nums):
    nums = [n for n in nums if not (n >= 1e6 and n == int(n))]
    for i, a in enumerate(nums):
        for j, b in enumerate(nums):
            if i == j or a <= 0 or b <= 0:
                continue
            for k, c in enumerate(nums):
                if k in (i, j):
                    continue
                if _close(a * b, c) and a < 1e6:
                    shares, price = (a, b) if (a == int(a) or b != int(b)) else (b, a)
                    rest = [n for x, n in enumerate(nums) if x not in (i, j, k)]
                    withheld = 0.0
                    for p, w in enumerate(rest):
                        for q, n in enumerate(rest):
                            if p != q and 0 < w < shares and _close(w + n, shares, 0.001):
                                withheld = w
                                break
                        if withheld:
                            break
                    return shares, price, withheld
    cand = [n for n in nums if not (n >= 1e6 and n == int(n))]   # big round numbers are IDs
    if len(cand) >= 2:
        return cand[0], cand[1], 0.0
    return (cand[0], None, 0.0) if cand else (None, None, 0.0)


def _sale_from_nums(nums):
    nums = [n for n in nums if not (n >= 1e6 and n == int(n))]
    for i, q in enumerate(nums):
        for j, p in enumerate(nums):
            if i == j or q <= 0 or p <= 0:
                continue
            for k, g in enumerate(nums):
                if k in (i, j):
                    continue
                if _close(q * p, g):
                    rest = [n for x, n in enumerate(nums) if x not in (i, j, k)]
                    fees = 0.0
                    for f in rest:
                        if 0 < f < g * 0.05 and any(_close(g - f, n, 0.0005) for n in rest if n != f):
                            fees = f
                            break
                    return q, p, fees
    if len(nums) >= 2:
        return nums[0], nums[1], 0.0
    return None, None, 0.0


def _sale_cost_proceeds(nums, cost_first=True):
    """Rows like 'Qty  Cost basis  Proceeds  Gain/loss' (no per-share price). Returns (qty, cost, proceeds)."""
    if len(nums) < 4:
        return None
    q, rest = nums[0], nums[1:]
    for i in range(len(rest) - 2):
        a, b, g = rest[i], rest[i + 1], rest[i + 2]
        if q > 0 and a > 0 and b > 0 and _close(abs(b - a), g, 0.002):
            return (q, a, b) if cost_first else (q, b, a)
    return None


# plan-type codes and other capitalised words that are not ticker symbols
NOT_SYMBOLS = {"RSU", "RSA", "PSU", "ESPP", "SAR", "ISO", "NQ", "SP", "DO", "RS", "SA", "USD", "INR", "US", "ET", "AM",
               "PM", "FMV", "ID", "NA", "LLC", "FMR", "IRS", "TIN", "PAN", "NRA", "ESOP", "CORP", "INC"}
# browser print header/footer ("23/11/2026, 13:18 ...", URLs, "1 / 7") and report timestamps ("Nov-23-2026 02:47 AM ET")
NOISE_RE = re.compile(r"^\s*(\d{1,2}/\d{1,2}/\d{2,4},?\s+\d{1,2}:\d{2}|\d+\s*/\s*\d+\s*$)|https?://|www\.|"
                      r"^\s*" + DATE_ANY + r",?\s+\d{1,2}:\d{2}", re.I)


def _find_symbol(text, default_symbol=""):
    head = re.findall(r"^\s*([A-Z]{1,5}):\s+[A-Z][A-Z .&,\-]{2,}$", text, re.M)       # "MSFT: MICROSOFT CORP"
    syms = [x for x in head if x not in NOT_SYMBOLS]
    if not syms:
        syms = re.findall(r"(?:symbol|ticker)\s*[:\-]?\s*([A-Z]{1,5})\b", text) + \
            [x for x in re.findall(r"\(([A-Z]{1,5})\)", text) if x not in NOT_SYMBOLS]
    syms = [x for x in syms if x not in NOT_SYMBOLS]
    return (max(set(syms), key=syms.count) if syms else "") or (default_symbol or "").upper()


def _sale_has_price(nums):
    """True if the row contains shares x price = total (classic trade confirmation)."""
    nums = [n for n in nums if not (n >= 1e6 and n == int(n))]
    return any(_close(a * b, c) for i, a in enumerate(nums) for j, b in enumerate(nums) if i != j and a > 0 and b > 0
               for k, c in enumerate(nums) if k not in (i, j))


def parse_rsu_text(text, date_fmt="US", default_symbol=""):
    symbol = _find_symbol(text, default_symbol)
    sale_cost_first = True
    today = date.today().isoformat()
    out = {"vests": [], "sales": [], "dividends": [], "skipped": []}
    section = None
    taxes = []
    merged = []
    for raw in text.splitlines():
        ln = raw.strip()
        if NOISE_RE.search(ln):
            continue
        if merged and ln and re.fullmatch(r"(?:" + NUM_TOKEN + r"\s*)+", ln) and re.match(r"^\W*" + DATE_ANY, merged[-1]):
            merged[-1] += "  " + ln          # wrapped continuation of a transaction row
        elif merged and ln and not re.search(r"\d", ln) and len(ln) < 40 and merged[-1] and \
                not re.match(r"^\W*" + DATE_ANY, merged[-1]) and len(merged[-1]) > 60 and \
                "date" in merged[-1].lower() and "|" not in merged[-1]:
            merged[-1] += ln                 # wrapped header text
        else:
            merged.append(raw)
    for raw in merged:
        line = re.sub(r"\s+", " ", raw).strip()
        if not line:
            continue
        low = line.lower()
        dates = [d for d in (parse_date(x, date_fmt) for x in re.findall(DATE_ANY, line)) if d]
        if not dates or not re.match(r"^\W*" + DATE_ANY, line):
            if "cost basis" in low and "proceeds" in low:
                sale_cost_first = low.index("cost basis") < low.index("proceeds")
            if len(line) < 120:
                if re.search(r"schedule|unvested|outstanding|upcoming|future|expected|grant summary|holdings|balance", low):
                    section = "ignore"
                elif re.search(r"interest income|backup", low):
                    section = "ignore"           # cash interest / US backup withholding on sales: not dividends
                elif re.search(r"releas|vest|deposit|distribution|lapse|conversion", low):
                    section = "vest"
                elif re.search(r"\bsales?\b|\bsold\b|\btrades?\b|disposition", low):
                    section = "sale"
                elif re.search(r"dividend", low):
                    section = "div"
                elif re.search(r"withholding|tax withheld", low):
                    section = "tax"
            continue
        rest = re.sub(DATE_ANY, " ", line)
        nums = [parse_num(x) for x in re.findall(NUM_TOKEN, rest)]
        nums = [abs(n) for n in nums if n is not None]
        kind = None
        if re.search(r"tax|withh", low) and re.search(r"div", low):
            kind = "divtax"
        elif re.search(r"reinvest|bought|purchase", low) and "espp" not in low:
            kind = "purchase"
        elif re.search(r"dividend", low):
            kind = "div"
        elif re.search(r"\bsold\b|\bsell\b|\bsale\b", low):
            kind = "sale"
        elif section == "ignore":
            continue
        elif re.search(r"releas|vest|deposit|distribution|lapse|conversion|espp", low):
            kind = "vest"
        elif section in ("vest", "sale", "div", "tax"):
            kind = {"tax": "divtax"}.get(section, section)
        if not kind or section == "ignore" and kind in ("vest",):
            continue
        d0 = min(dates)
        d1 = max(dates)
        if d1 > today and kind in ("vest", "sale"):
            continue
        if kind == "vest":
            sh, px, wh = _vest_from_nums(nums)
            if sh:
                out["vests"].append({"kind": "ESPP" if "espp" in low else "RSU", "symbol": symbol, "vest_date": d0 if len(dates) == 1 else max(dates),
                                     "shares": sh, "fmv_usd": px, "purchase_price_usd": 0, "shares_withheld": wh,
                                     "_note": None if px else "FMV missing"})
        elif kind == "purchase":
            sh, px, _ = _vest_from_nums(nums)
            if sh:
                out["vests"].append({"kind": "PURCHASE", "symbol": symbol, "vest_date": d1, "shares": sh, "fmv_usd": px,
                                     "purchase_price_usd": px, "shares_withheld": 0})
        elif kind == "sale":
            cp = None if _sale_has_price(nums) else _sale_cost_proceeds(nums, sale_cost_first)
            if cp:
                q, cost, proceeds = cp
                out["sales"].append({"symbol": symbol, "sale_date": d1, "shares": q, "price_usd": round(proceeds / q, 6),
                                     "fees_usd": 0.0, "acq_date": d0 if d0 != d1 else None, "cost_basis_usd": cost})
                continue
            q, p, fees = _sale_from_nums(nums)
            if q:
                out["sales"].append({"symbol": symbol, "sale_date": d1, "shares": q, "price_usd": p, "fees_usd": fees,
                                     "acq_date": d0 if d0 != d1 else None, "cost_basis_usd": None})
        elif kind == "div":
            if nums:
                out["dividends"].append({"symbol": symbol, "pay_date": d1, "gross_usd": max(nums), "tax_withheld_usd": 0})
        elif kind == "divtax":
            if nums:
                taxes.append((d1, max(nums)))
    for d, amt in taxes:
        dv = next((x for x in out["dividends"] if abs((date.fromisoformat(x["pay_date"]) - date.fromisoformat(d)).days) <= 7), None)
        if dv:
            dv["tax_withheld_usd"] += amt
        else:
            out["dividends"].append({"symbol": symbol, "pay_date": d, "gross_usd": 0, "tax_withheld_usd": amt})
    return out


def parse_rsu_pdf(path, text, date_fmt="US", default_symbol=""):
    """Combine release-confirmation label parsing with line-based transaction parsing."""
    a = parse_rsu_text(text, date_fmt, default_symbol)
    try:
        b = parse_release_pdf(path, date_fmt, default_symbol)
    except Exception:
        b = {"vests": [], "sales": []}
    for t, keyf in (("vests", lambda r: (r["vest_date"], round(r["shares"], 3))),
                    ("sales", lambda r: (r["sale_date"], round(r["shares"], 3)))):
        seen = {keyf(r) for r in a[t]}
        for r in b.get(t, []):
            if keyf(r) not in seen:
                a[t].append(r)
                seen.add(keyf(r))
    return a
