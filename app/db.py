"""Local SQLite storage. Everything lives in ./data (never leaves your machine)."""
import contextvars
import json
import os
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("TAXCALC_DATA_DIR", os.path.join(BASE_DIR, "data"))
TMP_DIR = os.path.join(DATA_DIR, "tmp")
PROFILES_DIR = os.path.join(DATA_DIR, "profiles")
COMMON_DB = os.path.join(DATA_DIR, "common.db")      # profile list + public FX rates (shared)
LEGACY_DB = os.path.join(DATA_DIR, "tax.db")          # single-profile layout from earlier versions
LEGACY_DOCS = os.path.join(DATA_DIR, "documents")

# Each profile has its own folder: data/profiles/<id>/tax.db and data/profiles/<id>/documents/
_current = contextvars.ContextVar("profile_id", default=None)
COMMON_SETTINGS = ("fx_auto_sync", "fx_last_sync")

COMMON_SCHEMA = """
CREATE TABLE IF NOT EXISTS people (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, created_at TEXT);
CREATE TABLE IF NOT EXISTS fx_rates (date TEXT PRIMARY KEY, rate REAL NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


def profile_dir(pid=None):
    return os.path.join(PROFILES_DIR, str(pid if pid is not None else current_profile()))


def db_path(pid=None):
    return os.path.join(profile_dir(pid), "tax.db")


def docs_dir(pid=None):
    return os.path.join(profile_dir(pid), "documents")

SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (fy TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS vests (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT DEFAULT 'RSU', symbol TEXT, grant_id TEXT,
  vest_date TEXT NOT NULL, shares REAL NOT NULL, fmv_usd REAL, purchase_price_usd REAL DEFAULT 0,
  shares_withheld REAL DEFAULT 0, fx_override REAL, perq_inr_override REAL, source TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS sales (
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, sale_date TEXT NOT NULL, shares REAL NOT NULL,
  price_usd REAL, fees_usd REAL DEFAULT 0, acq_date TEXT, cost_basis_usd REAL, fx_override REAL,
  source TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS dividends (
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, pay_date TEXT NOT NULL, gross_usd REAL,
  tax_withheld_usd REAL DEFAULT 0, fx_override REAL, source TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS fx_rates (date TEXT PRIMARY KEY, rate REAL NOT NULL);
CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY AUTOINCREMENT, fy TEXT NOT NULL, pay_date TEXT NOT NULL, amount REAL NOT NULL,
  kind TEXT DEFAULT 'advance', reference TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY AUTOINCREMENT, fy TEXT NOT NULL, category TEXT, original_name TEXT,
  stored_name TEXT, size INTEGER, mime TEXT, notes TEXT, uploaded_at TEXT);
CREATE TABLE IF NOT EXISTS payslips (
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER, fy TEXT NOT NULL, month TEXT NOT NULL,
  data TEXT NOT NULL, confidence TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS tax_docs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER, fy TEXT NOT NULL, kind TEXT NOT NULL,
  data TEXT NOT NULL, created_at TEXT);
CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER, broker TEXT, segment TEXT, listed INTEGER, name TEXT, isin TEXT,
  buy_date TEXT, sell_date TEXT NOT NULL, qty REAL, buy_value REAL, sell_value REAL, expenses REAL DEFAULT 0,
  fmv_value REAL, reported_pnl REAL, reported_term TEXT, type_override TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS inr_income (
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER, kind TEXT DEFAULT 'dividend', broker TEXT, name TEXT, isin TEXT,
  date TEXT NOT NULL, amount REAL NOT NULL, tds REAL DEFAULT 0, qty REAL, dps REAL, notes TEXT);
CREATE TABLE IF NOT EXISTS fa_inputs (
  symbol TEXT NOT NULL, year INTEGER NOT NULL, peak_price_usd REAL, peak_date TEXT,
  closing_price_usd REAL, entity_name TEXT, entity_address TEXT, PRIMARY KEY (symbol, year));
"""

# Columns the API may write, per table
TABLE_COLUMNS = {
    "vests": ["kind", "symbol", "grant_id", "vest_date", "shares", "fmv_usd", "purchase_price_usd",
              "shares_withheld", "fx_override", "perq_inr_override", "source", "notes", "doc_id"],
    "sales": ["symbol", "sale_date", "shares", "price_usd", "fees_usd", "acq_date", "cost_basis_usd",
              "fx_override", "source", "notes", "doc_id"],
    "dividends": ["symbol", "pay_date", "gross_usd", "tax_withheld_usd", "fx_override", "source", "notes", "doc_id"],
    "payments": ["fy", "pay_date", "amount", "kind", "reference", "notes", "doc_id"],
    "inr_income": ["doc_id", "kind", "broker", "name", "isin", "date", "amount", "tds", "qty", "dps", "notes"],
    "trades": ["doc_id", "broker", "segment", "listed", "name", "isin", "buy_date", "sell_date", "qty", "buy_value",
               "sell_value", "expenses", "fmv_value", "reported_pnl", "reported_term", "type_override", "notes"],
}
DATE_COL = {"vests": "vest_date", "sales": "sale_date", "dividends": "pay_date", "payments": "pay_date",
            "trades": "sell_date", "inr_income": "date"}

