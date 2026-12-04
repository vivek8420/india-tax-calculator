"""
Income-tax return export: the official CSV import files, a schedule-by-schedule fill sheet, and a full ITR-2 / ITR-3
JSON in the official CBDT layout, checked locally against the official JSON schema (stored in app/schemas).

The JSON is a *draft*: the schema requires `SWCreatedBy` / `JSONCreatedBy` to be a software ID issued by the
Income Tax Department to registered return-filing software. We do not have one and must not borrow one, so those
fields are left blank. The portal will not accept the file as it is; a registered utility / CA software can import
the data, and the CSVs below can be imported in the portal and the official utility directly.

Nothing here talks to the internet.
"""
import copy
import csv
import io
import json
import os
import re
from datetime import date

from .tax_engine import PRESUMPTIVE, num, own_business

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA_DIR = os.path.join(HERE, "schemas")
SCHEMAS = {
    # form -> (file, the financial year the schema was published for)
    "ITR-1": ("ITR-1_AY2026-27_V1.1.json", "2025-26"),
    "ITR-2": ("ITR-2_AY2026-27_V1.2.json", "2025-26"),
    "ITR-3": ("ITR-3_AY2026-27_V1.1.json", "2025-26"),
    "ITR-4": ("ITR-4_AY2026-27_V1.1.json", "2025-26"),
}
ROOTS = {"ITR-1": "ITR1", "ITR-2": "ITR2", "ITR-3": "ITR3", "ITR-4": "ITR4"}
CSV_TEMPLATES = {"112A": "CSV_112A.csv", "IT": "CSV_IT.csv", "TDS1": "CSV_TDS1.csv", "TDS2": "CSV_TDS2.csv"}
US = "2"            # country code of the USA in the ITR code list
STATE_CODES = {
    "Andaman and Nicobar Islands": "01", "Andhra Pradesh": "02", "Arunachal Pradesh": "03", "Assam": "04", "Bihar": "05",
    "Chandigarh": "06", "Dadra Nagar and Haveli": "07", "Daman and Diu": "08", "Delhi": "09", "Goa": "10", "Gujarat": "11",
    "Haryana": "12", "Himachal Pradesh": "13", "Jammu and Kashmir": "14", "Karnataka": "15", "Kerala": "16",
    "Lakshadweep": "17", "Madhya Pradesh": "18", "Maharashtra": "19", "Manipur": "20", "Meghalaya": "21", "Mizoram": "22",
    "Nagaland": "23", "Odisha": "24", "Puducherry": "25", "Punjab": "26", "Rajasthan": "27", "Sikkim": "28",
    "Tamil Nadu": "29", "Tripura": "30", "Uttar Pradesh": "31", "West Bengal": "32", "Chhattisgarh": "33",
    "Uttarakhand": "34", "Jharkhand": "35", "Telangana": "36", "Ladakh": "37",
}
YN = [["N", "No"], ["Y", "Yes"]]
EMPLOYER_TYPES = [["OTH", "Private company / others"], ["CGOV", "Central Government"], ["SGOV", "State Government"],
                  ["PSU", "Public sector undertaking"], ["PE", "Pensioner: Central Government"], ["PESG", "Pensioner: State Government"],
                  ["PEPS", "Pensioner: PSU"], ["PEO", "Pensioner: others"], ["NA", "Not applicable (no salary)"]]
FILING_SECTIONS = [["11", "Original return, on time: 139(1)"], ["12", "Belated return (after the due date): 139(4)"],
                   ["13", "Revised return: 139(5)"]]
FORM_CHOICES = [["", "Automatic (recommended)"], ["ITR-1", "ITR-1 (Sahaj)"], ["ITR-2", "ITR-2"], ["ITR-3", "ITR-3"], ["ITR-4", "ITR-4 (Sugam)"]]
ACCOUNT_TYPES = [["SB", "Savings"], ["CA", "Current"], ["CC", "Cash credit"], ["OD", "Overdraft"], ["NRO", "NRO"], ["OTH", "Other"]]
HP1, HP2, EL, BK = "House you own (self-occupied)", "House you rent out", "Education loan (80E)", "Bank accounts"
DETAIL_FIELDS = [
    # key, label, group, help[, options]
    ("name_as_pan", "Name as per PAN", "You", "exactly as printed on the PAN card"),
    ("father_name", "Father's name", "You", "for the verification"),
    ("aadhaar", "Aadhaar number", "You", "12 digits"), ("mobile", "Mobile", "You", "10 digits"), ("email", "Email", "You", ""),
    ("flat", "Flat / house no.", "Address", ""), ("building", "Building", "Address", ""), ("street", "Road / street", "Address", ""),
    ("area", "Area / locality", "Address", ""), ("city", "City / district", "Address", ""),
    ("state", "State", "Address", ""), ("pin", "PIN code", "Address", ""),
    ("place", "Place (for verification)", "Address", "usually your city"),
    ("form_override", "ITR form", "Filing", "leave on automatic unless your CA says otherwise", FORM_CHOICES),
    ("filing_section", "Type of return", "Filing", "", FILING_SECTIONS),
    ("original_ack", "Original return acknowledgement no.", "Filing", "only for a revised return: 15 digits"),
    ("original_date", "Original return filed on", "Filing", "only for a revised return: YYYY-MM-DD"),
    ("foreign_assets", "Held foreign assets at any time this year?", "Filing", "RSUs / ESPP / US shares, a foreign bank or broker account", YN),
    ("director", "Director in a company at any time this year?", "Filing", "", YN),
    ("unlisted", "Held unlisted equity shares at any time this year?", "Filing", "e.g. shares of a private / startup company", YN),
    ("employer_name", "Employer name", "Employer", "as in Form 16"), ("employer_tan", "Employer TAN", "Employer", "e.g. MUMU07023C"),
    ("employer_type", "Type of employer", "Employer", "", EMPLOYER_TYPES),
    ("employer_address", "Employer address", "Employer", ""), ("employer_city", "Employer city", "Employer", ""),
    ("employer_state", "Employer state", "Employer", ""), ("employer_pin", "Employer PIN", "Employer", ""),
    *[f for i in (2, 3) for f in (
        (f"employer{i}_name", f"Employer {i}: name", "Other employers (one per extra Form 16)", "as in that Form 16" if i == 2 else ""),
        (f"employer{i}_tan", f"Employer {i}: TAN", "Other employers (one per extra Form 16)", "read from the Form 16 if left blank"),
        (f"employer{i}_address", f"Employer {i}: address", "Other employers (one per extra Form 16)", ""),
        (f"employer{i}_city", f"Employer {i}: city", "Other employers (one per extra Form 16)", ""),
        (f"employer{i}_state", f"Employer {i}: state", "Other employers (one per extra Form 16)", ""),
        (f"employer{i}_pin", f"Employer {i}: PIN", "Other employers (one per extra Form 16)", ""))],
    ("bank_ifsc", "Refund account: IFSC", BK, "the refund is paid here"), ("bank_name", "Refund account: bank name", BK, ""),
    ("bank_account", "Refund account: number", BK, ""), ("bank_type", "Refund account: type", BK, "", ACCOUNT_TYPES),
    ("bank2_ifsc", "2nd account: IFSC", BK, "list every account you held in India this year (dormant ones excepted)"),
    ("bank2_name", "2nd account: bank name", BK, ""), ("bank2_account", "2nd account: number", BK, ""),
    ("bank2_type", "2nd account: type", BK, "", ACCOUNT_TYPES),
    ("bank3_ifsc", "3rd account: IFSC", BK, ""), ("bank3_name", "3rd account: bank name", BK, ""),
    ("bank3_account", "3rd account: number", BK, ""), ("bank3_type", "3rd account: type", BK, "", ACCOUNT_TYPES),
    ("hp1_address", "Address", HP1, "only if you entered home-loan interest"), ("hp1_city", "City", HP1, ""),
    ("hp1_state", "State", HP1, ""), ("hp1_pin", "PIN", HP1, ""), ("hp1_share", "Your ownership share (%)", HP1, "100 if you own it alone"),
    ("hp1_lender", "Home-loan lender", HP1, "bank / housing finance company"), ("hp1_loan_account", "Loan account no.", HP1, ""),
    ("hp1_loan_date", "Loan taken on", HP1, "YYYY-MM-DD"), ("hp1_loan_amount", "Loan amount (₹)", HP1, ""),
    ("hp1_loan_outstanding", "Outstanding on 31 March (₹)", HP1, ""),
    ("hp2_address", "Address", HP2, "only if you entered rent received"), ("hp2_city", "City", HP2, ""),
    ("hp2_state", "State", HP2, ""), ("hp2_pin", "PIN", HP2, ""), ("hp2_share", "Your ownership share (%)", HP2, ""),
    ("hp2_tenant", "Tenant name", HP2, ""), ("hp2_tenant_pan", "Tenant PAN / TAN", HP2, "if available"),
    ("hp2_lender", "Home-loan lender", HP2, ""), ("hp2_loan_account", "Loan account no.", HP2, ""),
    ("hp2_loan_date", "Loan taken on", HP2, "YYYY-MM-DD"), ("hp2_loan_amount", "Loan amount (₹)", HP2, ""),
    ("hp2_loan_outstanding", "Outstanding on 31 March (₹)", HP2, ""),
    ("el_lender", "Lender (bank / institution)", EL, "only if you claim 80E"), ("el_account", "Loan account no.", EL, ""),
    ("el_date", "Loan taken on", EL, "YYYY-MM-DD"), ("el_amount", "Loan amount (₹)", EL, ""), ("el_outstanding", "Outstanding on 31 March (₹)", EL, ""),
    ("broker_name", "Foreign broker (custodian)", "Foreign assets", "e.g. Fidelity / Morgan Stanley"),
    ("broker_address", "Broker address", "Foreign assets", ""), ("broker_zip", "Broker ZIP", "Foreign assets", ""),
    ("broker_account", "Broker account number", "Foreign assets", ""), ("broker_open_date", "Account opened on", "Foreign assets", "YYYY-MM-DD"),
    ("foreign_tin", "US tax ID (if any)", "Foreign assets", "leave blank to use your PAN"),
    ("form10ba_ack", "Form 10BA acknowledgement no.", "Deductions", "only if you claim 80GG (rent without HRA)"),
    ("form10iea_ack", "Form 10-IEA acknowledgement no.", "Deductions", "business / freelance income + old regime only"),
    ("form10iea_date", "Form 10-IEA filed on", "Deductions", "YYYY-MM-DD"),
    ("al_bank", "Bank deposits on 31 March (₹)", "Assets (Schedule AL, income > ₹50L)", ""),
    ("al_shares", "Shares & securities at cost (₹)", "Assets (Schedule AL, income > ₹50L)", "incl. RSUs held"),
    ("al_insurance", "Insurance policies (₹)", "Assets (Schedule AL, income > ₹50L)", ""),
    ("al_loans", "Loans given (₹)", "Assets (Schedule AL, income > ₹50L)", ""),
    ("al_cash", "Cash in hand (₹)", "Assets (Schedule AL, income > ₹50L)", ""),
    ("al_jewellery", "Jewellery / bullion (₹)", "Assets (Schedule AL, income > ₹50L)", ""),
    ("al_vehicles", "Vehicles (₹)", "Assets (Schedule AL, income > ₹50L)", ""),
    ("al_immovable", "Land / house at cost (₹)", "Assets (Schedule AL, income > ₹50L)", ""),
    ("al_liability", "Loans against these assets (₹)", "Assets (Schedule AL, income > ₹50L)", ""),
]
# TDS sections as coded in the ITR schemas (label, schema code)
TDS_SECTIONS = [["194", "194: Dividend"], ["94A", "194A: Interest (bank FD / RD, others)"], ["193", "193: Interest on securities"],
                ["94K", "194K: Mutual fund income"], ["94J-B", "194J: Professional fees"], ["94J-A", "194J: Technical services"],
                ["94C", "194C: Contract work"], ["4H", "194H: Commission"], ["94O", "194O: E-commerce sales"], ["4DA", "194DA: Life insurance payout"],
                ["94R", "194R: Business perquisites"], ["192A", "192A: PF withdrawal"]]
BUSINESS_TDS = {"94J-B", "94J-A", "94C", "4H", "94O", "94R"}


# ------------------------------------------------------------------ schema helpers
_schema_cache = {}


def load_schema(form):
    if form not in _schema_cache:
        with open(os.path.join(SCHEMA_DIR, SCHEMAS[form][0]), encoding="utf-8") as fh:
            _schema_cache[form] = json.load(fh)
    return _schema_cache[form]


class Skeleton:
    """Builds the required structure of the official schema with neutral defaults (0 / 'N'); strings we
    don't know are left out so the validator lists them as 'needs your input'."""

    def __init__(self, schema):
        self.s = schema
        self.D = schema["definitions"]

    def res(self, n, depth=0):
        while isinstance(n, dict) and "$ref" in n and depth < 30:
            n = self.D[n["$ref"].split("/")[-1]]
            depth += 1
        if isinstance(n, dict) and "allOf" in n:
            merged = {k: v for k, v in n.items() if k != "allOf"}
            for a in n["allOf"]:
                a = self.res(a, depth + 1)
                for k, v in a.items():
                    merged.setdefault(k, v)
            n = merged
        if isinstance(n, dict) and ("anyOf" in n or "oneOf" in n) and "type" not in n and "properties" not in n:
            n = self.res((n.get("anyOf") or n.get("oneOf"))[0], depth + 1)
        return n

    def node(self, path):
        n = self.res(self.s["properties"]["ITR"])
        for k in path:
            n = self.res(n)
            if n.get("type") == "array" or "items" in n:
                n = self.res(n["items"])
            props = n.get("properties", {})
            if k not in props:
                return None
            n = self.res(props[k])
        return n

    def default(self, n):
        n = self.res(n)
        t = n.get("type")
        if t == "object" or "properties" in n:
            out = {}
            for k in n.get("required", []):
                v = self.default(n.get("properties", {}).get(k, {}))
                if v is not None:
                    out[k] = v
            return out
        if t == "array":
            return [] if not n.get("minItems") else None
        if t in ("integer", "number"):
            return max(0, n.get("minimum", 0)) if "maximum" not in n or n["maximum"] >= 0 else n["maximum"]
        enum = n.get("enum")
        if enum:
            for pref in ("N", "NO", "X"):
                if pref in enum:
                    return pref
            return None
        pat = n.get("pattern", "")
        if pat in ("Y|N", "N|Y"):
            return "N"
        return None


