"""
Personalised tax-saving suggestions. Every rupee figure is computed by
re-running the tax engine with the change applied, not a rule of thumb.
"""
from copy import deepcopy
from datetime import date

from .fx import add_months
from .tax_engine import compute, num


def _tax(profile, rsu_fy, rules, regime):
    return compute(profile, rsu_fy, rules, regime)["net_tax"]


def marginal_rate(profile, rsu_fy, rules, regime, step=10000):
    p = deepcopy(profile)
    p["other"]["other_income"] = num(p["other"].get("other_income")) + step
    return (_tax(p, rsu_fy, rules, regime) - _tax(profile, rsu_fy, rules, regime)) / step


def _latest_prices(analysis):
    px = {}
    for l in analysis["lots"]:
        if l["fmv_usd"]:
            if l["symbol"] not in px or l["vest_date"] >= px[l["symbol"]][1]:
                px[l["symbol"]] = (l["fmv_usd"], l["vest_date"])
    for p in analysis["pieces"]:
        if p["sale_price_usd"]:
            if p["symbol"] not in px or p["sale_date"] >= px[p["symbol"]][1]:
                px[p["symbol"]] = (p["sale_price_usd"], p["sale_date"])
    return px


def suggest(profile, rsu_fy, analysis, holdings, rules, results, chosen, adv, fx_latest, today: date):
    S = []
    other = "old" if chosen == "new" else "new"
    base = results[chosen]["net_tax"]

    def add(title, saving, detail, kind="save", how=None):
        S.append({"title": title, "saving": round(max(0.0, saving)), "detail": detail, "kind": kind, "how": how or []})

    # 1. Regime
    diff = results[other]["net_tax"] - base
    if diff >= 0:
        add(f"Stay in the {chosen} regime", diff,
            f"The {chosen} regime costs ₹{diff:,.0f} less than the {other} regime with your current income and deductions.",
            "info", [f"Tell your employer you want the {chosen} regime (it affects monthly TDS).",
                     f"Choose the {chosen} regime when filing your ITR."])

    sal = profile["salary"]
    basic = num(sal.get("basic"))

    # 2. Employer NPS restructuring (works in both regimes)
    if basic > 0:
        R = rules[chosen]
        cap = R["employer_nps_pct"] * basic
        cur = num(sal.get("employer_nps"))
        if cap - cur > 5000:
            p = deepcopy(profile)
            p["salary"]["employer_nps"] = cap
            saving = base - _tax(p, rsu_fy, rules, chosen)
            if saving > 500:
                add("Move part of your salary into employer NPS (80CCD(2))", saving,
                    f"Your employer can contribute up to {int(R['employer_nps_pct'] * 100)}% of basic "
                    f"(₹{cap:,.0f}/yr) to NPS tax-free. You contribute ₹{cur:,.0f} today. Restructuring ₹{cap - cur:,.0f} "
                    "of your special allowance into NPS cuts the tax shown here. Your CTC stays the same.",
                    "save", ["Ask HR/payroll about the 'Corporate NPS' option (usually changeable once a year).",
                             "Money is locked till 60 (60% tax-free lump sum, partial withdrawals allowed).",
                             "Employer PF + NPS + superannuation above ₹7.5L/yr becomes taxable."])

    # 3. Old regime: what would it take?
    if chosen == "new":
        p = deepcopy(profile)
        L = rules["old"]["limits"]
        d = p["deductions"]
        d["80C"] = L["80C"]
        d["80CCD1B"] = L["80CCD1B"]
        d["80D_self"] = max(num(d.get("80D_self")), L["80D_self"])
        old_max = _tax(p, rsu_fy, rules, "old")
        need = None
        lo, hi = 0.0, 3000000.0
        if old_max > base:
            for _ in range(30):
                mid = (lo + hi) / 2
                q = deepcopy(p)
                q["deductions"]["other"] = num(q["deductions"].get("other")) + mid
                if _tax(q, rsu_fy, rules, "old") <= base:
                    hi = mid
                else:
                    lo = mid
            need = hi if hi < 2999999 else None
        if old_max < base:
            add("Old regime could be cheaper if you max out deductions", base - old_max,
                f"With full 80C (₹1.5L incl. PF), NPS 80CCD(1B) ₹50k and health insurance ₹25k, the old regime "
                f"tax would be ₹{old_max:,.0f}.", "save",
                ["80C: EPF/VPF, PPF, ELSS, life insurance, children's tuition, home-loan principal",
                 "80CCD(1B): extra ₹50,000 into your own NPS", "80D: health insurance for self/family and parents"])
        elif need is not None and S and S[0]["kind"] == "info":
            S[0]["detail"] += (f" Even with full 80C, NPS (80CCD(1B)) and 80D, the old regime would need another "
                               f"₹{need:,.0f} of deductions (e.g. HRA on rent, home-loan interest) to win.")

    # 4. HRA (old regime) if rent is not entered
    if num(sal.get("hra_received")) > 0 and not num(sal.get("rent_paid")) and basic:
        p = deepcopy(profile)
        p["salary"]["rent_paid"] = num(sal["hra_received"]) + 0.1 * basic
        old_hra = _tax(p, rsu_fy, rules, "old")
        if old_hra < base:
            add("If you pay rent, claim HRA (old regime)", base - old_hra,
                f"You receive ₹{num(sal['hra_received']):,.0f}/yr HRA. Paying rent of about "
                f"₹{p['salary']['rent_paid'] / 12:,.0f}/month makes the old regime cheaper by this amount.", "save",
                ["Enter your rent in Incomes & Deductions to see the exact figure.",
                 "Keep rent receipts; landlord PAN needed above ₹1L/yr."])

    # 5. RSU: wait for long-term status
    px = _latest_prices(analysis)
    mr = marginal_rate(profile, rsu_fy, rules, chosen)
    lt_rate = rules["cg"]["ltcg_112"] * (1 + min(results[chosen]["surcharge_rate"], 0.15)) * (1 + rules["cess"])
    soon = []
    for h in holdings:
        if h["symbol"] not in px or not fx_latest:
            continue
        vd = date.fromisoformat(h["vest_date"])
        lt_from = add_months(vd, rules["cg"]["foreign_ltcg_months"])
        price, pdate = px[h["symbol"]]
        gain = h["shares"] * (price * fx_latest - h["cost_per_share_inr"])
        if lt_from >= today and (lt_from - today).days <= 240 and gain > 0:
            soon.append((lt_from, h, gain, price, pdate))
    if soon:
        total = sum(g for _, _, g, _, _ in soon) * max(0.0, mr - lt_rate)
        lines = [f"{h['shares']:g} {h['symbol']} shares vested {h['vest_date']} → long-term after {lt.isoformat()}"
                 for lt, h, g, _, _ in sorted(soon, key=lambda x: x[0])[:6]]
        add("Hold RSUs a little longer before selling", total,
            f"Selling these shares after they cross 24 months taxes the gain at ~{lt_rate * 100:.1f}% instead of your "
            f"~{mr * 100:.1f}% slab rate. Estimated with the last known price ${soon[0][3]:,.2f} ({soon[0][4]}).",
            "save", lines)

    # 6. Tax-loss harvesting
    gains = max(0.0, results[chosen]["cg"]["stcg_slab"] + results[chosen]["cg"]["ltcg_112"])
    losers = []
    for h in holdings:
        if h["symbol"] in px and fx_latest:
            loss = h["shares"] * (h["cost_per_share_inr"] - px[h["symbol"]][0] * fx_latest)
            if loss > 1000:
                losers.append((h, loss))
    if gains > 0 and losers:
        loss_total = sum(l for _, l in losers)
        use = min(loss_total, gains)
        add("Book losses on RSU lots that are below cost", use * mr,
            f"You have ₹{gains:,.0f} of foreign-share gains this year and lots worth ~₹{loss_total:,.0f} below their "
            "vest value. Selling them before 31 March offsets the gains (India has no wash-sale rule; you can buy back).",
            "save", [f"{h['shares']:g} {h['symbol']} vested {h['vest_date']} (loss ~₹{l:,.0f})" for h, l in losers[:6]])

    # 7. Indian equity LTCG harvesting
    used_112a = results[chosen]["cg"]["ltcg_112a"]
    room = rules["cg"]["ltcg_112a_exempt"] - used_112a
    if room > 10000 and today.isoformat() <= rules["end"]:
        add("Harvest tax-free gains on Indian equity / equity mutual funds", room * rules["cg"]["ltcg_112a"] * 1.04,
            f"₹{room:,.0f} of long-term gains on listed Indian equity/equity MFs is still tax-free this FY. If you hold "
            "such investments for over a year, sell and rebuy to reset the cost and save tax on future gains.",
            "tip", ["Only for Indian listed shares / equity funds held > 12 months.", "Do it before 31 March."])

    # 8. Foreign tax credit
    ftc = results[chosen]["foreign_tax_credit"]
    if ftc > 0:
        add("Claim the US tax already withheld on dividends", ftc,
            "This credit is included in the calculation, but you only get it if you file Form 67 before the ITR.",
            "must", ["incometax.gov.in → e-File → Income Tax Forms → Form 67 (attach the broker tax statement)."])

    # 9. Avoid interest
    nxt = adv.get("next")
    if adv.get("required") and nxt and nxt.get("suggested_payment"):
        avoid = nxt.get("interest_234c", 0)
        add(f"Pay ₹{nxt['suggested_payment']:,.0f} advance tax by {date.fromisoformat(nxt['due_date']).strftime('%d %b')}",
            avoid, f"Paying on time avoids about ₹{avoid:,.0f} interest under 234C, and 234B interest later.", "must",
            ["incometax.gov.in → e-Pay Tax → Minor head (100) Advance Tax", "Then upload the challan here."])

    # 10. Refund expected
    if adv.get("balance", 0) < -5000:
        add("You have paid more than needed", 0,
            f"About ₹{-adv['balance']:,.0f} will come back as a refund after you file. Update your employer "
            "declarations to reduce monthly TDS.", "info")

    order = {"must": 0, "save": 1, "tip": 2, "info": 3}
    S.sort(key=lambda s: (order[s["kind"]], -s["saving"]))
    return S


