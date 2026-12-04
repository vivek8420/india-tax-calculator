"""
Upload pipeline: one call per file -> detect type -> extract -> store document
and structured data in the right FY. Also keeps SBI TT rates in sync.
"""
import json
import os
import re
import shutil
import threading
import urllib.request
import uuid
from datetime import date, datetime, timedelta

from werkzeug.utils import secure_filename

from . import brokers, db, extractors, importers
from .rules import RULES, fy_for_date

SBI_USD_CSV = "https://raw.githubusercontent.com/sahilgupta/sbi-fx-ratekeeper/main/csv_files/SBI_REFERENCE_RATES_USD.csv"

CATEGORY = {
    "payslip": "Salary slips", "challan": "Tax challans (advance / self-assessment)", "form16": "Form 16", "form16a": "Form 16",
    "ais": "Form 26AS / AIS / TIS", "tis": "Form 26AS / AIS / TIS", "26as": "Form 26AS / AIS / TIS",
    "rsu": "RSU / ESPP statements", "ibkr": "RSU / ESPP statements", "pnl": "Broker / capital gains statements",
    "inr_dividend": "Broker / capital gains statements",
    "other": "Other",
}
TYPE_LABEL = {"payslip": "Payslip", "challan": "Tax payment challan", "form16": "Form 16",
              "form16a": "Form 16A (TDS on freelance / other payments)", "ais": "AIS", "tis": "TIS",
              "26as": "Form 26AS", "rsu": "Stock / RSU statement", "ibkr": "Interactive Brokers statement",
              "pnl": "Broker P&L statement", "inr_dividend": "Dividend report (Indian shares)", "other": "Other document"}


# ------------------------------------------------------------------ FX sync (public data only, nothing sent)
_fx_lock = threading.Lock()


def sync_fx(force=False, timeout=25):
    """Download SBI TT buying rates (public CSV). Returns dict with status."""
    with _fx_lock:
        s = db.get_settings()
        last = s.get("fx_last_sync") or ""
        if not force and last and datetime.fromisoformat(last) > datetime.now() - timedelta(hours=12):
            return {"status": "fresh", "last_sync": last}
        try:
            req = urllib.request.Request(SBI_USD_CSV, headers={"User-Agent": "local-tax-calculator"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                text = r.read().decode("utf-8", "replace")
        except Exception as e:  # offline etc.
            return {"status": "error", "error": str(e), "last_sync": last}
        pairs = {}
        lines = text.splitlines()
        hdr = [h.strip().upper() for h in lines[0].split(",")]
        di, ri = hdr.index("DATE"), hdr.index("TT BUY")
        for ln in lines[1:]:
            c = ln.split(",")
            if len(c) <= ri:
                continue
            try:
                v = float(c[ri])
            except ValueError:
                continue
            if v > 1:
                pairs[c[di][:10]] = v
        db.upsert_fx(list(pairs.items()))
        now = datetime.now().isoformat(timespec="seconds")
        db.save_settings({"fx_last_sync": now})
        return {"status": "ok", "count": len(pairs), "last_sync": now, "latest": max(pairs) if pairs else None}


def sync_fx_background():
    threading.Thread(target=sync_fx, daemon=True).start()


# ------------------------------------------------------------------ helpers
def _store_doc(fy, doc_type, original, src_path, summary, status):
    folder = os.path.join(db.docs_dir(), secure_filename(fy) or "misc")
    os.makedirs(folder, exist_ok=True)
    stored = f"{uuid.uuid4().hex[:8]}_{secure_filename(original) or 'file'}"
    shutil.copyfile(src_path, os.path.join(folder, stored))
    ext = os.path.splitext(original)[1].lower()
    mime = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".csv": "text/csv", ".json": "application/json",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}.get(ext, "application/octet-stream")
    return db.execute(
        "INSERT INTO documents(fy,category,original_name,stored_name,size,mime,notes,uploaded_at,doc_type,summary,status) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (fy, CATEGORY.get(doc_type, "Other"), original, os.path.join(secure_filename(fy) or "misc", stored),
         os.path.getsize(src_path), mime, None, datetime.now().isoformat(timespec="seconds"), doc_type,
         json.dumps(summary), status))


def _known_fy(fy, default_fy):
    return fy if fy in RULES else default_fy


