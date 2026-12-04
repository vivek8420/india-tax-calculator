"""Generate realistic Form 16 PDFs (fake data) in several layouts, via headless Chrome."""
import subprocess, sys, html
CH = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
OUT = "/tmp/f16gen"

def fmt(v, style):
    if v is None: return ""
    if style == "indian":
        s = f"{v:,.2f}"; ip, dp = s.split(".")
        n = ip.replace(",", "")
        if len(n) > 3:
            head, tail = n[:-3], n[-3:]
            parts = []
            while len(head) > 2: parts.insert(0, head[-2:]); head = head[:-2]
            if head: parts.insert(0, head)
            ip = ",".join(parts) + "," + tail
        return ip + "." + dp
    return f"{v:.2f}"

def part_b_rows(d):
    # (no, label, col, value) col: 1,2,3 = which Rs. column
    return [
        ("", "Whether opting out of taxation u/s 115BAC(1A)?", 3, None, d.get("optout", "No")),
        ("1.", "Gross Salary", 0, None),
        ("(a)", "Salary as per provisions contained in section 17(1)", 1, d["s171"]),
        ("(b)", "Value of perquisites under section 17(2) (as per Form No. 12BA, wherever applicable)", 1, d["s172"]),
        ("(c)", "Profits in lieu of salary under section 17(3) (as per Form No. 12BA, wherever applicable)", 1, d["s173"]),
        ("(d)", "Total", 2, d["s171"] + d["s172"] + d["s173"]),
        ("(e)", "Reported total amount of salary received from other employer(s)", 2, d.get("oth", 0)),
        ("2.", "Less: Allowances to the extent exempt under section 10", 0, None),
        ("(a)", "Travel concession or assistance under section 10(5)", 1, 0),
        ("(b)", "Death-cum-retirement gratuity under section 10(10)", 1, 0),
        ("(c)", "Commuted value of pension under section 10(10A)", 1, 0),
        ("(d)", "Cash equivalent of leave salary encashment under section 10(10AA)", 1, 0),
        ("(e)", "House rent allowance under section 10(13A)", 1, d["hra"]),
        ("(f)", "Amount of any other exemption under section 10", 0, None),
        ("(g)", "Total amount of any other exemption under section 10", 1, 0),
        ("(h)", "Total amount of exemption claimed under section 10 [2(a)+2(b)+2(c)+2(d)+2(e)+2(g)]", 2, d["hra"]),
        ("3.", "Total amount of salary received from current employer [1(d)-2(h)]", 2, d["s171"] + d["s172"] + d["s173"] - d["hra"]),
        ("4.", "Less: Deductions under section 16", 0, None),
        ("(a)", "Standard deduction under section 16(ia)", 1, d["std"]),
        ("(b)", "Entertainment allowance under section 16(ii)", 1, 0),
        ("(c)", "Tax on employment under section 16(iii)", 1, d["pt"]),
        ("5.", "Total amount of deductions under section 16 [4(a)+4(b)+4(c)]", 2, d["std"] + d["pt"]),
        ("6.", 'Income chargeable under the head "Salaries" [(3+1(e)-5]', 2, d["s171"] + d["s172"] + d["s173"] - d["hra"] + d.get("oth", 0) - d["std"] - d["pt"]),
        ("7.", "Add: Any other income reported by the employee under as per section 192 (2B)", 0, None),
        ("(a)", "Income (or admissible loss) from house property reported by employee offered for TDS", 1, 0),
        ("(b)", "Income under the head Other Sources offered for TDS", 1, 0),
        ("8.", "Total amount of other income reported by the employee [7(a)+7(b)]", 2, 0),
        ("9.", "Gross total income (6+8)", 2, d["gti"]),
        ("10.", "Deductions under Chapter VI-A", 0, None),
        ("(a)", "Deduction in respect of life insurance premia, contributions to provident fund etc. under section 80C", 9, (d["c80"], d["c80"])),
        ("(d)", "Total deduction under section 80C, 80CCC and 80CCD(1)", 9, (d["c80"], d["c80"])),
        ("(f)", "Deduction in respect of contribution by Employer to pension scheme under section 80CCD (2)", 9, (d["nps"], d["nps"])),
        ("11.", "Aggregate of deductible amount under Chapter VI-A [10(a)+10(b)+10(c)+10(d)+10(e)+10(f)+10(g)+10(h)+10(i)+10(j)+10(l)]", 3, d["c80"] + d["nps"]),
        ("12.", "Total taxable income (9-11)", 3, d["gti"] - d["c80"] - d["nps"]),
        ("13.", "Tax on total income", 3, d["tax"]),
        ("14.", "Rebate under section 87A, if applicable", 3, 0),
        ("15.", "Surcharge, wherever applicable", 3, 0),
        ("16.", "Health and education cess", 3, round(d["tax"] * 0.04)),
        ("17.", "Tax payable (13+15+16-14)", 3, d["tax"] + round(d["tax"] * 0.04)),
        ("18.", "Less: Relief under section 89 (attach details)", 3, 0),
        ("19.", "Net tax payable (17-18)", 3, d["tax"] + round(d["tax"] * 0.04)),
    ]

