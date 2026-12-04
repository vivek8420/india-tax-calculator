"""
Compare what the tax department knows about you (AIS / TIS / Form 26AS) with what the app has from your own
documents, so nothing reported in AIS is left out of the return. Validation only: AIS / TIS figures are never
copied into the calculation; any gap is shown so you can add the missing document or amount yourself.

Statuses:
  ok       – both agree (within 1% or ₹100)
  missing  – AIS shows more than the app has: add the missing document / amount
  extra    – the app has more than AIS (often fine: AIS lags a quarter, or the payer hasn't reported yet)
  info     – shown for your information only
"""
from .tax_engine import num

ORDER = ("ais", "tis", "26as")


def pick(tax_docs):
    """The most detailed statement uploaded for the FY (AIS, else TIS, else 26AS)."""
    for k in ORDER:
        d = next((x for x in tax_docs if x.get("kind") == k), None)
        if d:
            return d
    return None


def _close(a, b):
    return abs(a - b) <= max(100.0, 0.01 * max(abs(a), abs(b)))


def own_tax_credits(profile, manual, inr_income):
    """TDS (non-salary) and TCS from your own documents only: what you typed in, else broker dividend reports.
    AIS / TIS / 26AS never change these figures; they are only compared against them."""
    taxes, m_taxes = profile["taxes"], manual.get("taxes", {}) or {}
    rows = [r for r in (manual.get("tds_entries") or []) if num(r.get("tds"))]
    auto = [r for r in (profile.get("tds_entries") or []) if r.get("source") == "Form 16A" and num(r.get("tds"))]
    typed = num(m_taxes.get("tds_other"))
    base = sum(num(r["tds"]) for r in rows) if rows else (typed or sum(num(r.get("tds")) for r in inr_income))
    taxes["tds_other"] = base + sum(num(r["tds"]) for r in auto)
    taxes["tcs"] = num(m_taxes.get("tcs"))


def reconcile_all(tax_docs, *args):
    """One comparison per uploaded statement (AIS, TIS, 26AS), most detailed first."""
    out = []
    for k in ORDER:
        d = next((x for x in tax_docs if x.get("kind") == k), None)
        if d:
            out.append(reconcile([d], *args))
    return out


def _tds_sources(d, salary):
    out = []
    for it in d.get("items", []):
        if not it.get("code", "").startswith("TDS") or (it.get("category") == "salary") != salary:
            continue
        if it.get("tds"):
            out.append(f"{it['code']} {it.get('source') or it.get('description', '')[:40]}: ₹{it['tds']:,.0f}")
        elif it.get("tds_unmatched"):
            out.append(f"{it['code']} {it.get('source') or ''}: ₹{it['tds_unmatched']:,.0f} not counted (rows didn't match the entry)")
    return out


