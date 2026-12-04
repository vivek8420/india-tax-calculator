"""
RSU / ESPP / foreign-share computations for an Indian resident.

Rules applied
-------------
* Vest (RSU) / purchase (ESPP): perquisite taxed as SALARY =
      shares x (FMV - price paid) x USD/INR rate.
  The FX rate defaults to the SBI TT buying rate on the last day of the month
  preceding the vest month (Rule 115 / Rule 206). Employers sometimes use the
  vest-day rate -- you can switch the rule in Settings or override per lot with
  the figure from your payslip / Form 16.
* Cost of acquisition for capital gains = FMV that was taxed as perquisite
  (in INR, same rate). For plain purchases (e.g. dividend reinvestment) the
  cost is the price paid.
* Shares withheld by the employer for tax (net settlement) never reach you:
  they are part of the perquisite but are not a sale by you, so no capital gain.
  Sell-to-cover trades done by the broker ARE sales and should be imported as sales.
* Sale: proceeds converted at the TT buying rate of the last day of the month
  preceding the sale month (Rule 115). Brokerage/fees are deductible.
* Foreign (not listed in India) shares: long term if held MORE than 24 months
  -> taxed at 12.5% without indexation (Sec 112), no 1.25 lakh exemption.
  Otherwise short term -> added to income and taxed at slab rates.
* Lot matching: if the sale record names the acquisition date we use that lot
  (specific identification, as in your broker statement). Otherwise FIFO, except
  that a sale within 5 days after a vest (sell-to-cover / immediate sale) is
  matched to that vest (setting "lot_matching" = "fifo_stc"; "fifo" = strict FIFO).
* Dividends: taxed at slab rate in India; US withholding (25% under DTAA with
  W-8BEN, else 30%) is claimable as Foreign Tax Credit (file Form 67 before the ITR).
"""
from datetime import date

from .fx import FxTable, add_months, to_date, RULE_LAST_DAY_PREV_MONTH, RULE_ON_DATE

EPS = 1e-6
STC_DAYS = 5