DEFAULT_SETTINGS = {
    "fx_rule_perquisite": "last_day_prev_month",
    "fx_rule_sale": "last_day_prev_month",
    "fx_rule_dividend": "last_day_prev_month",
    "fx_fallback_rate": "",
    "default_symbol": "",
    "foreign_ltcg_months": "24",
    "lot_matching": "fifo_stc",
    "pdf_passwords": "",
    "fx_auto_sync": "1",
    "fx_last_sync": "",
    "payslip_parser_version": "",
    "pan": "",
    "dob": "",
    "itr_details": "", "form16_fixes": "",
}


MIGRATIONS = {
    "vests": ["doc_id INTEGER"], "sales": ["doc_id INTEGER"], "dividends": ["doc_id INTEGER"],
    "payments": ["doc_id INTEGER"],
    "documents": ["doc_type TEXT", "summary TEXT", "status TEXT"],
}


@contextmanager
def _open(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def connect():
    return _open(db_path())


def common():
    return _open(COMMON_DB)


def _init_profile_db(pid):
    os.makedirs(docs_dir(pid), exist_ok=True)
    with _open(db_path(pid)) as c:
        c.executescript(SCHEMA)
        for table, cols in MIGRATIONS.items():
            have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
            for col in cols:
                if col.split()[0] not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col}")


def init():
    for d in (DATA_DIR, TMP_DIR, PROFILES_DIR):
        os.makedirs(d, exist_ok=True)
    cutoff = datetime.now().timestamp() - 86400          # scratch copies of uploads older than a day
    for fn in os.listdir(TMP_DIR):
        f = os.path.join(TMP_DIR, fn)
        if os.path.isfile(f) and os.path.getmtime(f) < cutoff:
            os.remove(f)
    with common() as c:
        c.executescript(COMMON_SCHEMA)
        has_people = c.execute("SELECT COUNT(*) FROM people").fetchone()[0]
    if not has_people:
        pid = create_person("Me")
        if os.path.exists(LEGACY_DB):          # move the earlier single-profile data into profile 1
            with _open(LEGACY_DB) as old, common() as c:
                for r in old.execute("SELECT date, rate FROM fx_rates"):
                    c.execute("INSERT OR REPLACE INTO fx_rates(date,rate) VALUES(?,?)", (r[0], r[1]))
                for r in old.execute("SELECT key, value FROM settings WHERE key IN (?,?)", COMMON_SETTINGS):
                    c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (r[0], r[1]))
            shutil.move(LEGACY_DB, db_path(pid))
            if os.path.isdir(LEGACY_DOCS):
                shutil.rmtree(docs_dir(pid))
                shutil.move(LEGACY_DOCS, docs_dir(pid))
    for p in list_people():
        _init_profile_db(p["id"])


# ---------- people (profiles) ----------
def list_people():
    with common() as c:
        return [dict(r) for r in c.execute("SELECT id, name, created_at FROM people ORDER BY id")]


def person_exists(pid):
    with common() as c:
        return c.execute("SELECT 1 FROM people WHERE id=?", (pid,)).fetchone() is not None


def create_person(name):
    with common() as c:
        pid = c.execute("INSERT INTO people(name, created_at) VALUES(?,?)",
                        (name.strip()[:60] or "Profile", datetime.now().isoformat(timespec="seconds"))).lastrowid
    _init_profile_db(pid)
    return pid


def rename_person(pid, name):
    with common() as c:
        c.execute("UPDATE people SET name=? WHERE id=?", (name.strip()[:60] or "Profile", pid))


def delete_person(pid):
    with common() as c:
        c.execute("DELETE FROM people WHERE id=?", (pid,))
    folder = os.path.realpath(profile_dir(pid))
    if folder.startswith(os.path.realpath(PROFILES_DIR) + os.sep) and os.path.isdir(folder):
        shutil.rmtree(folder)


def current_profile():
    pid = _current.get()
    if pid is not None:
        return pid
    people = list_people()
    return people[0]["id"] if people else 1


def set_current_profile(pid):
    return _current.set(pid)


