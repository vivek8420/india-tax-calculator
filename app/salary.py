"""
Turn uploaded payslips (and, at year end, Form 16 / AIS / TIS) into the
annual figures the tax engine needs. Projects the rest of the year from the
latest payslip so advance tax can be estimated mid-year.
"""
import calendar
import statistics
from copy import deepcopy

from .tax_engine import num

MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def fy_months(start_year):
    return [f"{start_year}-{m:02d}" for m in range(4, 13)] + [f"{start_year + 1}-{m:02d}" for m in range(1, 4)]


def month_label(ym):
    return f"{MONTH_NAMES[int(ym[5:7]) - 1]} {ym[:4]}"


def _add_month(ym, k):
    y, m = int(ym[:4]), int(ym[5:7]) + k
    y += (m - 1) // 12
    m = (m - 1) % 12 + 1
    return f"{y}-{m:02d}"


def month_end(ym):
    y, m = int(ym[:4]), int(ym[5:7])
    return f"{ym}-{calendar.monthrange(y, m)[1]:02d}"


FIELDS = ("gross", "gross_excl_rsu", "basic", "hra", "lta", "allowance", "bonus", "arrears", "perq_other", "rsu",
          "tds", "pt", "pf", "vpf", "nps_employee", "employer_nps", "net", "other_ded")


def _merge_months(payslips):
    by = {}
    for p in payslips:
        m = p["month"]
        if m not in by:
            by[m] = {k: num(p.get(k)) for k in FIELDS}
            by[m]["confidence"] = p.get("confidence")
            by[m]["doc_ids"] = [p.get("doc_id")]
            by[m]["count"] = 1
        else:
            cur = by[m]
            if abs(cur["gross"] - num(p.get("gross"))) < 1 and abs(cur["tds"] - num(p.get("tds"))) < 1:
                continue  # duplicate upload of the same slip
            for k in FIELDS:
                cur[k] += num(p.get(k))
            cur["doc_ids"].append(p.get("doc_id"))
            cur["count"] += 1
            if p.get("confidence") == "low":
                cur["confidence"] = "low"
    return by


CERT_NUMS = ("salary_17_1", "perq_17_2", "profits_17_3", "gross_total", "other_employer_salary", "hra", "lta", "exemptions_10",
             "salary_current", "std_deduction", "pt", "ded_16", "income_salaries", "employer_nps", "ded_80c", "ded_via",
             "taxable_income", "tax_on_income", "net_tax_payable", "tds_total", "amount_paid")
FIXABLE = ("employer", "tan", "salary_17_1", "perq_17_2", "profits_17_3", "gross_total", "other_employer_salary", "exemptions_10",
           "pt", "employer_nps", "tds_total")
CERT_TEXT = ("employer", "tan", "period_from", "period_to", "cert_no", "employer_regime")


def _norm_name(x):
    import re
    x = re.sub(r"[^a-z0-9 ]", " ", (x or "").lower())
    x = re.sub(r"\b(private|pvt|limited|ltd|llp|inc|the|india|co|company)\b", " ", x)
    return " ".join(x.split())


def _emp_key(d):
    return (d.get("tan") or "").upper() or _norm_name(d.get("employer"))


def _differs(a, b, keys=("salary_17_1", "perq_17_2", "gross_total", "tds_total", "amount_paid")):
    return [k for k in keys if a.get(k) and b.get(k) and abs(num(a[k]) - num(b[k])) >= 1]


def _overlap(a, b):
    if not (a.get("period_from") and a.get("period_to") and b.get("period_from") and b.get("period_to")):
        return None
    return a["period_from"] <= b["period_to"] and b["period_from"] <= a["period_to"]


def _fill(cert, d, prefer_new=False):
    for k in CERT_NUMS + CERT_TEXT:
        if d.get(k) not in (None, "", 0) and (prefer_new or cert.get(k) in (None, "", 0)):
            cert[k] = d[k]
    # TDS from the Part A quarterly table is what the employer actually deposited: it wins over Part B's figure
    if d.get("tds_source") == "part_a" and d.get("tds_total"):
        cert["tds_total"], cert["tds_source"] = d["tds_total"], "part_a"
    elif not cert.get("tds_source"):
        cert["tds_source"] = d.get("tds_source")
    cert["part"] = "".join(sorted(set((cert.get("part") or "") + (d.get("part") or "")))) or None
    cert["doc_ids"].append(d.get("doc_id"))


