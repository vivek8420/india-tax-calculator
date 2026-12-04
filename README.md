# India Tax Calculator (local-only)

A personal web app for Indian income tax: advance tax, RSU/ESPP taxation from Fidelity/Shareworks statements,
old vs new regime comparison, Schedule FA, and a per-FY document vault.

**Privacy:** runs entirely on your Mac. The server binds to `127.0.0.1` only, with no CDNs or analytics, and all
your data stays in the `data/` folder. The only internet access is downloading the *public* SBI TT buying
rate table (USD/INR) from the open-source *sbi-fx-ratekeeper* project. Nothing about you is sent anywhere.
You can switch this off in ⚙ Settings.

## Start

```bash
cd ~/Desktop/india-tax-calculator
./run.sh            # first run creates .venv and installs the dependencies
```
Opens http://127.0.0.1:8765. Stop with `Ctrl+C`.

## How to use: just upload files

Click **⬆ Upload files** (or drag files onto the page) and pick what kind of document it is: Payslip, Form 16,
RSU statement, IBKR, Indian broker P&L, Dividend report, Tax challan, AIS, TIS, Form 26AS, Other (stored only), or
"Not sure: detect it". The file is read as that type and filed under the correct financial year. A file that was
read wrongly can be fixed from **Documents → ↻ Re-read as…**.

| Upload | What it gives the app |
|---|---|
| Monthly payslips (PDF, password-protected is fine) | Salary, basic, HRA, PF, NPS, prof. tax, TDS, RSU perquisite. Future months are projected from the latest slip |
| Fidelity / Shareworks transaction summaries or release confirmations (PDF/CSV/XLSX) | RSU vests (FMV, withheld shares), sales, dividends and US tax withheld |
| Advance / self-assessment tax challans (ITNS 280 receipt PDF) | Tax already paid, with dates (used for 234B/234C) |
| Form 16 (one per employer; Part A, Part B or both) | Read in the official layout (Part A quarterly TDS table; Part B items 1(a)–1(e), 2(h), 4, 6, 11, 12, 19), using each word's position on the page so TRACES PDFs read correctly. Dashboard → **Salary by company** shows every item per employer with totals, and ✎ lets you correct a figure. Replaces the payslip projection. Several Form 16s are added up: a repeated upload is ignored, Part A + Part B of the same employer are combined, a revised Form 16 for the same period replaces the old one, and a Form 16 from an earlier employer is combined with payslips from the current one. Each employer gets its own row in Schedule S / TDS1 |
| Form 16A (freelance client, contractor, bank) | TDS goes to Schedule TDS2; fees under 194J / 194C / 194H become business receipts (taxed in full until you choose 44ADA / 44AD or enter expenses) |
| AIS / TIS / Form 26AS (PDF; AIS JSON too) | Every entry (TDS-192 salary + TDS, interest, dividends, share/MF sales, rent, foreign remittance/TCS, tax payments) is compared with your uploads in **Dashboard → Please check**. Missing items are flagged; AIS figures fill gaps (interest, non-salary TDS, TCS, salary if no payslips) |
| Zerodha / Upstox / Groww dividend report (Excel/CSV/PDF) | Indian dividends with TDS (gross amount is taxed) |
| Shareworks (Morgan Stanley) activity / release reports, IBKR activity statement (CSV best, PDF best-effort) | Vests, shares withheld, buys, sales (IBKR closed lots give exact cost), dividends and US tax |
| Zerodha Console tax P&L, Upstox P&L, Groww capital-gains report (Excel/CSV best, PDF best-effort) | Each trade classified: 111A / 112A (with 31-Jan-2018 grandfathering), debt funds (Sec 50AA), Sec 112, intraday / F&O as business income |

Four tabs:

1. **Dashboard**: which ITR you need to file, why, and the due date (at the top); what to pay by the next advance-tax date; the advance-tax computation (total tax − employer TDS
   for the full year, so far + expected − other TDS/TCS) and each instalment as % × that amount; a new vs old regime
   comparison with the line-by-line calculation; **Ways to save tax**, including an HRA planner (largest HRA
   exemption you can claim, the monthly rent it needs, old vs new regime at that rent, break-even rent); and
   **Please check**, with the AIS/TIS comparison.
2. **Incomes & Deductions**: monthly salary chart and a month-by-month table with the income tax for each month
   (effective-rate method, formula shown), TDS vs tax, net pay, every line read from each payslip (earlier months are
   filled from the YTD column), the employer's TDS regime, broker capital gains trade by trade, a deductions
   comparison and a few optional fields that save automatically.
3. **RSU / Stocks**: vests, sales with short/long-term gains, dividends, holdings and Schedule FA. All in INR at the
   SBI TT rate for each transaction date.
4. **Documents**: everything you uploaded, grouped by type, plus a checklist of what is still missing. Deleting a
   document also removes the data it added.

**ITR export (Dashboard → 📤 File your ITR):** picks the simplest form the law allows and says why:
ITR-1 (salary / house / other income up to ₹50L), ITR-2 (capital gains, foreign RSUs, director, unlisted shares, losses),
ITR-3 (intraday / F&O, business or freelance income on actual profit) or ITR-4 (presumptive 44AD / 44ADA income).
You can choose a bigger form under Filing details → ITR form. It gives you:
1. **Official CSV import files** in the CBDT templates (Schedule 112A, IT challans, TDS1, TDS2). Upload them inside the
   ITR on the portal or in the official utility ("Upload CSV").