def _dup_key(table, r):
    f = lambda x: round(float(x or 0), 4)
    sym = (r.get("symbol") or "").upper()
    if table == "vests":
        return (r.get("vest_date"), f(r.get("shares")), sym, (r.get("kind") or "RSU").upper())
    if table == "sales":
        return (r.get("sale_date"), f(r.get("shares")), f(r.get("price_usd")), sym)
    return (r.get("pay_date"), f(r.get("gross_usd")), f(r.get("tax_withheld_usd")), sym)


def _commit_rsu(records, doc_id, source):
    counts = {}
    for table in ("vests", "sales", "dividends"):
        existing = {_dup_key(table, r) for r in db.list_records(table)}
        added = dup = 0
        for r in records.get(table) or []:
            k = _dup_key(table, r)
            if k in existing:
                dup += 1
                continue
            r = {kk: vv for kk, vv in r.items() if not kk.startswith("_")}
            if r.get("symbol"):
                r["symbol"] = r["symbol"].upper()
            db.insert_record(table, {**r, "source": source, "doc_id": doc_id})
            existing.add(k)
            added += 1
        counts[table] = {"added": added, "duplicates": dup}
    return counts


def _summarise_rsu(rec):
    all_dates = [r.get("vest_date") for r in rec["vests"]] + [r.get("sale_date") for r in rec["sales"]] + \
                [r.get("pay_date") for r in rec["dividends"]]
    return [d for d in all_dates if d]


# ------------------------------------------------------------------ re-read stored payslips after parser updates
PAYSLIP_PARSER_VERSION = "3"


def reparse_payslips(force=False):
    """Re-extract every stored payslip of the current profile with the latest parser."""
    if not force and db.get_settings().get("payslip_parser_version") == PAYSLIP_PARSER_VERSION:
        return 0
    pw = [p.strip() for p in (db.get_settings().get("pdf_passwords") or "").split(",") if p.strip()]
    n = 0
    for r in db.rows("SELECT p.id, d.stored_name FROM payslips p JOIN documents d ON d.id = p.doc_id"):
        path = os.path.join(db.docs_dir(), r["stored_name"])
        if not os.path.exists(path):
            continue
        try:
            text, layout = extractors.pdf_texts(path, pw)
        except Exception:
            continue
        ps = extractors.parse_payslip(layout or text)
        if not ps.get("basic") and not ps.get("gross"):
            ps2 = extractors.parse_payslip(text)
            if ps2.get("gross"):
                ps = ps2
        db.execute("UPDATE payslips SET data=?, confidence=? WHERE id=?", (json.dumps(ps), ps["confidence"], r["id"]))
        n += 1
    db.save_settings({"payslip_parser_version": PAYSLIP_PARSER_VERSION})
    return n


# ------------------------------------------------------------------ main entry
def password_candidates(passwords):
    """Saved passwords plus the income-tax portal pattern (PAN in lower case + date of birth DDMMYYYY) used for
    AIS / TIS / 26AS, built from the PAN and DOB found on your payslips. Stays on this Mac."""
    s = db.get_settings()
    out = list(passwords)
    pan, dob = (s.get("pan") or "").strip(), (s.get("dob") or "").strip()
    if pan and dob:
        out += [pan.lower() + dob, pan.upper() + dob, pan.lower()]
    elif pan:
        out += [pan.lower(), pan.upper()]
    return out


def _remember_identity(text):
    """PAN and date of birth from a payslip, kept locally to open AIS / TIS / 26AS PDFs automatically."""
    s = db.get_settings()
    upd = {}
    if not s.get("pan"):
        m = re.search(r"\b([A-Z]{5}\d{4}[A-Z])\b", text)
        if m:
            upd["pan"] = m.group(1)
    if not s.get("dob"):
        m = re.search(r"(?:date\s*of\s*birth|\bdob\b)\s*[:\-]?\s*(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})", text, re.I)
        if m:
            upd["dob"] = f"{int(m.group(1)):02d}{int(m.group(2)):02d}{m.group(3)}"
    if upd:
        db.save_settings(upd)


FORCED_TYPES = {"payslip", "challan", "form16", "form16a", "ais", "tis", "26as", "rsu", "ibkr", "pnl", "inr_dividend", "other"}
# Upload from a section: the kind of document is known, the exact type is detected within it
FAMILIES = {"salary": ("payslip", "form16", "form16a"), "stock": ("rsu", "ibkr"), "indian": ("pnl", "inr_dividend")}