class Doc:
    """The ITR body plus a record of every value we set (for the fill sheet)."""

    def __init__(self, sk, root):
        self.sk, self.root, self.body, self.sheet = sk, root, {}, []

    def ensure(self, path):
        cur = self.body
        for i, k in enumerate(path):
            if k not in cur or not isinstance(cur[k], dict):
                n = self.sk.node([self.root] + path[:i + 1])
                cur[k] = self.sk.default(n) if n is not None else {}
                if not isinstance(cur[k], dict):
                    cur[k] = {}
            cur = cur[k]
        return cur

    def section(self, key):
        n = self.sk.node([self.root, key])
        if n is None:
            return None
        self.body[key] = self.sk.default(n)
        return self.body[key]

    def put(self, path, value, label=None, schedule=None, note=None, show=True):
        if isinstance(path, str):
            path = path.split(".")
        if self.sk.node([self.root] + path) is None:
            return False
        parent = self.ensure(path[:-1])
        if isinstance(value, float) and self._is_int(path):
            value = int(round(value))
        parent[path[-1]] = value
        if label and show:
            self.sheet.append({"schedule": schedule or path[0], "field": label, "path": ".".join(path), "value": value, "note": note})
        return True

    def fit(self, path, value):
        """put(), after dropping keys this form's schema doesn't have."""
        if isinstance(path, str):
            path = path.split(".")
        return self.put(path, _fit(self.sk, self.sk.node([self.root] + path), value))

    def _is_int(self, path):
        n = self.sk.node([self.root] + path)
        return bool(n) and n.get("type") == "integer"


def _fit(sk, n, v):
    if n is None:
        return v
    n = sk.res(n)
    if isinstance(v, list):
        it = sk.res(n.get("items", {})) if (n.get("type") == "array" or "items" in n) else n
        return [_fit(sk, it, x) for x in v]
    if isinstance(v, dict):
        props = n.get("properties")
        if props is None:
            return v
        return {k: _fit(sk, props[k], x) for k, x in v.items() if k in props}
    return v


def _prune(o):
    if isinstance(o, dict):
        return {k: _prune(v) for k, v in o.items() if v is not None}
    if isinstance(o, list):
        return [_prune(v) for v in o if v is not None]
    return o


def R(x):
    return int(round(num(x)))


# ------------------------------------------------------------------ data gathering
def _line(res, contains, section=None):
    for l in res["lines"]:
        if contains.lower() in l["label"].lower() and (section is None or l["section"] == section):
            return l["amount"]
    return 0.0


def choose_form(b, D=None):
    """Pick the simplest ITR the law allows, and say why. Returns (form, reason, info)."""
    D = D or {}
    res, prof, rules = b["res"][b["chosen"]], b["profile"], b["rules"]
    own = own_business(prof.get("biz"))
    trading = [t for t in b["trades"] if t["type"].startswith("business")]
    an = b["analysis"]
    in_fy = lambda d: rules["start"] <= (d or "") <= rules["end"]
    foreign = D.get("foreign_assets") == "Y" or bool((b.get("fa") or {}).get("rows")) or any(in_fy(d.get("pay_date")) for d in an.get("dividends", [])) or bool(_fy_pieces(b))
    raw = res.get("cg_raw") or {}
    blockers = []                       # why ITR-1 / ITR-4 can't be used
    if res["total_income"] > 5000000:
        blockers.append("total income is above ₹50 lakh")
    if foreign:
        blockers.append("you hold foreign shares / RSUs or have foreign income (Schedule FA / FSI needed)")
    if any(abs(num(raw.get(k))) > 0.5 for k in ("stcg_111a", "stcg_slab", "ltcg_112")):
        blockers.append("you have capital gains other than long-term gains on listed shares / equity funds")
    if num(raw.get("ltcg_112a")) > rules["cg"]["ltcg_112a_exempt"]:
        blockers.append("long-term gains on listed shares / equity funds are above ₹1.25 lakh")
    if num(raw.get("ltcg_112a")) < -0.5 or any(num(v) > 0.5 for v in (res.get("carry_forward") or {}).values()) \
            or any(num(v) for v in (prof.get("bf_losses") or {}).values()) or any("carry forward" in n or "carried forward" in n for n in res["notes"]):
        blockers.append("there are losses to carry forward / brought forward")
    if D.get("director") == "Y":
        blockers.append("you were a director in a company")
    if D.get("unlisted") == "Y":
        blockers.append("you held unlisted equity shares")
    needs3 = []                          # why it has to be ITR-3
    if trading:
        needs3.append("intraday / F&O trading is business income that ITR-1 / 2 / 4 can't take")
    if own["kind"] == "actual" and (prof.get("biz") or {}).get("auto_from_16a"):
        needs3.append("the freelance fees in your Form 16A are not declared under 44ADA / 44AD yet, so they count as business "
                      "income on actual profit (choose 44ADA in Incomes → Business / freelancing if it applies)")
    elif own["kind"] == "actual":
        needs3.append("business / freelance income is declared on actual profit (not presumptive)")
    if own["presumptive"] and not own["eligible"]:
        needs3.append("business receipts are above the presumptive (44AD / 44ADA) limit")
    has_biz = bool(own["kind"] or trading)
    if needs3:
        auto, why = "ITR-3", "ITR-3 because " + "; ".join(needs3) + "."
    elif own["presumptive"]:
        if blockers:
            auto, why = "ITR-3", "Presumptive business / freelance income, but ITR-4 can't be used because " + "; ".join(blockers) + ": ITR-3."
        else:
            auto, why = "ITR-4", (f"Presumptive {'freelance / professional' if own['kind'] == '44ADA' else 'business'} income (Sec {own['kind']}), "
                                  "total income up to ₹50 lakh and nothing that needs a bigger form: ITR-4 (Sugam).")
    elif blockers:
        auto, why = "ITR-2", "No business income, but ITR-1 can't be used because " + "; ".join(blockers) + ": ITR-2."
    else:
        auto, why = "ITR-1", ("Salary, house property and other income only, total income up to ₹50 lakh, no foreign assets and no "
                              "capital gains beyond the 112A limit: ITR-1 (Sahaj).")
    allowed = ["ITR-3"]
    if not has_biz:
        allowed.append("ITR-2")
        if not blockers:
            allowed.append("ITR-1")
    if own["presumptive"] and not needs3 and not blockers:
        allowed.append("ITR-4")
    want = D.get("form_override") or ""
    form = auto
    if want and want != auto:
        if want in allowed:
            form, why = want, f"{want}, as chosen in Filing details (the simplest form for you would be {auto}). " + why
        else:
            why = f"You chose {want} in Filing details, but it can't be used here. " + why
    return form, why, {"auto": auto, "allowed": sorted(allowed), "blockers": blockers, "needs_itr3": needs3, "own_business": own}


def business_codes():
    """Nature-of-business codes from the official ITR-4 schema: {'44ADA': [[code, label]], '44AD': [...]}."""
    if "_codes" in _schema_cache:
        return _schema_cache["_codes"]
    sk = Skeleton(load_schema("ITR-4"))
    out = {}
    for kind, key, fld in (("44ADA", "NatOfBus44ADA", "CodeADA"), ("44AD", "NatOfBus44AD", "CodeAD")):
        n = sk.node(["ITR4", "ScheduleBP", key, fld]) or {}
        desc = n.get("description", "")
        labels = dict((m.group(1), m.group(2).strip(" ,;")) for m in re.finditer(r"(\d{5}(?:_\d)?)\s*-\s*([^,;]+(?:,(?!\s*\d{5})[^,;]*)*)", desc))
        out[kind] = [[c, labels.get(c, c)] for c in n.get("enum", [])]
    _schema_cache["_codes"] = out
    return out


def _fy_pieces(b):
    s, e = b["rules"]["start"], b["rules"]["end"]
    return [p for p in b["analysis"]["pieces"] if s <= p["sale_date"] <= e]


def _date_bucket(d, sy):
    """234C date ranges used by the ITR for gains / dividends."""
    if not d:
        return "Up16Of3To31Of3"
    y, md = int(d[:4]), d[5:]
    if y == sy and md <= "06-15":
        return "Upto15Of6"
    if y == sy and md <= "09-15":
        return "Up16Of6To15Of9"
    if y == sy and md <= "12-15":
        return "Up16Of9To15Of12"
    if (y == sy and md > "12-15") or (y == sy + 1 and md <= "03-15"):
        return "Up16Of12To15Of3"
    return "Up16Of3To31Of3"


# ------------------------------------------------------------------ main builder
LEGACY_NAME_KEYS = ("first_name", "middle_name", "last_name")


def split_name(full):
    """Name as per PAN -> (first, middle, surname) as the ITR wants it: last word is the surname."""
    w = full.upper().split()
    if not w:
        return "", "", ""
    if len(w) == 1:
        return "", "", w[0]
    return w[0], " ".join(w[1:-1]), w[-1]


def _details(details):
    D = {k: (str(v).strip() if v is not None else "") for k, v in (details or {}).items()}
    if D.get("name_as_pan"):
        D["first_name"], D["middle_name"], D["last_name"] = split_name(D["name_as_pan"])
    return D


def _start(b, D, form, today):
    """Document with every required section, CreationInfo and the form block; plus common values."""
    sk = Skeleton(load_schema(form))
    root = ROOTS[form]
    doc = Doc(sk, root)
    rules, fy, sy = b["rules"], b["fy"], b["rules"]["start_year"]
    schema_fy = SCHEMAS[form][1]
    settings = b["settings"]
    dob = settings.get("dob") or ""
    c = {"form": form, "root": root, "sk": sk, "rules": rules, "fy": fy, "sy": sy, "schema_fy": schema_fy,
         "res": b["res"][b["chosen"]], "chosen": b["chosen"], "profile": b["profile"], "today": today,
         "pan": (settings.get("pan") or "").upper(),
         "dob_iso": f"{dob[4:8]}-{dob[2:4]}-{dob[0:2]}" if re.fullmatch(r"\d{8}", dob) else None,
         "year_note": None if fy == schema_fy else (
             f"The official JSON schema for FY {fy} isn't published yet (CBDT releases it around May–June of the next year). "
             f"This uses the latest official layout (FY {schema_fy} / AY {int(schema_fy[:4]) + 1}-{str(int(schema_fy[:4]) + 2)[2:]}). "
             "Year-specific fields are marked; the app will need the new schema once it's out.")}
    for k in sk.res(sk.D[root]).get("required", []):
        doc.section(k)
    # CreationInfo: software ID deliberately blank (we are not registered software)
    doc.put("CreationInfo.SWVersionNo", "1.0")
    doc.put("CreationInfo.SWCreatedBy", "")
    doc.put("CreationInfo.JSONCreatedBy", "")
    doc.put("CreationInfo.JSONCreationDate", today.isoformat())
    doc.put("CreationInfo.IntermediaryCity", (D.get("city") or "Delhi")[:25])
    doc.put("CreationInfo.Digest", "-")
    fk = "Form_" + root
    fnode = sk.node([root, fk])
    doc.put(f"{fk}.FormName", form)
    doc.put(f"{fk}.Description", (sk.res(fnode["properties"]["Description"]).get("description") or form)[:70])
    doc.put(f"{fk}.AssessmentYear", str(sy + 1))
    doc.put(f"{fk}.SchemaVer", "Ver1.0")
    doc.put(f"{fk}.FormVer", "Ver1.0")
    return doc, c


def _personal(doc, P, D, c):
    S = "Personal info"
    if D.get("first_name"):
        doc.put(f"{P}.AssesseeName.FirstName", D["first_name"][:25], "First name", S)
    if D.get("middle_name"):
        doc.put(f"{P}.AssesseeName.MiddleName", D["middle_name"][:25], "Middle name", S)
    if D.get("last_name"):
        doc.put(f"{P}.AssesseeName.SurNameOrOrgName", D["last_name"], "Surname", S)
    if c["pan"]:
        doc.put(f"{P}.PAN", c["pan"], "PAN", S)
    if c["dob_iso"]:
        doc.put(f"{P}.DOB", c["dob_iso"], "Date of birth", S)
    doc.put(f"{P}.Status", "I")
    if re.fullmatch(r"\d{12}", D.get("aadhaar", "")):
        doc.put(f"{P}.AadhaarCardNo", D["aadhaar"], "Aadhaar", S)
    emp_types = dict(EMPLOYER_TYPES)
    et = D.get("employer_type") or ("OTH" if num(c["res"].get("salary_income")) else "NA")
    doc.put(f"{P}.EmployerCategory", et if et in emp_types else "OTH", "Employer category", S, emp_types.get(et, ""))
    A = f"{P}.Address"
    for key, fld in (("flat", "ResidenceNo"), ("building", "ResidenceName"), ("street", "RoadOrStreet"),
                     ("area", "LocalityOrArea"), ("city", "CityOrTownOrDistrict")):
        if D.get(key):
            doc.put(f"{A}.{fld}", D[key][:50], f"Address: {fld}", S)
    if D.get("state") in STATE_CODES:
        doc.put(f"{A}.StateCode", STATE_CODES[D["state"]], "State code", S, D["state"])
    doc.put(f"{A}.CountryCode", "91")
    if re.fullmatch(r"[1-9]\d{5}", D.get("pin", "")):
        doc.put(f"{A}.PinCode", int(D["pin"]), "PIN", S)
    doc.put(f"{A}.CountryCodeMobile", 91)
    if re.fullmatch(r"[1-9]\d{9}", D.get("mobile", "")):
        doc.put(f"{A}.MobileNo", int(D["mobile"]), "Mobile", S)
    if D.get("email"):
        doc.put(f"{A}.EmailAddress", D["email"], "Email", S)
    doc.put(f"{P}.SecondaryAdd", "N")