def cert_key(c):
    """Stable id of a certificate (employer + period) for corrections the user types in."""
    return f"{_emp_key(c) or 'employer'}|{c.get('period_from') or ''}|{c.get('period_to') or ''}"


def combine_form16(docs, fixes=None):
    """Group Form 16 uploads into one certificate per employer and period.
    - the same certificate uploaded twice is counted once;
    - Part A (TRACES, TDS) and Part B (employer, salary break-up) of the same employer are merged;
    - a revised Form 16 for the same employer and period replaces the earlier one;
    - different employers, or the same employer for different periods, are added up.
    Returns (certificates, notes, warnings)."""
    certs, notes, warns = [], [], []
    for d in sorted(docs or [], key=lambda x: x.get("id") or 0):
        if not any(d.get(k) for k in ("salary_17_1", "gross_total", "amount_paid", "tds_total")):
            warns.append(f"A Form 16{' from ' + d['employer'] if d.get('employer') else ''} has no salary or TDS figures that could be read. "
                         "It is stored but not used: check it in Documents.")
            continue
        who = d.get("employer") or d.get("tan") or "your employer"
        hit = None
        for c in certs:
            if d.get("cert_no") and c.get("cert_no") and d["cert_no"] == c["cert_no"]:
                hit = ("same", c)
                break
            k1, k2 = _emp_key(d), _emp_key(c)
            if not k1 or not k2:
                if not _differs(c, d) and all(c.get(k) for k in ("salary_17_1", "tds_total")) and all(d.get(k) for k in ("salary_17_1", "tds_total")):
                    hit = ("same", c)
                    break
                continue
            if k1 != k2:
                continue
            ov = _overlap(c, d)
            if ov is False:
                continue                                    # same employer, a different part of the year
            parts = {c.get("part") or "", d.get("part") or ""}
            if not _differs(c, d) or parts == {"A", "B"}:
                hit = ("same", c)
                break
            hit = ("revised" if ov else "unclear", c)
            break
        if hit and hit[0] == "same":
            c = hit[1]
            before = set(c.get("part") or "")
            _fill(c, d)
            if (d.get("part") or "") and not set(d["part"]) <= before:
                notes.append(f"Form 16 Part A and Part B from {who} were combined into one certificate.")
            else:
                notes.append(f"A second copy of the Form 16 from {who} was ignored (same certificate, same figures).")
        elif hit and hit[0] == "revised":
            c = hit[1]
            _fill(c, d, prefer_new=True)
            warns.append(f"Two Form 16s from {who} cover the same period with different figures. The later upload is used "
                         "(treated as a revised Form 16). If that's wrong, delete the wrong one in Documents.")
        else:
            if hit:                                         # same employer, no period printed, different figures
                warns.append(f"Two Form 16s from {who} have different figures and no readable period, so both are added. "
                             "If one is a revised copy of the other, delete the old one in Documents.")
            c = {"doc_ids": [], "part": None}
            _fill(c, d)
            certs.append(c)
    for c in certs:
        c["key"] = cert_key(c)
        fx = (fixes or {}).get(c["key"]) or {}
        for k, v in fx.items():
            if k in FIXABLE and v not in (None, ""):
                c[k] = v if k in ("employer", "tan") else num(v)
        c["fixed"] = sorted(k for k in fx if k in FIXABLE and fx[k] not in (None, ""))
        parts = num(c.get("salary_17_1")) + num(c.get("perq_17_2")) + num(c.get("profits_17_3"))
        if "gross_total" in c["fixed"] or (c.get("gross_total") and not any(k in c["fixed"] for k in ("salary_17_1", "perq_17_2", "profits_17_3"))):
            sal = num(c.get("gross_total")) or parts        # item 1(d): total salary from this employer
        else:
            sal = parts
        if not sal and c.get("amount_paid"):
            sal = num(c["amount_paid"])
            warns.append(f"Only Part A of the Form 16 from {c.get('employer') or c.get('tan') or 'an employer'} is uploaded: "
                         f"the total salary paid (₹{sal:,.0f}) is used, without exemptions or professional tax. Upload Part B too.")
        c["gross_incl_perq"] = sal
        c["gross"] = sal - num(c.get("perq_17_2"))
    # item 1(e): salary from an earlier employer, reported on this employer's Form 16
    extra = []
    for c in certs:
        oth = num(c.get("other_employer_salary"))
        if oth <= 0.5:
            continue
        who = c.get("employer") or c.get("tan") or "an employer"
        others = [o for o in certs if o is not c]
        if others:
            got = sum(o["gross_incl_perq"] for o in others)
            notes.append(f"{who}'s Form 16 also reports ₹{oth:,.0f} of salary from your other employer (item 1(e)). That employer's "
                         "own Form 16 is uploaded, so it is counted from there and not added twice.")
            if abs(got - oth) > max(1000, 0.02 * oth):
                warns.append(f"{who}'s Form 16 says your other employer paid ₹{oth:,.0f} (item 1(e)), but the other Form 16(s) add up "
                             f"to ₹{got:,.0f}. Check that every Form 16 is uploaded once and read correctly.")
        else:
            extra.append({"employer": f"Earlier employer (reported in {who}'s Form 16, item 1(e))", "tan": None, "part": "1(e)",
                          "gross_incl_perq": oth, "gross": oth, "perq_17_2": 0, "tds_total": 0, "doc_ids": list(c["doc_ids"]),
                          "key": c["key"] + "|1e", "fixed": [], "reported_by": who})
            warns.append(f"{who}'s Form 16 reports ₹{oth:,.0f} of salary from an earlier employer this year (item 1(e)). It is "
                         "added to your salary, but that employer's TDS isn't in this Form 16: upload their Form 16 too so the "
                         "TDS is credited.")
    certs += extra
    if len(certs) > 1:
        tans = [c.get("tan") for c in certs if c.get("tan")]
        if len(set(tans)) < len(tans):
            notes.append("More than one Form 16 from the same employer for different parts of the year: all are added.")
    return certs, notes, warns


