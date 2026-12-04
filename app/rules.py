"""
Indian income-tax rules, per financial year (FY) / tax year.

Everything that changes between budgets lives here so it can be reviewed and
edited in one place. Amounts are in INR. Slabs are lists of
(upper_limit_of_slab, rate); `None` as the upper limit means "and above".

Sources checked (Nov 2026):
  * Budget 2025 introduced the current new-regime slabs (FY 2025-26 onwards).
  * Budget 2026 (1 Feb 2026) made NO change to slabs, the 87A rebate or the
    standard deduction for FY 2026-27.
  * The Income-tax Act, 2025 applies from 1 April 2026 (FY 2026-27 is the
    first "tax year"). Section numbers changed (e.g. 87A -> 156,
    234B -> 424, 234C -> 425, Rule 115 -> Rule 206) but the mechanics used here
    are the same. Old section names are shown in the UI because that is what
    Form 16 / AIS / most CAs still use.
  * Income-tax Rules, 2026: 50% HRA cities expanded from 4 to 8 for FY 2026-27.
"""
from copy import deepcopy

NEW_SLABS_2025 = [
    (400000, 0.0), (800000, 0.05), (1200000, 0.10), (1600000, 0.15),
    (2000000, 0.20), (2400000, 0.25), (None, 0.30),
]

OLD_SLABS = {
    "below60": [(250000, 0.0), (500000, 0.05), (1000000, 0.20), (None, 0.30)],
    "60to80": [(300000, 0.0), (500000, 0.05), (1000000, 0.20), (None, 0.30)],
    "80plus": [(500000, 0.0), (1000000, 0.20), (None, 0.30)],
}

# Surcharge: list of (income_threshold, rate) -> rate applies when total income > threshold
SURCHARGE_OLD = [(5000000, 0.10), (10000000, 0.15), (20000000, 0.25), (50000000, 0.37)]
SURCHARGE_NEW = [(5000000, 0.10), (10000000, 0.15), (20000000, 0.25)]  # capped at 25%

METRO4 = ["Delhi", "Mumbai", "Kolkata", "Chennai"]
METRO8 = METRO4 + ["Bengaluru", "Hyderabad", "Pune", "Ahmedabad"]

_BASE = {
    "verified": True,
    "act": "Income-tax Act, 1961",
    "new": {
        "slabs": NEW_SLABS_2025,
        "std_deduction": 75000,
        "rebate_limit": 1200000,
        "rebate_max": 60000,
        "surcharge": SURCHARGE_NEW,
        "employer_nps_pct": 0.14,
    },
    "old": {
        "slabs_by_age": OLD_SLABS,
        "std_deduction": 50000,
        "rebate_limit": 500000,
        "rebate_max": 12500,
        "surcharge": SURCHARGE_OLD,
        "employer_nps_pct": 0.10,
        "limits": {
            "80C": 150000,          # incl. EPF, PPF, ELSS, LIC, principal on home loan, tuition
            "80CCD1B": 50000,       # own NPS contribution over and above 80C
            "80D_self": 25000,
            "80D_self_senior": 50000,
            "80D_parents": 25000,
            "80D_parents_senior": 50000,
            "80TTA": 10000,         # savings interest (non-senior)
            "80TTB": 50000,         # all deposit interest (senior)
            "80DD": 75000, "80DD_severe": 125000,      # disabled dependant (flat amount)
            "80U": 75000, "80U_severe": 125000,        # own disability (flat amount)
            "80DDB": 40000, "80DDB_senior": 100000,    # treatment of specified diseases
            "80EEA": 150000,        # extra home-loan interest, affordable house (loan sanctioned Apr 2019 – Mar 2022)
            "80EEB": 150000,        # electric-vehicle loan interest (loan sanctioned Apr 2019 – Mar 2023)
            "80GG_month": 5000,     # rent paid without HRA
            "80G_qualifying_pct": 0.10,
            "24b_self_occupied": 200000,
            "hp_loss_setoff": 200000,
            "professional_tax": 2500,
        },
    },
    "cg": {
        "stcg_111a": 0.20,          # listed equity / equity MF with STT, held <= 12m
        "ltcg_112a": 0.125,         # listed equity / equity MF with STT, held > 12m
        "ltcg_112a_exempt": 125000,
        "ltcg_112": 0.125,          # other LTCG (incl. foreign shares > 24m), no indexation
        "foreign_ltcg_months": 24,  # unlisted-in-India shares (e.g. US RSUs) become long term after 24 months
        "special_surcharge_cap": 0.15,  # surcharge cap on 111A/112/112A gains and dividends
    },
    "cess": 0.04,
    "hra_50pct_cities": METRO4,
    "advance_tax": {
        "threshold": 10000,
        # (MM-DD, cumulative %, min % below which 234C applies, months of interest)
        "installments": [
            ("06-15", 0.15, 0.12, 3),
            ("09-15", 0.45, 0.36, 3),
            ("12-15", 0.75, 0.75, 3),
            ("03-15", 1.00, 1.00, 1),
        ],
        "interest_rate_per_month": 0.01,
    },
    "sections": {
        "rebate": "87A", "int_shortfall": "234B", "int_deferment": "234C",
        "fx_rule": "Rule 115",
    },
}


def _fy(label, start_year, overrides=None):
    r = deepcopy(_BASE)
    r["label"] = label
    r["start"] = f"{start_year}-04-01"
    r["end"] = f"{start_year + 1}-03-31"
    r["start_year"] = start_year
    for k, v in (overrides or {}).items():
        if isinstance(v, dict) and isinstance(r.get(k), dict):
            r[k].update(v)
        else:
            r[k] = v
    return r


ACT_2025_OVERRIDES = {
    "act": "Income-tax Act, 2025",
    "hra_50pct_cities": METRO8,
    "sections": {
        "rebate": "156 (old 87A)", "int_shortfall": "424 (old 234B)",
        "int_deferment": "425 (old 234C)", "fx_rule": "Rule 206 (old Rule 115)",
    },
}

RULES = {
    "2025-26": _fy("FY 2025-26 (AY 2026-27)", 2025),
    "2026-27": _fy("Tax Year 2026-27 (first year under Income-tax Act, 2025)", 2026, ACT_2025_OVERRIDES),
    # Budget 2027 is not out yet (Feb 2027). Carried forward from 2026-27 -- re-check after the budget.
    "2027-28": _fy("Tax Year 2027-28 (PROVISIONAL – same as 2026-27 until Budget 2027)", 2027,
                   {**ACT_2025_OVERRIDES, "verified": False}),
}

DEFAULT_FY = "2026-27"


def fy_for_date(iso_date: str) -> str:
    y, m = int(iso_date[:4]), int(iso_date[5:7])
    start = y if m >= 4 else y - 1
    return f"{start}-{str(start + 1)[-2:]}"


def get_rules(fy: str) -> dict:
    if fy not in RULES:
        raise KeyError(f"No tax rules configured for FY {fy}")
    return RULES[fy]
