"""Local-only web server. Binds to 127.0.0.1 – nothing is exposed to the network or the cloud."""
import copy
import io
import json
import os
import re
import uuid
import zipfile
from datetime import date, datetime

from flask import Flask, abort, jsonify, request, send_file, send_from_directory
from werkzeug.utils import secure_filename

from . import advisor, brokers, db, importers, itr, pipeline, reconcile, rsu, salary
from .advance_tax import plan
from .fx import FxTable
from .rules import RULES, DEFAULT_FY, get_rules, fy_for_date
from .tax_engine import compute, taxes_paid, num, DATED_TYPE_LABELS

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
app = Flask(__name__, static_folder=STATIC, static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024

DOC_CATEGORIES = [
    "Form 16", "Form 26AS / AIS / TIS", "Salary slips", "RSU / ESPP statements", "Broker / capital gains statements",
    "Investment proofs (80C / 80D / NPS)", "Rent receipts / HRA", "Home loan certificates",
    "Bank interest certificates", "Tax challans (advance / self-assessment)", "ITR & acknowledgement", "Other",
]

DEFAULT_PROFILE = {
    "age": "below60", "regime": "auto", "city": "Bengaluru", "has_business_income": False,
    "salary": {"gross": 0, "basic": 0, "hra_received": 0, "rent_paid": 0, "lta_exempt": 0, "other_exempt": 0,
               "professional_tax": 2400, "employer_nps": 0, "rsu_included_in_gross": False, "rsu_perq_override": ""},
    "house": {"self_interest": 0, "let_rent": 0, "let_municipal": 0, "let_interest": 0},
    "other": {"savings_interest": 0, "fd_interest": 0, "other_income": 0},
    "dated": [],
    "bf_losses": {"stcl": 0, "ltcl": 0},
    "deductions": {"80C": 0, "80CCD1B": 0, "80D_self": 0, "self_senior": False, "80D_parents": 0,
                   "parents_senior": False, "80E": 0, "80EEA": 0, "80EEB": 0, "80G": 0, "80G_100": 0, "80G_50": 0,
                   "80GGC": 0, "claim_80gg": False, "80DD": "", "80U": "", "80DDB": 0, "ddb_senior": False, "other": 0},
    "taxes": {"tds_salary_till_date": 0, "tds_salary_remaining": 0, "tds_other": 0, "tcs": 0},
    "biz": {"kind": "", "name": "", "code": "", "receipts": 0, "receipts_cash": 0, "declared_profit": 0, "expenses": 0,
            "gstin": "", "cash_in_hand": 0, "bank_balance": 0, "debtors": 0, "creditors": 0, "stock": 0},
    "tds_entries": [],
    "donations": [],
    "filing_date": "",
}

_IMPORTS = {}  # token -> {path, filename, ext}


# ---------------------------------------------------------------- profiles (one data folder per person)
@app.before_request
def _select_profile():
    raw = request.headers.get("X-Profile") or request.args.get("profile") or request.cookies.get("profile") or ""
    pid = int(raw) if raw.isdigit() and db.person_exists(int(raw)) else None
    request._profile_token = db.set_current_profile(pid if pid is not None else db.current_profile())


@app.teardown_request
def _clear_profile(_exc):
    tok = getattr(request, "_profile_token", None)
    if tok is not None:
        db.reset_current_profile(tok)


@app.post("/api/documents/<int:doc_id>/reprocess")
def doc_reprocess(doc_id):
    body = request.get_json(silent=True) or {}
    saved = [p.strip() for p in (db.get_settings().get("pdf_passwords") or "").split(",") if p.strip()]
    pw = ([body["password"]] if body.get("password") else []) + saved
    return jsonify(pipeline.reprocess(doc_id, body.get("doc_type") or None, pw))


@app.get("/api/people")
def people_list():
    return jsonify({"people": db.list_people(), "current": db.current_profile()})


@app.post("/api/people")
def people_create():
    name = (request.get_json(force=True) or {}).get("name", "").strip()
    if not name:
        return jsonify({"error": "Please enter a name"}), 400
    return jsonify({"id": db.create_person(name)})


@app.put("/api/people/<int:pid>")
def people_rename(pid):
    if not db.person_exists(pid):
        abort(404)
    db.rename_person(pid, (request.get_json(force=True) or {}).get("name", ""))
    return jsonify({"ok": True})


@app.delete("/api/people/<int:pid>")
def people_delete(pid):
    if not db.person_exists(pid):
        abort(404)
    if len(db.list_people()) <= 1:
        return jsonify({"error": "You need at least one profile"}), 400
    db.delete_person(pid)
    return jsonify({"ok": True})


def _merge(base, data):
    out = dict(base)
    for k, v in (data or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            out[k] = _merge(base[k], v)
        else:
            out[k] = v
    return out


def _profile(fy):
    return _merge(DEFAULT_PROFILE, db.get_profile(fy))


def _fx():
    s = db.get_settings()
    fb = importers.parse_num(s.get("fx_fallback_rate"))
    return FxTable(db.fx_rates(), fb), s


def _analysis():
    fx, settings = _fx()
    return rsu.analyse(db.list_records("vests"), db.list_records("sales"), db.list_records("dividends"), fx, settings), fx


def _today():
    t = request.args.get("today")
    return date.fromisoformat(t) if t else date.today()


@app.after_request
def no_cache(resp):
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/")
def index():
    return send_from_directory(STATIC, "index.html")


@app.get("/report")
def report_page():
    return send_from_directory(STATIC, "index.html")


CHROME_PATHS = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
]


@app.get("/api/export.pdf")
def export_pdf():
    """One PDF with every section, printed by a local headless browser (nothing leaves this Mac)."""
    import shutil
    import subprocess
    import tempfile
    fy = request.args.get("fy") or DEFAULT_FY
    if fy not in RULES:
        abort(400)
    chrome = next((p for p in CHROME_PATHS if os.path.exists(p)), None) or shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        return jsonify({"error": "no_browser"}), 501
    pid = db.current_profile()
    port = request.host.split(":")[-1] if ":" in request.host else "80"
    url = f"http://127.0.0.1:{port}/report?fy={fy}&profile={pid}&print=1"
    with tempfile.TemporaryDirectory(prefix="taxpdf_") as tmp:
        out = os.path.join(tmp, "report.pdf")
        cmd = [chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
               "--disable-extensions", "--disable-background-networking", "--disable-sync", "--metrics-recording-only",
               f"--user-data-dir={os.path.join(tmp, 'profile')}", "--no-pdf-header-footer",
               "--virtual-time-budget=20000", "--run-all-compositor-stages-before-draw",
               f"--print-to-pdf={out}", url]
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90, check=False)
        except subprocess.TimeoutExpired:
            return jsonify({"error": "timeout"}), 504
        if not os.path.exists(out) or os.path.getsize(out) < 1000:
            return jsonify({"error": "print_failed"}), 500
        with open(out, "rb") as fh:
            data = fh.read()
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", next((p["name"] for p in db.list_people() if p["id"] == pid), "tax"))
    return send_file(io.BytesIO(data), mimetype="application/pdf", as_attachment=True,
                     download_name=f"Tax_report_{name}_FY{fy}.pdf")