def _f(x, default=0.0):
    try:
        if x is None or x == "":
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def analyse(lots, sales, dividends, fx: FxTable, settings: dict):
    perq_rule = settings.get("fx_rule_perquisite", RULE_LAST_DAY_PREV_MONTH)
    sale_rule = settings.get("fx_rule_sale", RULE_LAST_DAY_PREV_MONTH)
    div_rule = settings.get("fx_rule_dividend", RULE_LAST_DAY_PREV_MONTH)
    ltcg_months = int(settings.get("foreign_ltcg_months", 24))
    match_rule = settings.get("lot_matching", "fifo_stc")
    warnings = []

    out_lots = []
    for v in sorted(lots, key=lambda r: (r["vest_date"], r["id"])):
        kind = (v.get("kind") or "RSU").upper()
        shares = _f(v.get("shares"))
        fmv = _f(v.get("fmv_usd"))
        paid = _f(v.get("purchase_price_usd"))
        if kind == "PURCHASE" and not fmv:
            fmv = paid
        withheld = _f(v.get("shares_withheld"))
        if v.get("fx_override"):
            fxr = {"rate": _f(v["fx_override"]), "rate_date": None, "target_date": v["vest_date"],
                   "source": "override", "warning": None}
        else:
            fxr = fx.lookup(v["vest_date"], perq_rule)
        rate = fxr["rate"]
        if fxr["warning"]:
            warnings.append(f"{kind} lot {v['vest_date']} ({v.get('symbol')}): {fxr['warning']}")
        if not fmv:
            warnings.append(f"{kind} lot {v['vest_date']} ({v.get('symbol')}): FMV per share is missing")

        if kind == "PURCHASE":
            perq_inr = 0.0
            cost_ps_inr = paid * rate
        else:
            perq_override = v.get("perq_inr_override")
            if perq_override not in (None, ""):
                perq_inr = _f(perq_override)
                cost_ps_inr = (perq_inr + shares * paid * rate) / shares if shares else 0.0
            else:
                perq_inr = shares * max(0.0, fmv - paid) * rate
                cost_ps_inr = fmv * rate
        out_lots.append({
            "id": v["id"], "kind": kind, "symbol": (v.get("symbol") or "").upper(),
            "grant_id": v.get("grant_id"), "vest_date": v["vest_date"], "shares": shares,
            "fmv_usd": fmv, "purchase_price_usd": paid, "shares_withheld": withheld,
            "available": max(0.0, shares - withheld), "fx_rate": rate, "fx_rate_date": fxr["rate_date"],
            "fx_target_date": fxr["target_date"], "fx_source": fxr["source"],
            "perq_inr": round(perq_inr, 2), "cost_per_share_inr": cost_ps_inr,
            "remaining": max(0.0, shares - withheld), "pieces": [],
        })

    lots_by_symbol = {}
    for lot in out_lots:
        lots_by_symbol.setdefault(lot["symbol"], []).append(lot)

    pieces = []
    for s in sorted(sales, key=lambda r: (r["sale_date"], r["id"])):
        sym = (s.get("symbol") or "").upper()
        qty = _f(s.get("shares"))
        price = _f(s.get("price_usd"))
        fees = _f(s.get("fees_usd"))
        if qty <= 0:
            warnings.append(f"Sale {s['sale_date']}: quantity is zero/missing")
            continue
        if s.get("fx_override"):
            sfx = {"rate": _f(s["fx_override"]), "rate_date": None, "source": "override", "warning": None}
        else:
            sfx = fx.lookup(s["sale_date"], sale_rule)
        if sfx["warning"]:
            warnings.append(f"Sale {s['sale_date']} ({sym}): {sfx['warning']}")
        srate = sfx["rate"]
        sdate = to_date(s["sale_date"])

        candidates = [l for l in lots_by_symbol.get(sym, []) if l["remaining"] > EPS
                      and to_date(l["vest_date"]) <= sdate]
        acq = (s.get("acq_date") or "")[:10]
        if acq:
            candidates.sort(key=lambda l: (l["vest_date"] != acq, l["vest_date"], l["id"]))
        elif match_rule == "fifo_stc":
            # Sell-to-cover / immediate sale: a sale within a few days of a vest is matched to that vest
            stc = [l for l in candidates if 0 <= (sdate - to_date(l["vest_date"])).days <= STC_DAYS
                   and l["remaining"] >= qty - EPS]
            if stc:
                pick = max(stc, key=lambda l: (l["vest_date"], l["id"]))
                candidates.remove(pick)
                candidates.insert(0, pick)
        remaining = qty
        sale_pieces = []
        for lot in candidates:
            if remaining <= EPS:
                break
            take = min(lot["remaining"], remaining)
            lot["remaining"] -= take
            remaining -= take
            sale_pieces.append((lot, take))

        def mk_piece(lot, take, acq_date, cost_inr, matched, cost_fx=None, cost_fx_date=None, cost_src=None, buy_usd=None):
            share_frac = take / qty
            proceeds_inr = take * price * srate
            fees_inr = fees * share_frac * srate
            ad = to_date(acq_date)
            long_term = sdate > add_months(ad, ltcg_months)
            months = (sdate.year - ad.year) * 12 + (sdate.month - ad.month) - (1 if sdate.day < ad.day else 0)
            p = {
                "sale_id": s["id"], "lot_id": lot["id"] if lot else None, "symbol": sym,
                "sale_date": s["sale_date"], "acq_date": acq_date, "shares": take,
                "sale_price_usd": price, "fx_rate": srate, "fx_rate_date": sfx.get("rate_date"),
                "proceeds_inr": round(proceeds_inr, 2), "fees_inr": round(fees_inr, 2),
                "cost_inr": round(cost_inr, 2),
                "gain_inr": round(proceeds_inr - fees_inr - cost_inr, 2),
                "term": "LTCG" if long_term else "STCG", "months_held": months,
                "cost_fx_rate": cost_fx if cost_fx is not None else (lot["fx_rate"] if lot else None),
                "cost_fx_date": cost_fx_date if cost_fx is not None else (lot["fx_rate_date"] if lot else None),
                "cost_source": cost_src or ("vest" if lot else "none"),
                "buy_price_usd": buy_usd if buy_usd is not None else (lot["fmv_usd"] if lot else None),
                "type": "ltcg_112" if long_term else "stcg_slab", "matched": matched,
                "proceeds_usd": take * price,
            }
            if lot:
                lot["pieces"].append(p)
            return p

        for lot, take in sale_pieces:
            pieces.append(mk_piece(lot, take, lot["vest_date"], take * lot["cost_per_share_inr"], True))
        if remaining > EPS:
            cb = _f(s.get("cost_basis_usd"))
            if acq and cb:
                afx = fx.lookup(acq, perq_rule)
                cost_inr = cb * (remaining / qty) * afx["rate"]
                pieces.append(mk_piece(None, remaining, acq, cost_inr, False, afx["rate"], afx.get("rate_date"), "statement", cb / qty))
            else:
                warnings.append(f"Sale {s['sale_date']} ({sym}): {remaining:g} shares could not be matched to any "
                                f"vest/purchase lot. Add the lot, otherwise cost is taken as ZERO (tax overstated).")
                pieces.append(mk_piece(None, remaining, acq or s["sale_date"], 0.0, False))

    divs = []
    for d in sorted(dividends, key=lambda r: (r["pay_date"], r["id"])):
        if d.get("fx_override"):
            dfx = {"rate": _f(d["fx_override"]), "rate_date": None, "warning": None}
        else:
            dfx = fx.lookup(d["pay_date"], div_rule)
        if dfx["warning"]:
            warnings.append(f"Dividend {d['pay_date']}: {dfx['warning']}")
        r = dfx["rate"]
        divs.append({
            "id": d["id"], "symbol": (d.get("symbol") or "").upper(), "pay_date": d["pay_date"],
            "gross_usd": _f(d.get("gross_usd")), "tax_withheld_usd": _f(d.get("tax_withheld_usd")),
            "fx_rate": r, "fx_rate_date": dfx.get("rate_date"),
            "gross_inr": round(_f(d.get("gross_usd")) * r, 2),
            "tax_withheld_inr": round(_f(d.get("tax_withheld_usd")) * r, 2),
        })

    for lot in out_lots:
        lot["remaining"] = round(lot["remaining"], 6)
    return {"lots": out_lots, "pieces": pieces, "dividends": divs, "warnings": warnings}