def due_date(form, sy):
    """Normal due date for this form (from the official schema; ITR-1/2: 31 July, ITR-3/4 without audit: 31 August)."""
    sk = Skeleton(load_schema(form))
    F = "FilingStatus" if form in ("ITR-1", "ITR-4") else "PartA_GEN1.FilingStatus"
    n = sk.node([ROOTS[form]] + F.split(".") + ["ItrFilingDueDate"]) or {}
    m = re.fullmatch(r"(\d{4})(-\d{2}-\d{2})", (n.get("enum") or [""])[0]) or re.fullmatch(r"(\d{4})(-\d{2}-\d{2})", n.get("pattern", ""))
    return f"{sy + 1}{m.group(2)}" if m else f"{sy + 1}-07-31"


def _due_date(doc, F, c):
    n = doc.sk.node([doc.root] + F.split(".") + ["ItrFilingDueDate"]) or {}
    m = re.fullmatch(r"(\d{4})(-\d{2}-\d{2})", (n.get("enum") or [""])[0]) or re.fullmatch(r"(\d{4})(-\d{2}-\d{2})", n.get("pattern", ""))
    return f"{c['sy'] + 1}{m.group(2)}" if m else f"{c['sy'] + 1}-07-31"


def _filing(doc, F, D, c, business):
    FS = "Filing status"
    sec = int(D.get("filing_section") or 11) if (D.get("filing_section") or "11").isdigit() else 11
    doc.put(f"{F}.ReturnFileSec", sec, "Filed under", FS, dict(FILING_SECTIONS).get(str(sec), str(sec)))
    if sec == 13:
        if re.fullmatch(r"\d{15}", D.get("original_ack", "")):
            doc.put(f"{F}.ReceiptNo", D["original_ack"], "Original return acknowledgement", FS)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", D.get("original_date", "")):
            doc.put(f"{F}.OrigRetFiledDate", D["original_date"], "Original return filed on", FS)
    doc.put(f"{F}.ResidentialStatus", "RES", "Residential status", FS, "Resident (the app assumes you lived in India 182+ days)")
    old = c["chosen"] == "old"
    if business:
        doc.put(f"{F}.IncFrmBusOrProf", "Y")
        doc.put(f"{F}.Form10IEAEarlierAYOldRegime", "N")
        doc.put(f"{F}.F10IEACurrAYOldRegime", "Y" if old else "N", "Old regime (Form 10-IEA)?", FS,
                "Old regime needs Form 10-IEA filed before the due date" if old else "New regime")
        if old and D.get("form10iea_date"):
            doc.put(f"{F}.F10IEADateCurrAYOldTax", D["form10iea_date"], "Form 10-IEA date", FS)
        if old and D.get("form10iea_ack", "").isdigit():
            doc.put(f"{F}.F10IEAAckNoCurrAYOldTax", int(D["form10iea_ack"]), "Form 10-IEA acknowledgement", FS)
    else:
        doc.put(f"{F}.OptOutNewTaxRegime", "Y" if old else "N", "Opting out of the new regime?", FS,
                f"{'Old' if old else 'New'} regime (lower tax for you)")
    doc.put(f"{F}.CompDirectorPrvYrFlg", "Y" if D.get("director") == "Y" else "N")
    doc.put(f"{F}.HeldUnlistedEqShrPrYrFlg", "Y" if D.get("unlisted") == "Y" else "N")
    doc.put(f"{F}.AsseseeRepFlg", "N")
    doc.put(f"{F}.ItrFilingDueDate", _due_date(doc, F, c), "Due date", FS)


def _banks(D):
    rows = []
    for i, pre in enumerate(("bank", "bank2", "bank3")):
        acct = D.get(f"{pre}_account") or ""
        if i and not acct:
            continue
        rows.append(_prune({"IFSCCode": D.get(f"{pre}_ifsc", "").upper() or None, "BankName": D.get(f"{pre}_name") or None,
                            "BankAccountNo": acct or None, "AccountType": (D.get(f"{pre}_type") or "SB").upper(),
                            "UseForRefund": "true" if i == 0 else "false"}))
    return rows


def _put_banks(doc, base, D, schedule):
    rows = _banks(D)
    doc.put(f"{base}.BankDtlsFlag", "Y")
    doc.fit(f"{base}.AddtnlBankDetails", rows)
    doc.sheet.append({"schedule": schedule, "field": "Bank accounts", "path": base, "value": D.get("bank_account") or "(enter in Filing details)",
                      "note": f"{len(rows)} account(s); refund to {D.get('bank_ifsc') or '?'}"})


def _loan(D, pre, interest):
    if not D.get(f"{pre}_lender"):
        return None
    return _prune({"LoanTknFrom": "B", "BankOrInstnName": D[f"{pre}_lender"][:125], "LoanAccNoOfBankOrInstnRefNo": (D.get(f"{pre}_loan_account") or D.get(f"{pre}_account") or None),
                   "DateofLoan": D.get(f"{pre}_loan_date") or D.get(f"{pre}_date") or None, "TotalLoanAmt": R(D.get(f"{pre}_loan_amount") or D.get(f"{pre}_amount") or 0),
                   "LoanOutstndngAmt": R(D.get(f"{pre}_loan_outstanding") or D.get(f"{pre}_outstanding") or 0), "InterestUs24B": R(interest)})


def _hp_rows(c, D):
    """Schedule HP / PropertyDetails rows (same layout in all four forms)."""
    hp = c["profile"].get("house") or {}
    rows = []
    self_int = num(hp.get("self_interest")) if c["chosen"] == "old" else 0.0
    if num(hp.get("self_interest")):
        allowed = min(self_int, 200000)
        loan = _loan(D, "hp1", allowed)
        rows.append(("hp1", "S", 0, 0, allowed, loan))
    if num(hp.get("let_rent")) or num(hp.get("let_interest")):
        li = num(hp.get("let_interest"))
        rows.append(("hp2", "L", num(hp.get("let_rent")), num(hp.get("let_municipal")), li, _loan(D, "hp2", li)))
    out = []
    for i, (pre, kind, rent, tax, interest, loan) in enumerate(rows, 1):
        share = num(D.get(f"{pre}_share")) or 100.0
        bal = max(0.0, rent - tax)
        sd30 = 0.30 * bal
        r = {"HPSNo": i,
             "AddressDetailWithZipCode": _prune({"AddrDetail": D.get(f"{pre}_address") or None, "CityOrTownOrDistrict": D.get(f"{pre}_city") or None,
                                                 "StateCode": STATE_CODES.get(D.get(f"{pre}_state", "")) or None, "CountryCode": "91",
                                                 "PinCode": int(D[f"{pre}_pin"]) if re.fullmatch(r"[1-9]\d{5}", D.get(f"{pre}_pin", "")) else None}),
             "PropertyOwner": "SE", "PropCoOwnedFlg": "YES" if share < 100 else "NO", "AsseseeShareProperty": share, "ifLetOut": kind,
             "Rentdetails": {"AnnualLetableValue": R(rent), "RentNotRealized": 0, "LocalTaxes": R(tax), "TotalUnrealizedAndTax": R(tax),
                             "BalanceALV": R(bal), "AnnualOfPropOwned": R(bal), "ThirtyPercentOfBalance": R(sd30), "IntOnBorwCap": R(interest),
                             "TotalDeduct": R(sd30 + interest), "ArrearsUnrealizedRentRcvd": 0, "IncomeOfHP": R(bal - sd30 - interest)}}
        if loan:
            r["Rentdetails"]["Section24B"] = {"Section24BDtls": [loan], "TotalInterestUs24B": R(interest)}
        if kind == "L" and D.get("hp2_tenant"):
            t = {"TenantSNo": 1, "NameofTenant": D["hp2_tenant"][:125]}
            tp = D.get("hp2_tenant_pan", "").upper()
            if re.fullmatch(r"[A-Z]{5}\d{4}[A-Z]", tp):
                t["PANofTenant"] = tp
            elif re.fullmatch(r"[A-Z]{4}\d{5}[A-Z]", tp):
                t["PANTANofTenant"] = tp
            r["TenantDetails"] = [t]
        out.append(r)
    return out


def _ded_totals(res):
    ded_map = {"80C": "Section80C", "80CCD(1B)": "Section80CCD1B", "80CCD(2)": "Section80CCDEmployer", "80D": "Section80D",
               "80DD": "Section80DD", "80DDB": "Section80DDB", "80E": "Section80E", "80EEA": "Section80EEA", "80EEB": "Section80EEB",
               "80G": "Section80G", "80GG": "Section80GG", "80GGC": "Section80GGC", "80U": "Section80U",
               "80TTA": "Section80TTA", "80TTB": "Section80TTB"}
    totals = {}
    for l in res["lines"]:
        if l["section"] == "Deductions" and l["kind"] == "item" and l["amount"] < 0:
            for k, fld in sorted(ded_map.items(), key=lambda kv: -len(kv[0])):
                if l["label"].startswith(k):
                    totals[fld] = totals.get(fld, 0) - l["amount"]
                    break
            else:
                totals["AnyOthSec80CCH"] = totals.get("AnyOthSec80CCH", 0) - l["amount"]
    return totals


DED_NOTES = {"Section80G": "donee details go in Schedule 80G (add them in Incomes → Deductions → donations)",
             "Section80GG": "file Form 10BA on the portal first and enter its acknowledgement number",
             "Section80DD": "keep the disability certificate (Form 10-IA for autism / cerebral palsy / multiple disability)",
             "Section80U": "keep the disability certificate",
             "Section80DDB": "pick the disease in the utility; keep the specialist's prescription",
             "Section80GGC": "paid by bank / UPI only; fill the party details in Schedule 80GGC",
             "AnyOthSec80CCH": "'Any other deduction' from the Deductions card: check it belongs here"}


def _put_via(doc, base_user, base_allowed, c, D):
    VIA = "Schedule VI-A: deductions"
    res = c["res"]
    totals = _ded_totals(res)
    for fld, v in totals.items():
        doc.put(f"{base_user}.{fld}", R(v), fld.replace("Section", "Section "), VIA, DED_NOTES.get(fld))
        doc.put(f"{base_allowed}.{fld}", R(v), show=False)
    if "Section80DDB" in totals:
        for base in (base_user, base_allowed):
            doc.put(f"{base}.Section80DDBUsrType", "2" if (c["profile"].get("deductions") or {}).get("ddb_senior") else "1", show=False)
    if "Section80GG" in totals and D.get("form10ba_ack"):
        doc.put(f"{base_user}.Form10BAAckNum", D["form10ba_ack"][:15], "Form 10BA acknowledgement", VIA)
    doc.put(f"{base_user}.TotalChapVIADeductions", R(res["deductions"]))
    doc.put(f"{base_allowed}.TotalChapVIADeductions", R(res["deductions"]), "Total deductions", VIA)
    return totals


def _donee(r):
    cash = num(r.get("cash"))
    other = max(0.0, num(r.get("amount")) - cash)
    eligible = other + (cash if cash <= 2000 else 0)
    pin = str(r.get("pin") or "")
    return _prune({"DoneeWithPanName": (r.get("name") or "")[:125] or None, "DoneePAN": (r.get("pan") or "").upper() or None,
                   "AddressDetail": _prune({"AddrDetail": r.get("address") or None, "CityOrTownOrDistrict": r.get("city") or None,
                                            "StateCode": STATE_CODES.get(r.get("state") or "") or None,
                                            "PinCode": int(pin) if re.fullmatch(r"[1-9]\d{5}", pin) else None}),
                   "DonationAmtCash": R(cash), "DonationAmtOtherMode": R(other), "DonationAmt": R(cash + other),
                   "EligibleDonationAmt": R(eligible if r.get("kind") != "50" else eligible * 0.5)}), cash, other


def _put_80g(doc, c):
    rows = [r for r in (c["profile"].get("donations") or []) if num(r.get("amount"))]
    if not rows:
        return
    groups = {"100": ("Don100Percent", "TotDon100Percent", "TotEligibleDon100Percent"),
              "50": ("Don50PercentNoApprReqd", "TotDon50PercentNoApprReqd", "TotEligibleDon50Percent")}
    out, tc, to, te = {}, 0.0, 0.0, 0.0
    for kind, (key, tot, el) in groups.items():
        dn = [_donee(r) for r in rows if (r.get("kind") or "100") == kind]
        if not dn:
            continue
        cash, other = sum(x[1] for x in dn), sum(x[2] for x in dn)
        elig = sum(x[0]["EligibleDonationAmt"] for x in dn)
        out[key] = {"DoneeWithPan": [x[0] for x in dn], f"{tot}Cash": R(cash), f"{tot}OtherMode": R(other), tot: R(cash + other), el: R(elig)}
        tc, to, te = tc + cash, to + other, te + elig
    out.update(TotalDonationsUs80GCash=R(tc), TotalDonationsUs80GOtherMode=R(to), TotalDonationsUs80G=R(tc + to), TotalEligibleDonationsUs80G=R(te))
    doc.section("Schedule80G")
    doc.fit("Schedule80G", out)
    doc.sheet.append({"schedule": "Schedule 80G", "field": f"{len(rows)} donation(s)", "path": "Schedule80G", "value": R(te),
                      "note": "eligible amount before the 10% limit on 50% donations"})


def _put_80e(doc, c, D, totals):
    v = totals.get("Section80E")
    if not v:
        return
    loan = _loan({**D, "el_lender": D.get("el_lender")}, "el", v)
    if loan:
        loan.pop("InterestUs24B", None)
        loan["Interest80E"] = R(v)
    doc.section("Schedule80E")
    doc.fit("Schedule80E", {"Schedule80EDtls": [loan] if loan else [], "TotalInterest80E": R(v)})
    if not loan:
        doc.sheet.append({"schedule": "Schedule 80E", "field": "Education-loan details", "path": "Schedule80E", "value": R(v),
                          "note": "add the lender and loan account in Filing details → Education loan"})


def _tds_entries(c):
    out = []
    for r in c["profile"].get("tds_entries") or []:
        if not num(r.get("tds")):
            continue
        out.append({"name": (r.get("name") or "")[:125], "tan": (r.get("tan") or "").upper(), "section": r.get("section") or "94A",
                    "amount": num(r.get("amount")), "tds": num(r.get("tds"))})
    return out