CSS = """body{font-family:Arial;font-size:9.5pt;margin:24px} table{border-collapse:collapse;width:100%} td,th{border:1px solid #444;padding:3px 5px}
.n{text-align:right;width:95px;white-space:nowrap} .c{text-align:center} .lbl{width:430px}"""

def part_a(d):
    q = d["quarters"]
    rows = "".join(f"<tr><td class=c>Q{i+1}</td><td>QQAB{1230+i}X</td><td class=n>{a:.2f}</td><td class=n>{t:.2f}</td><td class=n>{t:.2f}</td></tr>" for i, (a, t) in enumerate(q))
    ta, tt = sum(a for a, _ in q), sum(t for _, t in q)
    return f"""<div class=c><b>FORM NO. 16</b><br>[See rule 31(1)(a)]<br><b>PART A</b><br>Certificate under Section 203 of the Income-tax Act, 1961 for tax deducted at source on salary paid to an employee under section 192 or pension/interest income of specified senior citizen under section 194P</div>
<table><tr><td>Certificate No. {d['cert']}</td><td>Last updated on 10-Jun-{d['ay'][:4]}</td></tr></table>
<table><tr><th>Name and address of the Employer/Specified Bank</th><th>Name and address of the Employee/Specified senior citizen</th></tr>
<tr><td>{d['emp']}<br>{d['addr']}<br>+91-8000000000<br>payroll@example.com</td><td>ASHA KUMARI RAO<br>12 Lake View, Indiranagar, Bengaluru - 560038 Karnataka</td></tr></table>
<table><tr><th>PAN of the Deductor</th><th>TAN of the Deductor</th><th>PAN of the Employee/Specified senior citizen</th><th>Employee Reference No. provided by the Employer/Pension Payment order no. provided by the Employer (If available)</th></tr>
<tr><td>AABCX1234Q</td><td>{d['tan']}</td><td>ABCPR1234F</td><td>E1234</td></tr></table>
<table><tr><th>CIT (TDS)</th><th>Assessment Year</th><th colspan=2>Period with the Employer</th></tr>
<tr><td rowspan=2>The Commissioner of Income Tax (TDS)<br>Room No. 411, Income Tax Towers, 10-2-3 A.C. Guards, Hyderabad - 500004</td><td rowspan=2 class=c>{d['ay']}</td><td class=c>From</td><td class=c>To</td></tr>
<tr><td class=c>{d['from']}</td><td class=c>{d['to']}</td></tr></table>
<div class=c><b>Summary of amount paid/credited and tax deducted at source thereon in respect of the employee</b></div>
<table><tr><th>Quarter(s)</th><th>Receipt Numbers of original quarterly statements of TDS under sub-section (3) of Section 200</th><th>Amount paid/credited</th><th>Amount of tax deducted (Rs.)</th><th>Amount of tax deposited / remitted (Rs.)</th></tr>
{rows}<tr><td colspan=2>Total (Rs.)</td><td class=n>{ta:.2f}</td><td class=n>{tt:.2f}</td><td class=n>{tt:.2f}</td></tr></table>
<p>I. DETAILS OF TAX DEDUCTED AND DEPOSITED IN THE CENTRAL GOVERNMENT ACCOUNT THROUGH CHALLAN</p>
<table><tr><th>Sl. No.</th><th>Tax Deposited in respect of the deductee (Rs.)</th><th>BSR Code of the Bank Branch</th><th>Date on which Tax deposited (dd/mm/yyyy)</th><th>Challan Serial Number</th></tr>
<tr><td>1</td><td class=n>{q[0][1]:.2f}</td><td>6390340</td><td>07-05-2025</td><td>04357</td></tr><tr><td colspan=1>Total (Rs.)</td><td class=n>{tt:.2f}</td><td colspan=3></td></tr></table>
<p>Notes: 1. Part B (Annexure) of the certificate in Form No.16 shall be issued by the employer.</p>
<div style="page-break-after:always"></div>"""

