"""
Income-tax computation for a resident individual (salaried, with investments).

compute(profile, rsu_fy, rules, regime, cutoff=None) -> detailed result

`cutoff` (ISO date) keeps only capital gains / dividends dated on or before
that date. It is used for the 234C proviso (gains that arise later in the year
do not create an instalment shortfall for earlier instalments).
"""
from .rules import OLD_SLABS

CG_TYPES = ("stcg_slab", "stcg_111a", "ltcg_112", "ltcg_112a")
DATED_TYPES = CG_TYPES + ("dividend",)

DATED_TYPE_LABELS = {
    "stcg_111a": "STCG – listed Indian equity / equity MF (Sec 111A, 20%)",
    "ltcg_112a": "LTCG – listed Indian equity / equity MF (Sec 112A, 12.5% over ₹1.25L)",
    "stcg_slab": "STCG – taxed at slab (foreign shares ≤24m, debt MF, gold, etc.)",
    "ltcg_112": "LTCG – other assets (Sec 112, 12.5%: foreign shares >24m, property, etc.)",
    "dividend": "Dividend income (slab rate)",
}


def num(x):
    try:
        return float(x) if x not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


def slab_tax(income, slabs):
    tax, prev = 0.0, 0.0
    for upper, rate in slabs:
        top = income if upper is None else min(income, upper)
        if top > prev:
            tax += (top - prev) * rate
        if upper is None or income <= upper:
            break
        prev = upper
    return tax


def surcharge_bracket(total_income, table):
    rate, thr = 0.0, None
    for threshold, r in table:
        if total_income > threshold:
            rate, thr = r, threshold
    return rate, thr


def round10(x):
    return int(round(x / 10.0)) * 10


def hra_exemption(basic, hra, rent, is_50pct_city):
    if hra <= 0 or rent <= 0:
        return 0.0, None
    a = hra
    b = rent - 0.10 * basic
    c = (0.50 if is_50pct_city else 0.40) * basic
    ex = max(0.0, min(a, b, c))
    return ex, {"hra_received": a, "rent_minus_10pct_basic": max(0.0, b),
                "pct_of_basic": c, "pct": "50%" if is_50pct_city else "40%"}


def _set_off_cg(buckets, bf_stcl, bf_ltcl):
    b = dict(buckets)
    st_loss = bf_stcl + sum(-b[k] for k in ("stcg_slab", "stcg_111a") if b[k] < 0)
    lt_loss = bf_ltcl + sum(-b[k] for k in ("ltcg_112", "ltcg_112a") if b[k] < 0)
    for k in CG_TYPES:
        b[k] = max(0.0, b[k])
    for k in ("ltcg_112", "ltcg_112a"):            # LT losses only against LT gains
        use = min(lt_loss, b[k]); b[k] -= use; lt_loss -= use
    for k in ("stcg_slab", "stcg_111a", "ltcg_112", "ltcg_112a"):   # ST losses against anything
        use = min(st_loss, b[k]); b[k] -= use; st_loss -= use
    return b, {"stcl_carry_forward": st_loss, "ltcl_carry_forward": lt_loss}