def _it_rows(payments):
    rows = []
    for p in sorted(payments, key=lambda p: p["pay_date"]):
        ref = re.sub(r"\D", "", str(p.get("reference") or ""))
        rows.append(_prune({"BSRCode": ref[:7] if len(ref) >= 20 else None, "DateDep": p["pay_date"],
                            "SrlNoOfChaln": int(ref[-5:]) if len(ref) >= 20 else None, "Amt": R(p["amount"])}))
    return rows


def _verification(doc, D, c):
    full_name = " ".join(x for x in (D.get("first_name"), D.get("middle_name"), D.get("last_name")) if x)
    if full_name:
        doc.put("Verification.Declaration.AssesseeVerName", full_name.upper(), "Name (verification)", "Verification")
    if D.get("father_name"):
        doc.put("Verification.Declaration.FatherName", D["father_name"].upper(), "Father's name", "Verification")
    if c["pan"]:
        doc.put("Verification.Declaration.AssesseeVerPAN", c["pan"])
    doc.put("Verification.Capacity", "S")
    doc.put("Verification.Date", c["today"].isoformat())
    if D.get("place"):
        doc.put("Verification.Place", D["place"], "Place", "Verification")


def _norm_name(x):
    x = re.sub(r"[^a-z0-9 ]", " ", (x or "").lower())
    x = re.sub(r"\b(private|pvt|limited|ltd|llp|inc|the|india|co|company)\b", " ", x)
    return " ".join(x.split())


def _employers(b, D, sp, tds_salary):
    """One row per employer: each Form 16 certificate, plus the current employer when the rest of the year comes
    from payslips. Address / type come from Filing details (matched by TAN, then by name)."""
    slots = []
    for pre in ("employer", "employer2", "employer3"):
        slots.append({"name": D.get(f"{pre}_name") or "", "tan": (D.get(f"{pre}_tan") or "").upper(), "address": D.get(f"{pre}_address"),
                      "city": D.get(f"{pre}_city"), "state": D.get(f"{pre}_state"), "pin": D.get(f"{pre}_pin"), "slot": pre})
    derived = b.get("derived") or {}
    certs = derived.get("employers") or []
    used = set()

    def pick(name, tan):
        for j, sl in enumerate(slots):
            if j not in used and tan and sl["tan"] == tan:
                return j
        for j, sl in enumerate(slots):
            if j not in used and name and sl["name"] and _norm_name(sl["name"]) == _norm_name(name):
                return j
        return None

    rows = []
    for e in certs:
        j = pick(e.get("employer"), (e.get("tan") or "").upper())
        rows.append({"e": e, "j": j, "matched": j is not None})
        if j is not None:
            used.add(j)
    rest = derived.get("source") == "mixed" or not certs
    # unmatched certificates take free slots: empty ones first; the main 'Employer' slot is kept for payslips if needed
    for r in rows:
        if r["j"] is None:
            free = [j for j in range(len(slots)) if j not in used and not (rest and j == 0)]
            free.sort(key=lambda j: bool(slots[j]["name"] or slots[j]["tan"]))
            if free:
                r["j"] = free[0]
                used.add(free[0])
    out = []
    for r in rows:
        e, sl = r["e"], (slots[r["j"]] if r["j"] is not None else {})
        name = (sl.get("name") if r["matched"] else e.get("employer") or sl.get("name")) or e.get("employer") or ""
        out.append({**sl, "name": name, "tan": (e.get("tan") or sl.get("tan") or "").upper(), "gross": num(e["gross"]),
                    "perq": num(e["perquisites"]), "tds": num(e["tds"]), "period": (e.get("period_from"), e.get("period_to"))})
    if rest:
        sl = slots[0] if 0 not in used else next((slots[j] for j in range(len(slots)) if j not in used), {})
        g = sp["gross"] - sum(o["gross"] for o in out)
        q = sp["perq"] - sum(o["perq"] for o in out)
        t = tds_salary - sum(o["tds"] for o in out)
        if g > 0.5 or q > 0.5 or t > 0.5 or not out:
            out.append({**sl, "gross": max(0.0, g), "perq": max(0.0, q), "tds": max(0.0, t), "period": (None, None)})
    elif out and abs((sp["gross"] + sp["perq"]) - sum(o["gross"] + o["perq"] for o in out)) > 1:
        # salary figures were edited by hand: keep the per-employer split but scale it to the total used in the calculation
        k = (sp["gross"] + sp["perq"]) / max(1.0, sum(o["gross"] + o["perq"] for o in out))
        for o in out:
            o["gross"], o["perq"] = o["gross"] * k, o["perq"] * k
    tot = sum(o["gross"] + o["perq"] for o in out) or 1.0
    for o in out:
        o["share"] = (o["gross"] + o["perq"]) / tot
    return out


def _addr(o):
    a = {"AddrDetail": o.get("address") or None, "CityOrTownOrDistrict": o.get("city") or None,
         "StateCode": STATE_CODES.get(o.get("state") or "") or None}
    if re.fullmatch(r"[1-9]\d{5}", o.get("pin") or ""):
        a["PinCode"] = int(o["pin"])
    return a


def _tds1_rows(emps, sal_income):
    return [_prune({"EmployerOrDeductorOrCollectDetl": _prune({"TAN": o["tan"] if re.fullmatch(r"[A-Z]{4}\d{5}[A-Z]", o.get("tan") or "") else None,
                                                               "EmployerOrDeductorOrCollecterName": (o.get("name") or "")[:125] or None}),
                    "IncChrgSal": R(sal_income * o["share"]), "TotalTDSSal": R(o["tds"])}) for o in emps if o["tds"] > 0.5]


def _salary_parts(res):
    gross = res["lines"][0]["amount"] if res["lines"] and res["lines"][0]["section"] == "Salary" else 0
    return {"gross": gross, "perq": num(res.get("rsu_perquisite")), "hra_ex": -_line(res, "HRA exemption"),
            "other_ex": -_line(res, "LTA exemption") - _line(res, "Other exempt allowances"),
            "std": -_line(res, "Standard deduction"), "pt": -_line(res, "Professional tax"), "income": num(res.get("salary_income"))}