# ---------------------------------------------------------------- ITR export
def _itr_details():
    try:
        return json.loads(db.get_settings().get("itr_details") or "{}")
    except ValueError:
        return {}


def _with_fa(b):
    analysis, fx = b["analysis"], b["fx"]
    year = b["rules"]["start_year"]
    return {**b, "settings": db.get_settings(), "taxes_paid": taxes_paid(b["profile"]),
            "fa": rsu.schedule_fa(analysis, year, fx, db.fa_inputs(year)) if analysis["lots"] else None}


def _itr(fy):
    return itr.build(_with_fa(_build(fy)), _itr_details(), _today())


def _itr_choice(b):
    """Which ITR to file, why, and by when (for the Dashboard)."""
    try:
        form, why, info = itr.choose_form(b, _itr_details())
    except Exception as e:  # noqa – never break the dashboard over this
        return {"form": None, "reason": f"Could not work out the ITR form: {e}"}
    due = itr.due_date(form, b["rules"]["start_year"])
    return {"form": form, "reason": why, "due_date": due, "auto": info["auto"], "allowed": info["allowed"],
            "blockers": info["blockers"], "needs_itr3": info["needs_itr3"],
            "business": {k: info["own_business"].get(k) for k in ("kind", "label", "income", "receipts", "presumptive")}}


@app.get("/api/business_codes")
def business_codes():
    from .tax_engine import BIZ_KINDS
    return jsonify({"codes": itr.business_codes(), "kinds": BIZ_KINDS, "tds_sections": itr.TDS_SECTIONS})


@app.get("/api/itr/details")
def itr_details_get():
    return jsonify({"details": _itr_details(), "fields": itr.DETAIL_FIELDS, "states": sorted(itr.STATE_CODES),
                    "pan": db.get_settings().get("pan") or "", "dob": db.get_settings().get("dob") or ""})


@app.put("/api/itr/details")
def itr_details_put():
    body = request.get_json(force=True) or {}
    keys = {k for k, *_ in itr.DETAIL_FIELDS} | set(itr.LEGACY_NAME_KEYS)
    new = {k: str(v).strip()[:200] for k, v in (body.get("details") or {}).items() if k in keys}
    checks = {"aadhaar": (r"\d{12}", "Aadhaar must be 12 digits"), "mobile": (r"[6-9]\d{9}", "Mobile must be a 10-digit Indian number"),
              "email": (r"[^@\s]+@[^@\s]+\.[^@\s]+", "Email doesn't look right"),
              "original_ack": (r"\d{15}", "Acknowledgement number must be 15 digits"),
              "employer_tan": (r"[A-Za-z]{4}\d{5}[A-Za-z]", "Employer TAN should look like MUMU07023C")}
    for k in [x for x in new if x.endswith("_pin") or x == "pin"]:
        checks[k] = (r"[1-9]\d{5}", "PIN codes are 6 digits")
    for k in [x for x in new if x.endswith("_ifsc")]:
        new[k] = new[k].upper()
        checks[k] = (r"[A-Z]{4}0[A-Z0-9]{6}", "IFSC should look like SBIN0001234")
    for k in [x for x in new if x.endswith("_date")]:
        checks[k] = (r"\d{4}-\d{2}-\d{2}", "Dates should be YYYY-MM-DD")
    for k, (pat, msg) in checks.items():
        if k == "aadhaar" and new.get(k):
            new[k] = re.sub(r"\s", "", new[k])
        if new.get(k) and not re.fullmatch(pat, new[k]):
            return jsonify({"error": msg}), 400
    pan, dob = (body.get("pan") or "").strip().upper(), (body.get("dob") or "").strip()
    if pan and not re.fullmatch(r"[A-Z]{5}\d{4}[A-Z]", pan):
        return jsonify({"error": "PAN should look like ABCDE1234F"}), 400
    if dob and not re.fullmatch(r"\d{8}", dob):
        return jsonify({"error": "Date of birth not understood"}), 400
    d = {**_itr_details(), **new}                     # merge: a partial save keeps the other fields
    if new.get("name_as_pan"):
        for k in itr.LEGACY_NAME_KEYS:
            d.pop(k, None)
    upd = {"itr_details": json.dumps(d)}
    if "pan" in body:
        upd["pan"] = pan
    if "dob" in body:
        upd["dob"] = dob
    db.save_settings(upd)
    return jsonify({"ok": True})