2. A **fill sheet** with every value, schedule by schedule.
3. The **full return as JSON** in the official ITR-1 / 2 / 3 / 4 schema (stored in `app/schemas/`, downloaded from
   incometax.gov.in), checked locally with `jsonschema`. Anything missing (name, address, bank, TAN…) is listed;
   enter it under **👤 profile menu → details** (saved only on this Mac): address, all bank accounts, employer type,
   house-property and loan details, filing type. TDS deductors (Incomes → TDS details) and donees (Deductions →
   donation details) fill Schedule TDS2 / 80G. The schema's software ID (`SWCreatedBy`) is left
   blank on purpose: only software registered with the Income Tax Department may set it, so the portal won't take
   this file directly. Use it with a CA / registered filing tool, or keep it as a record.
   The official schema for FY 2026-27 isn't published yet; until it is, the latest (AY 2026-27) layout is used and
   year-specific fields are flagged.

**Business / freelancing income (Incomes → 🧑‍💻):** presumptive 44ADA (professionals, 50% of receipts), 44AD
(6% / 8% of turnover) or actual profit (receipts − expenses). The 44AD / 44ADA limits are checked.

**AIS / TIS / 26AS** are used only to check your figures (Dashboard → Please check, one tab per statement). Nothing
from them is copied into the calculation. When it is released, put the new schema file in `app/schemas/` and update `SCHEMAS` at the top of `app/itr.py`.

**PDF export:** **⤓ PDF** in the top bar saves one PDF with every tab and calculation expanded. It is printed by
your local Chrome / Edge / Brave in headless mode, and nothing is uploaded. If no such browser is installed, a
printable page opens instead (use "Save as PDF").

**Profiles:** use the 👤 menu at the top to add profiles (e.g. you, spouse, a parent). Each profile has its own
uploads, documents, settings and tax calculation, stored in its own folder (`data/profiles/<id>/`). The public SBI
rate table is shared between profiles.

PDF passwords you type are saved locally in Settings and tried automatically next time. Your PAN and date of
birth are read from your payslip and kept locally, so the standard AIS / 26AS password (PAN in lowercase + DOB)
is tried automatically. Scanned or image-only
PDFs cannot be read (there is no OCR). They are stored, but nothing is extracted.

The app never logs in to the income-tax portal. Download Form 16 / AIS / TIS / 26AS yourself and upload them.

## Rules implemented (FY 2025-26, 2026-27; 2027-28 provisional)

| Area | Implementation |
|---|---|
| New regime | Slabs 0–4L nil, 5/10/15/20/25/30% in 4L steps; std deduction ₹75k; 87A rebate up to ₹60k for income ≤ ₹12L (not on special-rate gains) with marginal relief |
| Old regime | Age-based slabs; std deduction ₹50k; HRA (50% cities: 4 metros, and from FY 2026-27 also Bengaluru/Hyderabad/Pune/Ahmedabad), LTA, prof. tax, 80C/80CCD(1B)/80D/80E/80G/80TTA/80TTB, 24(b) |
| Both | Employer NPS 80CCD(2) (14% / 10% of basic), surcharge 10/15/25/37% (new capped at 25%; 15% cap on CG & dividends) with marginal relief; 4% cess; rounding to ₹10 |
| Capital gains | 111A 20%, 112A 12.5% over ₹1.25L, 112 12.5% (foreign shares > 24 months), slab rate for short-term foreign shares; loss set-off rules and b/f losses; unused basic exemption adjusted against special-rate gains |
| RSU / ESPP | Perquisite = shares × (FMV − price paid) × SBI TT buying rate (Rule 115 / Rule 206: last day of the previous month; configurable). Cost = taxed FMV. Withheld shares are not a sale. FIFO with sell-to-cover detection, or specific lot when the statement names it |
| Dividends | Taxed at slab; US withholding claimed as foreign tax credit (limited to Indian tax on that income; file Form 67) |
| Advance tax | ₹10k threshold, senior exemption, 15/45/75/100% schedule, 234C with the capital-gains/dividend proviso, 234B, suggested payment per instalment |
| Schedule FA | Calendar-year Table A3: initial, peak and closing value and sale proceeds, at the TT rate on each date |

All rate and limit constants live in `app/rules.py`. Update them after each Budget.

## Not covered (enter manually or consult a CA)

Business/professional income, Section 89 relief, agricultural income, clubbing, NRI/RNOR status, crypto (30% VDA),
F&O, 234A late-filing interest, perquisite rules for employer PF/NPS/superannuation above ₹7.5L, and
Schedule FA Table A2 cash balances.

## Tests

```bash
.venv/bin/python -m unittest discover tests -v
```

## Backup

⚙ Settings → *Download full backup* gives a zip of the SQLite DB and all documents. Or copy the `data/` folder.

> This tool is for planning. Verify against Form 16, AIS/26AS and the official rules before paying or filing.