def build(b, details, today=None):
    today = today or date.today()
    D = _details(details)
    form, form_reason, form_info = choose_form(b, D)
    if form in ("ITR-1", "ITR-4"):
        return build_simple(b, D, form, form_reason, form_info, today)
    doc, c = _start(b, D, form, today)
    sk, root, rules, fy, sy = c["sk"], c["root"], c["rules"], c["fy"], c["sy"]
    chosen, res, profile, pan = c["chosen"], c["res"], c["profile"], c["pan"]
    schema_fy, year_note = c["schema_fy"], c["year_note"]
    _personal(doc, "PartA_GEN1.PersonalInfo", D, c)
    _filing(doc, "PartA_GEN1.FilingStatus", D, c, business=form == "ITR-3")

    # -- Schedule S (salary)
    gross = res["lines"][0]["amount"] if res["lines"] and res["lines"][0]["section"] == "Salary" else 0
    perq = num(res.get("rsu_perquisite"))
    hra_ex = -_line(res, "HRA exemption")
    other_ex = -_line(res, "LTA exemption") - _line(res, "Other exempt allowances")
    std = -_line(res, "Standard deduction")
    pt = -_line(res, "Professional tax")
    sal_income = num(res.get("salary_income"))
    if gross or perq:
        SS = "Schedule S: salary"
        emps = _employers(b, D, {"gross": gross, "perq": perq}, b["taxes_paid"]["tds_salary"])
        c["employers"] = emps
        sal_rows = []
        for i, o in enumerate(emps):
            emp = {"NameOfEmployer": (o.get("name") or "")[:125] or None, "NatureOfEmployment": "OTH", "AddressDetail": _addr(o),
                   "Salarys": {"GrossSalary": R(o["gross"] + o["perq"]), "Salary": R(o["gross"]), "ValueOfPerquisites": R(o["perq"]),
                               "ProfitsinLieuOfSalary": 0, "IncomeNotified89A": 0, "IncomeNotifiedOther89A": 0}}
            if re.fullmatch(r"[A-Z]{4}\d{5}[A-Z]", o.get("tan") or ""):
                emp["TANofEmployer"] = o["tan"]
            if o["perq"] > 0.5:
                emp["Salarys"]["NatureOfPerquisites"] = {"OthersIncDtls": [{"NatureDesc": "OTH", "OthNatOfInc": "RSU / ESPP / other perquisites", "OthAmount": R(o["perq"])}]}
            sal_rows.append(_prune(emp))
            tag = f" ({i + 1} of {len(emps)})" if len(emps) > 1 else ""
            per = f"{o['period'][0]} to {o['period'][1]}" if o["period"][0] else ""
            doc.sheet += [
                {"schedule": SS, "field": f"Employer{tag}", "path": f"ScheduleS.Salaries[{i}].NameOfEmployer",
                 "value": o.get("name") or "(enter in Filing details)", "note": " · ".join(x for x in (o.get("tan"), per) if x)},
                {"schedule": SS, "field": f"Salary as per 17(1){tag}", "path": "…Salarys.Salary", "value": R(o["gross"]), "note": "basic, allowances, bonus"},
                {"schedule": SS, "field": f"Value of perquisites 17(2){tag}", "path": "…Salarys.ValueOfPerquisites", "value": R(o["perq"]), "note": "RSU / ESPP perquisite"},
                {"schedule": SS, "field": f"Gross salary{tag}", "path": "…Salarys.GrossSalary", "value": R(o["gross"] + o["perq"]), "note": ""},
            ]
        doc.put("ScheduleS.Salaries", sal_rows)
        doc.put("ScheduleS.TotalGrossSalary", R(gross + perq), "Total gross salary", SS)
        doc.put("ScheduleS.AllwncExtentExemptUs10", R(hra_ex + other_ex), "Exempt allowances (Sec 10)", SS, "HRA etc. (old regime)")
        if hra_ex:
            doc.put("ScheduleS.AllwncExemptUs10.AllwncExemptUs10Dtls", [{"SalNatureDesc": "10(13A)", "SalOthAmount": R(hra_ex)}])
        doc.put("ScheduleS.NetSalary", R(gross + perq - hra_ex - other_ex), "Net salary", SS)
        doc.put("ScheduleS.DeductionUS16", R(std + pt), "Deductions u/s 16", SS)
        doc.put("ScheduleS.DeductionUnderSection16ia", R(std), "Standard deduction 16(ia)", SS)
        doc.put("ScheduleS.EntertainmntalwncUs16ii", 0)
        doc.put("ScheduleS.ProfessionalTaxUs16iii", R(pt), "Professional tax 16(iii)", SS)
        doc.put("ScheduleS.TotIncUnderHeadSalaries", R(sal_income), "Income under head Salaries", SS)

    # -- capital gains
    cg = res["cg"]
    trades = [t for t in b["trades"] if not t["type"].startswith("business")]
    pieces = _fy_pieces(b)
    t111a = [t for t in trades if t["type"] == "stcg_111a"]
    t112a = [t for t in trades if t["type"] == "ltcg_112a"]
    st_slab_sale = sum(t["sell_value"] for t in trades if t["type"] == "stcg_slab") + sum(p["proceeds_inr"] for p in pieces if p["term"] == "STCG")
    st_slab_cost = sum(t["cost"] for t in trades if t["type"] == "stcg_slab") + sum(p["cost_inr"] for p in pieces if p["term"] == "STCG")
    st_slab_exp = sum(t.get("expenses") or 0 for t in trades if t["type"] == "stcg_slab") + sum(p["fees_inr"] for p in pieces if p["term"] == "STCG")
    lt_oth_sale = sum(t["sell_value"] for t in trades if t["type"] == "ltcg_112") + sum(p["proceeds_inr"] for p in pieces if p["term"] == "LTCG")
    lt_oth_cost = sum(t["cost"] for t in trades if t["type"] == "ltcg_112") + sum(p["cost_inr"] for p in pieces if p["term"] == "LTCG")
    lt_oth_exp = sum(t.get("expenses") or 0 for t in trades if t["type"] == "ltcg_112") + sum(p["fees_inr"] for p in pieces if p["term"] == "LTCG")
    CG = "Schedule CG: capital gains"
    if t111a:
        sale, cost, exp = (sum(t[k] or 0 for t in t111a) for k in ("sell_value", "cost", "expenses"))
        doc.put("ScheduleCGFor23.ShortTermCapGainFor23.EquityMFonSTT", [{"MFSectionCode": "1A", "EquityMFonSTTDtls": {
            "FullConsideration": R(sale), "DeductSec48": {"AquisitCost": R(cost), "ImproveCost": 0, "ExpOnTrans": R(exp), "TotalDedn": R(cost + exp)},
            "BalanceCG": R(sale - cost - exp), "LossSec94of7Or94of8": 0, "CapgainonAssets": R(sale - cost - exp)}}])
        doc.sheet.append({"schedule": CG, "field": "A2: STCG on listed shares / equity MFs (111A, STT paid)", "path": "ShortTermCapGainFor23.EquityMFonSTT",
                          "value": R(sale - cost - exp), "note": f"sale {R(sale):,} − cost {R(cost):,} − expenses {R(exp):,}; {len(t111a)} trade(s)"})
    if st_slab_sale or st_slab_cost:
        base = "ScheduleCGFor23.ShortTermCapGainFor23.SaleOnOtherAssets"
        bal = st_slab_sale - st_slab_cost - st_slab_exp
        for k, v in (("FullValueConsdOthUnqshr", st_slab_sale), ("FullConsideration", st_slab_sale), ("DeductSec48.AquisitCost", st_slab_cost),
                     ("DeductSec48.ImproveCost", 0), ("DeductSec48.ExpOnTrans", st_slab_exp), ("DeductSec48.TotalDedn", st_slab_cost + st_slab_exp),
                     ("BalanceCG", bal), ("CapgainonAssets", bal)):
            doc.put(f"{base}.{k}", R(v))
        doc.sheet.append({"schedule": CG, "field": "A5: STCG on other assets (RSU / foreign shares, debt funds), slab rate", "path": base,
                          "value": R(bal), "note": f"sale {R(st_slab_sale):,} − cost {R(st_slab_cost):,} − expenses {R(st_slab_exp):,}"})
    if t112a:
        bal112a = sum(t["gain"] for t in t112a)
        doc.put("ScheduleCGFor23.LongTermCapGain23.SaleOfEquityShareUs112A.BalanceCG", R(bal112a))
        doc.put("ScheduleCGFor23.LongTermCapGain23.SaleOfEquityShareUs112A.CapgainonAssets", R(bal112a))
        doc.sheet.append({"schedule": CG, "field": "B4: LTCG on listed shares / equity MFs (112A)", "path": "LongTermCapGain23.SaleOfEquityShareUs112A",
                          "value": R(bal112a), "note": f"from Schedule 112A ({len(t112a)} rows; import the 112A CSV)"})
    if lt_oth_sale or lt_oth_cost:
        base = "ScheduleCGFor23.LongTermCapGain23.SaleofAssetNADtls.SaleofAssetNA"
        bal = lt_oth_sale - lt_oth_cost - lt_oth_exp
        for k, v in (("FullValueConsdOthUnqshr", lt_oth_sale), ("FullConsideration", lt_oth_sale), ("DeductSec48.AquisitCost", lt_oth_cost),
                     ("DeductSec48.ImproveCost", 0), ("DeductSec48.ExpOnTrans", lt_oth_exp), ("DeductSec48.TotalDedn", lt_oth_cost + lt_oth_exp),
                     ("BalanceCG", bal), ("DeductionUs54F", 0), ("CapgainonAssets", bal)):
            doc.put(f"{base}.{k}", R(v))
        doc.sheet.append({"schedule": CG, "field": "B9: LTCG on other assets (RSU / foreign shares held > 24 months), 12.5%", "path": base,
                          "value": R(bal), "note": f"sale {R(lt_oth_sale):,} − cost {R(lt_oth_cost):,} − expenses {R(lt_oth_exp):,}"})
    manual_cg = [d for d in profile.get("dated", []) if d.get("source") not in ("broker", "broker_div", "ais") and d.get("type") in ("stcg_111a", "ltcg_112a", "stcg_slab", "ltcg_112")]
    if manual_cg:
        doc.sheet.append({"schedule": CG, "field": "Gains you typed in (Incomes tab)", "path": "", "value": R(sum(d["amount"] for d in manual_cg)),
                          "note": "only the gain is known: enter sale value and cost in the utility"})
    st_total = num(cg.get("stcg_111a")) + num(cg.get("stcg_slab"))
    lt_total = num(cg.get("ltcg_112a")) + num(cg.get("ltcg_112"))
    doc.put("ScheduleCGFor23.ShortTermCapGainFor23.TotalSTCG", R(st_total), "Total short-term gains (after set-off)", CG)
    doc.put("ScheduleCGFor23.LongTermCapGain23.TotalLTCG", R(lt_total), "Total long-term gains (after set-off)", CG)
    doc.put("ScheduleCGFor23.SumOfCGIncm", R(st_total + lt_total))
    doc.put("ScheduleCGFor23.TotScheduleCGFor23", R(st_total + lt_total), "Total capital gains", CG)
    # 234C accrual ranges
    buckets = {k: {"Upto15Of6": 0, "Upto15Of9": 0, "Up16Of9To15Of12": 0, "Up16Of12To15Of3": 0, "Up16Of3To31Of3": 0}
               for k in ("st20", "stapp", "lt")}
    remap = {"Up16Of6To15Of9": "Upto15Of9"}
    for t in trades:
        k = "st20" if t["type"] == "stcg_111a" else "stapp" if t["type"] == "stcg_slab" else "lt"
        bk = remap.get(_date_bucket(t["sell_date"], sy), _date_bucket(t["sell_date"], sy))
        buckets[k][bk] += max(0, t["gain"])
    for p in pieces:
        k = "stapp" if p["term"] == "STCG" else "lt"
        bk = remap.get(_date_bucket(p["sale_date"], sy), _date_bucket(p["sale_date"], sy))
        buckets[k][bk] += max(0, p["gain_inr"])
    for k, node in (("st20", "ShortTermUnder20Per"), ("stapp", "ShortTermUnderAppRate"), ("lt", "LongTermUnder12_5Per")):
        for rk, v in buckets[k].items():
            doc.put(f"ScheduleCGFor23.AccruOrRecOfCG.{node}.DateRange.{rk}", R(v))

    # -- Schedule 112A, row by row
    rows112a = []
    for t in t112a:
        be = (t.get("buy_date") or "9999") <= "2018-01-31"
        qty = num(t["qty"]) or 1
        fmv_total = num(t.get("fmv_value")) if be else 0
        col9 = min(fmv_total, t["sell_value"]) if be else 0
        col8 = num(t["buy_value"])
        col7 = max(col8, col9)
        exp = num(t.get("expenses"))
        isin = (t.get("isin") or "").upper()
        rows112a.append({"ShareOnOrBefore": "BE" if be else "AE", "ISINCode": isin if re.fullmatch(r"IN[0-9A-Z]{10}", isin) else "INNOTREQUIRD",
                         "ShareUnitName": (t.get("name") or "Share")[:100], "NumSharesUnits": round(qty, 3),
                         "SalePricePerShareUnit": round(t["sell_value"] / qty, 4), "TotSaleValue": R(t["sell_value"]),
                         "CostAcqWithoutIndx": R(col7), "AcquisitionCost": round(col8, 2), "LTCGBeforelowerB1B2": R(col9),
                         "FairMktValuePerShareunit": round(fmv_total / qty, 4) if be else 0, "TotFairMktValueCapAst": R(fmv_total),
                         "ExpExclCnctTransfer": round(exp, 2), "TotalDeductions": R(col7 + exp), "Balance": R(t["sell_value"] - col7 - exp)})
    row_node = sk.node([root, "Schedule112A", "Schedule112ADtls"])
    if row_node is not None and "items" in row_node:
        row_node = sk.res(row_node["items"])
    if rows112a and row_node is not None and "LTCGBeforelowerB1B2" not in row_node.get("properties", {}):
        alt = next((k for k in row_node.get("properties", {}) if k.startswith("LTCGBeforelower")), None)
        for r in rows112a:
            r[alt] = r.pop("LTCGBeforelowerB1B2")
    if rows112a:
        doc.section("Schedule112A")
        doc.put("Schedule112A.Schedule112ADtls", rows112a)
        tot = lambda k: sum(num(r[k]) for r in rows112a)
        for k, src in (("SaleValue112A", "TotSaleValue"), ("CostAcqWithoutIndx112A", "CostAcqWithoutIndx"), ("AcquisitionCost112A", "AcquisitionCost"),
                       ("LTCGBeforelowerB1B2112A", next(k for k in rows112a[0] if k.startswith("LTCGBeforelower"))), ("FairMktValueCapAst112A", "TotFairMktValueCapAst"),
                       ("ExpExclCnctTransfer112A", "ExpExclCnctTransfer"), ("Deductions112A", "TotalDeductions"), ("Balance112A", "Balance"),
                       ("TotalBalance112A", "Balance")):
            doc.put(f"Schedule112A.{k}", R(tot(src)))
        doc.sheet.append({"schedule": "Schedule 112A", "field": f"{len(rows112a)} share / fund sales", "path": "Schedule112A",
                          "value": R(tot("Balance")), "note": f"sale {R(tot('TotSaleValue')):,} − cost {R(tot('TotalDeductions')):,}; import CSV_112A.csv"})

    # -- Schedule OS
    oth = profile.get("other", {})
    sav, fd, oi = num(oth.get("savings_interest")), num(oth.get("fd_interest")), num(oth.get("other_income"))
    divs = num(res.get("dividends"))
    OS = "Schedule OS: other sources"
    O = "ScheduleOS.IncOthThanOwnRaceHorse"
    doc.ensure(["ScheduleOS", "IncOthThanOwnRaceHorse"])
    doc.put(f"{O}.DividendGross", R(divs), "Dividends (gross)", OS, "Indian + foreign")
    doc.put(f"{O}.DividendOthThan22e", R(divs))
    doc.put(f"{O}.InterestGross", R(sav + fd))
    doc.put(f"{O}.IntrstFrmSavingBank", R(sav), "Savings bank interest", OS)
    doc.put(f"{O}.IntrstFrmTermDeposit", R(fd), "Deposit interest", OS)
    doc.put(f"{O}.AnyOtherIncome", R(oi), "Any other income", OS)
    gos = sav + fd + divs + oi
    doc.put(f"{O}.GrossIncChrgblTaxAtAppRate", R(gos))
    doc.put(f"{O}.BalanceNoRaceHorse", R(gos))
    doc.put("ScheduleOS.TotOthSrcNoRaceHorse", R(gos))
    doc.put("ScheduleOS.IncChargeable", R(num(res.get("other_sources"))), "Income from other sources", OS)
    dv_b = {"Upto15Of6": 0, "Up16Of6To15Of9": 0, "Up16Of9To15Of12": 0, "Up16Of12To15Of3": 0, "Up16Of3To31Of3": 0}
    fy_divs = [(r["date"], r["amount"]) for r in b["inr_income"]] + [
        (d["pay_date"], d.get("gross_inr") or 0) for d in b["analysis"].get("dividends", []) if rules["start"] <= d["pay_date"] <= rules["end"]]
    for d, a in fy_divs:
        dv_b[_date_bucket(d, sy)] += num(a)
    for rk, v in dv_b.items():
        doc.put(f"ScheduleOS.DividendIncUs115BBDA.DateRange.{rk}", R(v))

    # -- ITR-3: business income (own business / freelancing + trading)
    if form == "ITR-3":
        BP = "Schedule BP: business"
        spec = num((profile.get("business") or {}).get("speculative"))
        trade_ns = num((profile.get("business") or {}).get("non_speculative"))
        own = own_business(profile.get("biz"))
        biz = profile.get("biz") or {}
        biz_trades = [t for t in b["trades"] if t["type"].startswith("business")]
        turnover = sum(abs(t["gain"]) for t in biz_trades)
        presum = own["income"] if own["presumptive"] else 0.0
        actual = own["income"] if own["kind"] == "actual" else 0.0
        if own["kind"]:
            code = biz.get("code") or ("16019_1" if own["kind"] == "44ADA" else "09028")
            doc.fit("PartA_GEN2.NatOfBus.NatureOfBusiness", [_prune({"Code": code.split("_")[0], "TradeName1": (biz.get("name") or "")[:75] or None})])
        if own["presumptive"]:
            nb = [_prune({"NameOfBusiness": (biz.get("name") or "Own business")[:75], ("CodeADA" if own["kind"] == "44ADA" else "CodeAD"): biz.get("code") or None})]
            if own["kind"] == "44ADA":
                doc.fit("PARTA_PL.NatOfBus44ADA", nb)
                doc.fit("PARTA_PL.PersumptiveInc44ADA", {"GrsReceipt": R(own["receipts"]), "GrsTrnOverBank44ADA": R(own["receipts"] - own["cash"]),
                                                         "GrsTotalTrnOverInCash44ADA": R(own["cash"]), "TotPersumptiveInc44ADA": R(presum)})
            else:
                doc.fit("PARTA_PL.NatOfBus44AD", nb)
                doc.fit("PARTA_PL.PersumptiveInc44AD", {"GrsTrnOverOrReceipt": R(own["receipts"]), "GrsTrnOverBank": R(own["receipts"] - own["cash"]),
                                                        "GrsTotalTrnOverInCash": R(own["cash"]), "PersumptiveInc44AD6Per": R(0.06 * (own["receipts"] - own["cash"])),
                                                        "PersumptiveInc44AD8Per": R(0.08 * own["cash"]), "TotPersumptiveInc44AD": R(presum)})
            doc.sheet.append({"schedule": BP, "field": f"Presumptive income u/s {own['kind']}", "path": "PARTA_PL.PersumptiveInc" + own["kind"],
                              "value": R(presum), "note": own["note"]})
        prof = (biz.get("code") or "")[:2] in ("14", "16", "18", "20")
        nb_rec = (own["receipts"] if own["kind"] == "actual" else 0.0)
        pl = {"GrossReceipt": R(turnover + (0 if prof else nb_rec)), "GrsRcptAccPayeeOrBankMode": R(turnover + (0 if prof else nb_rec - own["cash"])),
              "GrsRcptOtherMode": R(0 if prof else (own["cash"] if own["kind"] == "actual" else 0)), "GrossProfit": R(trade_ns + (0 if prof else actual)),
              "Expenses": R(0 if prof else own["expenses"]), "NetProfit": R(trade_ns + (0 if prof else actual)),
              "GrossReceiptPrf": R(nb_rec if prof else 0), "GrsRcptAccPayeeOrBankModePrf": R(nb_rec - own["cash"] if prof else 0),
              "GrsRcptOtherModePrf": R(own["cash"] if prof and own["kind"] == "actual" else 0), "GrossProfitPrf": R(actual if prof else 0),
              "ExpensesPrf": R(own["expenses"] if prof else 0), "NetProfitPrf": R(actual if prof else 0),
              "TotBusinessProfession": R(trade_ns + actual)}
        for k, v in pl.items():
            doc.put(f"PARTA_PL.NoBooksOfAccPL.{k}", v)
        if turnover:
            doc.sheet.append({"schedule": BP, "field": "Trading turnover (sum of absolute profits / losses)", "path": "PARTA_PL.NoBooksOfAccPL",
                              "value": R(turnover), "note": "for F&O add premium received on options sold; check with your broker's tax P&L"})
        if own["kind"] == "actual":
            doc.sheet.append({"schedule": BP, "field": "Business / freelance: receipts − expenses (no books)", "path": "PARTA_PL.NoBooksOfAccPL",
                              "value": R(actual), "note": own["note"]})
        doc.put("PARTA_PL.TurnverFrmSpecActivity", R(sum(abs(t["gain"]) for t in biz_trades if t["type"] == "business_spec")))
        doc.put("PARTA_PL.NetIncomeFrmSpecActivity", R(spec), "Net income from speculative activity (intraday)", BP)
        nonspec_all = trade_ns + own["income"]
        doc.put("ITR3ScheduleBP.BusinessIncOthThanSpec.ProfBfrTaxPL", R(nonspec_all))
        doc.put("ITR3ScheduleBP.BusinessIncOthThanSpec.PLUs44sChapXIIG", R(presum))
        doc.put("ITR3ScheduleBP.BusinessIncOthThanSpec.NetPLAftAdjBusOthThanSpec", R(nonspec_all))
        doc.put("ITR3ScheduleBP.SpecBusinessInc.NetPLFrmSpecBus", R(spec))
        doc.put("ITR3ScheduleBP.SpecBusinessInc.AdjustedPLFrmSpecuBus", R(spec))
        doc.put("ITR3ScheduleBP.IncChrgUnHdProftGain", R(max(0, num(res.get("business_income")))), "Income under 'Business'", BP)
        doc.put("PartA_GEN2.AuditInfo.LiableSec44AAflg", "N")
        doc.put("PartA_GEN2.AuditInfo.LiableSec44ABflg", "N")

    # -- Chapter VI-A deductions (old regime) + their schedules
    totals = _put_via(doc, "ScheduleVIA.UsrDeductUndChapVIA", "ScheduleVIA.DeductUndChapVIA", c, D)
    _put_80g(doc, c)
    _put_80e(doc, c, D, totals)

    # -- house property
    hp_rows = _hp_rows(c, D)
    if hp_rows:
        doc.section("ScheduleHP")
        doc.fit("ScheduleHP.PropertyDetails", hp_rows)
        doc.put("ScheduleHP.TotalIncomeChargeableUnHP", R(res.get("hp_income")), "Income from house property", "Schedule HP: house property",
                f"{len(hp_rows)} propert(ies); address / loan details from Filing details")

    # -- set-off schedules (heads after the app's set-off)
    heads = {"Salary": sal_income, "HP": num(res.get("hp_income")), "STCG20Per": num(cg.get("stcg_111a")),
             "STCGAppRate": num(cg.get("stcg_slab")), "LTCG12_5Per": lt_total, "OthSrcExclRaceHorse": num(res.get("other_sources")),
             "BusProfExclSpecProf": max(0, num(res.get("business_income")))}
    for h, v in heads.items():
        doc.put(f"ScheduleCYLA.{h}.IncCYLA.IncOfCurYrUnderThatHead", R(v))
        doc.put(f"ScheduleCYLA.{h}.IncCYLA.IncOfCurYrAfterSetOff", R(v))
        doc.put(f"ScheduleBFLA.{h}.IncBFLA.IncOfCurYrUndHeadFromCYLA", R(v))
        doc.put(f"ScheduleBFLA.{h}.IncBFLA.IncOfCurYrAfterSetOffBFLosses", R(v))
    gti = num(res["gross_total_income"])
    doc.put("ScheduleBFLA.IncomeOfCurrYrAftCYLABFLA", R(gti))

    # -- Schedule SI (special rates)
    SI = "Schedule SI: special-rate income"
    si_rows = []
    if num(cg.get("stcg_111a")):
        si_rows.append({"SecCode": "1A", "SplRatePercent": 20, "SplRateInc": R(cg["stcg_111a"]), "SplRateIncTax": R(res.get("cg_tax_111a") or cg["stcg_111a"] * 0.20)})
    if num(cg.get("ltcg_112a")):
        taxable = max(0.0, num(cg["ltcg_112a"]) - rules["cg"]["ltcg_112a_exempt"])
        si_rows.append({"SecCode": "2A", "SplRatePercent": 12.5, "SplRateInc": R(cg["ltcg_112a"]), "SplRateIncTax": R(taxable * 0.125)})
    if num(cg.get("ltcg_112")):
        si_rows.append({"SecCode": "21", "SplRatePercent": 12.5, "SplRateInc": R(cg["ltcg_112"]), "SplRateIncTax": R(num(cg["ltcg_112"]) * 0.125)})
    if si_rows:
        doc.section("ScheduleSI")
        doc.put("ScheduleSI.SplCodeRateTax", si_rows)
        doc.put("ScheduleSI.TotSplRateInc", sum(r["SplRateInc"] for r in si_rows), "Income at special rates", SI)
        doc.put("ScheduleSI.TotSplRateIncTax", R(res["special_tax"]), "Tax at special rates", SI)

    # -- Part B: total income and tax
    TI = "Part B-TI: total income"
    doc.put("PartB-TI.Salaries", R(sal_income), "Salaries", TI)
    doc.put("PartB-TI.IncomeFromHP", R(res.get("hp_income")), "House property", TI)
    if form == "ITR-3":
        doc.put("PartB-TI.ProfBusGain.ProfGainNoSpecBus", R(max(0, num((profile.get("business") or {}).get("non_speculative")) + own_business(profile.get("biz"))["income"])))
        doc.put("PartB-TI.ProfBusGain.ProfGainSpecBus", R(max(0, num((profile.get("business") or {}).get("speculative")))))
        doc.put("PartB-TI.ProfBusGain.TotProfBusGain", R(max(0, num(res.get("business_income")))), "Business income", TI)
    doc.put("PartB-TI.CapGain.ShortTerm.ShortTerm20Per", R(cg.get("stcg_111a")), "STCG @20% (111A)", TI)
    doc.put("PartB-TI.CapGain.ShortTerm.ShortTermAppRate", R(cg.get("stcg_slab")), "STCG at slab rate", TI)
    doc.put("PartB-TI.CapGain.ShortTerm.TotalShortTerm", R(st_total))
    doc.put("PartB-TI.CapGain.LongTerm.LongTerm12_5Per", R(lt_total), "LTCG @12.5%", TI)
    doc.put("PartB-TI.CapGain.LongTerm.TotalLongTerm", R(lt_total))
    doc.put("PartB-TI.CapGain.ShortTermLongTermTotal", R(st_total + lt_total))
    doc.put("PartB-TI.CapGain.TotalCapGains", R(st_total + lt_total), "Total capital gains", TI)
    doc.put("PartB-TI.IncFromOS.OtherSrcThanOwnRaceHorse", R(res.get("other_sources")))
    doc.put("PartB-TI.IncFromOS.TotIncFromOS", R(res.get("other_sources")), "Other sources", TI)
    doc.put("PartB-TI.TotalTI", R(gti))
    doc.put("PartB-TI.BalanceAfterSetoffLosses", R(gti))
    doc.put("PartB-TI.GrossTotalIncome", R(gti), "Gross total income", TI)
    doc.put("PartB-TI.IncChargeTaxSplRate111A112", R(res["special_income"]))
    doc.put("PartB-TI.DeductionsUnderScheduleVIA", R(res["deductions"]), "Deductions (VI-A)", TI)
    doc.put("PartB-TI.DeductionsUndSchVIADtl.TotDeductUndSchVIA", R(res["deductions"]))
    doc.put("PartB-TI.TotalIncome", R(res["total_income"]), "Total income", TI)
    doc.put("PartB-TI.IncChargeableTaxSplRates", R(res["special_income"]))
    doc.put("PartB-TI.AggregateIncome", R(res["total_income"] - res["special_income"]), "Aggregate income (slab-rate part)", TI)

    TT = "Part B-TTI: tax"
    C = "PartB_TTI.ComputationOfTaxLiability"
    adv = b["adv"]
    normal, special = R(res["normal_tax"]), R(res["special_tax"])
    doc.put(f"{C}.TaxPayableOnTI.TaxAtNormalRatesOnAggrInc", normal, "Tax at normal rates", TT)
    doc.put(f"{C}.TaxPayableOnTI.TaxAtSpecialRates", special, "Tax at special rates", TT)
    doc.put(f"{C}.TaxPayableOnTI.TaxPayableOnTotInc", normal + special)
    doc.put(f"{C}.Rebate87A", R(res["rebate"]), "Rebate 87A", TT)
    doc.put(f"{C}.TaxPayableOnRebate", R(normal + special - res["rebate"]))
    doc.put(f"{C}.SurchargeOnAboveCrore", R(res["surcharge"]))
    doc.put(f"{C}.SurchargeOnAboveCroreBeforeMarginal", R(res["surcharge"]))
    doc.put(f"{C}.TotalSurcharge", R(res["surcharge"]), "Surcharge", TT)
    doc.put(f"{C}.EducationCess", R(res["cess"]), "Health & education cess", TT)
    doc.put(f"{C}.GrossTaxLiability", R(res["total_tax"]), "Gross tax liability", TT)
    doc.put(f"{C}.GrossTaxPayable", R(res["total_tax"]))
    doc.put(f"{C}.GrossTaxPay.TaxInc17", R(res["total_tax"]))
    doc.put(f"{C}.TaxPayAfterCreditUs115JD", R(res["total_tax"]))
    ftc = R(res.get("foreign_tax_credit"))
    doc.put(f"{C}.TaxRelief.Section90", ftc, "Relief u/s 90 (US tax on dividends)", TT)
    doc.put(f"{C}.TaxRelief.TotTaxRelief", ftc)
    doc.put(f"{C}.NetTaxLiability", R(res["net_tax"]), "Net tax liability", TT)
    i234b = R(adv.get("interest_234b_with_current_payments"))
    i234c = R(adv.get("interest_234c_if_no_more_payments"))
    doc.put(f"{C}.IntrstPay.IntrstPayUs234B", i234b, "Interest 234B (estimate)", TT, "the utility recomputes this")
    doc.put(f"{C}.IntrstPay.IntrstPayUs234C", i234c, "Interest 234C (estimate)", TT, "the utility recomputes this")
    doc.put(f"{C}.IntrstPay.TotalIntrstPay", i234b + i234c)
    agg = R(res["net_tax"]) + i234b + i234c
    doc.put(f"{C}.AggregateTaxInterestLiability", agg, "Tax + interest", TT)
    tp = b["taxes_paid"]
    adv_paid = R(sum(num(p["amount"]) for p in b["payments"] if (p.get("kind") or "advance") == "advance"))
    sat_paid = R(sum(num(p["amount"]) for p in b["payments"] if p.get("kind") == "self_assessment"))
    tds = R(tp["tds_salary"] + tp["tds_other"])
    doc.put("PartB_TTI.TaxPaid.TaxesPaid.AdvanceTax", adv_paid, "Advance tax paid", TT)
    doc.put("PartB_TTI.TaxPaid.TaxesPaid.TDS", tds, "TDS", TT, "salary (full year incl. expected) + other")
    doc.put("PartB_TTI.TaxPaid.TaxesPaid.TCS", R(tp["tcs"]), "TCS", TT)
    doc.put("PartB_TTI.TaxPaid.TaxesPaid.SelfAssessmentTax", sat_paid, "Self-assessment tax paid", TT)
    total_paid = adv_paid + tds + R(tp["tcs"]) + sat_paid
    doc.put("PartB_TTI.TaxPaid.TaxesPaid.TotalTaxesPaid", total_paid)
    doc.put("PartB_TTI.TaxPaid.BalTaxPayable", max(0, agg - total_paid), "Balance tax payable", TT)
    doc.put("PartB_TTI.Refund.RefundDue", max(0, total_paid - agg), "Refund due", TT)
    _put_banks(doc, "PartB_TTI.Refund.BankAccountDtls", D, TT)
    has_foreign = bool(b["analysis"]["lots"]) or bool(b["analysis"].get("dividends"))
    doc.put("PartB_TTI.AssetOutIndiaFlag", "YES" if has_foreign else "NO", "Assets outside India?", TT)

    # -- taxes paid schedules
    it_rows = _it_rows(b["payments"])
    if it_rows:
        doc.section("ScheduleIT")
        doc.put("ScheduleIT.TaxPayment", it_rows)
        doc.put("ScheduleIT.TotalTaxPayments", sum(r["Amt"] for r in it_rows), "Advance / self-assessment tax challans", "Schedule IT: tax paid",
                f"{len(it_rows)} challan(s); import CSV_IT.csv")
    if tp["tds_salary"]:
        doc.section("ScheduleTDS1")
        emps = c.get("employers") or _employers(b, D, _salary_parts(res), tp["tds_salary"])
        doc.put("ScheduleTDS1.TDSonSalary", _tds1_rows(emps, sal_income))
        doc.put("ScheduleTDS1.TotalTDSonSalaries", R(tp["tds_salary"]), "TDS on salary", "Schedule TDS1",
                "full year: deducted so far + expected (match Form 16 / AIS before filing)")
    tds2 = [_prune({"TDSCreditName": "S", "TANOfDeductor": e["tan"] or None, "TDSSection": e["section"], "DeductedYr": str(sy),
                    "BroughtFwdTDSAmt": 0, "TaxDeductCreditDtls": {"TaxDeductedOwnHands": R(e["tds"]), "TaxClaimedOwnHands": R(e["tds"])},
                    "GrossAmount": R(e["amount"]), "HeadOfIncome": "BP" if e["section"] in BUSINESS_TDS and form == "ITR-3" else "OS",
                    "AmtCarriedFwd": 0}) for e in _tds_entries(c)]
    if num(tp["tds_other"]) and not tds2:
        doc.sheet.append({"schedule": "Schedule TDS2", "field": "TDS other than salary", "path": "ScheduleTDS2", "value": R(tp["tds_other"]),
                          "note": "add each deductor (name, TAN, section, amount) in Incomes → TDS details so this schedule can be filled"})
    if tds2:
        doc.section("ScheduleTDS2")
        doc.fit("ScheduleTDS2.TDSOthThanSalaryDtls", tds2)
        doc.put("ScheduleTDS2.TotalTDSonOthThanSals", sum(r["TaxDeductCreditDtls"]["TaxClaimedOwnHands"] for r in tds2),
                "TDS other than salary", "Schedule TDS2", f"{len(tds2)} entr(ies) from your TDS details")

    # -- foreign assets / foreign tax credit
    fa = b.get("fa") or {}
    FA = "Schedule FA: foreign assets"
    if fa.get("rows"):
        eq = []
        for r in fa["rows"]:
            eq.append(_prune({"CountryName": "UNITED STATES OF AMERICA", "CountryCodeExcludingIndia": US, "NameOfEntity": r["entity_name"],
                              "AddressOfEntity": r.get("entity_address") or None, "ZipCode": None, "NatureOfEntity": "Company",
                              "InterestAcquiringDate": r["acq_date"], "InitialValOfInvstmnt": R(r["initial_value_inr"]),
                              "PeakBalanceDuringPeriod": R(r["peak_value_inr"]), "ClosingBalance": R(r["closing_value_inr"]),
                              "TotGrossAmtPaidCredited": 0, "TotGrossProceeds": R(r["sale_proceeds_inr"])}))
            m = re.search(r"\b(\d{5})(?:-\d{4})?\s*$", r.get("entity_address") or "")
            if m:
                eq[-1]["ZipCode"] = m.group(1)
        doc.section("ScheduleFA")
        doc.put("ScheduleFA.DtlsForeignEquityDebtInterest", eq)
        doc.sheet.append({"schedule": FA, "field": f"A3: foreign equity ({len(eq)} lot(s), calendar year {fa.get('year')})", "path": "ScheduleFA.DtlsForeignEquityDebtInterest",
                          "value": R(sum(e["ClosingBalance"] for e in eq)), "note": "closing value; peak / initial / proceeds per lot are in the JSON"})
        divs_fa = sum(num(v) for v in (fa.get("dividends_inr") or {}).values())
        if D.get("broker_name"):
            doc.put("ScheduleFA.DtlsForeignCustodialAcc", [_prune({
                "CountryName": "UNITED STATES OF AMERICA", "CountryCodeExcludingIndia": US, "FinancialInstName": D["broker_name"],
                "FinancialInstAddress": D.get("broker_address") or None, "ZipCode": D.get("broker_zip") or None,
                "AccountNumber": D.get("broker_account") or None, "Status": "OWNER", "AccOpenDate": D.get("broker_open_date") or None,
                "PeakBalanceDuringPeriod": 0, "ClosingBalance": 0, "GrossAmtPaidCredited": R(divs_fa), "NatureOfAmount": "D"})])
            doc.sheet.append({"schedule": FA, "field": "A2: custodial account (broker)", "path": "ScheduleFA.DtlsForeignCustodialAcc",
                              "value": D["broker_name"], "note": f"dividends credited {R(divs_fa):,}; add any cash balance yourself"})
    rsu_div_inr = sum(num(d.get("gross_inr")) for d in b["analysis"].get("dividends", []) if rules["start"] <= d["pay_date"] <= rules["end"])
    us_tax = sum(num(d.get("tax_withheld_inr")) for d in b["analysis"].get("dividends", []) if rules["start"] <= d["pay_date"] <= rules["end"])
    foreign_cg = sum(p["gain_inr"] for p in pieces)
    if rsu_div_inr or foreign_cg:
        tin = D.get("foreign_tin") or pan or None
        avg = res["total_tax"] / res["total_income"] if res["total_income"] else 0
        payable_os = rsu_div_inr * avg
        doc.section("ScheduleFSI")
        z = lambda inc=0, paid=0, payable=0, relief=0: {"IncFrmOutsideInd": R(inc), "TaxPaidOutsideInd": R(paid), "TaxPayableinInd": R(payable),
                                                       "TaxReliefinInd": R(relief), "DTAAReliefUs90or90A": "Article 10" if relief else None}
        fsi = {"CountryName": "UNITED STATES OF AMERICA", "CountryCodeExcludingIndia": US, "TaxIdentificationNo": tin,
               "IncFromSal": z(), "IncFromHP": z(), "IncCapGain": z(foreign_cg, 0, 0, 0), "IncOthSrc": z(rsu_div_inr, us_tax, payable_os, ftc),
               "TotalCountryWise": {k: v for k, v in z(rsu_div_inr + foreign_cg, us_tax, payable_os, ftc).items() if k != "DTAAReliefUs90or90A"}}
        doc.put("ScheduleFSI.ScheduleFSIDtls", [_prune(fsi)])
        doc.sheet.append({"schedule": "Schedule FSI / TR: foreign income", "field": "USA: dividends / capital gains", "path": "ScheduleFSI",
                          "value": R(rsu_div_inr + foreign_cg), "note": f"US tax withheld {R(us_tax):,}, relief claimed {ftc:,} (file Form 67 first)"})
        if us_tax:
            doc.section("ScheduleTR1")
            doc.put("ScheduleTR1.ScheduleTR", [_prune({"CountryName": "UNITED STATES OF AMERICA", "CountryCodeExcludingIndia": US, "TaxIdentificationNo": tin,
                                                       "TaxPaidOutsideIndia": R(us_tax), "TaxReliefOutsideIndia": ftc, "ReliefClaimedUsSection": "90"})])
            doc.put("ScheduleTR1.TotalTaxPaidOutsideIndia", R(us_tax))
            doc.put("ScheduleTR1.TotalTaxReliefOutsideIndia", ftc)
            doc.put("ScheduleTR1.TaxReliefOutsideIndiaDTAA", ftc)
            doc.put("ScheduleTR1.TaxReliefOutsideIndiaNotDTAA", 0)
            doc.put("ScheduleTR1.TaxPaidOutsideIndFlg", "YES")

    # -- Schedule AL (income above ₹50 lakh)
    if res["total_income"] > 5000000:
        AL = "Schedule AL: assets & liabilities"
        doc.section("ScheduleAL")
        for key, fld in (("al_bank", "DepositsInBank"), ("al_shares", "SharesAndSecurities"), ("al_insurance", "InsurancePolicies"),
                         ("al_loans", "LoansAndAdvancesGiven"), ("al_cash", "CashInHand"), ("al_jewellery", "JewelleryBullionEtc"),
                         ("al_vehicles", "VehiclYachtsBoatsAircrafts")):
            doc.put(f"ScheduleAL.MovableAsset.{fld}", R(D.get(key) or 0), fld, AL)
        doc.put("ScheduleAL.MovableAsset.ArchCollDrawPaintSulpArt", 0)
        doc.put("ScheduleAL.LiabilityInRelatAssets", R(D.get("al_liability") or 0), "Liabilities", AL)
        if num(D.get("al_immovable")):
            doc.sheet.append({"schedule": AL, "field": "Immovable property", "path": "ScheduleAL.ImmovableDetails", "value": R(D["al_immovable"]),
                              "note": "add the property address in the utility"})

    # -- verification
    _verification(doc, D, c)

    body = _prune(doc.body)
    out = {"ITR": {root: body}}
    validation = validate(out, form, fy != schema_fy)
    return {"form": form, "form_reason": form_reason, "form_info": _info(form_info), "json": out, "sheet": doc.sheet, "validation": validation,
            "employers": c.get("employers") or [], "year_note": year_note, "schema": SCHEMAS[form][0], "csv": csv_files(b, D, rows112a, it_rows, tds2)}