@app.get("/api/itr/<fy>")
def itr_preview(fy):
    if fy not in RULES:
        abort(404)
    r = _itr(fy)
    return jsonify({k: v for k, v in r.items() if k not in ("json", "csv")} | {"csv_files": sorted(r["csv"])})


@app.get("/api/itr/<fy>/json")
def itr_json(fy):
    if fy not in RULES:
        abort(404)
    r = _itr(fy)
    data = json.dumps(r["json"], indent=2, ensure_ascii=False).encode("utf-8")
    return send_file(io.BytesIO(data), mimetype="application/json", as_attachment=True,
                     download_name=f"{r['form']}_FY{fy}_draft.json")


@app.get("/api/itr/<fy>/csv.zip")
def itr_csv(fy):
    if fy not in RULES:
        abort(404)
    r = _itr(fy)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in r["csv"].items():
            z.writestr(name, text.encode("utf-8"))
        z.writestr("README.txt", ITR_README.format(form=r["form"], fy=fy))
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True, download_name=f"ITR_import_files_FY{fy}.zip")


ITR_README = """Import files for your {form} (FY {fy}), in the official CBDT CSV templates.

CSV_112A.csv  -> Schedule 112A (sale of listed shares / equity funds, long-term). In the portal or the official
                 utility, open Schedule 112A and choose "Upload CSV".
CSV_IT.csv    -> Schedule IT (advance / self-assessment tax challans).
CSV_TDS1.csv  -> Schedule TDS1 (TDS on salary).
CSV_TDS2.csv  -> Schedule TDS2 (TDS other than salary, from your AIS).

Check every figure against Form 16, AIS and 26AS before filing. Generated on your own computer; nothing was uploaded.
"""


@app.get("/api/meta")
def meta():
    today = date.today()
    cur = fy_for_date(today.isoformat())
    return jsonify({
        "fys": [{"fy": k, "label": v["label"], "verified": v["verified"]} for k, v in RULES.items()],
        "current_fy": cur if cur in RULES else DEFAULT_FY, "today": today.isoformat(),
        "doc_categories": DOC_CATEGORIES, "dated_types": DATED_TYPE_LABELS,
        "import_fields": {t: [{"key": f, "label": importers.FIELD_LABELS.get(f, f)} for f in fs]
                          for t, fs in importers.FIELDS.items()},
        "hra_cities": {k: v["hra_50pct_cities"] for k, v in RULES.items()},
        "states": sorted(itr.STATE_CODES),
    })


# ---------------------------------------------------------------- profile & settings
@app.get("/api/profile/<fy>")
def get_profile(fy):
    get_rules(fy)
    return jsonify(_profile(fy))


@app.put("/api/profile/<fy>")
def put_profile(fy):
    get_rules(fy)
    db.save_profile(fy, _merge(DEFAULT_PROFILE, request.get_json(force=True)))
    return jsonify({"ok": True})


@app.get("/api/settings")
def get_settings():
    return jsonify(db.get_settings())


@app.put("/api/settings")
def put_settings():
    db.save_settings(request.get_json(force=True))
    return jsonify(db.get_settings())


# ---------------------------------------------------------------- generic records
@app.get("/api/records/<table>")
def list_records(table):
    if table not in db.TABLE_COLUMNS:
        abort(404)
    return jsonify(db.list_records(table, request.args.get("fy")))


@app.post("/api/records/<table>")
def add_record(table):
    if table not in db.TABLE_COLUMNS:
        abort(404)
    data = request.get_json(force=True)
    if not data.get(db.DATE_COL[table]):
        return jsonify({"error": "Date is required"}), 400
    rid = db.insert_record(table, {**data, "source": data.get("source") or "manual"})
    return jsonify({"id": rid})


@app.put("/api/records/<table>/<int:rid>")
def edit_record(table, rid):
    if table not in db.TABLE_COLUMNS:
        abort(404)
    db.update_record(table, rid, request.get_json(force=True))
    return jsonify({"ok": True})