def _months_in(c, months_all):
    if not (c.get("period_from") and c.get("period_to")):
        return None
    return [m for m in months_all if c["period_from"][:7] <= m <= c["period_to"][:7]]


def derive(payslips, form16, rules, rsu_fy, fixes=None):
    """Returns derived annual salary figures (or None if nothing uploaded).
    `form16` may be one Form 16 or a list of them (several employers, Part A + Part B, re-uploads)."""
    sy = rules["start_year"]
    months_all = fy_months(sy)
    rsu_lots = (rsu_fy or {}).get("perq_lots", [])
    res = {"source": None, "months": [], "assumptions": [], "warnings": []}
    f16_docs = form16 if isinstance(form16, list) else ([form16] if form16 else [])
    certs, f_notes, f_warns = combine_form16(f16_docs, fixes)
    covered = set()
    if certs:
        spans = [_months_in(c, months_all) for c in certs]
        covered = set(months_all) if any(sp is None for sp in spans) else {m for sp in spans for m in sp}
    rest = [p for p in payslips or [] if p.get("month") not in covered]
    res["assumptions"] += f_notes
    res["warnings"] += f_warns

    def employers():
        return [{"key": c.get("key"), "fixed": c.get("fixed") or [], "employer": c.get("employer"), "tan": c.get("tan"), "period_from": c.get("period_from"),
                 "period_to": c.get("period_to"), "part": c.get("part"), "gross": c["gross"], "perquisites": num(c.get("perq_17_2")),
                 "gross_incl_perq": c["gross_incl_perq"], "exemptions_10": num(c.get("exemptions_10")), "pt": num(c.get("pt")),
                 "employer_nps": num(c.get("employer_nps")), "tds": num(c.get("tds_total")), "doc_ids": c["doc_ids"],
                 "employer_regime": c.get("employer_regime"),
                 **{k: c.get(k) for k in ("salary_17_1", "profits_17_3", "other_employer_salary", "hra", "std_deduction",
                                          "income_salaries", "ded_via", "taxable_income", "net_tax_payable", "amount_paid", "reported_by")}}
                for c in certs]

    F = {k: sum(num(c.get(k)) for c in certs) for k in ("perq_17_2", "pt", "employer_nps", "exemptions_10", "tds_total")}
    F["gross_incl"] = sum(c["gross_incl_perq"] for c in certs)
    if certs and not rest:
        perq = F["perq_17_2"]
        many = len(certs) > 1
        res.update(source="form16", employers=employers(), annual={
            "gross_incl_rsu": F["gross_incl"], "gross": F["gross_incl"] - perq, "perquisites": perq,
            "basic": 0, "hra": 0, "pt": F["pt"], "pf": 0, "employer_nps": F["employer_nps"],
            "exemptions_10": F["exemptions_10"], "tds_so_far": F["tds_total"], "tds_remaining": 0,
            "rsu_perquisite": perq, "rsu_source": "Form 16 (perquisites u/s 17(2), includes RSU)",
            "employer_regime": next((c.get("employer_regime") for c in reversed(certs) if c.get("employer_regime")), None),
        })
        res["assumptions"].append(f"Salary and TDS are the sum of {len(certs)} Form 16 certificates ("
                                  + ", ".join(c.get("employer") or c.get("tan") or "employer" for c in certs) + ")."
                                  if many else "Using your Form 16 (actual full-year salary and TDS from your employer).")
        if payslips:
            by = _merge_months(payslips)
            pf = sum(v["pf"] + v["vpf"] for v in by.values())
            res["annual"]["pf"] = pf
            res["annual"]["basic"] = sum(v["basic"] for v in by.values())
            res["annual"]["hra"] = sum(v["hra"] for v in by.values())
        return res

    payslips = rest
    if certs:                                   # Form 16 for part of the year (e.g. a previous employer) + payslips after it
        rsu_lots = [l for l in rsu_lots if l["vest_date"][:7] not in covered]
    if not payslips:
        return None
    by = _merge_months(payslips)
    have = sorted(m for m in by if m in months_all)
    if not have:
        return None
    first, last = have[0], have[-1]
    L = by[last]
    future = [m for m in months_all if m > last and m not in covered]

    # ---- earlier months from the YTD column of the latest payslip
    latest_slip = max((p for p in payslips if p.get("month") == last), key=lambda p: p.get("id") or 0)
    ytd = latest_slip.get("ytd") or {}
    uncovered = [m for m in months_all if m < last and m not in by and m not in covered]
    pre = None
    if ytd.get("gross") and uncovered:
        upto = [m for m in have if m <= last]
        diff = lambda k: max(0.0, num(ytd.get(k)) - sum(by[m][k] for m in upto))
        pre = {k: diff(k) for k in ("gross_excl_rsu", "basic", "hra", "bonus", "arrears", "rsu", "tds", "pt", "pf", "vpf",
                                    "employer_nps", "nps_employee")}
        pre["other_ded"] = num(ytd.get("other_ded")) - sum(by[m]["other_ded"] for m in upto)
        if pre["gross_excl_rsu"] < 1:
            pre = None
    gaps = [] if pre else [m for m in months_all if first < m < last and m not in by and m not in covered]
    before = [] if pre else [m for m in months_all if m < first and m not in covered]
    ytd_months = uncovered if pre else []
    proj = future + gaps

    regular = lambda v: max(0.0, v["gross_excl_rsu"] - v["bonus"] - v["arrears"])
    rec_gross = regular(L)
    # TDS for projected months: median of months without RSU/bonus; otherwise scale the latest month's TDS
    # down to the share of regular pay (the rest of that month's TDS was for RSU / bonus).
    regular_months = [m for m in have if by[m]["rsu"] == 0 and by[m]["bonus"] == 0 and by[m]["arrears"] == 0]
    if regular_months:
        sample = [by[m]["tds"] for m in regular_months][-3:]
        tds_monthly = statistics.median(sample)
        tds_formula = (f"median TDS of {len(sample)} month(s) without RSU/bonus "
                       f"({', '.join(month_label(m) for m in regular_months[-3:])})")
    else:
        total_pay = L["gross_excl_rsu"] + L["rsu"]
        share = rec_gross / total_pay if total_pay else 1.0
        tds_monthly = L["tds"] * share
        tds_formula = (f"{month_label(last)} TDS ₹{L['tds']:,.0f} × regular-pay share {share:.1%} "
                       f"(₹{rec_gross:,.0f} regular ÷ ₹{total_pay:,.0f} incl. RSU/bonus)")
    n = len(proj)
    P = pre or {}

    def s(field):
        return sum(by[m][field] for m in have) + P.get(field, 0.0)

    annual = {
        "gross": s("gross_excl_rsu") + rec_gross * n,
        "basic": s("basic") + L["basic"] * n,
        "hra": s("hra") + L["hra"] * n,
        "pt": s("pt") + L["pt"] * n,
        "pf": s("pf") + s("vpf") + (L["pf"] + L["vpf"]) * n,
        "employer_nps": s("employer_nps") + L["employer_nps"] * n,
        "bonus": s("bonus") + s("arrears"),
        "tds_so_far": s("tds"), "tds_remaining": tds_monthly * n, "tds_monthly_projection": tds_monthly,
        "tds_formula": tds_formula,
        "rsu_payslips": s("rsu"), "exemptions_10": 0, "regular_monthly": rec_gross,
        "employer_regime": latest_slip.get("employer_regime"),
    }
    # Match each statement vest to an RSU line on a payslip (payroll may lag the vest by 0-2 months).
    # Vests in months covered only by YTD are matched against the YTD RSU amount.
    left = {m: by[m]["rsu"] for m in have if by[m]["rsu"] > 0}
    ytd_pool = P.get("rsu", 0.0)
    fid_unmatched, unmatched_dates = 0.0, []
    for lot in sorted(rsu_lots, key=lambda l: l["vest_date"]):
        vm = lot["vest_date"][:7]
        window = [m for m in sorted(left) if vm <= m <= _add_month(vm, 2)]
        hit = next((m for m in window if left[m] >= 0.5 * lot["perq_inr"]), None)
        if hit:
            left[hit] = max(0.0, left[hit] - lot["perq_inr"])
        elif vm in ytd_months and ytd_pool >= 0.5 * lot["perq_inr"]:
            ytd_pool = max(0.0, ytd_pool - lot["perq_inr"])
        else:
            fid_unmatched += lot["perq_inr"]
            unmatched_dates.append(lot["vest_date"])
    annual["rsu_perquisite"] = annual["rsu_payslips"] + fid_unmatched
    if annual["rsu_payslips"] and fid_unmatched:
        annual["rsu_source"] = "Payslips + vests not on uploaded payslips (from statements)"
    elif annual["rsu_payslips"]:
        annual["rsu_source"] = "Payslips (RSU Gain / perquisite lines)"
    else:
        annual["rsu_source"] = "RSU statements" if fid_unmatched else "—"
    res.update(source="payslips", annual=annual)
    if certs:
        annual.update(gross=annual["gross"] + F["gross_incl"] - F["perq_17_2"], pt=annual["pt"] + F["pt"],
                      employer_nps=annual["employer_nps"] + F["employer_nps"], exemptions_10=F["exemptions_10"],
                      tds_so_far=annual["tds_so_far"] + F["tds_total"], form16_perquisite=F["perq_17_2"],
                      rsu_perquisite=annual["rsu_perquisite"] + F["perq_17_2"])
        annual["rsu_source"] = "Form 16 perquisites (earlier employer) + " + annual["rsu_source"]
        res.update(source="mixed", employers=employers())
        res["assumptions"].append(f"{month_label(min(covered))} – {month_label(max(covered))}: from "
                                  f"{len(certs)} Form 16 ({', '.join(c.get('employer') or c.get('tan') or 'employer' for c in certs)}); "
                                  "later months from your payslips.")

    def net_of(v, net):
        return net if net else v["gross_excl_rsu"] - v["tds"] - v["pf"] - v["vpf"] - v["pt"] - v.get("nps_employee", 0) \
            - v.get("other_ded", 0)

    k_ytd = len(ytd_months)
    cert_month = {}
    for c in certs:
        sp = _months_in(c, months_all) or []
        for m in sp:
            cert_month[m] = (c, len(sp))
    for m in months_all:
        if m in cert_month:
            c, n_m = cert_month[m]
            g, rq, td = c["gross"] / n_m, num(c.get("perq_17_2")) / n_m, num(c.get("tds_total")) / n_m
            res["months"].append({"month": m, "label": month_label(m), "kind": "form16", "projected": False,
                                  "gross": g, "regular": g, "rsu": rq, "bonus": 0, "tds": td, "pf": 0, "pt": num(c.get("pt")) / n_m,
                                  "other_ded": 0, "net": None, "confidence": None,
                                  "employer": c.get("employer") or c.get("tan"), "doc_ids": c["doc_ids"]})
        elif m in by:
            v = by[m]
            res["months"].append({"month": m, "label": month_label(m), "kind": "payslip", "projected": False,
                                  "gross": v["gross_excl_rsu"], "regular": regular(v), "rsu": v["rsu"],
                                  "bonus": v["bonus"] + v["arrears"], "tds": v["tds"], "pf": v["pf"] + v["vpf"],
                                  "pt": v["pt"], "other_ded": v["other_ded"] + v.get("nps_employee", 0),
                                  "net": net_of(v, v["net"]), "net_source": "payslip" if v["net"] else "calculated",
                                  "confidence": v["confidence"], "doc_ids": v["doc_ids"]})
        elif m in ytd_months:
            res["months"].append({"month": m, "label": month_label(m), "kind": "ytd", "projected": False,
                                  "gross": P["gross_excl_rsu"] / k_ytd, "regular": (P["gross_excl_rsu"] - P["bonus"] - P["arrears"]) / k_ytd,
                                  "rsu": P["rsu"] / k_ytd, "bonus": (P["bonus"] + P["arrears"]) / k_ytd,
                                  "tds": P["tds"] / k_ytd, "pf": (P["pf"] + P["vpf"]) / k_ytd, "pt": P["pt"] / k_ytd,
                                  "other_ded": P["other_ded"] / k_ytd, "net": None, "confidence": None})
        elif m in proj:
            pf_m = L["pf"] + L["vpf"]
            res["months"].append({"month": m, "label": month_label(m), "kind": "projected", "projected": True,
                                  "gross": rec_gross, "regular": rec_gross, "rsu": 0, "bonus": 0, "tds": tds_monthly,
                                  "pf": pf_m, "pt": L["pt"], "other_ded": 0,
                                  "net": rec_gross - tds_monthly - pf_m - L["pt"], "net_source": "calculated",
                                  "confidence": None})
        else:
            res["months"].append({"month": m, "label": month_label(m), "kind": "missing", "projected": False, "missing": True,
                                  "gross": 0, "regular": 0, "rsu": 0, "bonus": 0, "tds": 0, "pf": 0, "pt": 0, "other_ded": 0,
                                  "net": None})
    if pre:
        lbl = f"{month_label(ytd_months[0])} – {month_label(ytd_months[-1])}" if k_ytd > 1 else month_label(ytd_months[0])
        ytd_net = (num(ytd.get("gross")) - num(ytd.get("deductions"))) if ytd.get("deductions") else None
        if ytd_net is not None:
            ytd_net -= sum(by[m]["net"] or net_of(by[m], None) for m in have if m <= last)
        res["ytd_block"] = {"label": lbl, "months": ytd_months, "count": k_ytd, "from": month_label(last),
                            "gross": P["gross_excl_rsu"], "regular": P["gross_excl_rsu"] - P["bonus"] - P["arrears"],
                            "rsu": P["rsu"], "bonus": P["bonus"] + P["arrears"], "tds": P["tds"],
                            "pf": P["pf"] + P["vpf"], "pt": P["pt"], "other_ded": P["other_ded"] + P.get("nps_employee", 0),
                            "net": ytd_net}
        res["assumptions"].append(f"{lbl} ({k_ytd} month(s) without a payslip) taken from the YTD column of your "
                                  f"{month_label(last)} payslip: YTD minus the months you uploaded.")
    if future:
        res["assumptions"].append(f"{month_label(future[0])} – {month_label(future[-1])} projected from your "
                                  f"{month_label(last)} payslip: ₹{rec_gross:,.0f}/month regular pay (bonus and RSU excluded), "
                                  f"TDS ₹{tds_monthly:,.0f}/month = {tds_formula}. Future RSU vests are not assumed "
                                  "unless they appear in your statements.")
    if gaps:
        res["warnings"].append(f"Missing payslip(s) for {', '.join(month_label(m) for m in gaps)} – projected for now. Upload them for accuracy.")
    if before:
        res["warnings"].append(f"No payslips for {month_label(before[0])} – {month_label(before[-1])}. If you were "
                               "employed then, upload them (treated as no salary).")
    if fid_unmatched:
        res["assumptions"].append(f"RSU vests on {', '.join(unmatched_dates)} are not on any uploaded payslip; "
                                  f"₹{fid_unmatched:,.0f} perquisite added from your statements.")
    if annual["bonus"]:
        res["assumptions"].append(f"One-time pay (bonus / relocation / arrears) so far: ₹{annual['bonus']:,.0f}. Future bonuses are not assumed.")
    low = [month_label(m) for m in have if by[m]["confidence"] == "low"]
    if low:
        res["warnings"].append(f"Payslip(s) for {', '.join(low)} could not be fully reconciled. Check the numbers in Incomes.")
    return res