def _info(fi):
    return {k: v for k, v in fi.items() if k != "own_business"}


# ------------------------------------------------------------------ ITR-1 (Sahaj) / ITR-4 (Sugam)
def build_simple(b, D, form, form_reason, form_info, today):
    doc, c = _start(b, D, form, today)
    res, profile, rules, sy = c["res"], c["profile"], c["rules"], c["sy"]
    itr4 = form == "ITR-4"
    _personal(doc, "PersonalInfo", D, c)
    _filing(doc, "FilingStatus", D, c, business=itr4)
    I = "IncomeDeductions" if itr4 else "ITR1_IncomeDeductions"
    INC = "Part B: income"
    sp = _salary_parts(res)
    exempt = sp["hra_ex"] + sp["other_ex"]
    doc.put(f"{I}.Salary", R(sp["gross"]), "Salary as per 17(1)", INC, "basic, allowances, bonus")
    doc.put(f"{I}.PerquisitesValue", R(sp["perq"]), "Value of perquisites 17(2)", INC, "RSU / ESPP perquisite" if sp["perq"] else None)
    doc.put(f"{I}.ProfitsInSalary", 0)
    doc.put(f"{I}.GrossSalary", R(sp["gross"] + sp["perq"]), "Gross salary", INC)
    if exempt:
        doc.fit(f"{I}.AllwncExemptUs10", {"AllwncExemptUs10Dtls": ([{"SalNatureDesc": "10(13A)", "SalOthAmount": R(sp["hra_ex"])}] if sp["hra_ex"] else [])
                                          + ([{"SalNatureDesc": "10(5)", "SalOthAmount": R(sp["other_ex"])}] if sp["other_ex"] else []),
                                          "TotalAllwncExemptUs10": R(exempt)})
        doc.sheet.append({"schedule": INC, "field": "Exempt allowances (Sec 10)", "path": f"{I}.AllwncExemptUs10", "value": R(exempt), "note": "HRA / LTA (old regime)"})
    doc.put(f"{I}.NetSalary", R(sp["gross"] + sp["perq"] - exempt), "Net salary", INC)
    doc.put(f"{I}.DeductionUs16ia", R(sp["std"]), "Standard deduction 16(ia)", INC)
    doc.put(f"{I}.EntertainmentAlw16ii", 0)
    doc.put(f"{I}.EntertainmntalwncUs16ii", 0)
    doc.put(f"{I}.ProfessionalTaxUs16iii", R(sp["pt"]), "Professional tax 16(iii)", INC)
    doc.put(f"{I}.DeductionUs16", R(sp["std"] + sp["pt"]))
    doc.put(f"{I}.IncomeFromSal", R(sp["income"]), "Income from salary", INC)
    # house property
    hp_rows = _hp_rows(c, D)
    if hp_rows:
        doc.fit(f"{I}.PropertyDetails", hp_rows)
    doc.put(f"{I}.TotalIncomeChargeableUnHP", R(res.get("hp_income")), "Income from house property", INC,
            f"{len(hp_rows)} propert(ies)" if hp_rows else None)
    # business (ITR-4)
    own = own_business(profile.get("biz"))
    biz = profile.get("biz") or {}
    if itr4:
        BP = "Schedule BP: presumptive business"
        doc.put(f"{I}.IncomeFromBusinessProf", R(own["income"]), "Income from business / profession", INC, own["note"])
        nb = [_prune({"NameOfBusiness": (biz.get("name") or "Own business")[:75], ("CodeADA" if own["kind"] == "44ADA" else "CodeAD"): biz.get("code") or None,
                      "Description": None})]
        if own["kind"] == "44ADA":
            doc.fit("ScheduleBP.NatOfBus44ADA", nb)
            doc.fit("ScheduleBP.PersumptiveInc44ADA", {"GrsReceipt": R(own["receipts"]), "GrsTrnOverBank44ADA": R(own["receipts"] - own["cash"]),
                                                       "GrsTotalTrnOverInCash44ADA": R(own["cash"]), "GrsTrnOverAnyOthMode44ADA": 0,
                                                       "TotPersumptiveInc44ADA": R(own["income"])})
        elif own["kind"] == "44AD":
            doc.fit("ScheduleBP.NatOfBus44AD", nb)
            doc.fit("ScheduleBP.PersumptiveInc44AD", {"GrsTotalTrnOver": R(own["receipts"]), "GrsTrnOverBank": R(own["receipts"] - own["cash"]),
                                                      "GrsTotalTrnOverInCash": R(own["cash"]), "GrsTrnOverAnyOthMode": 0,
                                                      "PersumptiveInc44AD6Per": R(0.06 * (own["receipts"] - own["cash"])),
                                                      "PersumptiveInc44AD8Per": R(0.08 * own["cash"]), "TotPersumptiveInc44AD": R(own["income"])})
        doc.sheet.append({"schedule": BP, "field": f"Gross receipts ({own['kind']})", "path": "ScheduleBP", "value": R(own["receipts"]),
                          "note": f"cash {R(own['cash']):,}; nature of business {biz.get('code') or '(choose in Incomes → Business)'}"})
        fin = {"SundryDebtors": R(biz.get("debtors")), "SundryCreditors": R(biz.get("creditors")), "Inventories": R(biz.get("stock")),
               "CashInHand": R(biz.get("cash_in_hand")), "BalWithBanks": R(biz.get("bank_balance"))}
        if any(fin.values()):
            doc.fit("ScheduleBP.FinanclPartclrOfBusiness", fin)
        if re.fullmatch(r"\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]{3}", (biz.get("gstin") or "").upper()):
            doc.fit("ScheduleBP.TurnoverGrsRcptForGSTIN", [{"GSTINNo": biz["gstin"].upper(), "AmtTurnGrossRcptGSTIN": R(own["receipts"])}])
            doc.put("ScheduleBP.TotalTurnoverGrsRcptGSTIN", R(own["receipts"]))
    # other sources
    oth = profile.get("other", {})
    sav, fd, oi = num(oth.get("savings_interest")), num(oth.get("fd_interest")), num(oth.get("other_income"))
    divs = num(res.get("dividends"))
    rows = [(k, v, lbl) for k, v, lbl in (("SAV", sav, "Savings bank interest"), ("IFD", fd, "Deposit interest"),
                                          ("DIV", divs, "Dividends"), ("OTH", oi, "Any other income")) if v]
    if rows:
        os_rows = []
        for k, v, lbl in rows:
            r = {"OthSrcNatureDesc": k, "OthSrcOthAmount": R(v)}
            if k == "OTH":
                r["OthSrcOthNatOfInc"] = "Other income"
            os_rows.append(r)
            doc.sheet.append({"schedule": INC, "field": lbl, "path": f"{I}.OthersInc", "value": R(v), "note": None})
        doc.fit(f"{I}.OthersInc.OthersIncDtlsOthSrc", os_rows)
    doc.put(f"{I}.IncomeOthSrc", R(res.get("other_sources")), "Income from other sources", INC)
    gti = sp["income"] + num(res.get("hp_income")) + num(res.get("other_sources")) + (own["income"] if itr4 else 0)
    ltcg = num(res["cg"].get("ltcg_112a"))
    doc.put(f"{I}.GrossTotIncome", R(gti), "Gross total income", INC)
    doc.put(f"{I}.GrossTotIncomeIncLTCG112A", R(gti + ltcg))
    totals = _put_via(doc, f"{I}.UsrDeductUndChapVIA", f"{I}.DeductUndChapVIA", c, D)
    doc.put(f"{I}.TotalIncome", R(res["total_income"]), "Total income", INC)
    _put_80g(doc, c)
    _put_80e(doc, c, D, totals)
    # LTCG u/s 112A (allowed up to ₹1.25 lakh in these forms)
    t112a = [t for t in b["trades"] if t["type"] == "ltcg_112a"]
    if t112a or ltcg:
        doc.section("LTCG112A")
        doc.put("LTCG112A.TotSaleCnsdrn", R(sum(t["sell_value"] for t in t112a)))
        doc.put("LTCG112A.TotCstAcqisn", R(sum(t["cost"] + (t.get("expenses") or 0) for t in t112a)))
        doc.put("LTCG112A.LongCap112A", R(ltcg), "Long-term gains u/s 112A (exempt up to ₹1.25 lakh)", INC)
    # tax
    T = "TaxComputation" if itr4 else "ITR1_TaxComputation"
    TT = "Part B: tax"
    adv = b["adv"]
    before_rebate = R(res["normal_tax"]) + R(res["special_tax"])
    doc.put(f"{T}.TotalTaxPayable", before_rebate, "Tax on total income", TT)
    doc.put(f"{T}.Rebate87A", R(res["rebate"]), "Rebate 87A", TT)
    doc.put(f"{T}.TaxPayableOnRebate", R(before_rebate - res["rebate"]))
    doc.put(f"{T}.EducationCess", R(res["cess"]), "Health & education cess", TT)
    doc.put(f"{T}.GrossTaxLiability", R(res["total_tax"]), "Gross tax liability", TT)
    doc.put(f"{T}.Section89", 0)
    doc.put(f"{T}.NetTaxLiability", R(res["net_tax"]), "Net tax liability", TT)
    i234b, i234c = R(adv.get("interest_234b_with_current_payments")), R(adv.get("interest_234c_if_no_more_payments"))
    for k, v in (("IntrstPayUs234A", 0), ("IntrstPayUs234B", i234b), ("IntrstPayUs234C", i234c), ("LateFilingFee234F", 0)):
        doc.put(f"{T}.IntrstPay.{k}", v)
    doc.sheet.append({"schedule": TT, "field": "Interest 234B + 234C (estimate)", "path": f"{T}.IntrstPay", "value": i234b + i234c,
                      "note": "the utility recomputes this"})
    doc.put(f"{T}.TotalIntrstPay", i234b + i234c)
    agg = R(res["net_tax"]) + i234b + i234c
    doc.put(f"{T}.TotTaxPlusIntrstPay", agg, "Tax + interest", TT)
    tp = b["taxes_paid"]
    adv_paid = R(sum(num(p["amount"]) for p in b["payments"] if (p.get("kind") or "advance") == "advance"))
    sat_paid = R(sum(num(p["amount"]) for p in b["payments"] if p.get("kind") == "self_assessment"))
    tds = R(tp["tds_salary"] + tp["tds_other"])
    doc.put("TaxPaid.TaxesPaid.AdvanceTax", adv_paid, "Advance tax paid", TT)
    doc.put("TaxPaid.TaxesPaid.TDS", tds, "TDS", TT, "salary (full year incl. expected) + other")
    doc.put("TaxPaid.TaxesPaid.TCS", R(tp["tcs"]), "TCS", TT)
    doc.put("TaxPaid.TaxesPaid.SelfAssessmentTax", sat_paid, "Self-assessment tax paid", TT)
    paid = adv_paid + tds + R(tp["tcs"]) + sat_paid
    doc.put("TaxPaid.TaxesPaid.TotalTaxesPaid", paid)
    doc.put("TaxPaid.BalTaxPayable", max(0, agg - paid), "Balance tax payable", TT)
    doc.put("Refund.RefundDue", max(0, paid - agg), "Refund due", TT)
    _put_banks(doc, "Refund.BankAccountDtls", D, TT)
    # taxes paid schedules
    if tp["tds_salary"]:
        doc.section("TDSonSalaries")
        emps = _employers(b, D, sp, tp["tds_salary"])
        c["employers"] = emps
        doc.fit("TDSonSalaries.TDSonSalary", _tds1_rows(emps, sp["income"]))
        if len(emps) > 1:
            for o in emps:
                doc.sheet.append({"schedule": "Schedule TDS1", "field": f"TDS by {o.get('name') or o.get('tan') or 'employer'}",
                                  "path": "TDSonSalaries.TDSonSalary", "value": R(o["tds"]), "note": o.get("tan") or ""})
        doc.put("TDSonSalaries.TotalTDSonSalaries", R(tp["tds_salary"]), "TDS on salary", "Schedule TDS1",
                "full year: deducted so far + expected (match Form 16 before filing)")
    ents = _tds_entries(c)
    if ents:
        doc.section("TDSonOthThanSals")
        doc.fit("TDSonOthThanSals.TDSonOthThanSal", [_prune({"EmployerOrDeductorOrCollectDetl": _prune({"TAN": e["tan"] or None, "EmployerOrDeductorOrCollecterName": e["name"] or None}),
                                                             "TDSSection": e["section"], "AmtForTaxDeduct": R(e["amount"]), "DeductedYr": str(sy),
                                                             "TotTDSOnAmtPaid": R(e["tds"]), "ClaimOutOfTotTDSOnAmtPaid": R(e["tds"])}) for e in ents])
        doc.put("TDSonOthThanSals.TotalTDSonOthThanSals", R(sum(e["tds"] for e in ents)), "TDS other than salary", "Schedule TDS2",
                f"{len(ents)} entr(ies) from your TDS details")
    elif num(tp["tds_other"]):
        doc.sheet.append({"schedule": "Schedule TDS2", "field": "TDS other than salary", "path": "TDSonOthThanSals", "value": R(tp["tds_other"]),
                          "note": "add each deductor (name, TAN, section, amount) in Incomes → TDS details so this schedule can be filled"})
    it_rows = _it_rows(b["payments"])
    if it_rows:
        key = "ScheduleIT" if itr4 else "TaxPayments"
        doc.section(key)
        doc.fit(f"{key}.TaxPayment", it_rows)
        doc.put(f"{key}.TotalTaxPayments", sum(r["Amt"] for r in it_rows), "Advance / self-assessment tax challans", "Schedule IT: tax paid",
                f"{len(it_rows)} challan(s)")
    _verification(doc, D, c)
    out = {"ITR": {c["root"]: _prune(doc.body)}}
    validation = validate(out, form, c["fy"] != c["schema_fy"])
    rows112a = []          # ITR-1 / ITR-4 only take the 112A total
    tds2 = [{"TDSCreditName": "S", "TANOfDeductor": e["tan"], "TDSSection": e["section"],
             "TaxDeductCreditDtls": {"TaxDeductedOwnHands": R(e["tds"]), "TaxClaimedOwnHands": R(e["tds"])},
             "GrossAmount": R(e["amount"]), "HeadOfIncome": "OS"} for e in ents]
    return {"form": form, "form_reason": form_reason, "form_info": _info(form_info), "json": out, "sheet": doc.sheet, "validation": validation,
            "employers": c.get("employers") or [], "year_note": c["year_note"], "schema": SCHEMAS[form][0], "csv": csv_files(b, D, rows112a, it_rows, tds2)}