@app.delete("/api/records/<table>/<int:rid>")
def del_record(table, rid):
    if table not in db.TABLE_COLUMNS:
        abort(404)
    db.delete_record(table, rid)
    return jsonify({"ok": True})


# ---------------------------------------------------------------- computation
def _build(fy):
    rules = get_rules(fy)
    manual = _profile(fy)
    analysis, fx = _analysis()
    rsu_fy = rsu.fy_summary(analysis, rules["start"], rules["end"])
    payslips = db.list_payslips(fy)
    pipeline.restore_certificates(_saved_passwords())
    tax_docs = db.list_tax_docs(fy)
    form16 = [d for d in tax_docs if d["kind"] == "form16"]
    derived = salary.derive(payslips, form16, rules, rsu_fy, _form16_fixes())
    profile = salary.apply(manual, derived, tax_docs)
    freelance = _apply_form16a(profile, [d for d in tax_docs if d["kind"] == "form16a"])
    trades = [brokers.classify_trade(t) for t in db.list_records("trades") if rules["start"] <= t["sell_date"] <= rules["end"]]
    for t in trades:
        if t["type"].startswith("business"):
            k = "speculative" if t["type"] == "business_spec" else "non_speculative"
            profile.setdefault("business", {})[k] = profile.get("business", {}).get(k, 0) + t["gain"]
        else:
            profile.setdefault("dated", []).append({"type": t["type"], "amount": t["gain"], "date": t["sell_date"],
                                                    "label": t["name"], "source": "broker"})
    inr_income = [r for r in db.list_records("inr_income") if rules["start"] <= r["date"] <= rules["end"]]
    for r in inr_income:
        profile.setdefault("dated", []).append({"type": "dividend", "amount": r["amount"], "date": r["date"],
                                                "label": f"{r['name']} (Indian dividend)", "source": "broker_div"})
    reconcile.own_tax_credits(profile, manual, inr_income)       # AIS / TIS are compared below, never copied in
    res = {r: compute(profile, rsu_fy, rules, r) for r in ("new", "old")}
    better = "new" if res["new"]["net_tax"] <= res["old"]["net_tax"] else "old"
    chosen = manual.get("regime") if manual.get("regime") in ("new", "old") else better
    payments = db.list_records("payments", fy)
    fd = manual.get("filing_date")
    today = _today()
    adv = plan(profile, rsu_fy, rules, chosen, payments, today, date.fromisoformat(fd) if fd else None)
    holdings = rsu.holdings_on(analysis, today.isoformat())
    rates = db.fx_rates()
    fx_latest = rates[max(rates)] if rates else None
    tips = advisor.suggest(profile, rsu_fy, analysis, holdings, rules, res, chosen, adv, fx_latest, today)
    monthly_tax = _monthly_tax(profile, rsu_fy, rules, chosen, derived)
    recon_all = reconcile.reconcile_all(tax_docs, derived, profile, manual, inr_income,
                                        [t for t in trades if not t["type"].startswith("business")], payments)
    recon = recon_all[0] if recon_all else None
    hra = advisor.hra_plan(profile, rsu_fy, rules, res, manual)
    return locals()


def _form16_fixes():
    try:
        return json.loads(db.get_settings().get("form16_fixes") or "{}")
    except ValueError:
        return {}


@app.put("/api/form16/fix")
def form16_fix():
    """Corrections to what was read from a Form 16 (per employer + period). Empty values remove a correction."""
    body = request.get_json(force=True) or {}
    key = str(body.get("key") or "")[:200]
    if not key:
        return jsonify({"error": "missing key"}), 400
    fixes = _form16_fixes()
    vals = {}
    for k, v in (body.get("values") or {}).items():
        if k not in salary.FIXABLE or v in (None, ""):
            continue
        if k in ("employer", "tan"):
            vals[k] = str(v).strip()[:120].upper() if k == "tan" else str(v).strip()[:120]
            if k == "tan" and not re.fullmatch(r"[A-Z]{4}\d{5}[A-Z]", vals[k]):
                return jsonify({"error": "TAN should look like MUMU07023C"}), 400
        else:
            n = importers.parse_num(str(v))
            if n is None or n < 0:
                return jsonify({"error": f"'{v}' is not an amount"}), 400
            vals[k] = n
    if vals:
        fixes[key] = vals
    else:
        fixes.pop(key, None)
    db.save_settings({"form16_fixes": json.dumps(fixes)})
    return jsonify({"ok": True, "fixes": fixes.get(key) or {}})


def _saved_passwords():
    return [p.strip() for p in (db.get_settings().get("pdf_passwords") or "").split(",") if p.strip()]