def _tax_core(n, div, s111a, l112, l112a, ctx):
    """Tax before cess for given income components. Returns dict."""
    slabs, cg, regime = ctx["slabs"], ctx["cg"], ctx["regime"]
    R = ctx["R"]
    normal_tax = slab_tax(n, slabs)
    basic = slabs[0][0] if slabs[0][1] == 0 else 0
    unused = max(0.0, basic - n)

    def absorb(base):
        nonlocal unused
        use = min(unused, base)
        unused -= use
        return base - use

    b111a = absorb(s111a)
    b112 = absorb(l112)
    b112a = absorb(max(0.0, l112a - cg["ltcg_112a_exempt"]))
    t111a = b111a * cg["stcg_111a"]
    t112 = b112 * cg["ltcg_112"]
    t112a = b112a * cg["ltcg_112a"]
    special_tax = t111a + t112 + t112a
    total_income = n + s111a + l112 + l112a

    rebate = mr87 = 0.0
    if regime == "new":
        if total_income <= R["rebate_limit"]:
            rebate = min(normal_tax, R["rebate_max"])     # not available on special-rate tax
        else:
            excess = total_income - R["rebate_limit"]
            if normal_tax + special_tax > excess:
                mr87 = max(0.0, min(normal_tax, normal_tax + special_tax - excess))
    else:
        if total_income <= R["rebate_limit"]:
            rebate = min(normal_tax + t111a + t112, R["rebate_max"])   # not on 112A tax
    tax_after_rebate = max(0.0, normal_tax + special_tax - rebate - mr87)

    rate, thr = surcharge_bracket(total_income, R["surcharge"])
    div_tax = normal_tax - slab_tax(max(0.0, n - div), slabs)
    capped = min(rate, cg["special_surcharge_cap"])
    surcharge = max(0.0, (normal_tax - div_tax) * rate + (div_tax + special_tax) * capped) if rate else 0.0
    return {
        "normal_tax": normal_tax, "tax_111a": t111a, "tax_112": t112, "tax_112a": t112a,
        "ltcg_112a_taxable": b112a, "special_tax": special_tax, "rebate": rebate, "rebate_marginal_relief": mr87,
        "tax_after_rebate": tax_after_rebate, "surcharge_rate": rate, "surcharge_threshold": thr,
        "surcharge": surcharge, "total_income": total_income,
    }


def _reduce_to(n, div, s111a, l112, l112a, target):
    excess = (n + s111a + l112 + l112a) - target
    cut = min(n, excess); n -= cut; excess -= cut
    div = min(div, n)
    for name in ("l112a", "l112", "s111a"):
        v = {"l112a": l112a, "l112": l112, "s111a": s111a}[name]
        cut = min(v, excess); excess -= cut
        if name == "l112a": l112a -= cut
        elif name == "l112": l112 -= cut
        else: s111a -= cut
    return n, div, s111a, l112, l112a