def reset_current_profile(token=None):
    _current.set(None)


def rows(sql, args=()):
    with connect() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def execute(sql, args=()):
    with connect() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


# ---------- profiles ----------
def get_profile(fy):
    r = rows("SELECT data FROM profiles WHERE fy=?", (fy,))
    return json.loads(r[0]["data"]) if r else {}


def save_profile(fy, data):
    execute("INSERT INTO profiles(fy,data,updated_at) VALUES(?,?,?) ON CONFLICT(fy) DO UPDATE SET "
            "data=excluded.data, updated_at=excluded.updated_at",
            (fy, json.dumps(data), datetime.now().isoformat(timespec="seconds")))


# ---------- settings ----------
def get_settings():
    s = dict(DEFAULT_SETTINGS)
    for r in rows("SELECT key, value FROM settings"):
        if r["key"] not in COMMON_SETTINGS:
            s[r["key"]] = r["value"]
    with common() as c:
        for r in c.execute("SELECT key, value FROM settings"):
            s[r["key"]] = r["value"]
    return s


def save_settings(data):
    up = "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value"
    with connect() as c, common() as cc:
        for k, v in data.items():
            if k in DEFAULT_SETTINGS:
                (cc if k in COMMON_SETTINGS else c).execute(up, (k, "" if v is None else str(v)))


# ---------- generic records ----------
def _clean(table, data):
    out = {}
    for k in TABLE_COLUMNS[table]:
        if k in data:
            v = data[k]
            out[k] = None if v == "" else v
    return out


def list_records(table, fy=None):
    if table == "payments" and fy:
        return rows("SELECT * FROM payments WHERE fy=? ORDER BY pay_date, id", (fy,))
    return rows(f"SELECT * FROM {table} ORDER BY {DATE_COL[table]}, id")


def insert_record(table, data):
    d = _clean(table, data)
    cols = ",".join(d)
    q = ",".join("?" * len(d))
    return execute(f"INSERT INTO {table}({cols}) VALUES({q})", tuple(d.values()))


def update_record(table, rid, data):
    d = _clean(table, data)
    if not d:
        return
    sets = ",".join(f"{k}=?" for k in d)
    execute(f"UPDATE {table} SET {sets} WHERE id=?", (*d.values(), rid))


def delete_record(table, rid):
    execute(f"DELETE FROM {table} WHERE id=?", (rid,))


# ---------- fx ----------
def fx_rates():
    with common() as c:
        return {r["date"]: r["rate"] for r in c.execute("SELECT date, rate FROM fx_rates")}


def upsert_fx(pairs):
    with common() as c:
        c.executemany("INSERT INTO fx_rates(date,rate) VALUES(?,?) ON CONFLICT(date) DO UPDATE SET rate=excluded.rate",
                      pairs)


# ---------- schedule FA ----------
def fa_inputs(year):
    return {r["symbol"]: r for r in rows("SELECT * FROM fa_inputs WHERE year=?", (year,))}


def save_fa_input(year, symbol, d):
    execute("INSERT INTO fa_inputs(symbol,year,peak_price_usd,peak_date,closing_price_usd,entity_name,entity_address) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(symbol,year) DO UPDATE SET peak_price_usd=excluded.peak_price_usd,"
            "peak_date=excluded.peak_date, closing_price_usd=excluded.closing_price_usd,"
            "entity_name=excluded.entity_name, entity_address=excluded.entity_address",
            (symbol.upper(), year, d.get("peak_price_usd") or None, d.get("peak_date") or None,
             d.get("closing_price_usd") or None, d.get("entity_name") or None, d.get("entity_address") or None))


# ---------- payslips & tax documents ----------
def list_payslips(fy):
    out = []
    for r in rows("SELECT * FROM payslips WHERE fy=? ORDER BY month, id", (fy,)):
        d = json.loads(r["data"])
        d.update(id=r["id"], doc_id=r["doc_id"], month=r["month"], confidence=r["confidence"])
        out.append(d)
    return out


def list_tax_docs(fy):
    out = []
    for r in rows("SELECT * FROM tax_docs WHERE fy=? ORDER BY id", (fy,)):
        d = json.loads(r["data"])
        d.update(id=r["id"], doc_id=r["doc_id"], kind=r["kind"])
        out.append(d)
    return out


def delete_document_cascade(doc_id):
    with connect() as c:
        for t in ("vests", "sales", "dividends", "payments", "payslips", "tax_docs", "trades", "inr_income"):
            c.execute(f"DELETE FROM {t} WHERE doc_id=?", (doc_id,))
        c.execute("DELETE FROM documents WHERE id=?", (doc_id,))
