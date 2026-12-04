"""
Advance tax schedule and interest (Sec 234B / 234C; Sec 424 / 425 of the 2025 Act).

* Advance tax is due if (tax − TDS − TCS) for the year is ≥ ₹10,000.
  A resident senior citizen (60+) with no business income is exempt.
* Cumulative instalments: 15% by 15 Jun, 45% by 15 Sep, 75% by 15 Dec, 100% by 15 Mar.
* 234C: 1% per month – 3 months on the shortfall of each of the first three
  instalments (only if paid < 12% / 36% / 75%), 1 month on the last one.
  Proviso: capital gains / dividends arising after an instalment date are
  excluded from the earlier instalments, as long as tax on them is paid in the
  remaining instalments. We model this by computing each instalment's
  liability only with gains/dividends dated on or before that due date.
* 234B: if advance tax paid by 31 March < 90% of assessed tax, 1% per month
  (part month = full month) from 1 April after the FY until payment.
  Interest is computed on amounts rounded down to the nearest ₹100.
"""
from datetime import date

from .tax_engine import compute, taxes_paid, num


def floor100(x):
    return int(max(0.0, x) // 100 * 100)


def months_234b(start_year: int, pay_date: date) -> int:
    ay_start = date(start_year + 1, 4, 1)
    if pay_date < ay_start:
        return 0
    return (pay_date.year - ay_start.year) * 12 + (pay_date.month - ay_start.month) + 1


def plan(profile, rsu_fy, rules, regime, payments, today: date, filing_date: date | None = None):
    sy = rules["start_year"]
    at = rules["advance_tax"]
    rate = at["interest_rate_per_month"]
    full = compute(profile, rsu_fy, rules, regime)
    credits = taxes_paid(profile)
    credit_total = credits["total_credit"]
    liability = max(0.0, full["net_tax"] - credit_total)
    senior_exempt = (profile.get("age") in ("60to80", "80plus")) and not profile.get("has_business_income")
    required = liability >= at["threshold"] and not senior_exempt

    fy_end = date(sy + 1, 3, 31)
    adv = sorted([p for p in payments if (p.get("kind") or "advance") == "advance"], key=lambda p: p["pay_date"])
    sat = [p for p in payments if p.get("kind") == "self_assessment"]
    paid_upto = lambda d: sum(num(p["amount"]) for p in adv if p["pay_date"] <= d.isoformat())
    total_adv_recorded = sum(num(p["amount"]) for p in adv)
    adv_by_fy_end = paid_upto(fy_end)

    rows = []
    for i, (mmdd, pct, min_pct, months) in enumerate(at["installments"]):
        m, d = int(mmdd[:2]), int(mmdd[3:])
        due = date(sy + 1 if m <= 3 else sy, m, d)
        last = i == len(at["installments"]) - 1
        res = full if last else compute(profile, rsu_fy, rules, regime, cutoff=due.isoformat())
        liab_i = max(0.0, res["net_tax"] - credit_total)
        req_cum = pct * liab_i
        paid_cum = paid_upto(due)
        shortfall = max(0.0, req_cum - paid_cum)
        interest = 0.0
        if required and paid_cum < min_pct * liab_i - 0.5:
            interest = floor100(shortfall) * rate * months
        if due < today:
            status = "short" if (required and interest > 0) else ("minor" if required and shortfall > 1 else "done")
        else:
            status = "upcoming"
        rows.append({"due_date": due.isoformat(), "pct": pct, "liability_basis": round(liab_i),
                     "required_cumulative": round(req_cum), "paid_cumulative": round(paid_cum),
                     "shortfall": round(shortfall), "interest_234c": round(interest), "status": status,
                     "months": months})

    # Suggested payments for upcoming instalments, assuming you pay exactly what is needed
    running = total_adv_recorded
    next_row = None
    for r in rows:
        if r["status"] == "upcoming":
            need = max(0.0, r["required_cumulative"] - running) if required else 0.0
            r["suggested_payment"] = round(need)
            running += need
            if next_row is None:
                next_row = r
                r["status"] = "next"
        else:
            r["suggested_payment"] = 0

    interest_locked = sum(r["interest_234c"] for r in rows if r["status"] in ("short", "done", "minor"))
    interest_if_unpaid = sum(r["interest_234c"] for r in rows)

    # 234B — assume remaining balance paid at filing
    filing_date = filing_date or date(sy + 1, 7, 31)
    adv_for_234b = adv_by_fy_end if today > fy_end else max(adv_by_fy_end, running if required else adv_by_fy_end)
    assessed = liability
    int_234b_projected = 0.0
    if required and adv_for_234b < 0.9 * assessed:
        int_234b_projected = floor100(assessed - adv_for_234b) * rate * months_234b(sy, filing_date)
    int_234b_current = 0.0
    if required and adv_by_fy_end < 0.9 * assessed:
        int_234b_current = floor100(assessed - adv_by_fy_end) * rate * months_234b(sy, filing_date)

    sa_paid = sum(num(p["amount"]) for p in sat)
    balance = assessed - total_adv_recorded - sa_paid

    if not required:
        if senior_exempt:
            headline = "Advance tax not required (resident senior citizen without business income)."
        elif liability <= 0:
            headline = "Your TDS/TCS already covers the estimated tax. No advance tax is due."
        else:
            headline = (f"Estimated tax after TDS is ₹{liability:,.0f}, which is below ₹{at['threshold']:,}. "
                        "No advance tax is needed. Pay it as self-assessment tax before filing.")
    elif next_row:
        if next_row["suggested_payment"] > 0:
            headline = (f"Pay ₹{next_row['suggested_payment']:,.0f} by "
                        f"{date.fromisoformat(next_row['due_date']).strftime('%d %b %Y')} to reach "
                        f"{int(next_row['pct'] * 100)}% of your estimated net tax.")
        else:
            headline = (f"You are on track: nothing more due for the "
                        f"{date.fromisoformat(next_row['due_date']).strftime('%d %b %Y')} instalment.")
    elif today <= fy_end:
        rem = max(0.0, liability - total_adv_recorded)
        headline = (f"All instalment dates have passed. Pay the remaining ₹{rem:,.0f} by 31 March "
                    "(counts as advance tax for 234B).") if rem > 0 else "Advance tax fully paid for the year."
    else:
        headline = (f"FY is over. Pay ₹{max(0, balance):,.0f} as self-assessment tax (+ interest) before filing."
                    if balance > 0 else "Taxes fully paid for the year.")

    return {
        "regime": regime, "required": required, "headline": headline,
        "total_tax": full["net_tax"], "credits": credits, "liability_after_tds": round(liability),
        "advance_paid": round(total_adv_recorded), "self_assessment_paid": round(sa_paid),
        "balance": round(balance), "installments": rows, "next": next_row,
        "interest_234c_locked": round(interest_locked), "interest_234c_if_no_more_payments": round(interest_if_unpaid),
        "interest_234b_if_you_follow_plan": round(int_234b_projected),
        "interest_234b_with_current_payments": round(int_234b_current),
        "filing_date_assumed": filing_date.isoformat(),
    }