def compute(profile: dict, rsu_fy: dict | None, rules: dict, regime: str, cutoff: str | None = None):
    old = regime == "old"
    R = rules["old"] if old else rules["new"]
    cg = rules["cg"]
    age = profile.get("age") or "below60"
    slabs = R["slabs_by_age"].get(age, OLD_SLABS["below60"]) if old else R["slabs"]
    sal = profile.get("salary", {}) or {}
    hp = profile.get("house", {}) or {}
    oth = profile.get("other", {}) or {}
    ded = profile.get("deductions", {}) or {}
    bf = profile.get("bf_losses", {}) or {}
    rsu_fy = rsu_fy or {}
    lines, notes = [], []

    def line(section, label, amount, note=None, kind="item"):
        lines.append({"section": section, "label": label, "amount": round(amount, 2), "note": note, "kind": kind})

    # ---------------- Salary ----------------
    gross = num(sal.get("gross"))
    perq = 0.0
    if not sal.get("rsu_included_in_gross"):
        if sal.get("rsu_perq_override") not in (None, ""):
            perq = num(sal.get("rsu_perq_override"))
        else:
            perq = num(rsu_fy.get("perquisite_inr"))
    f16 = sal.get("source") == "form16"
    line("Salary", "Salary u/s 17(1) + 17(3), from Form 16" if f16 else "Gross salary (excl. RSU/ESPP)", gross,
         sal.get("source_note"))
    if perq:
        line("Salary", "Perquisites u/s 17(2) (RSU / ESPP etc.), from Form 16" if f16 else "RSU / ESPP perquisite (Sec 17(2))", perq,
             "From your vest records" if sal.get("rsu_perq_override") in (None, "") else
             ("Form 16 item 1(b)" if f16 else "Override from payslip/Form 16"))
    total_salary = gross + perq
    exempt = 0.0
    if old:
        city = profile.get("city") or "Other"
        is50 = city in rules.get("hra_50pct_cities", [])
        hra_ex, hra_detail = hra_exemption(num(sal.get("basic")), num(sal.get("hra_received")),
                                           num(sal.get("rent_paid")), is50)
        if hra_ex:
            line("Salary", "Less: HRA exemption (Sec 10(13A))", -hra_ex,
                 f"Least of HRA ₹{hra_detail['hra_received']:,.0f}, rent−10% basic ₹{hra_detail['rent_minus_10pct_basic']:,.0f}, "
                 f"{hra_detail['pct']} of basic ₹{hra_detail['pct_of_basic']:,.0f}")
        lta = num(sal.get("lta_exempt"))
        if lta:
            line("Salary", "Less: LTA exemption (Sec 10(5))", -lta)
        oe = num(sal.get("other_exempt"))
        if oe:
            line("Salary", "Less: Other exempt allowances", -oe)
        exempt = hra_ex + lta + oe
    std = min(R["std_deduction"], max(0.0, total_salary - exempt))
    line("Salary", f"Less: Standard deduction (Sec 16(ia))", -std)
    pt = 0.0
    if old:
        pt = min(num(sal.get("professional_tax")), R["limits"]["professional_tax"])
        if pt:
            line("Salary", "Less: Professional tax (Sec 16(iii))", -pt)
    salary_income = max(0.0, total_salary - exempt - std - pt)
    line("Salary", "Income from salary", salary_income, kind="subtotal")

    # ---------------- House property ----------------
    self_int = num(hp.get("self_interest"))
    rent = num(hp.get("let_rent"))
    hp_income = 0.0
    if old and self_int:
        allowed = min(self_int, R["limits"]["24b_self_occupied"])
        line("House property", "Self-occupied: interest on home loan (Sec 24(b))", -allowed)
        hp_income -= allowed
    elif self_int and not old:
        notes.append("New regime: interest on a self-occupied home loan is not deductible.")
    if rent or num(hp.get("let_interest")):
        nav = rent - num(hp.get("let_municipal"))
        sd30 = 0.30 * max(0.0, nav)
        li = num(hp.get("let_interest"))
        line("House property", "Let-out: annual value (rent − municipal tax)", nav)
        line("House property", "Less: 30% standard deduction (Sec 24(a))", -sd30)
        line("House property", "Less: interest on loan (Sec 24(b))", -li)
        hp_income += nav - sd30 - li
    hp_setoff = hp_income
    if hp_income < 0:
        if old:
            hp_setoff = max(hp_income, -R["limits"]["hp_loss_setoff"])
        else:
            hp_setoff = 0.0
            notes.append("New regime: house-property loss cannot be set off against other income.")
        if hp_setoff != hp_income:
            notes.append(f"House-property loss of ₹{-(hp_income - hp_setoff):,.0f} to carry forward (up to 8 years).")
    if self_int or rent:
        line("House property", "Income from house property (after set-off limit)", hp_setoff, kind="subtotal")

    # ---------------- Business income (own business / freelancing + intraday / F&O from broker statements) ----------------
    biz = profile.get("business") or {}
    spec, nonspec = num(biz.get("speculative")), num(biz.get("non_speculative"))
    own = own_business(profile.get("biz"))
    if own["kind"]:
        line("Business income", own["label"], own["income"], own["note"])
        notes.extend(own["warnings"])
        nonspec_trading = nonspec
        nonspec += own["income"]
    else:
        nonspec_trading = nonspec
    biz_income = 0.0
    if spec or nonspec:
        if nonspec_trading:
            line("Business income", "F&O (non-speculative business income)", nonspec_trading)
        if spec:
            line("Business income", "Intraday equity (speculative business income)", spec)
        spec_pos = max(0.0, spec)
        nonspec_pos = max(0.0, nonspec)
        if nonspec < 0:
            use = min(-nonspec, spec_pos)                # non-speculative loss can absorb speculative profit
            spec_pos -= use
            if -nonspec - use > 0.5:
                notes.append(f"F&O loss of ₹{-nonspec - use:,.0f} is not set off against salary; carry it forward "
                             "(8 years) by filing ITR-3 on time.")
        if spec < 0:
            notes.append(f"Intraday (speculative) loss of ₹{-spec:,.0f} can only be set off against speculative "
                         "income; carry it forward (4 years) by filing ITR-3 on time.")
        biz_income = spec_pos + nonspec_pos
        line("Business income", "Income from business (taxed at slab rates)", biz_income, kind="subtotal")
        if spec or nonspec_trading:
            notes.append("Intraday / F&O income means you file ITR-3 (not ITR-2).")

    # ---------------- Dated items (CG, dividends) ----------------
    dated = [dict(d, source=d.get("source", "manual")) for d in (profile.get("dated") or [])]
    dated += list(rsu_fy.get("dated_entries") or [])
    if cutoff:
        dated = [d for d in dated if (d.get("date") or "0000")[:10] <= cutoff]
    buckets = {k: 0.0 for k in CG_TYPES}
    dividends = foreign_div = foreign_tax = 0.0
    for d in dated:
        t = d.get("type")
        amt = num(d.get("amount"))
        if t == "dividend":
            dividends += amt
            if d.get("source") == "rsu" or num(d.get("foreign_tax")) > 0:
                foreign_div += amt
                foreign_tax += num(d.get("foreign_tax"))
        elif t in buckets:
            buckets[t] += amt

    # ---------------- Other sources ----------------
    sav = num(oth.get("savings_interest"))
    fd = num(oth.get("fd_interest"))
    oi = num(oth.get("other_income"))
    other_sources = sav + fd + oi + dividends
    if sav: line("Other sources", "Savings bank interest", sav)
    if fd: line("Other sources", "FD / RD / bond interest", fd)
    if dividends: line("Other sources", "Dividends (Indian + foreign, gross)", dividends)
    if oi: line("Other sources", "Other income", oi)
    line("Other sources", "Income from other sources", other_sources, kind="subtotal")

    # ---------------- Capital gains ----------------
    net_cg, cf = _set_off_cg(buckets, num(bf.get("stcl")), num(bf.get("ltcl")))
    for k in CG_TYPES:
        if buckets[k] or net_cg[k]:
            line("Capital gains", DATED_TYPE_LABELS[k], buckets[k],
                 f"after loss set-off: ₹{net_cg[k]:,.0f}" if abs(net_cg[k] - buckets[k]) > 0.5 else None)
    if num(bf.get("stcl")) or num(bf.get("ltcl")):
        line("Capital gains", "Brought-forward losses used", -(num(bf.get("stcl")) + num(bf.get("ltcl"))
                                                               - cf["stcl_carry_forward"] - cf["ltcl_carry_forward"]))
    for k, lbl in (("stcl_carry_forward", "short-term"), ("ltcl_carry_forward", "long-term")):
        if cf[k] > 0.5:
            notes.append(f"Unabsorbed {lbl} capital loss ₹{cf[k]:,.0f} can be carried forward 8 years (file ITR on time).")

    normal_gti = max(0.0, salary_income + hp_setoff + biz_income + other_sources + net_cg["stcg_slab"])
    special_income = net_cg["stcg_111a"] + net_cg["ltcg_112"] + net_cg["ltcg_112a"]
    line("Total", "Gross total income", normal_gti + special_income, kind="subtotal")

    # ---------------- Deductions ----------------
    dlines = []
    basic = num(sal.get("basic"))
    enps = num(sal.get("employer_nps"))
    if enps:
        cap = R["employer_nps_pct"] * basic if basic else enps
        dlines.append(("80CCD(2) Employer NPS", min(enps, cap),
                       f"capped at {int(R['employer_nps_pct'] * 100)}% of basic" if enps > cap else None))
    if old:
        L = R["limits"]
        senior = age in ("60to80", "80plus")
        dlines.append(("80C (EPF, PPF, ELSS, LIC, principal, tuition…)", min(num(ded.get("80C")), L["80C"]), None))
        dlines.append(("80CCD(1B) Own NPS", min(num(ded.get("80CCD1B")), L["80CCD1B"]), None))
        dlines.append(("80D Health insurance – self/family",
                       min(num(ded.get("80D_self")), L["80D_self_senior"] if (ded.get("self_senior") or senior) else L["80D_self"]), None))
        dlines.append(("80D Health insurance – parents",
                       min(num(ded.get("80D_parents")), L["80D_parents_senior"] if ded.get("parents_senior") else L["80D_parents"]), None))
        dlines.append(("80E Education-loan interest", num(ded.get("80E")), "interest only, no upper limit" if num(ded.get("80E")) else None))
        e_a, e_b = num(ded.get("80EEA")), num(ded.get("80EEB"))
        dlines.append(("80EEA Extra home-loan interest (affordable house)", min(e_a, L["80EEA"]), "capped at ₹1.5L" if e_a > L["80EEA"] else None))
        dlines.append(("80EEB Electric-vehicle loan interest", min(e_b, L["80EEB"]), "capped at ₹1.5L" if e_b > L["80EEB"] else None))
        for key, lbl in (("80DD", "80DD Disabled dependant"), ("80U", "80U Own disability")):
            lvl = ded.get(key) or ""
            if lvl in ("normal", "severe"):
                dlines.append((lbl, L[key + "_severe"] if lvl == "severe" else L[key],
                               "severe disability (80% or more)" if lvl == "severe" else "disability of 40% or more"))
        ddb, ddb_cap = num(ded.get("80DDB")), L["80DDB_senior"] if ded.get("ddb_senior") else L["80DDB"]
        dlines.append(("80DDB Treatment of specified diseases", min(ddb, ddb_cap), f"capped at ₹{ddb_cap:,}" if ddb > ddb_cap else None))
        dlines.append(("80GGC Donations to political parties", num(ded.get("80GGC")), None))
        if senior:
            dlines.append(("80TTB Deposit interest (senior)", min(sav + fd, L["80TTB"]), None))
        else:
            dlines.append(("80TTA Savings interest", min(sav, L["80TTA"]), None))
        dlines.append(("Other deductions", num(ded.get("other")), None))
        # 80GG and 80G depend on income left after the other deductions
        base_ded = sum(a for _, a, _ in dlines)
        rent_paid = num(sal.get("rent_paid"))
        gg = 0.0
        if ded.get("claim_80gg") and rent_paid:
            if num(sal.get("hra_received")) > 0:
                notes.append("80GG is not allowed because you receive HRA from your employer (claim the HRA exemption instead).")
            else:
                adj = max(0.0, normal_gti - base_ded)
                gg = max(0.0, min(12 * L["80GG_month"], 0.25 * adj, rent_paid - 0.10 * adj))
                dlines.append(("80GG Rent paid (no HRA)", gg,
                               f"least of ₹{12 * L['80GG_month']:,}/yr, 25% of adjusted income ₹{0.25 * adj:,.0f}, "
                               f"rent − 10% of adjusted income ₹{max(0.0, rent_paid - 0.10 * adj):,.0f}. File Form 10BA"))
        g100, g50, g_old = num(ded.get("80G_100")), num(ded.get("80G_50")), num(ded.get("80G"))
        dons = [d for d in (profile.get("donations") or []) if num(d.get("amount"))]
        if dons:                          # donation-by-donation details win over the two totals
            def _elig(d):
                cash = num(d.get("cash"))
                return max(0.0, num(d.get("amount")) - cash) + (cash if cash <= 2000 else 0)
            g100 = sum(_elig(d) for d in dons if (d.get("kind") or "100") != "50")
            g50 = sum(_elig(d) for d in dons if d.get("kind") == "50")
            g_old = 0.0
        if g100 or g50 or g_old:
            ql = L["80G_qualifying_pct"] * max(0.0, normal_gti - base_ded - gg)
            g = g100 + 0.5 * min(g50, ql) + g_old
            dlines.append(("80G Donations", g, (f"100% of ₹{g100:,.0f}" if g100 else "") + (" + " if g100 and g50 else "")
                           + (f"50% of ₹{min(g50, ql):,.0f} (limited to 10% of adjusted income ₹{ql:,.0f})" if g50 else "")
                           + (" + eligible amount entered earlier" if g_old else "")))
    total_ded_raw = sum(a for _, a, _ in dlines)
    total_ded = min(total_ded_raw, normal_gti)
    for lbl, a, nt in dlines:
        if a:
            line("Deductions", lbl, -a, nt)
    if total_ded < total_ded_raw:
        notes.append("Deductions are limited to income other than special-rate capital gains.")
    line("Deductions", "Total deductions (Chapter VI-A)", -total_ded, kind="subtotal")

    normal_income = normal_gti - total_ded
    total_income = normal_income + special_income
    line("Total", "Total taxable income", total_income, kind="total")

    # ---------------- Tax ----------------
    ctx = {"slabs": slabs, "cg": cg, "regime": regime, "R": R}
    div_in_normal = min(dividends, normal_income)
    core = _tax_core(normal_income, div_in_normal, net_cg["stcg_111a"], net_cg["ltcg_112"], net_cg["ltcg_112a"], ctx)
    sur_mr = 0.0
    if core["surcharge_rate"]:
        reduced = _reduce_to(normal_income, div_in_normal, net_cg["stcg_111a"], net_cg["ltcg_112"],
                             net_cg["ltcg_112a"], core["surcharge_threshold"])
        at_thr = _tax_core(*reduced, ctx)
        cap = at_thr["tax_after_rebate"] + at_thr["surcharge"] + (total_income - core["surcharge_threshold"])
        if core["tax_after_rebate"] + core["surcharge"] > cap:
            sur_mr = min(core["surcharge"], core["tax_after_rebate"] + core["surcharge"] - cap)
    surcharge = core["surcharge"] - sur_mr
    cess = rules["cess"] * (core["tax_after_rebate"] + surcharge)
    total_tax = round10(core["tax_after_rebate"] + surcharge + cess)

    S = rules["sections"]
    line("Tax", "Tax on normal income at slab rates", core["normal_tax"])
    if core["tax_111a"]: line("Tax", "Tax on STCG u/s 111A @ 20%", core["tax_111a"])
    if core["tax_112"]: line("Tax", "Tax on LTCG u/s 112 @ 12.5%", core["tax_112"])
    if net_cg["ltcg_112a"]:
        line("Tax", "Tax on LTCG u/s 112A @ 12.5%", core["tax_112a"],
             f"taxable ₹{core['ltcg_112a_taxable']:,.0f} after ₹{cg['ltcg_112a_exempt']:,} exemption")
    if core["rebate"]: line("Tax", f"Less: Rebate u/s {S['rebate']}", -core["rebate"])
    if core["rebate_marginal_relief"]: line("Tax", "Less: Marginal relief on rebate", -core["rebate_marginal_relief"])
    if core["surcharge"]:
        line("Tax", f"Surcharge @ {int(core['surcharge_rate'] * 100)}%", core["surcharge"],
             "capped at 15% on capital gains & dividends")
    if sur_mr: line("Tax", "Less: Marginal relief on surcharge", -sur_mr)
    line("Tax", "Health & education cess @ 4%", cess)
    line("Tax", "Total tax liability (rounded)", total_tax, kind="total")

    ftc = 0.0
    if foreign_tax and total_income > 0:
        avg = total_tax / total_income
        ftc = min(foreign_tax, foreign_div * avg)
        line("Tax", "Less: Foreign tax credit (US withholding on dividends)", -ftc,
             f"US tax ₹{foreign_tax:,.0f}, limited to Indian tax on that income. File Form 67 before ITR.")
    net_tax = max(0.0, total_tax - ftc)
    line("Tax", "Net tax after foreign tax credit", net_tax, kind="total")

    return {
        "regime": regime, "lines": lines, "notes": notes,
        "salary_income": salary_income, "rsu_perquisite": perq, "hp_income": hp_setoff, "business_income": biz_income,
        "other_sources": other_sources, "dividends": dividends, "cg": net_cg, "cg_raw": buckets,
        "carry_forward": cf, "gross_total_income": normal_gti + special_income, "deductions": total_ded,
        "normal_income": normal_income, "special_income": special_income, "total_income": total_income,
        "normal_tax": core["normal_tax"], "special_tax": core["special_tax"], "rebate": core["rebate"] + core["rebate_marginal_relief"],
        "surcharge": surcharge, "surcharge_rate": core["surcharge_rate"], "cess": cess,
        "total_tax": total_tax, "foreign_tax_credit": ftc, "net_tax": net_tax,
        "effective_rate": (net_tax / total_income) if total_income else 0.0,
    }