def fy_summary(analysis: dict, fy_start: str, fy_end: str):
    """Filter an analysis to one financial year and produce engine-ready entries."""
    inside = lambda d: fy_start <= d[:10] <= fy_end
    perq_lots = [l for l in analysis["lots"] if l["kind"] in ("RSU", "ESPP") and inside(l["vest_date"])]
    pieces = [p for p in analysis["pieces"] if inside(p["sale_date"])]
    divs = [d for d in analysis["dividends"] if inside(d["pay_date"])]

    dated = []
    by_sale = {}
    for p in pieces:
        k = (p["sale_id"], p["type"])
        if k not in by_sale:
            by_sale[k] = {"type": p["type"], "amount": 0.0, "date": p["sale_date"],
                          "label": f"{p['symbol']} sale {p['sale_date']} ({p['term']})", "source": "rsu"}
            dated.append(by_sale[k])
        by_sale[k]["amount"] += p["gain_inr"]
    for d in divs:
        dated.append({"type": "dividend", "amount": d["gross_inr"], "date": d["pay_date"],
                      "foreign_tax": d["tax_withheld_inr"], "label": f"{d['symbol']} dividend {d['pay_date']}",
                      "source": "rsu"})

    stcg = sum(p["gain_inr"] for p in pieces if p["term"] == "STCG")
    ltcg = sum(p["gain_inr"] for p in pieces if p["term"] == "LTCG")
    return {
        "perquisite_inr": round(sum(l["perq_inr"] for l in perq_lots), 2),
        "perq_lots": perq_lots,
        "vested_shares": sum(l["shares"] for l in perq_lots),
        "withheld_shares": sum(l["shares_withheld"] for l in perq_lots),
        "withheld_value_inr": round(sum(l["shares_withheld"] * l["cost_per_share_inr"] for l in perq_lots), 2),
        "pieces": pieces,
        "stcg_inr": round(stcg, 2), "ltcg_inr": round(ltcg, 2),
        "sale_proceeds_inr": round(sum(p["proceeds_inr"] for p in pieces), 2),
        "dividends": divs,
        "dividend_inr": round(sum(d["gross_inr"] for d in divs), 2),
        "dividend_tax_withheld_inr": round(sum(d["tax_withheld_inr"] for d in divs), 2),
        "dated_entries": dated,
    }