def part_b(d, style):
    valign = {"middle": "middle", "bottom": "bottom", "top": "top"}[d.get("valign", "middle")]
    body = ""
    for r in part_b_rows(d):
        no, label, col, val = r[:4]
        cells = ["", "", ""]
        if col == 9:
            cells = ["", fmt(val[0], style), fmt(val[1], style)]
        elif len(r) > 4:
            cells[2] = r[4]
        elif col and val is not None:
            cells[col - 1] = ("Rs. " if d.get("rs") else "") + fmt(val, style)
        body += f"<tr><td style='vertical-align:{valign};width:30px'>{no}</td><td class=lbl>{html.escape(label)}</td>" + "".join(f"<td class=n style='vertical-align:{valign}'>{c}</td>" for c in cells) + "</tr>"
    head = f"<div class=c><b>FORM NO. 16</b><br><b>PART B</b></div>" if d.get("heading", True) else ""
    return f"""{head}<div class=c><b>Annexure-I</b><br>Details of Salary Paid and any other income and tax deducted</div>
<table><tr><td>Name and address of the Employer</td><td>{d['emp']}</td></tr><tr><td>TAN of the Deductor</td><td>{d['tan']}</td></tr>
<tr><td>Assessment Year</td><td>{d['ay']}</td></tr><tr><td>Period with the Employer</td><td>From {d['from']} To {d['to']}</td></tr></table><br>
<table><tr><th></th><th>Particulars</th><th>Rs.</th><th>Rs.</th><th>Rs.</th></tr>{body}</table>"""

def make(name, d, parts="AB", style="plain"):
    doc = "<html><head><meta charset=utf-8><style>" + CSS + "</style></head><body>"
    if "A" in parts: doc += part_a(d)
    if "B" in parts: doc += part_b(d, style)
    doc += "</body></html>"
    open(f"{OUT}/{name}.html", "w").write(doc)
    subprocess.run([CH, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={OUT}/{name}.pdf", f"file://{OUT}/{name}.html"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

base = dict(emp="ACME TECHNOLOGIES PRIVATE LIMITED", addr="Prestige Tech Park, Marathahalli, Bengaluru 560103 Karnataka", tan="BLRA01234A",
            cert="QWERTY1", ay="2026-27", s171=1834560, s172=412300.5, s173=0, hra=0, std=75000, pt=2500, c80=0, nps=96000, tax=310000,
            quarters=[(560000, 70000), (560000, 70000), (560000, 85000), (566860.5, 97400)])
base["gti"] = base["s171"] + base["s172"] + base["s173"] - base["hra"] - base["std"] - base["pt"]
base["from"], base["to"] = "01-Apr-2025", "31-Mar-2026"
make("acme_full_middle", base)
make("acme_full_bottom_indian", {**base, "valign": "bottom", "rs": True}, style="indian")
make("acme_partA", base, parts="A")
make("acme_partB_noheading", {**base, "heading": False, "valign": "top"}, parts="B")
beta = dict(base, emp="BETA SOFTWARE SOLUTIONS PVT. LTD.", tan="MUMB01234B", cert="ZZTOP9", s171=950000, s172=0, s173=25000, hra=180000,
            std=50000, pt=2500, c80=150000, nps=0, tax=98000, oth=1834560 + 412300.5, optout="Yes",
            quarters=[(0, 0), (0, 0), (487500, 49000), (487500, 49000)])
beta["gti"] = beta["s171"] + beta["s172"] + beta["s173"] - beta["hra"] + beta["oth"] - beta["std"] - beta["pt"]
beta["from"], beta["to"] = "01-Oct-2025", "31-Mar-2026"
base["to"] = "30-Sep-2025"
make("beta_full_with_1e", beta)
print("ok")