def _apply_form16a(profile, docs):
    """Form 16A (TDS certificates from freelance clients, contractors, banks…): one Schedule TDS2 row per certificate,
    and fees under 194J / 194C / 194H… become business receipts. Your own typed figures always win."""
    from .tax_engine import BIZ_KINDS
    out = {"certs": [], "receipts": 0.0, "tds": 0.0, "notes": [], "warnings": []}
    if not docs:
        return out
    manual_rows = [r for r in (profile.get("tds_entries") or []) if num(r.get("tds"))]
    auto, clients = [], []
    for d in docs:
        row = {"name": (d.get("employer") or "")[:125], "tan": (d.get("tan") or "").upper(), "section": d.get("section_code") or "94J-B",
               "amount": num(d.get("amount_paid")), "tds": num(d.get("tds_total")), "source": "Form 16A", "doc_id": d.get("doc_id")}
        typed = any((r.get("tan") or "").upper() == row["tan"] and row["tan"] and abs(num(r.get("tds")) - row["tds"]) < 1 for r in manual_rows)
        business = row["section"] in itr.BUSINESS_TDS
        out["certs"].append({**row, "section_label": d.get("section"), "period_from": d.get("period_from"), "period_to": d.get("period_to"),
                             "already_typed": typed, "business": business})
        if not typed:
            auto.append(row)
            out["tds"] += row["tds"]
        if business:
            out["receipts"] += row["amount"]
            clients.append(row["name"] or row["tan"] or "a client")
        elif row["amount"]:
            out["notes"].append(f"Form 16A from {row['name'] or row['tan']} (section {d.get('section')}): ₹{row['amount']:,.0f} paid. "
                                "Its TDS is credited; add the income itself under Incomes → Other income if it isn't there yet.")
    profile["tds_entries"] = list(profile.get("tds_entries") or []) + auto
    rec = out["receipts"]
    if rec:
        biz = profile.setdefault("biz", {})
        who = ", ".join(dict.fromkeys(clients))
        if biz.get("kind") in BIZ_KINDS:
            if not num(biz.get("receipts")):
                biz["receipts"] = rec
                out["notes"].append(f"Freelance / professional receipts of ₹{rec:,.0f} are taken from your Form 16A ({who}). "
                                    "If other clients paid you without TDS, enter the full total in Incomes → Business / freelancing.")
            elif num(biz["receipts"]) + 1 < rec:
                out["warnings"].append(f"Your business receipts (₹{num(biz['receipts']):,.0f}) are less than the ₹{rec:,.0f} that your "
                                       f"Form 16A ({who}) shows was paid to you. Correct them in Incomes → Business / freelancing.")
        else:
            biz.update(kind="actual", receipts=rec, expenses=0, auto_from_16a=True)
            out["warnings"].append(f"Your Form 16A ({who}) shows ₹{rec:,.0f} of freelance / professional fees. Until you say how to declare "
                                   "it, the full amount is taxed as business income (no expenses), which needs ITR-3. Choose Sec 44ADA "
                                   "(only 50% is taxed) or enter your expenses in Incomes → 🧑‍💻 Business / freelancing.")
    return out


def _monthly_tax(profile, rsu_fy, rules, regime, derived):
    """Tax attributable to salary, spread over the months in proportion to each month's taxable pay."""
    if not derived or derived.get("source") not in ("payslips", "mixed"):
        return None
    p = copy.deepcopy(profile)
    p["dated"] = []
    p["business"] = {}
    p["house"] = {k: 0 for k in (p.get("house") or {})}
    p["other"] = {k: 0 for k in (p.get("other") or {})}
    r = compute(p, {"perquisite_inr": (rsu_fy or {}).get("perquisite_inr", 0), "dated_entries": []}, rules, regime)
    pay = r["lines"][0]["amount"] + r["rsu_perquisite"]          # gross salary + RSU perquisite
    rate = r["total_tax"] / pay if pay else 0.0
    rows, cum_tax, cum_tds = [], 0.0, 0.0
    for m in derived["months"]:
        if m.get("missing"):
            continue
        taxable = (m["gross"] or 0) + (m["rsu"] or 0)
        tax = taxable * rate
        cum_tax += tax
        cum_tds += m["tds"] or 0
        rows.append({"month": m["month"], "taxable_pay": taxable, "tax": tax, "tds": m["tds"], "diff": (m["tds"] or 0) - tax,
                     "cum_tax": cum_tax, "cum_tds": cum_tds})
    return {"regime": regime, "pay": pay, "tax": r["total_tax"], "rate": rate, "rows": rows,
            "lines": [l for l in r["lines"] if l["section"] in ("Salary", "Deductions", "Total", "Tax")
                      and "foreign" not in l["label"].lower() and "Net tax" not in l["label"]]}