def holdings_on(analysis: dict, on: str):
    """Shares held per lot at the end of date `on`."""
    res = []
    for lot in analysis["lots"]:
        if lot["vest_date"] > on:
            continue
        sold = sum(p["shares"] for p in lot["pieces"] if p["sale_date"] <= on)
        held = lot["available"] - sold
        if held > EPS:
            res.append({**{k: lot[k] for k in ("id", "kind", "symbol", "vest_date", "cost_per_share_inr")},
                        "shares": round(held, 6)})
    return res


def schedule_fa(analysis: dict, year: int, fx: FxTable, fa_inputs: dict):
    """
    Schedule FA Table A3 (foreign equity) for CALENDAR year `year`.
    fa_inputs: {symbol: {peak_price_usd, peak_date, closing_price_usd, entity_name, entity_address}}
    Uses the SBI TT buying rate on the actual date (initial value: acquisition date,
    peak: peak date or 31-Dec, closing: 31-Dec, proceeds: sale date).
    """
    y0, y1 = f"{year}-01-01", f"{year}-12-31"
    rows, warnings = [], []
    for lot in analysis["lots"]:
        if lot["vest_date"] > y1:
            continue
        sold_before = sum(p["shares"] for p in lot["pieces"] if p["sale_date"] < y0)
        start_held = lot["available"] - sold_before
        if start_held <= EPS:
            continue
        sold_in_year = [p for p in lot["pieces"] if y0 <= p["sale_date"] <= y1]
        end_held = start_held - sum(p["shares"] for p in sold_in_year)
        inp = fa_inputs.get(lot["symbol"], {}) or {}
        peak_px = _f(inp.get("peak_price_usd"))
        close_px = _f(inp.get("closing_price_usd"))
        peak_date = (inp.get("peak_date") or "")[:10] or y1
        if lot["vest_date"] > peak_date:
            peak_held = 0.0
        else:
            peak_held = lot["available"] - sum(p["shares"] for p in lot["pieces"] if p["sale_date"] < peak_date)
        peak_held = max(peak_held, end_held)

        r_acq = fx.lookup(lot["vest_date"], RULE_ON_DATE)
        r_peak = fx.lookup(peak_date, RULE_ON_DATE)
        r_close = fx.lookup(y1, RULE_ON_DATE)
        for r in (r_acq, r_peak, r_close):
            if r["warning"]:
                warnings.append(f"{lot['symbol']} {lot['vest_date']}: {r['warning']}")
        if not peak_px or not close_px:
            warnings.append(f"{lot['symbol']}: enter peak and 31-Dec closing price for {year}")
        unit_cost_usd = lot["fmv_usd"] if lot["kind"] != "PURCHASE" else lot["purchase_price_usd"]
        proceeds = 0.0
        for p in sold_in_year:
            pr = fx.lookup(p["sale_date"], RULE_ON_DATE)
            proceeds += p["proceeds_usd"] * pr["rate"]
        rows.append({
            "symbol": lot["symbol"], "kind": lot["kind"], "acq_date": lot["vest_date"],
            "entity_name": inp.get("entity_name") or lot["symbol"],
            "entity_address": inp.get("entity_address") or "", "country": "United States of America (2)",
            "nature": "Company", "shares_start": round(start_held, 6), "shares_end": round(end_held, 6),
            "initial_value_inr": round(start_held * unit_cost_usd * r_acq["rate"]),
            "peak_value_inr": round(peak_held * peak_px * r_peak["rate"]),
            "closing_value_inr": round(end_held * close_px * r_close["rate"]),
            "sale_proceeds_inr": round(proceeds),
        })
    div_by_symbol = {}
    for d in analysis["dividends"]:
        if y0 <= d["pay_date"] <= y1:
            r = fx.lookup(d["pay_date"], RULE_ON_DATE)
            div_by_symbol[d["symbol"]] = div_by_symbol.get(d["symbol"], 0) + d["gross_usd"] * r["rate"]
    return {"year": year, "rows": rows, "dividends_inr": {k: round(v) for k, v in div_by_symbol.items()},
            "warnings": sorted(set(warnings))}