CERT_KEYS = ("salary_17_1", "perq_17_2", "profits_17_3", "amount_paid", "tds_total")


def same_certificate(a, b):
    """True if two Form 16 / 16A uploads are the same document (same deductor, period, part and figures)."""
    if (a.get("tan") or "") != (b.get("tan") or "") or (a.get("part") or "") != (b.get("part") or ""):
        return False
    if (a.get("period_from"), a.get("period_to")) != (b.get("period_from"), b.get("period_to")):
        return False
    if a.get("cert_no") and b.get("cert_no") and a["cert_no"] != b["cert_no"]:
        return False
    if not any(a.get(k) for k in CERT_KEYS):
        return False
    return all(abs((a.get(k) or 0) - (b.get(k) or 0)) < 1 for k in CERT_KEYS)


def _in_family(family, detected, sample=""):
    allowed = FAMILIES[family]
    if detected in allowed:
        return detected
    if family == "indian":
        return "inr_dividend" if brokers.looks_like_dividends(sample) and not brokers.looks_like_pnl(sample) else "pnl"
    return allowed[0]


def process(path, filename, passwords, default_fy, forced_type=None, existing_doc=None):
    ext = os.path.splitext(filename)[1].lower()
    settings = db.get_settings()
    symbol = settings.get("default_symbol", "")
    result = {"filename": filename, "status": "ok", "type": "other", "fy": default_fy, "summary": {}, "messages": []}
    text = layout = ""
    sheets = []
    family = forced_type if forced_type in FAMILIES else None
    forced_type = forced_type if forced_type in FORCED_TYPES else None
    try:
        if ext == ".pdf":
            text, layout = extractors.pdf_texts(path, password_candidates(passwords))
            if len(text.strip()) < 30:
                result["messages"].append("This PDF looks like a scanned image (no readable text). It has been stored, "
                                          "but nothing could be extracted.")
            doc_type = forced_type or extractors.classify(text, filename)
            if family:
                doc_type = _in_family(family, doc_type, text)
        elif ext in (".csv", ".xlsx", ".xlsm", ".txt"):
            sheets = importers.read_tables(path, ext)
            sample = brokers.text_of_tables(sheets) + " " + filename
            if forced_type:
                doc_type = forced_type
            elif brokers.looks_like_ibkr(sample):
                doc_type = "ibkr"
            elif brokers.looks_like_dividends(sample) and not brokers.looks_like_pnl(sample):
                doc_type = "inr_dividend"
            elif (brokers.detect_broker(sample) or re.search(r"\bIN[EF][A-Z0-9]{9}\b", sample)) and brokers.looks_like_pnl(sample):
                doc_type = "pnl"
            else:
                doc_type = "rsu"
            if family:
                doc_type = _in_family(family, doc_type, sample)
        elif ext == ".json":
            with open(path, "rb") as fh:
                text = fh.read().decode("utf-8-sig", "replace")
            doc_type = forced_type or ("ais" if re.search(r"(TDS|SFT)-?\d{2,3}|information", text, re.I) else "other")
        else:
            doc_type = forced_type or "other"
    except extractors.NeedPassword:
        return {**result, "status": "password", "type": "unknown",
                "messages": ["Password protected. Enter the PDF password (often your PAN or date of birth)."]}
    except Exception as e:  # noqa
        return {**result, "status": "error", "messages": [f"Could not read file: {e}"]}
    result["type"] = doc_type
    result["type_label"] = TYPE_LABEL[doc_type]

    fy = default_fy
    summary, after = {}, None

    if doc_type == "payslip":
        ps = extractors.parse_payslip(layout or text)
        if not ps.get("basic") and not ps.get("gross"):
            ps2 = extractors.parse_payslip(text)
            if ps2.get("gross"):
                ps = ps2
        month = extractors.find_pay_month(text) or extractors.find_pay_month(layout)
        if not month:
            result["messages"].append("Could not find the pay month on this payslip. Stored, but not used.")
            result["status"] = "warning"
        else:
            fy = _known_fy(fy_for_date(month + "-15"), default_fy)
            existing = db.rows("SELECT id, data FROM payslips WHERE month=?", (month,))
            for e in existing:
                d = json.loads(e["data"])
                if abs(d.get("gross", 0) - ps["gross"]) < 1 and abs(d.get("tds", 0) - ps["tds"]) < 1:
                    return {**result, "status": "duplicate", "fy": fy,
                            "messages": [f"Payslip for {month} is already uploaded."]}
            summary = {"month": month, "gross": ps["gross"], "rsu": ps["rsu"], "tds": ps["tds"], "net": ps["net"],
                       "confidence": ps["confidence"]}
            result["messages"] += ps["warnings"]
            if ps["confidence"] == "low":
                result["status"] = "warning"

            def after(doc_id, ps=ps, month=month, fy=fy):
                db.execute("INSERT INTO payslips(doc_id,fy,month,data,confidence,created_at) VALUES(?,?,?,?,?,?)",
                           (doc_id, fy, month, json.dumps(ps), ps["confidence"], datetime.now().isoformat(timespec="seconds")))
                _remember_identity(text + "\n" + layout)

    elif doc_type == "challan":
        ch = extractors.parse_challan(text)
        fy = _known_fy(ch.get("fy") or (fy_for_date(ch["date"]) if ch.get("date") else default_fy), default_fy)
        summary = {k: ch.get(k) for k in ("amount", "date", "kind", "minor_head", "ay", "reference")}
        result["messages"] += ch["warnings"]
        if ch.get("amount") and ch.get("date"):
            dup = db.rows("SELECT id FROM payments WHERE pay_date=? AND amount=? AND fy=?", (ch["date"], ch["amount"], fy))
            if dup:
                return {**result, "status": "duplicate", "fy": fy, "messages": ["This challan is already recorded."]}

            def after(doc_id, ch=ch, fy=fy):
                db.insert_record("payments", {"fy": fy, "pay_date": ch["date"], "amount": ch["amount"], "kind": ch["kind"],
                                              "reference": ch.get("reference"), "source": "upload", "doc_id": doc_id})
        else:
            result["status"] = "warning"

    elif doc_type in ("form16", "form16a", "ais", "tis", "26as"):
        if doc_type in ("form16", "form16a"):
            lines = extractors.pdf_lines(path, password_candidates(passwords)) if ext == ".pdf" else ""
            data = (extractors.parse_form16 if doc_type == "form16" else extractors.parse_form16a)(text, layout, lines)
        elif ext == ".json":
            data = extractors.parse_ais_json(text, doc_type) or extractors.parse_ais_tis(text, doc_type)
        else:
            data = extractors.parse_ais_tis(text, doc_type)
        if data.get("pan") and not settings.get("pan"):
            db.save_settings({"pan": data["pan"]})
        fy = _known_fy(data.get("fy") or default_fy, default_fy)
        summary = {k: v for k, v in data.items() if k not in ("warnings", "items", "tax_payments") and v not in (None, 0, {})}
        result["messages"] += data["warnings"]

        if doc_type in ("form16", "form16a"):
            # every certificate is kept (several employers / Part A + Part B / a freelance client); only an exact copy is skipped
            for e in db.rows("SELECT data FROM tax_docs WHERE fy=? AND kind=?", (fy, doc_type)):
                if same_certificate(json.loads(e["data"]), data):
                    return {**result, "status": "duplicate", "fy": fy,
                            "messages": [f"This {TYPE_LABEL[doc_type]} is already uploaded"
                                         f"{' (' + data['employer'] + ')' if data.get('employer') else ''}."]}

        def after(doc_id, data=data, fy=fy, kind=doc_type):
            if kind not in ("form16", "form16a"):
                db.execute("DELETE FROM tax_docs WHERE fy=? AND kind=?", (fy, kind))   # AIS / TIS / 26AS: latest upload wins
            db.execute("INSERT INTO tax_docs(doc_id,fy,kind,data,created_at) VALUES(?,?,?,?,?)",
                       (doc_id, fy, kind, json.dumps(data), datetime.now().isoformat(timespec="seconds")))

    elif doc_type == "rsu":
        if ext == ".pdf":
            rec = extractors.parse_rsu_pdf(path, layout or text, "US", symbol)
            if not (rec["vests"] or rec["sales"] or rec["dividends"]) and layout:
                rec = extractors.parse_rsu_pdf(path, text, "US", symbol)
        else:
            sheets = importers.read_tables(path, ext)
            rec = {"vests": [], "sales": [], "dividends": [], "skipped": []}
            for sh in sheets:
                hi = importers.find_header(sh["rows"])
                hdr = sh["rows"][hi] if sh["rows"] else []
                rtype = importers.guess_type(hdr)
                mp = importers.guess_mapping(hdr, rtype)
                if not all(f in mp for f in importers.REQUIRED[rtype]):
                    continue
                n = importers.normalize(sh["rows"], hi, rtype, mp, "US", symbol)
                for k in ("vests", "sales", "dividends"):
                    rec[k] += n[k]
        dates = _summarise_rsu(rec)
        if dates:
            fy = _known_fy(fy_for_date(max(dates)), default_fy)
        summary = {"vests": len(rec["vests"]), "sales": len(rec["sales"]), "dividends": len(rec["dividends"]),
                   "missing_fmv": sum(1 for v in rec["vests"] if not v.get("fmv_usd") and v.get("kind") != "PURCHASE")}
        if not dates:
            result["status"] = "warning"
            result["messages"].append("No vests, sales or dividends could be recognised in this file.")
        if summary["missing_fmv"]:
            result["messages"].append(f"{summary['missing_fmv']} vest(s) have no FMV. Upload the release confirmation "
                                      "or edit them in RSU / Stocks.")

        def after(doc_id, rec=rec):
            summary["counts"] = _commit_rsu(rec, doc_id, f"upload:{filename}")
    elif doc_type == "ibkr":
        if ext == ".pdf":
            rec = brokers.parse_ibkr_text(layout or text)
            if not (rec["vests"] or rec["sales"] or rec["dividends"]):
                rec = brokers.parse_ibkr_text(text)
        else:
            with open(path, "rb") as fh:
                raw = fh.read().decode("utf-8-sig", "replace")
            rec = brokers.parse_ibkr_csv(raw)
        result["messages"] += rec.get("warnings", [])
        dates = _summarise_rsu(rec)
        if dates:
            fy = _known_fy(fy_for_date(max(dates)), default_fy)
        summary = {"buys": len(rec["vests"]), "sales": len(rec["sales"]), "dividends": len(rec["dividends"])}
        if not dates:
            result["status"] = "warning"
            result["messages"].append("No trades or dividends recognised. Export the Activity Statement as CSV from "
                                      "IBKR (Performance & Reports → Statements → Activity → CSV) and upload that.")

        def after(doc_id, rec=rec):
            summary["counts"] = _commit_rsu(rec, doc_id, f"upload:{filename}")

    elif doc_type == "inr_dividend":
        broker = brokers.detect_broker((text or "") + " " + filename + " " + brokers.text_of_tables(sheets))
        rows = brokers.parse_dividend_tables(sheets, broker) if ext != ".pdf" else brokers.parse_dividend_text(layout or text, broker)
        if rows:
            fys = [fy_for_date(r["date"]) for r in rows]
            fy = _known_fy(max(set(fys), key=fys.count), default_fy)
        summary = {"broker": broker, "dividends": len(rows), "amount": round(sum(r["amount"] for r in rows), 2),
                   "tds": round(sum(r["tds"] for r in rows), 2)}
        if not rows:
            result["status"] = "warning"
            result["messages"].append("No dividend rows recognised in this file.")

        def after(doc_id, rows=rows):
            have = {(r["date"], (r["isin"] or r["name"] or "").upper(), round(r["amount"], 2)) for r in db.list_records("inr_income")}
            added = dup = 0
            for r in rows:
                k = (r["date"], (r["isin"] or r["name"] or "").upper(), round(r["amount"], 2))
                if k in have:
                    dup += 1
                    continue
                db.insert_record("inr_income", {**r, "doc_id": doc_id})
                have.add(k)
                added += 1
            summary["counts"] = {"dividends": {"added": added, "duplicates": dup}}

    elif doc_type == "pnl":
        broker = brokers.detect_broker((text or "") + " " + filename + " " +
                                       (brokers.text_of_tables(sheets) if ext != ".pdf" else ""))
        if ext == ".pdf":
            parsed = brokers.parse_pnl_text(layout or text, broker)
            if not parsed["trades"]:
                parsed = brokers.parse_pnl_text(text, broker)
        else:
            parsed = brokers.parse_pnl_tables(sheets, broker)
        trades = parsed["trades"]
        if trades:
            fys = [fy_for_date(t["sell_date"]) for t in trades]
            fy = _known_fy(max(set(fys), key=fys.count), default_fy)
        by_seg = {}
        for t in trades:
            by_seg[t["segment"]] = by_seg.get(t["segment"], 0) + 1
        summary = {"broker": broker, "trades": len(trades), "segments": by_seg, "skipped_rows": len(parsed["skipped"]),
                   "sell_value": round(sum(t["sell_value"] for t in trades), 2),
                   "pnl": round(sum(t["sell_value"] - t["buy_value"] for t in trades), 2)}
        if not trades:
            result["status"] = "warning"
            result["messages"].append("No trades recognised. Please upload the trade-wise / tax P&L report "
                                      "(Zerodha Console → Reports → Tax P&L, Groww → Reports → Capital gains, "
                                      "Upstox → Reports → P&L) as Excel/CSV.")
        if parsed["skipped"]:
            result["messages"].append(f"{len(parsed['skipped'])} row(s) could not be read; check the Other capital "
                                      "gains table in Incomes.")
        if parsed["business_rows"]:
            result["messages"].append("Intraday / F&O trades found: these are business income (slab rate) and are "
                                      "shown separately in Incomes.")

        def after(doc_id, trades=trades):
            existing = {(r["sell_date"], r["buy_date"], (r["isin"] or r["name"] or "").upper(), round(r["qty"] or 0, 4),
                         round(r["sell_value"] or 0, 2)) for r in db.list_records("trades")}
            added = dup = 0
            for t in trades:
                k = (t["sell_date"], t["buy_date"], (t["isin"] or t["name"] or "").upper(), round(t["qty"] or 0, 4),
                     round(t["sell_value"] or 0, 2))
                if k in existing:
                    dup += 1
                    continue
                db.insert_record("trades", {**t, "listed": 1 if t.get("listed") else 0, "doc_id": doc_id})
                existing.add(k)
                added += 1
            summary["counts"] = {"trades": {"added": added, "duplicates": dup}}
    else:
        result["messages"].append("Stored in Documents. This document type isn't used in calculations.")

    if existing_doc:
        doc_id = existing_doc
        db.execute("UPDATE documents SET fy=?, doc_type=?, category=?, summary=?, status=? WHERE id=?",
                   (fy, doc_type, CATEGORY.get(doc_type, "Other"), json.dumps(summary), result["status"], doc_id))
    else:
        doc_id = _store_doc(fy, doc_type, filename, path, summary, result["status"])
    if after:
        after(doc_id)
        db.execute("UPDATE documents SET summary=? WHERE id=?", (json.dumps(summary), doc_id))
    result.update(fy=fy, summary=summary, doc_id=doc_id)
    return result