@app.get("/api/compute/<fy>")
def compute_fy(fy):
    b = _with_fa(_build(fy))
    rules, analysis, rsu_fy, profile, derived = b["rules"], b["analysis"], b["rsu_fy"], b["profile"], b["derived"]
    warnings = []
    if not rules["verified"]:
        warnings.append(f"Rules for FY {fy} are provisional (carried forward). Re-check after the Budget.")
    if derived:
        warnings += derived["warnings"]
        if derived.get("assumptions") is not None:
            derived["assumptions"] = derived["assumptions"] + b["freelance"]["notes"]
    warnings += b["freelance"]["warnings"]
    for w in analysis["warnings"]:
        ds = re.findall(r"\d{4}-\d{2}-\d{2}", w)
        if not ds or any(rules["start"] <= x <= rules["end"] for x in ds):
            warnings.append(w)
    if analysis["lots"] or analysis["dividends"]:
        warnings.append("You hold foreign shares, so report them in Schedule FA (calendar year) in your ITR. "
                        "See RSU / Stocks → Schedule FA.")
    strip = lambda p: {k: v for k, v in p.items() if k != "pieces"}
    s = db.get_settings()
    return jsonify({
        "fy": fy, "rules_label": rules["label"], "act": rules["act"], "sections": rules["sections"],
        "regime_chosen": b["chosen"], "regime_better": b["better"],
        "saving_with_better": abs(b["res"]["new"]["net_tax"] - b["res"]["old"]["net_tax"]),
        "results": b["res"], "advance_tax": b["adv"], "taxes_paid": taxes_paid(profile),
        "rsu": {**{k: v for k, v in rsu_fy.items() if k not in ("perq_lots", "pieces", "dated_entries")},
                "perq_lots": [strip(l) for l in rsu_fy["perq_lots"]], "pieces": rsu_fy["pieces"]},
        "salary": derived, "monthly_tax": b["monthly_tax"], "trades": b["trades"], "inr_income": b["inr_income"],
        "reconcile": b["recon"], "reconcile_all": b["recon_all"], "itr_choice": _itr_choice(b),
        "freelance": b["freelance"], "employers": (derived or {}).get("employers") or [],
        "tax_docs_kinds": sorted({d["kind"] for d in b["tax_docs"]}), "hra_plan": b["hra"],
        "payslips": [{k: p.get(k) for k in ("id", "doc_id", "month", "components", "gross", "gross_excl_rsu", "net",
                                            "total_deductions", "confidence", "employer_regime", "ytd", "strategy")}
                     for p in b["payslips"]],
        "effective_profile": {k: profile[k] for k in ("salary", "taxes", "deductions", "other")},
        "payments": b["payments"], "tax_docs": b["tax_docs"], "suggestions": b["tips"],
        "fx": {"last_sync": s.get("fx_last_sync"), "count": len(b["rates"]),
               "latest_date": max(b["rates"]) if b["rates"] else None, "latest_rate": b["fx_latest"]},
        "has_data": bool(b["payslips"] or analysis["lots"] or b["payments"] or b["tax_docs"] or b["trades"] or b["inr_income"]
                         or (b["manual"]["salary"].get("gross") or 0)),
        "warnings": warnings,
    })


# ---------------------------------------------------------------- uploads
@app.post("/api/upload")
def upload():
    fy = request.form.get("fy") or DEFAULT_FY
    pw = request.form.get("password") or ""
    saved = [p.strip() for p in (db.get_settings().get("pdf_passwords") or "").split(",") if p.strip()]
    passwords = ([pw] if pw else []) + saved
    results = []
    for f in request.files.getlist("files"):
        if not f or not f.filename:
            continue
        ext = os.path.splitext(f.filename)[1].lower()
        tmp = os.path.join(db.TMP_DIR, uuid.uuid4().hex + ext)
        f.save(tmp)
        try:
            r = pipeline.process(tmp, f.filename, passwords, fy, request.form.get("doc_type") or None)
        finally:
            os.remove(tmp)
        if pw and r["status"] not in ("password", "error") and pw not in saved:
            db.save_settings({"pdf_passwords": ",".join(saved + [pw])})
            saved.append(pw)
        results.append(r)
    fx = pipeline.sync_fx() if db.get_settings().get("fx_auto_sync", "1") == "1" else None
    return jsonify({"results": results, "fx": fx})


@app.post("/api/fx/sync")
def fx_sync():
    return jsonify(pipeline.sync_fx(force=True))


@app.get("/api/payslips/<fy>")
def payslips_get(fy):
    return jsonify(db.list_payslips(fy))


@app.get("/api/rsu")
def rsu_all():
    analysis, _ = _analysis()
    holdings = rsu.holdings_on(analysis, date.today().isoformat())
    for l in analysis["lots"]:
        l.pop("pieces", None)
    return jsonify({**analysis, "holdings_today": holdings})


@app.get("/api/fa/<int:year>")
def fa_get(year):
    analysis, fx = _analysis()
    inputs = db.fa_inputs(year)
    res = rsu.schedule_fa(analysis, year, fx, inputs)
    symbols = sorted({l["symbol"] for l in analysis["lots"]} | {d["symbol"] for d in analysis["dividends"]})
    return jsonify({**res, "inputs": inputs, "symbols": symbols})


@app.put("/api/fa/<int:year>")
def fa_put(year):
    for sym, d in (request.get_json(force=True) or {}).items():
        if sym:
            db.save_fa_input(year, sym, d)
    return jsonify({"ok": True})


# ---------------------------------------------------------------- FX rates
@app.get("/api/fx")
def fx_list():
    rates = db.fx_rates()
    return jsonify([{"date": d, "rate": rates[d]} for d in sorted(rates, reverse=True)])


@app.post("/api/fx")
def fx_add():
    data = request.get_json(force=True)
    items = data if isinstance(data, list) else [data]
    pairs = []
    for it in items:
        d = importers.parse_date(it.get("date"), "IN")
        r = importers.parse_num(it.get("rate"))
        if d and r:
            pairs.append((d, r))
    db.upsert_fx(pairs)
    return jsonify({"added": len(pairs)})


@app.delete("/api/fx/<d>")
def fx_del(d):
    with db.common() as c:
        c.execute("DELETE FROM fx_rates WHERE date=?", (d,))
    return jsonify({"ok": True})