# ------------------------------------------------------------------ validation
FRIENDLY = [
    (r"SWCreatedBy|JSONCreatedBy", "software", "Software ID of a registered filing utility (left blank on purpose)"),
    (r"AssesseeName|FirstName|SurNameOrOrgName", "you", "Your name (Filing details)"),
    (r"FatherName", "you", "Father's name (Filing details)"),
    (r"AssesseeVerName|AssesseeVerPAN", "you", "Name / PAN for the verification (Filing details)"),
    (r"\.PAN|PAN'", "you", "PAN (read from your payslip, or Filing details)"),
    (r"\bDOB\b", "you", "Date of birth"),
    (r"Address\.|ResidenceNo|LocalityOrArea|CityOrTownOrDistrict|StateCode|PinCode", "you", "Your address (Filing details)"),
    (r"MobileNo|EmailAddress", "you", "Mobile / email (Filing details)"),
    (r"Salaries.*(NameOfEmployer|AddrDetail|TAN)|TDSonSalary.*(TAN|Name)", "employer", "Employer name / TAN / address (Filing details → Employer, Other employers)"),
    (r"AddtnlBankDetails|BankAccount|IFSC", "bank", "Refund bank account (Filing details)"),
    (r"TaxPayment.*(BSRCode|SrlNoOfChaln)", "challan", "BSR code / challan serial (re-upload the challan receipt PDF)"),
    (r"TANOfDeductor", "tds", "Deductor TAN for non-salary TDS (from AIS)"),
    (r"ScheduleFA.*(Address|ZipCode)", "foreign", "Foreign company address / ZIP (RSU / Stocks → Schedule FA)"),
    (r"DtlsForeignCustodialAcc", "foreign", "Foreign broker account details (Filing details)"),
    (r"TaxIdentificationNo", "foreign", "Tax ID for foreign income (your PAN is used if blank)"),
    (r"Place", "you", "Place for the verification (Filing details)"),
    (r"PropertyDetails|ScheduleHP", "house", "House property address / home-loan details (Filing details)"),
    (r"Schedule80E", "loan", "Education-loan lender and account (Filing details → Education loan)"),
    (r"Schedule80G|Donee", "donations", "Donee name / PAN / address (Incomes → Deductions → donations)"),
    (r"TDSonOthThanSal|TDSOthThanSalaryDtls", "tds", "Deductor name / TAN for non-salary TDS (Incomes → TDS details)"),
    (r"NatOfBus|CodeADA|CodeAD|NatureOfBusiness|NameOfBusiness", "business", "Business name / nature of business (Incomes → Business)"),
    (r"F10IEA|Form10IEA", "business", "Form 10-IEA details (Filing details → Deductions)"),
    (r"ReceiptNo|OrigRetFiledDate", "you", "Original return acknowledgement / date (Filing details → Filing)"),
    (r"EmployerCategory", "employer", "Type of employer (Filing details)"),
]