def hra_plan(profile, rsu_fy, rules, results, manual=None):
    """How much HRA you can claim (old regime) and the rent you need to pay for it, with the tax effect."""
    from .tax_engine import hra_exemption
    sal = profile["salary"]
    basic, hra = num(sal.get("basic")), num(sal.get("hra_received"))
    city = profile.get("city") or "Other"
    cities50 = rules.get("hra_50pct_cities", [])
    if basic <= 0 or hra <= 0:
        return {"available": False, "reason": "Your payslips don't show HRA and basic salary, so the HRA exemption can't be worked out. "
                "HRA only helps if your salary includes an HRA component (old regime)."}
    is50 = city in cities50
    pct = 0.5 if is50 else 0.4
    cap_basic = pct * basic
    max_ex = min(hra, cap_basic)
    rent_for_max = max_ex + 0.1 * basic
    cur_rent = num(sal.get("rent_paid"))
    cur_ex, _ = hra_exemption(basic, hra, cur_rent, is50)
    new_tax = results["new"]["net_tax"]

    def old_tax(rent_year, full_deductions=False):
        p = deepcopy(profile)
        p["salary"]["rent_paid"] = rent_year
        if full_deductions:
            d = p["deductions"]
            d["80C"] = max(num(d.get("80C")), 150000)
            d["80CCD1B"] = max(num(d.get("80CCD1B")), 50000)
            d["80D_self"] = max(num(d.get("80D_self")), 25000)
        return _tax(p, rsu_fy, rules, "old")

    old_now = old_tax(cur_rent)
    old_max = old_tax(rent_for_max)
    old_max_all = old_tax(rent_for_max, True)
    # rent at which old regime = new regime (if any)
    breakeven = None
    if old_max < new_tax:
        lo, hi = 0.0, rent_for_max
        if old_tax(0) <= new_tax:
            breakeven = 0.0
        else:
            for _ in range(30):
                mid = (lo + hi) / 2
                if old_tax(mid) <= new_tax:
                    hi = mid
                else:
                    lo = mid
            breakeven = hi
    options = []
    seen = set()
    for f in (0.1 * basic, 0.1 * basic + 0.25 * max_ex, 0.1 * basic + 0.5 * max_ex, 0.1 * basic + 0.75 * max_ex, rent_for_max, rent_for_max * 1.25):
        m = round(f / 12 / 500) * 500
        if m in seen or m <= 0:
            continue
        seen.add(m)
        ex, _ = hra_exemption(basic, hra, m * 12, is50)
        ot = old_tax(m * 12)
        options.append({"rent_month": m, "rent_year": m * 12, "exemption": round(ex), "old_tax": round(ot),
                        "vs_new": round(ot - new_tax), "is_max": abs(f - rent_for_max) < 1})
    other50 = None
    if not is50:
        mx50 = min(hra, 0.5 * basic)
        if mx50 > max_ex:
            other50 = {"max_exemption": round(mx50), "rent_month": round((mx50 + 0.1 * basic) / 12),
                       "cities": cities50}
    return {
        "available": True, "city": city, "is50": is50, "pct": pct, "basic": round(basic), "hra": round(hra),
        "cap_basic": round(cap_basic), "ten_pct_basic": round(0.1 * basic),
        "max_exemption": round(max_ex), "rent_for_max_year": round(rent_for_max), "rent_for_max_month": round(rent_for_max / 12),
        "limited_by": "HRA received" if hra <= cap_basic else f"{int(pct * 100)}% of basic",
        "current_rent_year": round(cur_rent), "current_exemption": round(cur_ex),
        "new_tax": round(new_tax), "old_tax_now": round(old_now), "old_tax_max_rent": round(old_max),
        "old_tax_max_rent_all_deductions": round(old_max_all),
        "saving_vs_now_old": round(old_now - old_max),
        "breakeven_rent_month": round(breakeven / 12) if breakeven is not None else None,
        "better_regime_with_max_rent": "old" if old_max < new_tax else "new",
        "options": options, "if_50pct_city": other50,
        "caveats": [
            "Only rent you actually pay counts. Pay by bank transfer and keep a rent agreement and receipts.",
            "If rent is above ₹1 lakh a year, you need your landlord's PAN for your employer / ITR.",
            "If rent is above ₹50,000 a month, you must deduct 2% TDS (Sec 194-IB) and pay it to the government.",
            "Rent paid to parents is allowed if it is genuine; they must show it as their income.",
            "HRA exemption exists only in the old regime. The new regime ignores rent completely.",
        ],
    }