@app.post("/api/fx/import")
def fx_import():
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "No file"}), 400
    ext = os.path.splitext(f.filename or "")[1].lower() or ".csv"
    path = os.path.join(db.TMP_DIR, f"fx_{uuid.uuid4().hex}{ext}")
    f.save(path)
    try:
        sheets = importers.read_tables(path, ext)
    finally:
        os.remove(path)
    rows_ = sheets[0]["rows"] if sheets else []
    if not rows_:
        return jsonify({"error": "Empty file"}), 400
    hdr = [importers.norm(h) for h in rows_[0]]
    di = next((i for i, h in enumerate(hdr) if "date" in h), 0)
    ri = next((i for i, h in enumerate(hdr) if h in ("tt buy", "tt buying", "tt buying rate")), None)
    if ri is None:
        ri = next((i for i, h in enumerate(hdr) if "tt buy" in h or "rate" in h or "usd" in h), 1)
    pairs = {}
    for r in rows_[1:]:
        if len(r) <= max(di, ri):
            continue
        d = importers.parse_date(r[di], "IN")
        v = importers.parse_num(r[ri])
        if d and v and v > 1:
            pairs[d] = v
    db.upsert_fx(list(pairs.items()))
    return jsonify({"added": len(pairs), "date_col": rows_[0][di], "rate_col": rows_[0][ri]})


# ---------------------------------------------------------------- statement import
def _table_preview(token, sheet=None, header_idx=None, rtype=None, mapping=None, date_fmt="US", symbol=""):
    info = _IMPORTS[token]
    sheets = importers.read_tables(info["path"], info["ext"])
    if not sheets:
        raise ValueError("No data found in file")
    if sheet is None:
        def score(s):
            h = s["rows"][importers.find_header(s["rows"])]
            return len(importers.guess_mapping(h, importers.guess_type(h)))
        chosen = max(sheets, key=score)
    else:
        chosen = next((s for s in sheets if s["name"] == sheet), sheets[0])
    rws = chosen["rows"]
    hi = importers.find_header(rws) if header_idx in (None, "") else int(header_idx)
    headers = rws[hi] if hi < len(rws) else []
    rtype = rtype or importers.guess_type(headers)
    if mapping is None:
        mapping = importers.guess_mapping(headers, rtype)
    norm = importers.normalize(rws, hi, rtype, mapping, date_fmt, symbol)
    return {"token": token, "kind": "table", "filename": info["filename"], "sheets": [s["name"] for s in sheets],
            "sheet": chosen["name"], "header_idx": hi, "headers": headers,
            "sample": rws[max(0, hi - 3): hi + 12], "sample_offset": max(0, hi - 3), "type": rtype,
            "mapping": mapping, "required": importers.REQUIRED[rtype], "records": norm}


@app.post("/api/import/preview")
def import_preview():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "No file"}), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in (".csv", ".txt", ".xlsx", ".xlsm", ".pdf"):
        return jsonify({"error": "Supported: CSV, XLSX, PDF (save old .xls files as .xlsx)"}), 400
    token = uuid.uuid4().hex
    path = os.path.join(db.TMP_DIR, token + ext)
    f.save(path)
    _IMPORTS[token] = {"path": path, "filename": f.filename, "ext": ext}
    date_fmt = request.form.get("date_fmt", "US")
    symbol = request.form.get("symbol", "") or db.get_settings().get("default_symbol", "")
    try:
        if ext == ".pdf":
            res = importers.parse_pdf(path, date_fmt, symbol)
            return jsonify({"token": token, "kind": "pdf", "filename": f.filename, "records": res,
                            "text_excerpt": res.pop("text_excerpt", "")})
        return jsonify(_table_preview(token, date_fmt=date_fmt, symbol=symbol))
    except Exception as e:  # noqa
        return jsonify({"error": f"Could not read file: {e}"}), 400


@app.post("/api/import/normalize")
def import_normalize():
    d = request.get_json(force=True)
    if d.get("token") not in _IMPORTS:
        return jsonify({"error": "Upload expired – upload the file again"}), 400
    try:
        return jsonify(_table_preview(d["token"], d.get("sheet"), d.get("header_idx"), d.get("type"),
                                      d.get("mapping"), d.get("date_fmt", "US"), d.get("symbol", "")))
    except Exception as e:  # noqa
        return jsonify({"error": str(e)}), 400


def _dup_key(table, r):
    f = lambda x: round(float(x or 0), 4)
    sym = (r.get("symbol") or "").upper()
    if table == "vests":
        return (r.get("vest_date"), f(r.get("shares")), sym, (r.get("kind") or "RSU").upper())
    if table == "sales":
        return (r.get("sale_date"), f(r.get("shares")), f(r.get("price_usd")), sym)
    return (r.get("pay_date"), f(r.get("gross_usd")), f(r.get("tax_withheld_usd")), sym)