def validate(doc, form, other_year):
    try:
        import jsonschema
    except ImportError:
        return {"available": False, "errors": [], "groups": {}, "ok": False}
    from decimal import Decimal
    # exact decimals, so "multipleOf 0.0001" checks aren't tripped by binary floating point
    key = form + ":dec"
    if key not in _schema_cache:
        with open(os.path.join(SCHEMA_DIR, SCHEMAS[form][0]), encoding="utf-8") as fh:
            _schema_cache[key] = json.load(fh, parse_float=Decimal)
    v = jsonschema.Draft4Validator(_schema_cache[key])
    inst = json.loads(json.dumps(doc), parse_float=Decimal)
    errs, year_locked, software = [], [], []
    for e in v.iter_errors(inst):
        path = ".".join(str(p) for p in e.absolute_path)
        msg = e.message
        if e.validator == "required":
            m = re.search(r"'([^']+)' is a required property", msg)
            if m:
                path = (path + "." if path else "") + m.group(1)
        sch = e.schema if isinstance(e.schema, dict) else {}
        txt = json.dumps(sch, default=str)[:400]
        if re.search(r"SWCreatedBy|JSONCreatedBy", path):
            software.append(path)
            continue
        if other_year and (re.search(r"20(2[6-9])", txt) and e.validator in ("pattern", "enum", "maximum") or "AssessmentYear" in path
                           or "DeductedYr" in path or "ItrFilingDueDate" in path):
            year_locked.append({"path": path, "message": msg[:200]})
            continue
        group, label = "other", None
        for pat, g, lab in FRIENDLY:
            if re.search(pat, path):
                group, label = g, lab
                break
        errs.append({"path": path, "message": msg[:240], "group": group, "label": label or path})
    groups = {}
    for e in errs:
        groups.setdefault(e["label"], []).append(e["path"])
    return {"available": True, "ok": not errs, "errors": errs[:200], "count": len(errs), "groups": groups,
            "year_locked": year_locked[:50], "software_id_blank": bool(software)}


# ------------------------------------------------------------------ official CSV import files
def _template_header(name):
    with open(os.path.join(SCHEMA_DIR, "csv", CSV_TEMPLATES[name]), encoding="utf-8-sig", newline="") as fh:
        return next(csv.reader(fh))


def _csv(name, rows):
    buf = io.StringIO()
    w = csv.writer(buf, quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    w.writerow(_template_header(name))
    for r in rows:
        w.writerow(["" if x is None else x for x in r])
    return buf.getvalue()


def _num_str(x, dp=2):
    x = round(num(x), dp)
    return str(int(x)) if x == int(x) else f"{x:.{dp}f}".rstrip("0").rstrip(".")


def csv_files(b, details, rows112a, it_rows, tds2):
    D = details or {}
    files = {}
    if rows112a:
        files["CSV_112A.csv"] = _csv("112A", [[r["ShareOnOrBefore"], r["ISINCode"], r["ShareUnitName"], _num_str(r["NumSharesUnits"], 3),
                                               _num_str(r["SalePricePerShareUnit"], 4), r["TotSaleValue"], r["CostAcqWithoutIndx"],
                                               _num_str(r["AcquisitionCost"]), next(v for k, v in r.items() if k.startswith("LTCGBeforelower")) if r["ShareOnOrBefore"] == "BE" else "",
                                               _num_str(r["FairMktValuePerShareunit"], 4) if r["ShareOnOrBefore"] == "BE" else "",
                                               r["TotFairMktValueCapAst"] if r["ShareOnOrBefore"] == "BE" else "",
                                               _num_str(r["ExpExclCnctTransfer"]), r["TotalDeductions"], r["Balance"]] for r in rows112a])
    if it_rows:
        files["CSV_IT.csv"] = _csv("IT", [[r.get("BSRCode", ""), date.fromisoformat(r["DateDep"]).strftime("%d/%m/%Y"),
                                           f"{r['SrlNoOfChaln']:05d}" if r.get("SrlNoOfChaln") is not None else "", r["Amt"]] for r in it_rows])
    tp = b["taxes_paid"]
    if tp["tds_salary"]:
        res = b["res"][b["chosen"]]
        sal_income = num(res.get("salary_income"))
        emps = _employers(b, D, _salary_parts(res), tp["tds_salary"])
        files["CSV_TDS1.csv"] = _csv("TDS1", [[o.get("tan") or "", o.get("name") or "", R(sal_income * o["share"]), R(o["tds"])]
                                              for o in emps if o["tds"] > 0.5])
    if tds2:
        files["CSV_TDS2.csv"] = _csv("TDS2", [[r["TDSCreditName"], "", "", r.get("TANOfDeductor", ""), r["TDSSection"], "", "",
                                               r["TaxDeductCreditDtls"]["TaxDeductedOwnHands"], "", "", r["TaxDeductCreditDtls"]["TaxClaimedOwnHands"],
                                               "", "", "", "", r.get("GrossAmount", ""), r.get("HeadOfIncome", ""), 0] for r in tds2])
    return files