def apply(profile, derived, tax_docs):
    """Overlay derived figures onto the (optional) manual profile."""
    p = deepcopy(profile)
    sal, taxes, ded, oth = p["salary"], p["taxes"], p["deductions"], p["other"]
    p["_manual_80c"] = num(ded.get("80C"))
    if derived:
        a = derived["annual"]
        if derived["source"] == "mixed":                # Form 16 (earlier employer) + payslips (current employer)
            sal.update(gross=a["gross"], basic=a["basic"], hra_received=a["hra"], professional_tax=a["pt"],
                       employer_nps=a["employer_nps"], rsu_included_in_gross=False, rsu_perq_override=a["rsu_perquisite"])
            if a.get("exemptions_10"):
                sal["other_exempt"] = a["exemptions_10"]
        elif derived["source"] == "form16":
            n = len(derived.get("employers") or [])
            sal.update(gross=a["gross"], rsu_included_in_gross=False, rsu_perq_override=a["perquisites"],
                       professional_tax=a["pt"], employer_nps=a["employer_nps"], source="form16",
                       source_note=f"total of {n} Form 16s (see Salary by company)" if n > 1 else "Form 16 items 1(a) + 1(c)")
            if a.get("basic"):
                sal["basic"] = a["basic"]
            if a["exemptions_10"]:
                sal.update(other_exempt=a["exemptions_10"], hra_received=0)
            elif a.get("hra"):
                sal["hra_received"] = a["hra"]
        else:
            sal.update(gross=a["gross"], basic=a["basic"], hra_received=a["hra"], professional_tax=a["pt"],
                       employer_nps=a["employer_nps"], rsu_included_in_gross=False, rsu_perq_override=a["rsu_perquisite"])
        taxes["tds_salary_till_date"] = a["tds_so_far"]
        taxes["tds_salary_remaining"] = a["tds_remaining"]
        ded["80C"] = num(ded.get("80C")) + a.get("pf", 0)
    # AIS / TIS / 26AS are only used to check these figures (reconcile.py), never to fill them in
    return p