@app.post("/api/import/commit")
def import_commit():
    d = request.get_json(force=True)
    recs = d.get("records") or {}
    info = _IMPORTS.get(d.get("token") or "", {})
    source = f"import:{info.get('filename', 'file')}"
    counts = {}
    for table in ("vests", "sales", "dividends"):
        existing = {_dup_key(table, r) for r in db.list_records(table)}
        added = dup = 0
        for r in recs.get(table) or []:
            k = _dup_key(table, r)
            if k in existing:
                dup += 1
                continue
            r = {kk: vv for kk, vv in r.items() if not kk.startswith("_")}
            if r.get("symbol"):
                r["symbol"] = r["symbol"].upper()
            db.insert_record(table, {**r, "source": source})
            existing.add(k)
            added += 1
        counts[table] = {"added": added, "duplicates_skipped": dup}
    if d.get("save_document") and info and os.path.exists(info["path"]):
        _store_document(d.get("fy") or DEFAULT_FY, "RSU / ESPP statements", info["filename"], info["path"],
                        "Imported statement")
    if info and os.path.exists(info["path"]):
        os.remove(info["path"])
    _IMPORTS.pop(d.get("token"), None)
    return jsonify(counts)


# ---------------------------------------------------------------- documents
def _store_document(fy, category, original, src_path=None, notes=None, fileobj=None):
    folder = os.path.join(db.docs_dir(), secure_filename(fy) or "misc")
    os.makedirs(folder, exist_ok=True)
    stored = f"{uuid.uuid4().hex[:8]}_{secure_filename(original) or 'file'}"
    dest = os.path.join(folder, stored)
    if fileobj is not None:
        fileobj.save(dest)
    else:
        with open(src_path, "rb") as s, open(dest, "wb") as t:
            t.write(s.read())
    ext = os.path.splitext(original)[1].lower()
    mime = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".csv": "text/csv", ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}.get(
        ext, "application/octet-stream")
    return db.execute("INSERT INTO documents(fy,category,original_name,stored_name,size,mime,notes,uploaded_at) "
                      "VALUES(?,?,?,?,?,?,?,?)",
                      (fy, category, original, os.path.join(secure_filename(fy) or "misc", stored),
                       os.path.getsize(dest), mime, notes, datetime.now().isoformat(timespec="seconds")))


@app.get("/api/documents")
def docs_list():
    fy = request.args.get("fy")
    if fy:
        return jsonify(db.rows("SELECT * FROM documents WHERE fy=? ORDER BY category, uploaded_at DESC", (fy,)))
    return jsonify(db.rows("SELECT * FROM documents ORDER BY fy DESC, category, uploaded_at DESC"))


@app.post("/api/documents")
def docs_upload():
    fy = request.form.get("fy") or DEFAULT_FY
    category = request.form.get("category") or "Other"
    notes = request.form.get("notes") or None
    ids = []
    for f in request.files.getlist("files"):
        if f and f.filename:
            ids.append(_store_document(fy, category, f.filename, notes=notes, fileobj=f))
    return jsonify({"ids": ids})


def _doc(did):
    r = db.rows("SELECT * FROM documents WHERE id=?", (did,))
    if not r:
        abort(404)
    return r[0]


@app.get("/api/documents/<int:did>/file")
def docs_file(did):
    d = _doc(did)
    path = os.path.realpath(os.path.join(db.docs_dir(), d["stored_name"]))
    if not path.startswith(os.path.realpath(db.docs_dir())) or not os.path.exists(path):
        abort(404)
    return send_file(path, mimetype=d["mime"], as_attachment=request.args.get("download") == "1",
                     download_name=d["original_name"])


@app.put("/api/documents/<int:did>")
def docs_update(did):
    _doc(did)
    data = request.get_json(force=True)
    db.execute("UPDATE documents SET notes=COALESCE(?,notes), category=COALESCE(?,category) WHERE id=?",
               (data.get("notes"), data.get("category"), did))
    return jsonify({"ok": True})


@app.delete("/api/documents/<int:did>")
def docs_delete(did):
    d = _doc(did)
    path = os.path.realpath(os.path.join(db.docs_dir(), d["stored_name"]))
    if path.startswith(os.path.realpath(db.docs_dir())) and os.path.exists(path):
        os.remove(path)
    db.delete_document_cascade(did)
    return jsonify({"ok": True})


# ---------------------------------------------------------------- backup
@app.get("/api/backup")
def backup():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for root, _, files in os.walk(db.DATA_DIR):
            if os.path.abspath(root).startswith(os.path.abspath(db.TMP_DIR)):
                continue
            for fn in files:
                full = os.path.join(root, fn)
                z.write(full, os.path.relpath(full, db.DATA_DIR))
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"tax-backup-{date.today().isoformat()}.zip")


@app.errorhandler(KeyError)
def key_error(e):
    return jsonify({"error": str(e)}), 400


def main():
    db.init()
    for person in db.list_people():                  # re-read stored payslips if the parser improved
        db.set_current_profile(person["id"])
        try:
            pipeline.reparse_payslips()
        finally:
            db.reset_current_profile()
    if db.get_settings().get("fx_auto_sync", "1") == "1":
        pipeline.sync_fx_background()
    port = int(os.environ.get("TAXCALC_PORT", "8765"))
    print(f"\n  India Tax Calculator running locally at  http://127.0.0.1:{port}\n"
          f"  Data folder: {db.DATA_DIR}\n  (Press Ctrl+C to stop)\n")
    app.run(host="127.0.0.1", port=port, debug=False)


if __name__ == "__main__":
    main()