# Presumptive taxation limits (Sec 44AD / 44ADA, as amended by Finance Act 2023)
PRESUMPTIVE = {
    "44ADA": {"limit": 5000000, "limit_low_cash": 7500000, "rate": 0.50},
    "44AD": {"limit": 20000000, "limit_low_cash": 30000000, "rate_digital": 0.06, "rate_cash": 0.08},
}
BIZ_KINDS = {"44ADA": "Freelancing / profession, presumptive (44ADA)", "44AD": "Small business, presumptive (44AD)",
             "actual": "Business / freelancing: actual profit (receipts − expenses)"}


def own_business(biz):
    """Business or freelancing income you run yourself (not share trading)."""
    biz = biz or {}
    kind = biz.get("kind") or ""
    out = {"kind": "", "income": 0.0, "label": "", "note": None, "warnings": [], "presumptive": False, "eligible": True,
           "receipts": 0.0, "cash": 0.0, "expenses": 0.0, "minimum": 0.0}
    if kind not in BIZ_KINDS:
        return out
    rec, cash = num(biz.get("receipts")), min(num(biz.get("receipts_cash")), num(biz.get("receipts")))
    declared = num(biz.get("declared_profit"))
    out.update(kind=kind, receipts=rec, cash=cash, label=BIZ_KINDS[kind], presumptive=kind in PRESUMPTIVE)
    low_cash = rec <= 0 or cash <= 0.05 * rec
    if kind == "44ADA":
        P = PRESUMPTIVE[kind]
        minimum = P["rate"] * rec
        limit = P["limit_low_cash"] if low_cash else P["limit"]
        out["note"] = f"50% of gross receipts ₹{rec:,.0f} = ₹{minimum:,.0f}" + (f"; you declared ₹{declared:,.0f}" if declared > minimum else "")
    elif kind == "44AD":
        P = PRESUMPTIVE[kind]
        minimum = P["rate_digital"] * (rec - cash) + P["rate_cash"] * cash
        limit = P["limit_low_cash"] if low_cash else P["limit"]
        out["note"] = (f"6% of bank / digital receipts ₹{rec - cash:,.0f} + 8% of cash ₹{cash:,.0f} = ₹{minimum:,.0f}"
                       + (f"; you declared ₹{declared:,.0f}" if declared > minimum else ""))
    else:
        exp = num(biz.get("expenses"))
        out.update(expenses=exp, income=rec - exp, note=f"receipts ₹{rec:,.0f} − expenses ₹{exp:,.0f}")
        return out
    out["minimum"] = minimum
    out["income"] = max(minimum, declared)
    if rec > limit:
        out["eligible"] = False
        out["warnings"].append(f"Receipts of ₹{rec:,.0f} are above the ₹{limit / 1e5:,.0f} lakh limit for Sec {kind}"
                               f"{'' if low_cash else ' (the higher limit needs cash receipts within 5%)'}: keep books, "
                               "get them audited if required, and file ITR-3 with actual profit.")
    return out


def taxes_paid(profile: dict):
    t = profile.get("taxes", {}) or {}
    tds_salary = num(t.get("tds_salary_till_date")) + num(t.get("tds_salary_remaining"))
    return {"tds_salary": tds_salary, "tds_other": num(t.get("tds_other")), "tcs": num(t.get("tcs")),
            "total_credit": tds_salary + num(t.get("tds_other")) + num(t.get("tcs"))}