_restore_tried = set()


def restore_certificates(passwords=()):
    """Earlier versions kept only the latest Form 16 per year. Re-read any stored Form 16 / 16A that has no data row."""
    rows = db.rows("SELECT id, doc_type FROM documents WHERE doc_type IN ('form16','form16a') "
                   "AND id NOT IN (SELECT doc_id FROM tax_docs WHERE doc_id IS NOT NULL)")
    for r in rows:
        key = (db.docs_dir(), r["id"])
        if key in _restore_tried:
            continue
        _restore_tried.add(key)
        try:
            reprocess(r["id"], r["doc_type"], passwords)
        except Exception:  # noqa – a file that can't be read again stays as it is
            pass


def reprocess(doc_id, forced_type=None, passwords=()):
    """Re-read a stored document (optionally as a given type): removes what it added, then reads it again."""
    d = db.rows("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not d:
        return {"status": "error", "messages": ["Document not found"]}
    d = d[0]
    path = os.path.join(db.docs_dir(), d["stored_name"])
    with db.connect() as c:
        for t in ("vests", "sales", "dividends", "payments", "payslips", "tax_docs", "trades", "inr_income"):
            c.execute(f"DELETE FROM {t} WHERE doc_id=?", (doc_id,))
    return process(path, d["original_name"], list(passwords), d["fy"], forced_type, existing_doc=doc_id)