def reconcile(tax_docs, derived, profile, manual, inr_income, trades, payments):
    d = pick(tax_docs)
    if not d:
        return None
    src = {"ais": "AIS", "tis": "TIS", "26as": "Form 26AS"}[d["kind"]]
    rows = []

    def row(key, label, ais, app, app_note, missing_hint, extra_hint=None, info=False):
        ais, app = num(ais), num(app)
        if not ais and not app:
            return
        if info:
            st = "info"
        elif _close(ais, app):
            st = "ok"
        elif ais > app:
            st = "missing"
        else:
            st = "extra"
        hint = {"missing": missing_hint, "extra": extra_hint or f"Your documents show more than {src}. "
                "Usually fine: {src} lags by a quarter, or the payer hasn't filed yet.".replace("{src}", src),
                "ok": "Matches.", "info": missing_hint}[st]
        rows.append({"key": key, "label": label, "ais": round(ais), "app": round(app), "diff": round(ais - app),
                     "status": st, "app_note": app_note, "hint": hint,
                     "sources": [it.get("source") for it in d.get("items", []) if it.get("category") == key and it.get("source")]})

    a = (derived or {}).get("annual", {}) if derived else {}
    # Salary: AIS shows salary credited so far (quarters already filed by the employer)
    so_far = 0.0
    if derived and derived.get("source") == "payslips":
        so_far = sum((m.get("gross") or 0) + (m.get("rsu") or 0) for m in derived["months"] if m.get("kind") in ("payslip", "ytd"))
        note = "salary + RSU from payslips so far"
    elif derived:
        so_far = num(a.get("gross_incl_rsu"))
        note = "Form 16"
    else:
        so_far = num((manual.get("salary") or {}).get("gross"))
        note = "typed in" if so_far else "no payslips"
    row("salary", "Salary (TDS-192)", d.get("salary"), so_far, note,
        "AIS shows more salary than your payslips. Upload the missing payslips or Form 16 "
        "(or a second employer's payslips if you changed jobs).")
    tds_app = num(a.get("tds_so_far")) if derived else num(profile["taxes"].get("tds_salary_till_date"))
    row("tds_salary", "TDS on salary", d.get("tds_salary"), tds_app, "from payslips so far" if derived else "",
        f"{src} shows more TDS on salary than your payslips. Upload the missing payslips. Extra TDS is credit you can claim.")
    if rows and rows[-1]["key"] == "tds_salary":
        rows[-1]["sources"] = _tds_sources(d, True)
    oth = profile.get("other", {})
    row("savings_interest", "Savings bank interest", d.get("savings_interest"), oth.get("savings_interest"), "Incomes tab",
        "Add the savings interest in Incomes → 'Anything not in your documents?'.")
    row("fd_interest", "FD / RD interest", d.get("fd_interest"), oth.get("fd_interest"), "Incomes tab",
        "Add the FD / RD interest in Incomes → 'Anything not in your documents?'.")
    totals = d.get("totals") or {}
    for k, label in (("other_interest", "Other interest"), ("refund_interest", "Interest on income-tax refund"),
                     ("business_receipts", "Business / professional receipts"), ("lottery", "Winnings")):
        if totals.get(k):
            row(k, label, totals[k], oth.get("other_income"), "'Any other income'",
                f"Not in the calculation yet. Add it under Incomes → 'Any other income' (or tell us if it isn't yours).")
    divs_app = sum(num(r["amount"]) for r in inr_income) + sum(
        num(x["amount"]) for x in profile.get("dated", []) if x.get("type") == "dividend" and x.get("source") != "broker_div")
    row("dividends", "Dividends (Indian)", d.get("dividends"), divs_app,
        "broker dividend reports" if inr_income else "nothing uploaded", "AIS shows more dividends than your broker dividend reports. "
        "Upload the dividend report from every broker / registrar, or add the rest as 'Any other income'.")
    sale_app = sum(num(t["sell_value"]) for t in trades)
    row("securities_sale", "Sale of shares / mutual funds (sale value)", d.get("securities_sale"), sale_app,
        f"{len(trades)} trade(s) from P&L uploads",
        "AIS shows sales that are not in your P&L uploads. Upload the capital-gains / P&L statement from each broker "
        "or fund house listed here (Groww / Kite / Upstox / CAMS / KFintech).")
    house = profile.get("house", {}) or {}
    rent_app = sum(num(v) for k, v in house.items() if "rent" in k)
    row("rent_received", "Rent received", d.get("rent_received"), rent_app, "house property",
        "AIS shows rent received. Rent you earn is taxable under 'House property'. Add it if it is yours.")
    row("foreign_remittance", "Foreign remittance (LRS)", d.get("foreign_remittance"), 0, "",
        "Money sent abroad. Not income, but TCS collected on it is credit you can claim.", info=True)
    tcs_ais = num(d.get("tcs_total"))
    if tcs_ais or num(profile["taxes"].get("tcs")):
        row("tcs", "TCS collected (foreign remittance, car, tour package…)", tcs_ais, profile["taxes"].get("tcs"), "",
            "Add this TCS in Incomes → 'TCS collected' so it is credited against your tax.")
    # Tax payments vs challans
    for tp in d.get("tax_payments", []):
        match = any(abs(num(p["amount"]) - tp["amount"]) < 1 and (p.get("pay_date") or "")[:7] == tp["date"][:7] for p in payments)
        rows.append({"key": "payment", "label": f"{'Advance' if tp['kind'] == 'advance' else 'Self-assessment'} tax paid on {tp['date']}",
                     "ais": round(tp["amount"]), "app": round(tp["amount"]) if match else 0, "diff": 0 if match else round(tp["amount"]),
                     "status": "ok" if match else "missing", "app_note": "challan uploaded" if match else "no challan",
                     "hint": "Matches an uploaded challan." if match else "This payment isn't counted yet. Upload its challan receipt "
                     "(or the amount won't reduce your balance).", "sources": []})
    ais_other_tds = num(d.get("tds_other"))
    if ais_other_tds or num(profile["taxes"].get("tds_other")):
        row("tds_other", "TDS by banks / companies (non-salary)", ais_other_tds, profile["taxes"].get("tds_other"), "",
            "Add each entry in Incomes → TDS details (deductor, TAN, amount) so it is credited and goes into the ITR.")
        if rows and rows[-1]["key"] == "tds_other":
            rows[-1]["sources"] = _tds_sources(d, False)
    # Anything else AIS reported that we don't map
    for it in d.get("items", []):
        if it.get("category") == "other":
            rows.append({"key": "other", "label": it.get("description") or it.get("code") or "Other entry", "ais": round(num(it.get("amount"))),
                         "app": 0, "diff": round(num(it.get("amount"))), "status": "missing", "app_note": it.get("code") or "",
                         "hint": "Not recognised automatically. Check whether it is taxable income for you.", "sources": [it.get("source")] if it.get("source") else []})
    attention = sum(1 for r in rows if r["status"] == "missing")
    return {"source": src, "kind": d["kind"], "doc_id": d.get("doc_id"), "rows": rows, "attention": attention,
            "warnings": d.get("warnings") or [],
            "note": f"Compared with your {src} (check only: nothing from {src} is added to the calculation). During the year {src} only has quarters already reported by payers, so small "
                    "'extra' differences are normal."}
