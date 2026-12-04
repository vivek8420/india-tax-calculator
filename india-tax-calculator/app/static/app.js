/* My Tax – local single-page app. Talks only to 127.0.0.1. */
"use strict";

const S = { meta: null, fy: null, profile: null, calc: null, settings: null, open: {}, people: [], person: null };
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

// ------------------------------------------------------------------ helpers
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const nf = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const inr = (x) => (x === null || x === undefined || x === "" || isNaN(x) ? "—" : (x < 0 ? "−₹" : "₹") + nf.format(Math.abs(Math.round(+x))));
const lakh = (x) => { if (x == null || isNaN(x)) return "—"; const a = Math.abs(x), s = x < 0 ? "−" : "";
  if (a >= 1e7) return `${s}₹${(a / 1e7).toFixed(2)}Cr`; if (a >= 1e5) return `${s}₹${(a / 1e5).toFixed(2)}L`; return inr(x); };
const usd = (x) => (x == null || x === "" ? "—" : "$" + (+x).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const qty = (x) => (x == null ? "—" : (+x).toLocaleString("en-US", { maximumFractionDigits: 3 }));
const pct = (x) => (x * 100).toFixed(1) + "%";
const fmtDate = (d) => (d ? new Date(d + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) : "—");
const fxNote = (rate, d, what) => (rate ? `<div class="small muted" title="SBI TT buying rate, last day of the month before the ${what || "transaction"} month">@ ₹${Number(rate).toFixed(2)}${d ? " · " + fmtDate(d) : ""}</div>` : "");
const calcNote = (amtUsd, rate, d, what) => (rate ? `<div class="small muted" title="SBI TT buying rate of ${d ? fmtDate(d) : "?"}: last day of the month before the ${what} month">${amtUsd ? usd(amtUsd) + " × " : "@ "}₹${Number(rate).toFixed(2)}${d ? "<br>rate of " + fmtDate(d) : ""}</div>` : "");
const termOf = (p) => (p.term === "LTCG" ? { cls: "lt", label: "Long-term" } : { cls: "st", label: "Short-term" });
function gainCell(p) {
  if (!p.term) return '<td class="n">—</td>';
  const t = termOf(p);
  return `<td class="n gain ${t.cls}${p.gain_inr < 0 ? " loss" : ""}" title="${p.months_held} months held"><b>${inr(p.gain_inr)}</b>
    <div class="small">${t.label}${p.gain_inr < 0 ? " loss" : ""} · ${p.months_held} mo</div></td>`;
}
function salesTotals(ps) {
  if (!ps.length) return "";
  const groups = [["STCG", "Short-term total", "st"], ["LTCG", "Long-term total", "lt"]].map(([k, label, cls]) => {
    const g = ps.filter((p) => p.term === k);
    if (!g.length) return "";
    const sum = (f) => g.reduce((a, p) => a + (p[f] || 0), 0);
    return `<tr class="total"><td colspan="5">${label}</td><td class="n">${inr(sum("proceeds_inr"))}</td><td class="n">${inr(sum("cost_inr"))}</td>
      <td class="n gain ${cls}${sum("gain_inr") < 0 ? " loss" : ""}"><b>${inr(sum("gain_inr"))}</b></td><td></td></tr>`;
  }).join("");
  return `<tfoot>${groups}</tfoot>`;
}
const monthName = (ym) => new Date(ym + "-01T00:00:00").toLocaleDateString("en-IN", { month: "short", year: "numeric" });
const daysUntil = (d) => Math.ceil((new Date(d + "T00:00:00") - new Date(new Date().toDateString())) / 86400000);
const getPath = (o, p) => p.split(".").reduce((a, k) => (a == null ? undefined : a[k]), o);
const setPath = (o, p, v) => { const ks = p.split("."); let c = o; ks.slice(0, -1).forEach((k) => (c = c[k] = c[k] || {})); c[ks.at(-1)] = v; };

async function api(path, opts = {}) {
  const o = { ...opts };
  if (o.body && !(o.body instanceof FormData)) { o.headers = { "Content-Type": "application/json" }; o.body = JSON.stringify(o.body); }
  if (S.person) o.headers = { ...(o.headers || {}), "X-Profile": String(S.person) };
  const r = await fetch(path, o);
  const data = (r.headers.get("content-type") || "").includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error((data && data.error) || r.statusText);
  return data;
}
function toast(msg, err = false) {
  const t = $("#toast"); t.textContent = msg; t.className = "toast" + (err ? " err" : "");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.add("hidden"), 3200);
}
function modal(title, html, onMount) {
  $("#modalTitle").textContent = title; $("#modalBody").innerHTML = html; $("#modal").classList.remove("hidden");
  onMount && onMount($("#modalBody"));
}
const closeModal = () => $("#modal").classList.add("hidden");
const fySY = () => +S.fy.slice(0, 4);
function countUp(el) {
  $$("[data-count]", el).forEach((n) => {
    const target = +n.dataset.count, t0 = performance.now();
    if (S.report) { n.textContent = inr(target); return; }
    const step = (t) => { const k = Math.min(1, (t - t0) / 600); n.textContent = inr(target * (1 - Math.pow(1 - k, 3))); if (k < 1) requestAnimationFrame(step); };
    requestAnimationFrame(step);
  });
}

// ------------------------------------------------------------------ boot
// ------------------------------------------------------------------ profiles (people)
const personName = () => (S.people.find((p) => p.id === S.person) || {}).name || "";
function setPerson(id) {
  S.person = id;
  localStorage.setItem("person", String(id));
  document.cookie = `profile=${id}; path=/; SameSite=Strict`;
}
async function loadPeople() {
  const r = await api("/api/people");
  S.people = r.people;
  const saved = +localStorage.getItem("person");
  setPerson(S.people.find((p) => p.id === saved) ? saved : S.people.find((p) => p.id === S.person) ? S.person : S.people[0].id);
  renderSwitcher();
}
const initials = (n) => n.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("") || "?";
function renderSwitcher() {
  const el = $("#profileSwitch");
  el.innerHTML = `<button class="pbtn" id="pbtn" title="Switch profile"><span class="avatar">${esc(initials(personName()))}</span>
      <span class="pname">${esc(personName())}</span><span class="muted">▾</span></button>
    <div class="pmenu hidden" id="pmenu">
      <div class="pmenu-h">Profiles</div>
      ${S.people.map((p) => `<button class="pitem ${p.id === S.person ? "on" : ""}" data-pid="${p.id}"><span class="avatar sm">${esc(initials(p.name))}</span>${esc(p.name)}${p.id === S.person ? '<span class="tick">✓</span>' : ""}</button>`).join("")}
      <div class="pmenu-sep"></div>
      <button class="pitem" id="pMe">👤 ${esc(personName())}'s details (PAN, address, bank…)</button>
      <button class="pitem" id="pAdd">＋ Add a profile</button>
      <button class="pitem" id="pManage">✎ Rename / delete profiles</button>
    </div>`;
  const menu = $("#pmenu");
  $("#pbtn").onclick = (e) => { e.stopPropagation(); menu.classList.toggle("hidden"); };
  if (!renderSwitcher.bound) {
    renderSwitcher.bound = true;
    document.addEventListener("click", (e) => { if (!el.contains(e.target)) $("#pmenu")?.classList.add("hidden"); });
  }
  $$("[data-pid]", el).forEach((b) => (b.onclick = () => switchPerson(+b.dataset.pid)));
  $("#pAdd").onclick = () => { menu.classList.add("hidden"); addPersonDialog(); };
  $("#pMe").onclick = () => { menu.classList.add("hidden"); filingDetails(false); };
  $("#pManage").onclick = () => { menu.classList.add("hidden"); managePeople(); };
}
async function switchPerson(id) {
  if (id === S.person) { $("#pmenu").classList.add("hidden"); return; }
  setPerson(id);
  renderSwitcher();
  S.settings = await api("/api/settings");
  S.open = {};
  await refresh();
  toast(`Switched to ${personName()}`);
}
function addPersonDialog() {
  modal("Add a profile", `<p class="muted">Each profile has its own payslips, statements, challans, documents and tax calculation, kept completely separate.</p>
    <label class="field"><span>Name</span><input id="newPerson" placeholder="e.g. Spouse, Father" maxlength="60"></label>
    <details class="fold" style="margin-top:12px"><summary><span class="ft">Personal details (optional)</span>
      <span class="small muted">PAN, name as per PAN, date of birth, father's name, Aadhaar, email, mobile. Used for the ITR JSON and to open locked PDFs. You can add them later.</span></summary>
      ${PERSON_FIELDS.map(([k, l, help, attrs]) => personInput(k, l, help, attrs, "")).join("")}</details>
    <div class="row" style="margin-top:14px"><span class="spacer"></span><button class="primary" id="newPersonGo">Create profile</button></div>`, (b) => {
    const inp = $("#newPerson", b); inp.focus();
    const go = async () => {
      if (!inp.value.trim()) return inp.focus();
      const pd = readPerson(b);
      if (pd.error) return toast(pd.error, true);
      try {
        const r = await api("/api/people", { method: "POST", body: { name: inp.value.trim() } });
        if (pd.any) {
          const sv = await fetch("/api/itr/details", { method: "PUT", headers: { "Content-Type": "application/json", "X-Profile": String(r.id) },
            body: JSON.stringify(pd.body) });
          if (!sv.ok) toast(((await sv.json().catch(() => ({}))).error) || "Personal details not saved", true);
        }
        closeModal(); await loadPeople(); await switchPerson(r.id);
        filingDetails(false, true);
      } catch (e) { toast(e.message, true); }
    };
    $("#newPersonGo", b).onclick = go;
    inp.onkeydown = (e) => e.key === "Enter" && go();
  });
}
// Personal details kept per profile (only on this Mac): used for the ITR JSON and PDF passwords
const PERSON_FIELDS = [
  ["pan", "PAN", "10 characters, e.g. ABCDE1234F", 'maxlength="10" style="text-transform:uppercase" autocomplete="off"'],
  ["name_as_pan", "Name as per PAN", "exactly as printed on the PAN card", 'style="text-transform:uppercase" autocomplete="off"'],
  ["dob", "Date of birth", "", 'type="date"'],
  ["father_name", "Father's name", "for the ITR verification", 'style="text-transform:uppercase" autocomplete="off"'],
  ["aadhaar", "Aadhaar number", "12 digits", 'inputmode="numeric" maxlength="14" autocomplete="off"'],
  ["email", "Email", "", 'type="email" autocomplete="off"'],
  ["mobile", "Mobile", "10 digits", 'inputmode="numeric" maxlength="10" autocomplete="off"'],
];
const personInput = (k, l, help, attrs, v) =>
  `<label class="field"><span>${esc(l)}${help ? ` <span class="help">· ${esc(help)}</span>` : ""}</span><input data-p="${k}" value="${esc(v || "")}" ${attrs}></label>`;
function readPerson(b) {
  const v = {}; $$("[data-p]", b).forEach((i) => (v[i.dataset.p] = i.value.trim()));
  const pan = (v.pan || "").toUpperCase(), aad = (v.aadhaar || "").replace(/\s/g, "");
  if (pan && !/^[A-Z]{5}\d{4}[A-Z]$/.test(pan)) return { error: "PAN should look like ABCDE1234F" };
  if (aad && !/^\d{12}$/.test(aad)) return { error: "Aadhaar must be 12 digits" };
  if (v.mobile && !/^[6-9]\d{9}$/.test(v.mobile)) return { error: "Mobile must be a 10-digit number" };
  if (v.email && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v.email)) return { error: "Email doesn't look right" };
  const dob = v.dob ? v.dob.slice(8, 10) + v.dob.slice(5, 7) + v.dob.slice(0, 4) : "";
  const details = { name_as_pan: (v.name_as_pan || "").toUpperCase().replace(/\s+/g, " "), father_name: (v.father_name || "").toUpperCase(),
    aadhaar: aad, email: v.email || "", mobile: v.mobile || "" };
  return { any: Object.values(v).some(Boolean), body: { details, pan, dob } };
}
function splitName(full) {
  const w = (full || "").toUpperCase().split(/\s+/).filter(Boolean);
  return w.length ? (w.length === 1 ? ["", "", w[0]] : [w[0], w.slice(1, -1).join(" "), w.at(-1)]) : null;
}
function managePeople() {
  const draw = (b) => {
    b.innerHTML = `<div class="plist">${S.people.map((p) => `<div class="prow"><span class="avatar sm">${esc(initials(p.name))}</span>
        <input value="${esc(p.name)}" data-rename="${p.id}" maxlength="60">
        ${p.id === S.person ? '<span class="chip brand">current</span>' : ""}
        <button class="danger-ghost sm" data-del="${p.id}" ${S.people.length <= 1 ? "disabled title='You need at least one profile'" : ""}>Delete</button></div>`).join("")}</div>
      <p class="muted small">Names save when you click away. Deleting a profile permanently removes its uploaded documents and data from this Mac.</p>`;
    $$("[data-rename]", b).forEach((i) => (i.onchange = async () => {
      await api(`/api/people/${i.dataset.rename}`, { method: "PUT", body: { name: i.value } });
      await loadPeople(); toast("Saved");
    }));
    $$("[data-del]", b).forEach((btn) => (btn.onclick = async () => {
      const p = S.people.find((x) => x.id === +btn.dataset.del);
      if (!confirm(`Delete the profile "${p.name}" and all of its documents and data? This cannot be undone.`)) return;
      try {
        await api(`/api/people/${p.id}`, { method: "DELETE" });
        const wasCurrent = p.id === S.person;
        await loadPeople();
        if (wasCurrent) { S.settings = await api("/api/settings"); await refresh(); }
        draw(b); toast(`Deleted ${p.name}`);
      } catch (e) { toast(e.message, true); }
    }));
  };
  modal("Profiles", "", draw);
}

async function boot() {
  if (location.pathname === "/report") return bootReport();
  await loadPeople();
  S.meta = await api("/api/meta");
  S.codes = await api("/api/business_codes");
  S.settings = await api("/api/settings");
  const sel = $("#fySelect");
  sel.innerHTML = S.meta.fys.map((f) => `<option value="${f.fy}">FY ${f.fy}${f.verified ? "" : " (provisional)"}</option>`).join("");
  S.fy = localStorage.getItem("fy") || S.meta.current_fy;
  if (!S.meta.fys.find((f) => f.fy === S.fy)) S.fy = S.meta.current_fy;
  sel.value = S.fy;
  sel.onchange = async () => { S.fy = sel.value; localStorage.setItem("fy", S.fy); await refresh(); };
  $$("#tabs button").forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));
  $("#modalClose").onclick = closeModal;
  $("#modal").onclick = (e) => e.target.id === "modal" && closeModal();
  $("#drawerClose").onclick = () => $("#drawer").classList.add("hidden");
  $("#settingsBtn").onclick = openSettings;
  $("#uploadBtn").onclick = () => chooseUpload();
  $("#pdfBtn").onclick = exportPdf;
  $("#fileInput").onchange = (e) => { const t = S.uploadType || ""; S.uploadType = ""; handleFiles([...e.target.files], t); e.target.value = ""; };
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closeModal(); $("#drawer").classList.add("hidden"); } });
  let depth = 0;
  window.addEventListener("dragenter", (e) => { if (e.dataTransfer?.types?.includes("Files")) { depth++; $("#dropOverlay").classList.remove("hidden"); } });
  window.addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) $("#dropOverlay").classList.add("hidden"); });
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => { e.preventDefault(); depth = 0; $("#dropOverlay").classList.add("hidden"); if (e.dataTransfer.files.length) chooseUpload([...e.dataTransfer.files]); });
  window.addEventListener("hashchange", () => { const t = location.hash.slice(1); if (RENDER[t]) showTab(t); });
  S.profile = await api(`/api/profile/${S.fy}`);
  S.calc = await api(`/api/compute/${S.fy}`);
  const h = location.hash.slice(1);
  showTab(RENDER[h] ? h : "dashboard");
}
// ---- one-page report (used for the PDF export)
async function bootReport() {
  const q = new URLSearchParams(location.search);
  document.body.classList.add("report");
  S.report = true;
  S.person = +q.get("profile") || null;
  const pr = await api("/api/people");
  S.people = pr.people;
  if (!S.person) S.person = pr.current;
  S.meta = await api("/api/meta");
  S.codes = await api("/api/business_codes");
  S.settings = await api("/api/settings");
  S.fy = q.get("fy") || S.meta.current_fy;
  S.profile = await api(`/api/profile/${S.fy}`);
  S.calc = await api(`/api/compute/${S.fy}`);
  S.open = { fold_months: true, fold_slips: true, fa: true, calc: true };
  const who = personName(), c = S.calc, r = c.results[c.regime_chosen], a = c.advance_tax;
  document.title = `Tax report · ${who} · FY ${S.fy}`;
  $("main").insertAdjacentHTML("afterbegin", `<div class="report-head">
    <div><div class="rh-t">Income-tax report · FY ${esc(S.fy)} (AY ${fySY() + 1}-${String(fySY() + 2).slice(2)})</div>
      <div class="rh-s">${esc(who)} · prepared on this Mac on ${new Date().toLocaleDateString("en-IN", { day: "numeric", month: "long", year: "numeric" })} · ${esc(c.rules_label || "")}</div></div>
    <div class="rh-k"><div><span>Total tax (${c.regime_chosen} regime)</span><b>${inr(r.net_tax)}</b></div><div><span>TDS / TCS</span><b>${inr(c.taxes_paid.total_credit)}</b></div>
      <div><span>Advance tax paid</span><b>${inr(a.advance_paid)}</b></div><div><span>${a.balance < 0 ? "Refund expected" : "Still to pay"}</span><b>${inr(Math.abs(a.balance))}</b></div></div></div>`);
  for (const [k, title] of [["dashboard", "1 · Dashboard: tax, advance tax, savings & checks"], ["income", "2 · Incomes & deductions"], ["rsu", "3 · RSU / foreign stocks"], ["documents", "4 · Documents used"]]) {
    const sec = $("#tab-" + k); sec.classList.add("active"); sec.dataset.title = title;
    S.tab = k; await RENDER[k]();
  }
  await new Promise((res) => setTimeout(res, 800));
  $$("details").forEach((d) => (d.open = true));
  $$(".tip").forEach((t) => t.classList.add("open"));
  $$("[data-w]").forEach((b) => (b.style.width = b.dataset.w + "%"));
  document.body.dataset.ready = "1";
  if (!q.get("print")) setTimeout(() => window.print(), 300);
}
async function exportPdf() {
  const b = $("#pdfBtn"), old = b.innerHTML;
  b.disabled = true; b.innerHTML = '<span class="spinner"></span> Making PDF…';
  try {
    const r = await fetch(`/api/export.pdf?fy=${encodeURIComponent(S.fy)}`, { headers: { "X-Profile": String(S.person) } });
    if (r.ok) {
      const blob = await r.blob(), url = URL.createObjectURL(blob), link = document.createElement("a");
      link.href = url;
      link.download = ((r.headers.get("content-disposition") || "").match(/filename="?([^";]+)/) || [])[1] || `Tax_report_FY${S.fy}.pdf`;
      document.body.appendChild(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
      toast("PDF saved (check your Downloads folder)");
    } else {
      window.open(`/report?fy=${encodeURIComponent(S.fy)}&profile=${S.person}`, "_blank");
      toast("Opened a printable report: choose 'Save as PDF' in the print dialog");
    }
  } catch (e) { toast(e.message, true); }
  finally { b.disabled = false; b.innerHTML = old; }
}
function showTab(name) {
  $$("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + name));
  if (location.hash !== "#" + name) history.replaceState(null, "", "#" + name);
  S.tab = name; RENDER[name]();
}
async function refresh() {
  S.profile = await api(`/api/profile/${S.fy}`);
  S.calc = await api(`/api/compute/${S.fy}`);
  RENDER[S.tab]();
}

// ------------------------------------------------------------------ uploads
const TYPE_ICON = { payslip: "💼", challan: "🧾", form16: "📑", form16a: "📑", ais: "🏛", tis: "🏛", "26as": "🏛", rsu: "📈", ibkr: "🌐", pnl: "🇮🇳", inr_dividend: "💰", other: "📄", unknown: "📄" };
function describe(r) {
  const s = r.summary || {};
  switch (r.type) {
    case "payslip": return s.month ? `Payslip · ${monthName(s.month)} · Gross ${lakh(s.gross)}${s.rsu ? ` (incl. RSU ${lakh(s.rsu)})` : ""} · TDS ${inr(s.tds)}` : "Payslip";
    case "challan": return s.amount ? `${s.kind === "advance" ? "Advance tax" : "Self-assessment tax"} ${inr(s.amount)} paid on ${fmtDate(s.date)}` : "Tax challan";
    case "rsu": return `Stock statement · ${s.vests || 0} vest(s), ${s.sales || 0} sale(s), ${s.dividends || 0} dividend(s)`;
    case "ibkr": return `Interactive Brokers · ${s.buys || 0} buy(s), ${s.sales || 0} sale(s), ${s.dividends || 0} dividend(s)`;
    case "pnl": return `${s.broker ? s.broker[0].toUpperCase() + s.broker.slice(1) : "Broker"} P&L · ${s.trades || 0} trade(s) · P&L ${inr(s.pnl)}`;
    case "form16": return `Form 16${s.part ? ` (Part ${s.part.split("").join(" + ")})` : ""}${s.employer ? ` · ${s.employer}` : ""}${s.period_from ? ` · ${fmtDate(s.period_from)} – ${fmtDate(s.period_to)}` : ""} · `
      + `${s.gross_total ? `Gross salary ${inr(s.gross_total)}${s.perq_17_2 ? ` (incl. perquisites ${inr(s.perq_17_2)})` : ""}` : s.amount_paid ? `Paid ${inr(s.amount_paid)} (Part A)` : "no salary read"}`
      + `${s.other_employer_salary ? ` · other employer ${inr(s.other_employer_salary)}` : ""} · TDS ${inr(s.tds_total)}`;
    case "form16a": return `Form 16A${s.employer ? ` · ${s.employer}` : ""}${s.section ? ` · ${s.section}` : ""} · Paid ${lakh(s.amount_paid)} · TDS ${inr(s.tds_total)}`;
    case "ais": case "tis": case "26as": return `${r.type === "26as" ? "Form 26AS" : r.type.toUpperCase()}${s.salary ? ` · salary ${lakh(s.salary)}` : ""}${s.tds_total ? ` · TDS ${lakh(s.tds_total)}` : ""}${(s.savings_interest || 0) + (s.fd_interest || 0) ? ` · interest ${inr((s.savings_interest || 0) + (s.fd_interest || 0))}` : ""}${s.dividends ? ` · dividends ${inr(s.dividends)}` : ""}${s.securities_sale ? ` · share sales ${lakh(s.securities_sale)}` : ""}`;
    case "inr_dividend": return `${s.broker ? s.broker[0].toUpperCase() + s.broker.slice(1) + " " : ""}dividend report · ${s.dividends || 0} dividend(s) · ${inr(s.amount)}`;
    default: return r.type_label || "Stored in Documents";
  }
}
const STATUS = { ok: ["✅", "Added"], warning: ["⚠️", "Added, please check"], duplicate: ["↺", "Already uploaded"], password: ["🔒", "Password needed"], error: ["❌", "Could not read"] };

const UPLOAD_TYPES = [
  ["payslip", "💼", "Payslip", "Monthly salary slip (PDF)"],
  ["form16", "📑", "Form 16", "From your employer, after June (Part A, Part B or both; one per employer)"],
  ["form16a", "📑", "Form 16A", "TDS certificate from a freelance client / contractor / bank (194J, 194C, 194A…)"],
  ["rsu", "📈", "RSU statement", "Fidelity / Shareworks / E*Trade: transaction summary or release confirmation"],
  ["ibkr", "🌐", "Interactive Brokers", "Activity statement (CSV or PDF)"],
  ["pnl", "🇮🇳", "Indian broker P&L", "Zerodha Console, Upstox, Groww: realised / tax P&L (Excel, CSV or PDF)"],
  ["inr_dividend", "💰", "Dividend report", "Dividend statement from Zerodha / Upstox / Groww (Indian shares)"],
  ["challan", "🧾", "Tax challan", "Advance / self-assessment tax receipt"],
  ["ais", "🏛", "AIS", "Annual Information Statement (PDF or JSON from incometax.gov.in)"],
  ["tis", "🏛", "TIS", "Taxpayer Information Summary (PDF)"],
  ["26as", "🏛", "Form 26AS", "Annual tax statement (PDF)"],
  ["other", "📄", "Other document", "Rent receipts, insurance, anything else: stored only"],
  ["", "✨", "Not sure: detect it", "We'll work out what the file is"],
];
// Where an upload starts decides what is asked: the Documents tab / top Upload button ask for the category;
// Salary uploads detect payslip vs Form 16, RSU uploads detect Fidelity / Shareworks / IBKR,
// Indian capital gains ask only "P&L or dividend report".
const UPLOAD_ZONES = {
  salary: { direct: true, text: "Payslips, Form 16 (every employer, Part A / B) or Form 16A from freelance clients (PDF). Detected automatically." },
  stock: { direct: true, text: "Fidelity / Shareworks / E*Trade statements or Interactive Brokers activity statements. Detected automatically." },
  indian: { ask: ["pnl", "inr_dividend"], title: "Which statement is it?", text: "P&L or dividend report from Zerodha, Upstox, Groww (Excel, CSV or PDF)." },
};
function chooseUpload(files, preset) {
  const zone = UPLOAD_ZONES[preset];
  if (preset && (!zone || zone.direct)) {
    if (files) return handleFiles(files, preset);
    S.uploadType = preset; $("#fileInput").click(); return;
  }
  const types = zone ? UPLOAD_TYPES.filter(([k]) => zone.ask.includes(k)) : UPLOAD_TYPES;
  const many = files && files.length > 1;
  modal(zone ? zone.title : files ? `What ${many ? `are these ${files.length} files` : "is this file"}?` : "What are you uploading?", `
    ${files ? `<div class="muted small" style="margin-bottom:10px">${files.map((f) => esc(f.name)).join(" · ")}</div>` : ""}
    <div class="type-grid ${zone ? "two" : ""}">${types.map(([k, ico, l, h]) => `<button class="type-tile ${k ? "" : "auto"}" data-ut="${k}"><span class="ti">${ico}</span><span class="tl">${esc(l)}</span><span class="th">${esc(h)}</span></button>`).join("")}</div>
    <p class="muted small" style="margin:12px 0 0">Picking the type makes sure each file is read the right way${many ? " (all these files will be read as that type; drop different kinds separately)" : ""}. Files stay on this Mac.</p>`, (b) => {
    $$("[data-ut]", b).forEach((t) => (t.onclick = () => { closeModal(); const k = t.dataset.ut;
      if (files) handleFiles(files, k); else { S.uploadType = k; $("#fileInput").click(); } }));
  });
}
async function handleFiles(files, type = "") {
  if (!files.length) return;
  $("#drawer").classList.remove("hidden");
  $("#drawerWho").textContent = S.people.length > 1 ? `for ${personName()}` : "";
  $("#drawerFoot").innerHTML = `<span class="muted small"><span class="spinner"></span> Reading ${files.length} file(s)…</span>`;
  const body = $("#drawerBody");
  const items = files.map((f) => { const d = document.createElement("div"); d.className = "fileitem";
    d.innerHTML = `<div class="row"><span class="spinner"></span><span class="fname">${esc(f.name)}</span></div>`; body.prepend(d); return [f, d]; });
  for (const [f, el] of items) await uploadOne(f, el, "", type);
  $("#drawerFoot").innerHTML = `<div class="row"><span class="muted small">Done. All numbers are updated.</span><span class="spacer"></span><button class="primary" id="drawerDone">View dashboard</button></div>`;
  $("#drawerDone").onclick = () => { $("#drawer").classList.add("hidden"); showTab("dashboard"); };
  await refresh();
}
async function uploadOne(file, el, password = "", type = "") {
  const fd = new FormData(); fd.append("files", file); fd.append("fy", S.fy); if (password) fd.append("password", password); if (type) fd.append("doc_type", type);
  el.innerHTML = `<div class="row"><span class="spinner"></span><span class="fname">${esc(file.name)}</span></div>`;
  let res;
  try { res = (await api("/api/upload", { method: "POST", body: fd })).results[0]; }
  catch (e) { res = { status: "error", messages: [e.message], type: "unknown" }; }
  const [ico, label] = STATUS[res.status] || STATUS.error;
  el.innerHTML = `<div class="row"><span style="font-size:18px">${TYPE_ICON[res.type] || "📄"}</span><span class="fname">${esc(file.name)}</span><span class="spacer"></span><span class="chip ${res.status === "ok" ? "good" : res.status === "duplicate" ? "" : res.status === "warning" ? "warn" : "bad"}">${ico} ${label}</span></div>
    ${res.status !== "password" && res.status !== "error" ? `<div class="meta">${esc(describe(res))}${res.fy && res.fy !== S.fy ? ` · <b>saved under FY ${esc(res.fy)}</b>` : ""}</div>` : ""}
    ${(res.messages || []).map((m) => `<div class="msg">${esc(m)}</div>`).join("")}
    ${res.status === "password" ? `<div class="row" style="margin-top:8px"><input type="password" placeholder="PDF password (e.g. PAN)" style="flex:1"><button class="primary sm">Unlock</button></div>` : ""}`;
  if (res.status === "password") {
    const inp = $("input", el), btn = $("button", el);
    const go = async () => { if (inp.value) { await uploadOne(file, el, inp.value, type); await refresh(); } };
    btn.onclick = go; inp.onkeydown = (e) => e.key === "Enter" && go(); inp.focus();
  }
}
function dropzone(compact = false, type = "") {
  const zt = (UPLOAD_ZONES[type] || {}).text || "PDF, CSV or Excel. You'll pick what kind of document it is.";
  return `<div class="dropzone ${compact ? "compact" : ""}" data-dz="${type}">
    <div class="di">⬆</div><div style="font-weight:700;font-size:${compact ? 15 : 18}px">Drop files here or click to choose</div>
    <div class="muted small">${esc(zt)} Locked PDFs are fine: your PAN / date of birth is tried automatically.</div></div>`;
}
function wireUp(root) { $$("[data-up]", root).forEach((b) => (b.onclick = () => chooseUpload(null, b.dataset.up || ""))); wireForm16Fix(root); }
function wireDropzones(root) {
  $$("[data-dz]", root).forEach((z) => {
    z.onclick = () => chooseUpload(null, z.dataset.dz || "");
    z.ondragover = (e) => { e.preventDefault(); z.classList.add("over"); };
    z.ondragleave = () => z.classList.remove("over");
    z.ondrop = (e) => { e.preventDefault(); e.stopPropagation(); z.classList.remove("over"); $("#dropOverlay").classList.add("hidden");
      if (e.dataTransfer.files.length) chooseUpload([...e.dataTransfer.files], z.dataset.dz || ""); };
  });
}

// ------------------------------------------------------------------ dashboard
function renderDashboard() {
  const el = $("#tab-dashboard"), c = S.calc;
  if (!c.has_data) {
    el.innerHTML = `<div class="empty"><h2>Let's work out ${S.people.length > 1 ? esc(personName()) + "'s" : "your"} tax for FY ${S.fy}</h2>
      <p class="muted">Just upload your documents. Everything is read and calculated on this Mac.</p>${dropzone()}</div>
      <div class="howto">
        <div class="card"><div class="n">1</div><h3>💼 Payslips</h3><p class="muted small">Every month so far this year (PDF). Salary, RSU perquisite and TDS are read automatically and the rest of the year is projected.</p></div>
        <div class="card"><div class="n">2</div><h3>📈 Stock statements</h3><p class="muted small">Fidelity, Shareworks (Morgan Stanley) or IBKR statements for RSUs and US shares. Zerodha, Upstox or Groww P&amp;L for Indian shares and mutual funds.</p></div>
        <div class="card"><div class="n">3</div><h3>🧾 Tax challans</h3><p class="muted small">Advance-tax receipts downloaded from incometax.gov.in. At year end, also add Form 16 and AIS/TIS.</p></div>
      </div>`;
    wireDropzones(el); return;
  }
  const r = c.results[c.regime_chosen], a = c.advance_tax, tp = c.taxes_paid;
  let hero;
  if (a.required && a.next && a.next.suggested_payment > 0) {
    const d = daysUntil(a.next.due_date);
    hero = { cls: d <= 7 ? "warn" : "", eyebrow: `Next advance tax instalment (${Math.round(a.next.pct * 100)}% of the year's tax)`,
      big: `Pay ${inr(a.next.suggested_payment)} by ${fmtDate(a.next.due_date)}`, count: d >= 0 ? `${d} day${d === 1 ? "" : "s"} left` : "" };
  } else if (!a.required) hero = { cls: "good", eyebrow: "Advance tax", big: "No advance tax needed", count: "" };
  else hero = { cls: "good", eyebrow: "Advance tax", big: a.balance > 0 ? `${inr(a.balance)} left for the year` : "You're fully paid up 🎉", count: "" };
  const need = Math.max(1, a.liability_after_tds), paidPct = Math.min(100, (a.advance_paid / need) * 100);
  const tips = c.suggestions;
  el.innerHTML = `
    ${itrBanner(c)}
    <div class="grid" style="grid-template-columns: 1.6fr 1fr; margin-bottom:16px">
      <div class="hero ${hero.cls}">
        <div class="eyebrow">${hero.eyebrow}</div>
        <div class="big">${hero.big}${hero.count ? `<span class="count">${hero.count}</span>` : ""}</div>
        <div class="sub">${esc(a.headline)}</div>
        ${a.required ? `<div class="progress"><span style="width:0%" data-w="${paidPct}"></span></div>
        <div class="sub small">Advance tax paid ${inr(a.advance_paid)} of ${inr(a.liability_after_tds)} needed for the year (after TDS)</div>` : ""}
        <div class="actions"><button id="howPay">How to pay</button><button id="upChallan">⬆ Upload challan</button></div>
      </div>
      <div class="kpis">
        <div class="kpi"><span class="k">Total tax for the year</span><span class="v" data-count="${r.net_tax}">${inr(r.net_tax)}</span></div>
        <div class="kpi"><span class="k">Cut by employer (TDS)${tp.tds_other || tp.tcs ? " + others" : ""}</span><span class="v" data-count="${tp.total_credit}">${inr(tp.total_credit)}</span></div>
        <div class="kpi"><span class="k">Advance tax you paid</span><span class="v" data-count="${a.advance_paid}">${inr(a.advance_paid)}</span></div>
        <div class="kpi"><span class="k">${a.balance < 0 ? "Refund expected" : "Still to pay"}</span><span class="v" style="color:${a.balance > 0 ? "var(--bad)" : "var(--good)"}" data-count="${Math.abs(a.balance)}">${inr(Math.abs(a.balance))}</span></div>
      </div>
    </div>

    ${form16Card(c, { upload: true })}
    <div class="card">
      <div class="card-head"><h3>Old vs New regime</h3><span class="sub">FY ${S.fy} · full calculation below (tap a card to hide it)</span><span class="spacer"></span>
        <span class="chip good">${c.regime_better === "new" ? "New" : "Old"} regime saves ${inr(c.saving_with_better)}</span></div>
      <div class="regimes">${["new", "old"].map((k) => regimeCard(k)).join("")}</div>
      <div id="calcDetail" class="${S.open.calc === false ? "hidden" : ""}" style="margin-top:16px">${calcDetail()}</div>
    </div>

    <div class="card">
      <div class="card-head"><h3>Advance tax plan</h3><span class="sub">${esc(c.regime_chosen)} regime · employer TDS is subtracted first · interest is 1% a month on any shortfall</span></div>
      ${advanceBreakdown(c)}
      ${timeline(a)}
      <div class="row" style="margin-top:12px">
        ${c.payments.length ? c.payments.map((p) => `<span class="chip ${p.kind === "advance" ? "good" : "brand"}">🧾 ${inr(p.amount)} · ${fmtDate(p.pay_date)}</span>`).join("") : '<span class="muted small">No challans uploaded yet.</span>'}
        <span class="spacer"></span>
        ${a.interest_234c_locked ? `<span class="chip bad">Interest already due: ${inr(a.interest_234c_locked)}</span>` : ""}
      </div>
    </div>

    <div class="card">
      <div class="card-head"><h3>💡 Ways to save tax</h3><span class="sub">worked out from your own numbers · tap for details</span></div>
      ${hraCard(c.hra_plan)}
      ${tips.filter((s) => !/claim HRA/i.test(s.title)).map((s) => tipCard(s)).join("") || '<p class="muted">Nothing more to suggest yet. Upload more documents.</p>'}
    </div>

    <div class="card"><details open><summary>Please check (${c.warnings.length + (c.reconcile?.attention || 0)}) · assumptions (${c.salary?.assumptions?.length || 0})</summary>
      ${reconCard(c)}
      ${c.warnings.length ? `<ul class="warnlist" style="margin-top:10px">${c.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}
      <ul class="notelist">${(c.salary?.assumptions || []).map((w) => `<li>${esc(w)}</li>`).join("")}</ul></details></div>
    <div class="card" id="itrCard"><div class="card-head"><h3>📤 File your ITR</h3><span class="sub"><span class="spinner"></span> preparing…</span></div></div>`;
  countUp(el);
  requestAnimationFrame(() => $$("[data-w]", el).forEach((b) => (b.style.width = b.dataset.w + "%")));
  $$(".regime", el).forEach((card) => (card.onclick = () => { S.open.calc = S.open.calc === false; $("#calcDetail").classList.toggle("hidden", S.open.calc === false); }));
  $$(".tip", el).forEach((t) => (t.onclick = () => t.classList.toggle("open")));
  $("#upChallan").onclick = () => chooseUpload(null, "challan");
  $$("[data-goto-itr]", el).forEach((b) => (b.onclick = () => $("#itrCard")?.scrollIntoView({ behavior: "smooth", block: "start" })));
  $$("[data-itr-details]", el).forEach((b) => (b.onclick = () => filingDetails()));
  const itrP = loadItr();
  wireUp(el);
  $$("[data-rec-up]", el).forEach((b) => (b.onclick = () => chooseUpload(null, b.dataset.recUp)));
  $$("[data-recon]", el).forEach((b) => (b.onclick = () => { S.open.recon = b.dataset.recon; const y = window.scrollY; renderDashboard(); window.scrollTo(0, y); }));
  $("#howPay").onclick = () => modal("How to pay advance tax", `
    <ol style="line-height:1.9">
      <li>Open <b>incometax.gov.in</b> → <b>e-Pay Tax</b> (works without login using PAN + OTP).</li>
      <li>Choose <b>Income Tax</b>, Assessment Year <b>${fySY() + 1}-${String(fySY() + 2).slice(2)}</b>, type <b>(100) Advance Tax</b>.</li>
      <li>Enter the amount${a.next?.suggested_payment ? ` (<b>${inr(a.next.suggested_payment)}</b>)` : ""} and pay by net-banking / UPI / card.</li>
      <li>Download the challan receipt PDF and <b>drop it here</b>. It's picked up automatically.</li>
    </ol><p class="muted small">After 31 March, use (300) Self-Assessment Tax instead.</p>`);
  return itrP;
}

// ---- which ITR to file (top of the Dashboard)
const ITR_NAMES = { "ITR-1": "ITR-1 (Sahaj)", "ITR-2": "ITR-2", "ITR-3": "ITR-3", "ITR-4": "ITR-4 (Sugam)" };
function itrBanner(c) {
  const ch = c.itr_choice;
  if (!ch || !ch.form) return "";
  const d = ch.due_date, left = d ? daysUntil(d) : null;
  const pts = [...(ch.needs_itr3 || []), ...(ch.form !== "ITR-1" && ch.form !== "ITR-4" ? ch.blockers || [] : [])];
  const emp = c.employers || [], fl = c.freelance || {};
  const srcs = [emp.length ? `${emp.length} Form 16${emp.length > 1 ? "s" : ""} (${emp.map((e) => esc(e.employer || e.tan || "employer")).join(", ")})` : "",
    (fl.certs || []).length ? `${fl.certs.length} Form 16A (${fl.certs.map((x) => esc(x.name || x.tan || "client")).join(", ")})` : ""].filter(Boolean);
  return `<div class="itr-banner">
      <div class="ib-main"><div class="eyebrow">Income-tax return for FY ${esc(S.fy)} (AY ${fySY() + 1}-${String(fySY() + 2).slice(2)})</div>
        <div class="ib-form">You need to file <b>${esc(ITR_NAMES[ch.form] || ch.form)}</b></div>
        <div class="ib-due">${d ? `Due by <b>${fmtDate(d)}</b>${left !== null ? (left >= 0 ? ` · ${left} day${left === 1 ? "" : "s"} left` : ` · ${-left} day${left === -1 ? "" : "s"} late: file a belated return (late fee 234F) as soon as you can`) : ""}` : ""}</div></div>
      <div class="ib-why"><div class="small">${esc(ch.reason)}</div>
        ${pts.length > 1 ? `<ul class="tight small">${pts.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
        ${srcs.length ? `<div class="small muted" style="margin-top:4px">Using ${srcs.join(" and ")}.</div>` : ""}
        ${ch.allowed && ch.allowed.length > 1 ? `<div class="small muted">Also allowed: ${ch.allowed.filter((f) => f !== ch.form).join(", ")} (Filing details → ITR form).</div>` : ""}
        <div class="row" style="margin-top:8px"><button class="sm primary" data-goto-itr>Prepare ${esc(ch.form)} ↓</button><button class="sm ghost" data-itr-details>✎ Filing details</button></div></div>
    </div>`;
}

// ---- ITR export: official CSV import files, fill sheet, schema-checked JSON draft
async function downloadFile(url, fallbackName) {
  const r = await fetch(url, { headers: { "X-Profile": String(S.person) } });
  if (!r.ok) throw new Error((await r.text()).slice(0, 200) || r.statusText);
  const blob = await r.blob(), href = URL.createObjectURL(blob), a = document.createElement("a");
  a.href = href; a.download = ((r.headers.get("content-disposition") || "").match(/filename="?([^";]+)/) || [])[1] || fallbackName;
  document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(href), 10000);
}
async function loadItr() {
  const box = $("#itrCard"); if (!box) return;
  let r;
  try { r = await api(`/api/itr/${S.fy}`); } catch (e) { box.innerHTML = `<div class="card-head"><h3>📤 File your ITR</h3></div><p class="muted">${esc(e.message)}</p>`; return; }
  S.itr = r;
  const v = r.validation, groups = Object.entries(v.groups || {});
  const bySched = {}; r.sheet.forEach((x) => (bySched[x.schedule] = bySched[x.schedule] || []).push(x));
  const val = (x, path = "") => (typeof x === "number" && !/PinCode|Mobile|ReturnFileSec|SrlNo|HPSNo|Code|AckN|DeductedYr/i.test(path) ? inr(x) : esc(String(x)));
  box.innerHTML = `<div class="card-head"><h3>📤 File your ITR: ${esc(r.form)}</h3>
      <span class="spacer"></span><button class="ghost" id="itrDetails">✎ Filing details</button></div>
    <p class="small muted" style="margin:-4px 0 0">${esc(r.form_reason)}</p>
    ${r.year_note ? `<div class="callout warn">📅 ${esc(r.year_note)}</div>` : ""}
    <div class="grid g2" style="margin-top:12px">
      <div class="itr-step"><div class="ft">① Import files for the portal (official CBDT CSV templates)</div>
        <p class="small muted">Inside the ITR on incometax.gov.in (or the official utility), open the schedule and use <b>Upload CSV</b>:
          ${r.csv_files.length ? r.csv_files.map((f) => `<b>${esc(f.replace(".csv", "").replace("CSV_", "Schedule "))}</b>`).join(", ") : "nothing to import yet"}.</p>
        <button class="primary" id="itrCsv" ${r.csv_files.length ? "" : "disabled"}>⤓ Download CSV import files (.zip)</button></div>
      <div class="itr-step"><div class="ft">② Full return as JSON (official ${esc(r.form)} schema)</div>
        <p class="small muted">Every schedule filled from your data and checked against the official schema on this Mac. The <b>software ID is left blank</b>
          (only registered filing software may set it), so the portal won't take this file directly. Give it to your CA or a registered filing tool, or keep it as a full record.</p>
        <button id="itrJson">⤓ Download ${esc(r.form)} JSON (draft)</button></div>
    </div>
    <div class="callout ${v.ok ? "ok" : "warn"}">${!v.available ? "Schema check unavailable (install jsonschema)." : v.ok
      ? `✓ The JSON passes the official ${esc(r.form)} schema (apart from the blank software ID${(v.year_locked || []).length ? " and the year-specific fields" : ""}).`
      : `<b>${groups.length} thing(s) to fill in</b> before the JSON passes the official schema:<ul class="tight">${groups.map(([label, paths]) => `<li>${esc(label)} <span class="muted small">(${paths.length} field${paths.length > 1 ? "s" : ""})</span></li>`).join("")}</ul>
        <button class="sm" id="itrDetails2">✎ Open filing details</button>`}</div>
    <details class="fold" data-fold="itr" ${S.open.fold_itr ? "open" : ""}><summary><span class="ft">🧾 Fill sheet: every value, schedule by schedule</span>
      <span class="small muted">${r.sheet.length} values · use this to type the return in, or to check what the utility shows</span></summary>
      ${Object.entries(bySched).map(([sch, rows]) => `<div class="slip-t" style="margin-top:10px">${esc(sch)}</div>
        <div class="table-wrap"><table class="cells"><thead><tr><th>Field in the ITR</th><th class="n">Value</th><th>Note</th></tr></thead>
        <tbody>${rows.map((x) => `<tr><td>${esc(x.field)}</td><td class="n"><b>${val(x.value, x.path)}</b></td><td class="small muted">${esc(x.note || "")}</td></tr>`).join("")}</tbody></table></div>`).join("")}
      <p class="small muted">Figures follow the calculation above (${esc(S.calc.regime_chosen)} regime). TDS includes the employer's expected TDS for the rest of the year: match it with Form 16 / AIS before filing. Interest 234B/234C is an estimate; the official utility recomputes it.</p>
    </details>`;
  $("#itrDetails").onclick = filingDetails;
  if ($("#itrDetails2")) $("#itrDetails2").onclick = filingDetails;
  $("#itrCsv").onclick = () => downloadFile(`/api/itr/${S.fy}/csv.zip`, `ITR_import_files_FY${S.fy}.zip`).then(() => toast("CSV files saved")).catch((e) => toast(e.message, true));
  $("#itrJson").onclick = () => downloadFile(`/api/itr/${S.fy}/json`, `${r.form}_FY${S.fy}_draft.json`).then(() => toast("JSON saved")).catch((e) => toast(e.message, true));
  $$("details[data-fold]", box).forEach((d) => (d.ontoggle = () => (S.open["fold_" + d.dataset.fold] = d.open)));
  if (S.report) $$("details", box).forEach((d) => (d.open = true));
}
async function filingDetails(onlyYou = false, fresh = false) {
  const d = await api("/api/itr/details"), v = d.details || {};
  const groups = {}; d.fields.forEach(([k, l, g, help, opts]) => (groups[g] = groups[g] || []).push([k, l, help, opts]));
  const dob = d.dob && d.dob.length === 8 ? `${d.dob.slice(4)}-${d.dob.slice(2, 4)}-${d.dob.slice(0, 2)}` : "";
  const legacyName = [v.first_name, v.middle_name, v.last_name].filter(Boolean).join(" ");
  const cur = { ...v, pan: d.pan, dob, name_as_pan: v.name_as_pan || legacyName };
  const input = (k, l, help, opts) => k === "state" || k.endsWith("_state")
    ? `<label class="field"><span>${esc(l)}</span><select data-d="${k}"><option value=""></option>${d.states.map((st) => `<option ${v[k] === st ? "selected" : ""}>${esc(st)}</option>`).join("")}</select></label>`
    : opts ? `<label class="field"><span>${esc(l)}${help ? ` <span class="help">· ${esc(help)}</span>` : ""}</span><select data-d="${k}">${opts.map(([o, lb]) => `<option value="${esc(o)}" ${(v[k] || opts[0][0]) === o ? "selected" : ""}>${esc(lb)}</option>`).join("")}</select></label>`
    : `<label class="field"><span>${esc(l)}${help ? ` <span class="help">· ${esc(help)}</span>` : ""}</span><input data-d="${k}" value="${esc(v[k] || "")}"></label>`;
  const personKeys = new Set(PERSON_FIELDS.map((f) => f[0]));
  modal(onlyYou ? `${personName()}: personal details (saved only on this Mac)` : "Filing details (saved only on this Mac)", `
    <p class="muted small" style="margin-top:0">${fresh ? "<b>Profile created.</b> Add the details the ITR asks for now, or skip and come back from the profile menu. " : ""}All optional. Used only to fill the ITR JSON / CSVs you download, and PAN + date of birth to open password-protected PDFs (AIS, Form 16, payslips). Nothing is sent anywhere.</p>
    <div class="slip-t">You</div><div class="form-grid">
      ${PERSON_FIELDS.map(([k, l, help, attrs]) => personInput(k, l, help, attrs, cur[k])).join("")}
      ${(groups.You || []).filter(([k]) => !personKeys.has(k)).map((x) => input(...x)).join("")}</div>
    <p class="small muted" id="nameSplit"></p>
    ${onlyYou ? "" : Object.entries(groups).filter(([g]) => g !== "You").map(([g, fs]) => `<div class="slip-t" style="margin-top:12px">${esc(g)}</div><div class="form-grid">${fs.map((x) => input(...x)).join("")}</div>`).join("")}
    <div class="row" style="margin-top:16px">${onlyYou ? '<button class="ghost" id="fdMore">Address, bank, employer…</button>' : ""}<span class="spacer"></span><button id="fdCancel">${fresh ? "Skip for now" : "Cancel"}</button><button class="primary" id="fdSave">Save</button></div>`, (b) => {
    const nameIn = $('[data-p="name_as_pan"]', b);
    const showSplit = () => { const sp = splitName(nameIn.value);
      $("#nameSplit", b).innerHTML = sp ? `In the ITR: first name <b>${esc(sp[0] || "—")}</b> · middle name <b>${esc(sp[1] || "—")}</b> · surname <b>${esc(sp[2])}</b> (the last word is taken as the surname)` : ""; };
    nameIn.oninput = showSplit; showSplit();
    $("#fdCancel", b).onclick = closeModal;
    if ($("#fdMore", b)) $("#fdMore", b).onclick = () => filingDetails(false);
    $("#fdSave", b).onclick = async () => {
      const pd = readPerson(b);
      if (pd.error) return toast(pd.error, true);
      const out = { ...pd.body.details }; $$("[data-d]", b).forEach((i) => (out[i.dataset.d] = i.value.trim()));
      try { await api("/api/itr/details", { method: "PUT", body: { details: out, pan: pd.body.pan, dob: pd.body.dob } }); }
      catch (e) { return toast(e.message, true); }
      closeModal(); toast("Details saved"); S.settings = await api("/api/settings"); if ($("#itrCard")) loadItr();
    };
  });
}
function advanceBreakdown(c) {
  const a = c.advance_tax, cr = a.credits, an = c.salary?.annual || {};
  const salLine = c.salary ? `deducted so far ${inr(an.tds_so_far)}${an.tds_remaining ? ` + expected for the rest of the year ${inr(an.tds_remaining)} (${esc(an.tds_formula || "")})` : ""}`
    : cr.tds_salary ? "as typed in by you (Incomes tab)" : "no payslips / Form 16 uploaded yet";
  const thr = 10000;
  return `<div class="formula adv-formula"><div class="ft">How the advance tax is worked out</div>
    <table class="cells"><tbody>
      <tr><td>① Total tax for the year (${c.regime_chosen === "new" ? "New" : "Old"} regime, all income incl. RSU, capital gains, dividends)</td><td class="n"><b>${inr(a.total_tax)}</b></td></tr>
      <tr><td>② Less: TDS by your employer for the <b>full year</b><div class="small muted">${salLine}</div></td><td class="n">${cr.tds_salary ? "−" : ""}${inr(cr.tds_salary)}</td></tr>
      <tr><td>③ Less: other TDS (banks, dividends, etc.)</td><td class="n">${cr.tds_other ? "−" : ""}${inr(cr.tds_other)}</td></tr>
      ${cr.tcs ? `<tr><td>④ Less: TCS (e.g. on foreign remittance)</td><td class="n">−${inr(cr.tcs)}</td></tr>` : ""}
      <tr class="hl"><td><b>Advance tax needed for the year</b> = ① − ② − ③${cr.tcs ? " − ④" : ""}</td><td class="n"><b>${inr(a.liability_after_tds)}</b></td></tr>
      <tr><td>Advance tax you have paid (challans)</td><td class="n">${inr(a.advance_paid)}</td></tr>
      <tr class="subtotal"><td>${a.liability_after_tds - a.advance_paid >= 0 ? "Still to pay as advance tax" : "Paid more than needed"}</td><td class="n">${inr(Math.abs(a.liability_after_tds - a.advance_paid))}</td></tr>
    </tbody></table>
    <p class="small muted" style="margin:8px 0 0">${a.liability_after_tds < thr ? `Below ₹10,000 after TDS, so no advance tax instalments are needed.` : `Each instalment below = its % × the advance tax needed (capital gains / dividends are counted from the instalment after they happen).`}
      If your employer's TDS looks wrong, upload the missing payslips (Incomes tab shows each month).</p></div>
    <div class="table-wrap" style="margin-top:12px"><table class="cells">
      <thead><tr><th>Due date</th><th class="n">Required by then</th><th class="n">Paid by then</th><th class="n">Short</th><th class="n">Interest 234C</th><th class="n">Pay now</th></tr></thead>
      <tbody>${a.installments.map((i) => `<tr class="${i.status === "next" ? "hl" : ""}"><td><b>${fmtDate(i.due_date)}</b></td>
        <td class="n">${Math.round(i.pct * 100)}% × ${inr(i.liability_basis)} = <b>${inr(i.required_cumulative)}</b></td><td class="n">${inr(i.paid_cumulative)}</td>
        <td class="n">${i.shortfall ? `<span class="neg">${inr(i.shortfall)}</span>` : "—"}</td><td class="n">${i.interest_234c ? `<span class="neg">${inr(i.interest_234c)}</span>` : "—"}</td>
        <td class="n">${i.suggested_payment ? `<b>${inr(i.suggested_payment)}</b>` : "—"}</td></tr>`).join("")}</tbody></table></div>`;
}
function hraCard(h) {
  if (!h) return "";
  if (!h.available) return `<div class="hra-plan"><div class="ft">🏠 HRA (rent) exemption</div><p class="muted small">${esc(h.reason)}</p></div>`;
  const old = h.better_regime_with_max_rent === "old";
  return `<div class="hra-plan"><div class="ft">🏠 HRA: the most you can claim, and the rent you need to pay for it</div>
    <div class="grid g2">
      <table class="cells"><tbody>
        <tr><td>① HRA in your salary (year)</td><td class="n">${inr(h.hra)}</td></tr>
        <tr><td>② ${Math.round(h.pct * 100)}% of basic ${inr(h.basic)} <div class="small muted">${esc(h.city)}: ${h.is50 ? "50% city" : "40% (not one of the 50% cities)"}</div></td><td class="n">${inr(h.cap_basic)}</td></tr>
        <tr class="hl"><td><b>③ Maximum HRA exemption</b> = lower of ① and ② <div class="small muted">limited by ${esc(h.limited_by)}</div></td><td class="n"><b>${inr(h.max_exemption)}</b></td></tr>
        <tr><td>④ 10% of basic (rent up to this gives no exemption)</td><td class="n">${inr(h.ten_pct_basic)}</td></tr>
        <tr class="total"><td>Rent needed for the full exemption = ③ + ④</td><td class="n">${inr(h.rent_for_max_year)}/yr<br><b class="big-rent">${inr(h.rent_for_max_month)}/month</b></td></tr>
      </tbody></table>
      <div>
        <table class="cells"><tbody>
          <tr><td>New regime tax (rent doesn't matter)</td><td class="n">${inr(h.new_tax)}</td></tr>
          <tr><td>Old regime tax now${h.current_rent_year ? ` (rent ${inr(h.current_rent_year / 12)}/month, exemption ${inr(h.current_exemption)})` : " (no rent entered)"}</td><td class="n">${inr(h.old_tax_now)}</td></tr>
          <tr class="${old ? "hl" : ""}"><td>Old regime tax if you pay ${inr(h.rent_for_max_month)}/month rent</td><td class="n"><b>${inr(h.old_tax_max_rent)}</b></td></tr>
          <tr><td>…and also max 80C ₹1.5L + NPS ₹50k + health insurance ₹25k</td><td class="n">${inr(h.old_tax_max_rent_all_deductions)}</td></tr>
        </tbody></table>
        <div class="callout ${old ? "ok" : "warn"}" style="margin-top:8px">${old
          ? `✓ Paying <b>${inr(h.rent_for_max_month)}/month</b> rent makes the old regime cheaper by <b>${inr(h.new_tax - h.old_tax_max_rent)}</b>.${h.breakeven_rent_month != null ? ` Break-even: rent above <b>${inr(h.breakeven_rent_month)}/month</b> beats the new regime.` : ""}`
          : `Even at ${inr(h.rent_for_max_month)}/month rent, the new regime is cheaper by <b>${inr(h.old_tax_max_rent - h.new_tax)}</b>, so HRA alone isn't worth switching.${h.old_tax_max_rent_all_deductions < h.new_tax ? ` With rent <b>and</b> full 80C / NPS / 80D, the old regime would save ${inr(h.new_tax - h.old_tax_max_rent_all_deductions)}.` : ""} Paying more rent than ${inr(h.rent_for_max_month)}/month never increases the exemption.`}</div>
      </div>
    </div>
    <div class="table-wrap" style="margin-top:10px"><table class="cells"><thead><tr><th class="n">Rent / month</th><th class="n">Rent / year</th><th class="n">HRA exempt</th><th class="n">Old regime tax</th><th class="n">vs New regime</th></tr></thead>
      <tbody>${h.options.map((o) => `<tr class="${o.is_max ? "hl" : ""}"><td class="n"><b>${inr(o.rent_month)}</b>${o.is_max ? ' <span class="chip good">max</span>' : ""}</td><td class="n">${inr(o.rent_year)}</td><td class="n">${inr(o.exemption)}</td><td class="n">${inr(o.old_tax)}</td>
        <td class="n"><span class="${o.vs_new > 0 ? "neg" : "pos"}">${o.vs_new > 0 ? inr(o.vs_new) + " more" : inr(-o.vs_new) + " less"}</span></td></tr>`).join("")}</tbody></table></div>
    ${h.if_50pct_city ? `<p class="small muted">If you actually live in ${esc(h.if_50pct_city.cities.join(", "))}, set your city in Incomes: the cap becomes 50% of basic, max exemption ${inr(h.if_50pct_city.max_exemption)} at ${inr(h.if_50pct_city.rent_month)}/month rent.</p>` : ""}
    <ul class="notelist">${h.caveats.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>`;
}
const RSTAT = { ok: ["good", "✓ Matches"], missing: ["bad", "Not added"], extra: ["", "More than AIS"], info: ["", "Info"] };
const STMTS = [["ais", "AIS"], ["tis", "TIS"], ["26as", "Form 26AS"]];
function reconCard(c) {
  const all = c.reconcile_all || [], have = new Set(c.tax_docs_kinds || []);
  const bar = `<div class="row wrap" style="gap:8px;margin-top:10px">${STMTS.map(([k, l]) => have.has(k)
    ? `<button class="sm" data-rec-up="${k}" title="Upload a newer ${l} (replaces the old one)">✓ ${l} · ↻ replace</button>`
    : `<button class="sm" data-rec-up="${k}">⬆ Upload ${l}</button>`).join("")}
    <span class="muted small">Only used to check your figures: nothing from them is added to the calculation.</span></div>`;
  if (!all.length) return `<div class="callout warn" style="margin-top:10px">🏛 <b>Upload your AIS / TIS</b> to check nothing the tax department knows about is missing
    (incometax.gov.in → AIS → download PDF; the password is your PAN in lowercase + date of birth, e.g. abcde1234f01011990, tried automatically).${bar}</div>`;
  const cur = all.find((r) => r.kind === S.open.recon) || all[0];
  return `<div class="recon">${bar}
    ${all.length > 1 ? `<div class="seg-tabs" style="margin-top:10px">${all.map((r) => `<button class="${r === cur ? "on" : ""}" data-recon="${r.kind}">${esc(r.source)}${r.attention ? ` <span class="chip bad">${r.attention}</span>` : ""}</button>`).join("")}</div>` : ""}
    <div class="slip-t" style="margin-top:10px">🏛 ${esc(cur.source)} vs your documents ${cur.attention ? `<span class="chip bad">${cur.attention} to add</span>` : '<span class="chip good">nothing missing</span>'}</div>
    ${(cur.warnings || []).map((w) => `<div class="callout warn">${esc(w)}</div>`).join("")}
    <div class="table-wrap"><table class="cells"><thead><tr><th>Item</th><th class="n">In ${esc(cur.source)}</th><th class="n">In this app</th><th class="n">Difference</th><th>Status</th><th>What to do</th></tr></thead>
    <tbody>${cur.rows.map((x) => `<tr class="${x.status === "missing" ? "rmiss" : ""}"><td><b>${esc(x.label)}</b>${x.sources.length ? `<ul class="tight small muted">${[...new Set(x.sources)].map((s) => `<li>${esc(s)}</li>`).join("")}</ul>` : ""}</td>
      <td class="n">${inr(x.ais)}</td><td class="n">${inr(x.app)}${x.app_note ? `<div class="small muted">${esc(x.app_note)}</div>` : ""}</td>
      <td class="n">${x.diff ? `<span class="${x.diff > 0 ? "neg" : ""}">${inr(x.diff)}</span>` : "—"}</td>
      <td><span class="chip ${RSTAT[x.status][0]}">${RSTAT[x.status][1]}</span></td><td class="small">${esc(x.hint)}</td></tr>`).join("")}</tbody></table></div>
    <p class="small muted">${esc(cur.note)}</p></div>`;
}
function regimeCard(k) {
  const c = S.calc, r = c.results[k];
  const best = c.regime_better === k, used = c.regime_chosen === k;
  return `<div class="regime ${best ? "best" : ""}">
    <span class="badge">${best ? '<span class="chip good">✓ Lower tax</span>' : ""} ${used && !best ? '<span class="chip brand">Selected</span>' : ""}</span>
    <div class="name">${k === "new" ? "New regime" : "Old regime"}</div>
    <div class="amt" data-count="${r.net_tax}">${inr(r.net_tax)}</div>
    <dl>
      <dt>Taxable income</dt><dd>${inr(r.total_income)}</dd>
      <dt>Deductions used</dt><dd>${inr(r.lines.filter((l) => ["Salary", "House property", "Deductions"].includes(l.section) && l.kind === "item" && l.amount < 0).reduce((t, l) => t - l.amount, 0))}</dd>
      ${r.surcharge ? `<dt>Surcharge</dt><dd>${inr(r.surcharge)}</dd>` : ""}
      <dt>Cess (4%)</dt><dd>${inr(r.cess)}</dd>
      <dt>Effective rate</dt><dd>${pct(r.effective_rate)}</dd>
    </dl></div>`;
}
function calcDetail() {
  const c = S.calc;
  const table = (r) => { let last = null, rows = "";
    r.lines.forEach((l) => { if (l.section !== last) { rows += `<tr class="sec"><td colspan="2">${esc(l.section)}</td></tr>`; last = l.section; }
      rows += `<tr class="${l.kind === "item" ? "" : l.kind}"><td>${esc(l.label)}${l.note ? `<div class="muted small">${esc(l.note)}</div>` : ""}</td><td class="n">${inr(l.amount)}</td></tr>`; });
    return `<table>${rows}</table>`; };
  return `<div class="grid g2">${["new", "old"].map((k) => `<div><h3 style="margin-bottom:8px">${k === "new" ? "New" : "Old"} regime: line by line</h3>${table(c.results[k])}
    ${c.results[k].notes.length ? `<ul class="notelist">${c.results[k].notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>` : ""}</div>`).join("")}</div>`;
}
function timeline(a) {
  return `<div class="timeline">${a.installments.map((i) => `<div class="step ${i.status}"><span class="dot"></span>
    <div class="when">${fmtDate(i.due_date)}</div><div class="pct">${Math.round(i.pct * 100)}% of yearly tax by this date</div>
    <div class="line" style="margin-top:6px">Needed ${inr(i.required_cumulative)} · paid ${inr(i.paid_cumulative)}</div>
    <div style="margin-top:6px">${{
      next: i.suggested_payment ? `<span class="chip brand">Pay ${inr(i.suggested_payment)}</span>` : '<span class="chip good">✓ Covered</span>', upcoming: i.suggested_payment ? `<span class="chip">Then ${inr(i.suggested_payment)}</span>` : '<span class="chip good">Covered</span>',
      done: '<span class="chip good">✓ On track</span>', minor: `<span class="chip warn">Short ${inr(i.shortfall)}, no interest</span>`,
      short: `<span class="chip bad">Short ${inr(i.shortfall)} · interest ${inr(i.interest_234c)}</span>` }[i.status]}</div></div>`).join("")}</div>`;
}
const TIP_ICON = { must: "⏰", save: "💰", tip: "💡", info: "ℹ️" };
function tipCard(s) {
  return `<div class="tip open ${s.kind === "tip" ? "tipk" : s.kind}"><div class="head"><span class="ico">${TIP_ICON[s.kind]}</span>
    <span class="t">${esc(s.title)}</span><span class="spacer"></span>${s.saving ? `<span class="save-amt">${s.kind === "must" ? "avoid " : s.kind === "info" ? "" : "save "}~${inr(s.saving)}</span>` : ""}<span class="muted">▾</span></div>
    <div class="body">${esc(s.detail)}${s.how.length ? `<ul>${s.how.map((h) => `<li>${esc(h)}</li>`).join("")}</ul>` : ""}</div></div>`;
}

// ------------------------------------------------------------------ incomes & deductions
const OPTIONAL = [
  { k: "regime", label: "Regime to use", type: "select", options: [["auto", "Auto: whichever is lower"], ["new", "New regime"], ["old", "Old regime"]] },
  { k: "age", label: "Your age", type: "select", options: [["below60", "Below 60"], ["60to80", "60 – 80"], ["80plus", "80+"]] },
  { k: "city", label: "City you live in", type: "select", options: "cities", help: "for HRA" },
  { k: "salary.rent_paid", label: "Rent you pay per month", monthly: true, help: "Old regime HRA exemption" },
  { k: "other.savings_interest", label: "Savings account interest (year)" },
  { k: "other.fd_interest", label: "FD / RD interest (year)" },
  { k: "taxes.tds_other", label: "TDS deducted by banks etc.", help: "Bank / company TDS not in an uploaded Form 16A (uploaded ones are added automatically)" },
  { k: "taxes.tcs", label: "TCS collected", help: "Foreign remittance, car purchase, tour package…" },
  { k: "other.other_income", label: "Any other income" },
];
// Editable row tables saved in the profile (TDS details, donations)
const ROW_TABLES = {
  tds_entries: { add: "+ Add TDS entry", cols: () => [["name", "Deductor (bank / company)", "text"], ["tan", "TAN", "text", "ABCD12345E"],
    ["section", "Section", "select", S.codes.tds_sections], ["amount", "Amount paid / credited ₹", "number"], ["tds", "TDS ₹", "number"]], blank: { section: "94A" } },
  donations: { add: "+ Add donation", cols: () => [["name", "Donee name", "text"], ["pan", "Donee PAN", "text"], ["address", "Address", "text"],
    ["city", "City", "text"], ["state", "State", "state"], ["pin", "PIN", "text"], ["kind", "Deduction", "select", [["50", "50% (10% limit)"], ["100", "100%"]]],
    ["amount", "Amount ₹", "number"], ["cash", "of which cash ₹", "number"]], blank: { kind: "50" } },
};
function rowTr(key, r = {}) {
  return `<tr>${ROW_TABLES[key].cols().map(([c, l, t, opts]) => `<td>${t === "select" || t === "state"
    ? `<select data-c="${c}">${(t === "state" ? [["", ""]].concat(S.meta.states.map((x) => [x, x])) : opts).map(([v, lb]) => `<option value="${esc(v)}" ${String(r[c] ?? "") === v ? "selected" : ""}>${esc(lb)}</option>`).join("")}</select>`
    : `<input data-c="${c}" ${t === "number" ? 'type="number" step="any" min="0" style="width:110px"' : ""} value="${esc(r[c] ?? "")}" placeholder="${esc(opts || "")}">`}</td>`).join("")}
    <td><button class="danger-ghost sm" data-rowdel>✕</button></td></tr>`;
}
function rowTable(key, rows) {
  return `<div class="table-wrap"><table class="cells rowtable" data-rows="${key}"><thead><tr>${ROW_TABLES[key].cols().map(([, l]) => `<th>${esc(l)}</th>`).join("")}<th></th></tr></thead>
    <tbody>${(rows || []).map((r) => rowTr(key, r)).join("")}</tbody></table></div><button class="ghost sm" data-addrow="${key}">${ROW_TABLES[key].add}</button>`;
}
function wireRowTables(el) {
  const wireTr = (tr) => { $("[data-rowdel]", tr).onclick = () => { tr.remove(); saveOptional(); }; $$("input,select", tr).forEach((x) => (x.onchange = saveOptional)); };
  $$("table[data-rows] tbody tr", el).forEach(wireTr);
  $$("[data-addrow]", el).forEach((b) => (b.onclick = () => { const k = b.dataset.addrow, tb = $(`table[data-rows="${k}"] tbody`, el);
    tb.insertAdjacentHTML("beforeend", rowTr(k, ROW_TABLES[k].blank)); wireTr(tb.lastElementChild); $("input", tb.lastElementChild)?.focus(); }));
}
function readRowTables(root) {
  const out = {};
  $$("table[data-rows]", root).forEach((t) => {
    const cols = ROW_TABLES[t.dataset.rows].cols();
    out[t.dataset.rows] = $$("tbody tr", t).map((tr) => Object.fromEntries(cols.map(([c, , ty]) => { const v = $(`[data-c="${c}"]`, tr).value.trim();
      return [c, ty === "number" ? (v === "" ? 0 : +v) : c === "tan" || c === "pan" ? v.toUpperCase() : v]; })))
      .filter((r) => Object.values(r).some((v) => v && v !== "50" && v !== "94A" && v !== "100"));
  });
  return out;
}
function businessCard(p, c) {
  const b = p.biz || {}, K = S.codes.kinds, R = c.results[c.regime_chosen];
  const codes = b.kind === "44ADA" ? S.codes.codes["44ADA"] : b.kind === "44AD" ? S.codes.codes["44AD"] : S.codes.codes["44ADA"].concat(S.codes.codes["44AD"]);
  const ln = R.lines.find((l) => l.section === "Business income" && l.label === K[b.kind]);
  const warn = (R.notes || []).filter((n) => /44AD|presumptive/.test(n));
  const presum = b.kind === "44ADA" || b.kind === "44AD";
  return `<div class="card"><div class="card-head"><h3>🧑‍💻 Business / freelancing income</h3><span class="sub">Consulting, freelance projects, a shop or any business you run yourself. Share trading comes from your broker P&amp;L.</span></div>
    <div class="form-grid">
      ${optField({ k: "biz.kind", label: "Do you have business / freelance income?", type: "select", options: [["", "No"], ...Object.entries(K)] }, p)}
      ${b.kind ? `${optField({ k: "biz.name", label: "Business / trade name", type: "text", help: "your name if you freelance under it" }, p)}
      ${optField({ k: "biz.code", label: "Nature of business (ITR code)", type: "select", options: [["", "Choose…"], ...codes.map(([k, l]) => [k, `${k.split("_")[0]} · ${l}`])] }, p)}
      ${optField({ k: "biz.receipts", label: "Gross receipts / turnover for the year", help: "all invoices / payments received, before expenses" }, p)}
      ${optField({ k: "biz.receipts_cash", label: "…of which received in cash", help: presum ? "keep it within 5% for the higher limit" : "" }, p)}
      ${presum ? optField({ k: "biz.declared_profit", label: "Profit you declare (optional)", help: b.kind === "44ADA" ? "at least 50% of receipts; enter more if your profit is higher" : "at least 6% (digital) / 8% (cash) of turnover" }, p)
        : optField({ k: "biz.expenses", label: "Business expenses for the year", help: "rent, equipment, software, travel… keep the bills" }, p)}
      ${optField({ k: "biz.gstin", label: "GSTIN (if registered)", type: "text" }, p)}` : ""}
    </div>
    ${form16aNote(b, c)}
    ${b.kind ? `${ln ? `<div class="callout ok" style="margin-top:10px">Taxable business income: <b>${inr(ln.amount)}</b>${ln.note ? ` <span class="muted small">(${esc(ln.note)})</span>` : ""}. It is taxed at your slab rate in both regimes.</div>` : ""}
      ${warn.map((n) => `<div class="callout warn" style="margin-top:8px">${esc(n)}</div>`).join("")}
      ${presum ? `<details class="fold" data-fold="bizfin" ${S.open.fold_bizfin ? "open" : ""}><summary><span class="ft">Financial particulars on 31 March</span><span class="small muted">asked in ITR-4 (Schedule BP); optional</span></summary>
        <div class="form-grid">${[["cash_in_hand", "Cash in hand"], ["bank_balance", "Bank balance (business)"], ["debtors", "Amounts clients owe you (debtors)"],
          ["creditors", "Amounts you owe suppliers (creditors)"], ["stock", "Stock / inventory"]].map(([k, l]) => optField({ k: "biz." + k, label: l }, p)).join("")}</div></details>
        <p class="small muted">Presumptive income (44AD / 44ADA): no books needed, and advance tax may be paid in one go by 15 March. ${c.regime_chosen === "old" ? "The old regime with business income needs Form 10-IEA before the due date." : ""}</p>` : ""}` : ""}
  </div>`;
}
function form16aNote(b, c) {
  const fl = c.freelance || {}, certs = (fl.certs || []).filter((x) => x.business);
  if (!certs.length) return "";
  return `<div class="callout ${b.kind ? "ok" : "warn"}" style="margin-top:10px">📑 <b>Form 16A:</b> ${certs.map((x) => `${esc(x.name || x.tan || "client")} paid you ${inr(x.amount)} (TDS ${inr(x.tds)}, ${esc(x.section_label || x.section)})`).join("; ")}.
    ${b.kind ? (Number(b.receipts) ? (Number(b.receipts) + 1 < fl.receipts ? " Your receipts above are lower than this: correct them." : "") : ` Receipts of ${inr(fl.receipts)} are taken from these certificates.`)
      : ` Until you choose how to declare it above, the full ${inr(fl.receipts)} is taxed as business income with no expenses (needs ITR-3). Most freelancers in a profession (software / technical consulting, design, medical, legal…) choose <b>44ADA</b>: only 50% is taxed and ITR-4 can be used if nothing else needs a bigger form.`}</div>`;
}
function tdsCard(p, c) {
  const auto = ((c && c.freelance && c.freelance.certs) || []);
  return `<div class="card"><div class="card-head"><h3>🧾 TDS details (for the ITR)</h3><span class="sub">Form 16A certificates you upload are added automatically. Add other deductors here from Form 26AS; when you add entries, their total replaces "TDS deducted by banks etc."</span></div>
    ${auto.length ? `<div class="table-wrap"><table class="cells"><thead><tr><th>From Form 16A</th><th>TAN</th><th>Section</th><th class="n">Amount paid</th><th class="n">TDS</th><th></th></tr></thead><tbody>
      ${auto.map((x) => `<tr><td>${esc(x.name || "—")}</td><td>${esc(x.tan || "—")}</td><td>${esc(x.section_label || x.section)}</td><td class="n">${inr(x.amount)}</td><td class="n">${inr(x.tds)}</td>
        <td class="small muted">${x.already_typed ? "already in your entries below: not added twice" : "added"}</td></tr>`).join("")}</tbody></table></div>` : ""}
    ${rowTable("tds_entries", p.tds_entries)}</div>`;
}

// Chapter VI-A deductions (all old regime only, except employer NPS which comes from the payslip)
const DEDUCTIONS = [
  ["Investments & insurance", [
    { k: "deductions.80C", label: "80C besides PF", help: "PPF, ELSS, LIC, tuition fees, home-loan principal, 5-yr FD, SSY. Max ₹1.5L incl. PF" },
    { k: "deductions.80CCD1B", label: "Your own NPS: 80CCD(1B)", help: "Extra ₹50,000 over 80C" },
    { k: "deductions.80D_self", label: "Health insurance: self & family (80D)", help: "Max ₹25,000 (₹50,000 if senior); incl. ₹5,000 health check-up" },
    { k: "deductions.80D_parents", label: "Health insurance: parents (80D)", help: "Max ₹25,000 (₹50,000 if parents are senior)" },
    { k: "deductions.parents_senior", label: "Parents are senior citizens", type: "check" },
  ]],
  ["Loans", [
    { k: "house.self_interest", label: "Home-loan interest, own house: 24(b)", help: "Max ₹2L" },
    { k: "deductions.80E", label: "Education-loan interest (80E)", help: "Interest only, from the bank's certificate. No limit, for 8 years" },
    { k: "deductions.80EEA", label: "Extra home-loan interest (80EEA)", help: "Loan sanctioned Apr 2019 – Mar 2022, house value ≤ ₹45L, first house; over the ₹2L of 24(b). Max ₹1.5L" },
    { k: "deductions.80EEB", label: "Electric-vehicle loan interest (80EEB)", help: "Loan sanctioned Apr 2019 – Mar 2023. Max ₹1.5L" },
  ]],
  ["Rent & donations", [
    { k: "deductions.claim_80gg", label: "Claim 80GG on the rent above", type: "check", help: "Only if you get no HRA and you / spouse / child own no house where you live. Max ₹60,000; needs Form 10BA" },
    { k: "deductions.80G_100", label: "Donations, 100% deductible (80G)", help: "PM CARES, PM National Relief Fund, National Defence Fund… Bank / UPI only above ₹2,000" },
    { k: "deductions.80G_50", label: "Donations, 50% deductible (80G)", help: "Most charities / NGOs with an 80G certificate. Limited to 10% of your income" },
    { k: "deductions.80GGC", label: "Donations to political parties (80GGC)", help: "Bank / UPI only, no cash" },
  ]],
  ["Disability & medical", [
    { k: "deductions.80DD", label: "Disabled dependant (80DD)", type: "select", options: [["", "None"], ["normal", "Disability 40%+: ₹75,000"], ["severe", "Severe 80%+: ₹1,25,000"]], help: "Flat amount, whatever you spend" },
    { k: "deductions.80U", label: "Your own disability (80U)", type: "select", options: [["", "None"], ["normal", "Disability 40%+: ₹75,000"], ["severe", "Severe 80%+: ₹1,25,000"]] },
    { k: "deductions.80DDB", label: "Treatment of specified diseases (80DDB)", help: "Cancer, neurological diseases, chronic renal failure… Max ₹40,000 (₹1L if the patient is senior)" },
    { k: "deductions.ddb_senior", label: "80DDB patient is a senior citizen", type: "check" },
    { k: "deductions.other", label: "Any other deduction", help: "e.g. 80CCH (Agniveer), 80GGA" },
  ]],
];
function renderIncome() {
  const el = $("#tab-income"), c = S.calc, sal = c.salary, R = c.results, p = S.profile;
  const cities = (S.meta.hra_cities[S.fy] || []).map((x) => [x, x]).concat([["Other", "Other city"]]);
  const maxBar = sal && sal.months.length ? Math.max(...sal.months.map((m) => (m.gross || 0) + (m.rsu || 0)), 1) : 1;
  const a = sal?.annual || {};
  const heads = [
    ["Salary (after standard deduction)", (r) => r.salary_income], ["   of which RSU / ESPP perquisite", (r) => r.rsu_perquisite],
    ["House property", (r) => r.hp_income], ["Interest, dividends & other", (r) => r.other_sources],
    ...(R.new.business_income || R.old.business_income ? [["Business / freelance income (incl. intraday / F&O)", (r) => r.business_income]] : []),
    ["Capital gains (shares, MFs)", (r) => r.cg.stcg_slab + r.cg.stcg_111a + r.cg.ltcg_112 + r.cg.ltcg_112a],
    ["Deductions (80C, NPS, 80D…)", (r) => -r.deductions], ["Taxable income", (r) => r.total_income],
  ];
  const dedRows = {};
  ["new", "old"].forEach((k) => R[k].lines.forEach((l) => {
    if (["Salary", "House property", "Deductions"].includes(l.section) && l.kind === "item" && l.amount < 0) {
      const key = l.label.replace(/^Less: /, ""); (dedRows[key] = dedRows[key] || { new: 0, old: 0 })[k] += -l.amount; }
  }));
  const fromPayslips = sal && (sal.source === "payslips" || sal.source === "mixed");
  const emps = c.employers || [];
  el.innerHTML = `
    <div class="card row" style="position:sticky;top:64px;z-index:5">
      <b>New regime ${inr(R.new.net_tax)}</b><span class="muted">·</span><b>Old regime ${inr(R.old.net_tax)}</b>
      <span class="chip good">${c.regime_better} saves ${inr(c.saving_with_better)}</span><span class="spacer"></span><span class="saved-flash" id="savedFlash">✓ Saved &amp; recalculated</span>
    </div>

    <div class="card">
      <div class="card-head"><h3>💼 Salary</h3>
        ${sal ? `<span class="chip ${sal.source === "form16" ? "good" : "brand"}">${sal.source === "form16" ? `From ${emps.length > 1 ? `${emps.length} Form 16s` : "Form 16"} (final)` : `${sal.source === "mixed" ? `Form 16 (${sal.months.filter((m) => m.kind === "form16").length} months) + ` : ""}${sal.months.filter((m) => m.kind === "payslip").length} payslip(s)${sal.ytd_block ? ` + ${sal.ytd_block.count} months from YTD` : ""}${sal.months.some((m) => m.projected) ? ` + ${sal.months.filter((m) => m.projected).length} projected` : ""}`}</span>` : '<span class="chip warn">No payslips yet</span>'}
        <span class="spacer"></span><button class="ghost" data-up="salary">⬆ Add payslips / Form 16</button></div>
      ${fromPayslips ? `
        <div class="bars">${sal.months.map((m) => { const g = m.gross || 0, rs = m.rsu || 0, h1 = (g / maxBar) * 150, h2 = (rs / maxBar) * 150;
          return `<div class="bar ${m.projected ? "projected" : ""} ${m.missing ? "missing" : ""} ${m.kind === "ytd" || m.kind === "form16" ? "ytdbar" : ""}" title="${esc(m.label)}${m.projected ? " (projected)" : m.kind === "ytd" ? " (average of YTD months)" : m.kind === "form16" ? ` (Form 16 ${esc(m.employer || "")}, monthly average)` : ""}&#10;Salary ${inr(g)}${rs ? `&#10;RSU perquisite ${inr(rs)}` : ""}${m.bonus ? `&#10;incl. bonus ${inr(m.bonus)}` : ""}&#10;TDS ${inr(m.tds)}">
            <span class="val">${g + rs ? lakh(g + rs) : ""}</span>
            <div class="stack"><div class="seg" style="height:${h1}px;background:#3b5bfd"></div><div class="seg" style="height:${h2}px;background:#7c5cff"></div></div>
            <span class="lbl">${m.label.slice(0, 3)}</span></div>`; }).join("")}</div>
        <div class="legend"><span><i style="background:#3b5bfd"></i>Salary</span><span><i style="background:#7c5cff"></i>RSU perquisite</span><span><i style="background:#c5cdf7"></i>Projected (striped)</span>${sal.ytd_block ? '<span><i style="background:#b9a6ff"></i>From YTD (monthly average)</span>' : ""}<span>Hover a bar for details</span></div>` : ""}
      ${sal ? `<div class="facts" style="margin-top:14px">
        ${sal.source === "form16" ? `${fact("Gross salary (Form 16, 1(d))", a.gross_incl_rsu, emps.length > 1 ? `total of ${emps.length} Form 16s` : "salary + perquisites")}
          ${fact("of which perquisites 17(2)", a.perquisites, "RSU / ESPP etc., included above")}
          ${a.exemptions_10 ? fact("Exempt allowances u/s 10", a.exemptions_10, "HRA etc. (old regime only)") : ""}`
        : `${fact("Salary for the year", a.gross, "excl. RSU, incl. projection")}
          ${fact("RSU perquisite", a.rsu_perquisite, a.rsu_source)}`}
        ${a.bonus ? fact("Bonus / arrears so far", a.bonus, "included above") : ""}
        ${a.basic ? fact("Basic salary", a.basic, "for HRA & NPS limits") : ""}
        ${a.hra ? fact("HRA received", a.hra, "exempt only in old regime") : ""}
        ${a.employer_nps ? fact("Employer NPS", a.employer_nps, "deductible in both regimes") : ""}
        ${a.pf ? fact("Your PF / VPF", a.pf, "counts in 80C (old)") : ""}
        ${fact("TDS by employer so far", a.tds_so_far, "")}
        ${a.tds_remaining ? fact("Expected TDS rest of year", a.tds_remaining, `~${inr(a.tds_monthly_projection)}/month`) : ""}
      </div>
      ${emps.length ? form16Card(c, { inline: true }) : ""}
      ${sal.assumptions.length ? `<ul class="notelist" style="margin-top:10px">${sal.assumptions.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
      ${fromPayslips ? salaryDetail(c) : ""}`
      : `${dropzone(true, "salary")}<div class="form-grid">${manualField("salary.gross", "Or type your annual salary (excl. RSU)")}${manualField("taxes.tds_salary_till_date", "Employer TDS for the year")}</div>`}
    </div>

    <div class="grid g2">
      <div class="card"><div class="card-head"><h3>📊 Income summary</h3></div>
        <table><thead><tr><th></th><th class="n">New</th><th class="n">Old</th></tr></thead><tbody>
        ${heads.map(([l, f], i) => `<tr class="${i === heads.length - 1 ? "subtotal" : ""}"><td ${l.startsWith("   ") ? 'class="muted small" style="padding-left:22px"' : ""}>${esc(l.trim())}</td><td class="n">${inr(f(R.new))}</td><td class="n">${inr(f(R.old))}</td></tr>`).join("")}
        <tr class="total"><td>Tax payable</td><td class="n">${inr(R.new.net_tax)}</td><td class="n">${inr(R.old.net_tax)}</td></tr></tbody></table></div>
      <div class="card"><div class="card-head"><h3>🧮 Standard deduction &amp; deductions</h3></div>
        <table><thead><tr><th></th><th class="n">New</th><th class="n">Old</th></tr></thead><tbody>
        ${Object.entries(dedRows).map(([l, v]) => `<tr><td>${esc(l)}</td><td class="n">${v.new ? inr(v.new) : '<span class="muted small">not allowed</span>'}</td><td class="n">${v.old ? inr(v.old) : '<span class="muted">—</span>'}</td></tr>`).join("")}
        </tbody></table><p class="muted small">The new regime allows only the standard deduction (₹75,000) and employer NPS. Rent (HRA), 80C, 80D and home-loan interest only help in the old regime.</p></div>
    </div>

    <div class="card">
      <div class="card-head"><h3>➕ Anything not in your documents?</h3><span class="sub">Optional. Changes save and recalculate instantly.</span></div>
      <div class="form-grid">${OPTIONAL.map((f) => optField(f, p, cities)).join("")}</div>
    </div>
    <div class="card">
      <div class="card-head"><h3>🧾 Deductions</h3><span class="sub">Old regime only (the new regime allows just the standard deduction and employer NPS). Leave blank what doesn't apply.</span></div>
      ${DEDUCTIONS.map(([g, fs]) => `<div class="slip-t" style="margin-top:10px">${esc(g)}</div><div class="form-grid">${fs.map((f) => optField(f, p, cities)).join("")}</div>`).join("")}
      <details class="fold" data-fold="donations" ${S.open.fold_donations || (p.donations || []).length ? "open" : ""}><summary><span class="ft">Donation details (for Schedule 80G)</span>
        <span class="small muted">the ITR needs each donee's name, PAN and address. Entries here replace the two 80G totals above. Cash above ₹2,000 isn't deductible.</span></summary>
        ${rowTable("donations", p.donations)}</details>
      ${(R.old.notes || []).filter((n) => n.includes("80GG")).map((n) => `<div class="callout warn" style="margin-top:8px">${esc(n)}</div>`).join("")}
    </div>
    ${businessCard(p, c)}
    ${tdsCard(p, c)}
    ${tradesCard(c)}
    ${inrDividendsCard(c)}`;
  wireUp(el);
  $$("details[data-fold]", el).forEach((d) => (d.ontoggle = () => (S.open["fold_" + d.dataset.fold] = d.open)));
  wireDropzones(el);
  $$("[data-k]", el).forEach((i) => (i.onchange = saveOptional));
  const tb = $("#dated tbody");
  const addRow = (d = {}) => { const tr = document.createElement("tr");
    tr.innerHTML = `<td><select data-f="type">${Object.entries(S.meta.dated_types).map(([k, l]) => `<option value="${k}" ${d.type === k ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></td>
      <td><input data-f="label" value="${esc(d.label || "")}"></td><td><input type="date" data-f="date" value="${esc(d.date || "")}"></td>
      <td><input type="number" data-f="amount" value="${d.amount ?? ""}" style="width:130px"></td><td><button class="danger-ghost">✕</button></td>`;
    $("button", tr).onclick = () => { tr.remove(); saveOptional(); }; $$("input,select", tr).forEach((x) => (x.onchange = saveOptional)); tb.appendChild(tr); };
  (p.dated || []).filter((d) => d.source !== "ais").forEach(addRow);
  $("#addDated").onclick = () => addRow({ date: S.meta.today, type: "ltcg_112a" });
  wireRowTables(el);
  if ($("#dvAdd")) $("#dvAdd").onclick = async () => {
    const amt = +$("#dvAmt").value, name = $("#dvName").value.trim();
    if (!amt || !name || !$("#dvDate").value) return toast("Enter the date, company and amount", true);
    await api("/api/records/inr_income", { method: "POST", body: { kind: "dividend", broker: "manual", name, date: $("#dvDate").value, amount: amt, tds: +$("#dvTds").value || 0 } });
    const y = window.scrollY; await refresh(); window.scrollTo(0, y); toast("Dividend added");
  };
  $$("[data-tt]", el).forEach((sel) => (sel.onchange = async () => {
    await api(`/api/records/trades/${sel.dataset.tt}`, { method: "PUT", body: { type_override: sel.value || null } });
    const y = window.scrollY; await refresh(); window.scrollTo(0, y); toast("Tax type updated");
  }));
  $$("[data-dvd]", el).forEach((btn) => (btn.onclick = async () => {
    if (!confirm("Remove this dividend from the calculation?")) return;
    await api(`/api/records/inr_income/${btn.dataset.dvd}`, { method: "DELETE" });
    const y = window.scrollY; await refresh(); window.scrollTo(0, y);
  }));
  $$("[data-td]", el).forEach((btn) => (btn.onclick = async () => {
    if (!confirm("Remove this trade from the calculation?")) return;
    await api(`/api/records/trades/${btn.dataset.td}`, { method: "DELETE" });
    const y = window.scrollY; await refresh(); window.scrollTo(0, y);
  }));
}

// ---- Form 16 company-wise breakdown (Dashboard + Incomes), with corrections
const F16_ROWS = [   // [label, field, add up?, note, row class]
  ["Salary u/s 17(1)", "salary_17_1", true, "item 1(a)"],
  ["Perquisites u/s 17(2)", "perquisites", true, "item 1(b): RSU / ESPP etc."],
  ["Profits in lieu of salary 17(3)", "profits_17_3", true, "item 1(c)"],
  ["Gross salary", "gross_incl_perq", true, "item 1(d)", "subtotal"],
  ["Salary from your other employer", "other_employer_salary", false, "item 1(e): counted from that employer's own Form 16, not added again"],
  ["Exempt allowances u/s 10", "exemptions_10", true, "item 2(h): HRA, LTA… (old regime)"],
  ["Standard deduction", "std_deduction", false, "item 4(a): allowed once in total"],
  ["Professional tax", "pt", true, "item 4(c)"],
  ["Income under 'Salaries'", "income_salaries", false, "item 6, as the employer computed it"],
  ["Chapter VI-A deductions", "ded_via", false, "item 11"],
  ["Taxable income (employer's view)", "taxable_income", false, "item 12"],
  ["Tax payable (employer's view)", "net_tax_payable", false, "item 19"],
  ["TDS deducted", "tds", true, "Part A total: what you get credit for", "total"],
];
function form16Card(c, opts = {}) {
  const emps = c.employers || [];
  if (!emps.length) return "";
  const many = emps.length > 1, v = (x) => (x === null || x === undefined ? '<span class="muted">—</span>' : inr(x));
  const head = emps.map((e, i) => `<th class="n" style="min-width:150px">${esc(e.employer || e.tan || `Employer ${i + 1}`)}
      <div class="small muted" style="font-weight:400">${esc(e.tan || "")}${e.period_from ? ` · ${fmtDate(e.period_from)} – ${fmtDate(e.period_to)}` : ""}</div>
      <div class="small" style="font-weight:400">${e.part === "1(e)" ? '<span class="chip warn">from item 1(e)</span>'
        : `<span class="chip ${e.part === "AB" ? "good" : "warn"}">Part ${esc((e.part || "?").split("").join(" + "))}</span>`}
      ${e.fixed && e.fixed.length ? '<span class="chip brand" title="You corrected some figures">corrected</span>' : ""}
      ${e.part !== "1(e)" ? `<button class="sm ghost" data-f16fix="${i}">✎ Correct</button>` : ""}</div></th>`).join("");
  const rows = F16_ROWS.map(([label, f, add, note, cls]) => {
    const vals = emps.map((e) => e[f]);
    if (vals.every((x) => x === null || x === undefined || x === 0) && !["gross_incl_perq", "tds", "salary_17_1"].includes(f)) return "";
    const tot = add ? vals.reduce((t, x) => t + (x || 0), 0) : null;
    return `<tr class="${cls || ""}"><td>${esc(label)}<div class="small muted">${esc(note)}</div></td>${vals.map((x) => `<td class="n">${v(x)}</td>`).join("")}
      ${many ? `<td class="n"><b>${add ? inr(tot) : '<span class="muted small">recomputed</span>'}</b></td>` : ""}</tr>`;
  }).join("");
  const a = (c.salary && c.salary.annual) || {};
  const body = `<div class="table-wrap"><table class="cells"><thead><tr><th>Form 16 item</th>${head}${many ? '<th class="n">Total</th>' : ""}</tr></thead><tbody>${rows}</tbody></table></div>
    <p class="small muted">Used in your tax: gross salary <b>${inr(a.gross_incl_rsu)}</b> (of which perquisites ${inr(a.perquisites)}), TDS <b>${inr(a.tds_so_far)}</b>.
      A repeated upload counts once; Part A + Part B of one employer are combined; different employers (or one employer for different
      periods) are added up. Standard deduction, taxable income and tax are worked out again for your whole income, so those rows aren't added.</p>`;
  const title = `<h3>🏢 Salary by company (Form 16)</h3><span class="sub">${many ? `${emps.length} employers, added up` : "one employer"} · as read from each Form 16 · ✎ fixes a wrong reading</span>`;
  if (opts.inline) return `<div style="margin-top:16px"><div class="card-head">${title}</div>${body}</div>`;
  return `<div class="card"><div class="card-head">${title}<span class="spacer"></span>${opts.upload ? '<button class="ghost" data-up="salary">⬆ Add Form 16</button>' : ""}</div>${body}</div>`;
}
function wireForm16Fix(root) {
  $$("[data-f16fix]", root).forEach((b) => (b.onclick = () => {
    const e = (S.calc.employers || [])[+b.dataset.f16fix]; if (!e) return;
    const num = (x) => (x === null || x === undefined ? "" : String(Math.round(x * 100) / 100));
    const F = [["employer", "Employer name", e.employer || "", true], ["tan", "TAN", e.tan || "", true],
      ["gross_total", "Gross salary, item 1(d)", num(e.gross_incl_perq)], ["salary_17_1", "Salary u/s 17(1), item 1(a)", num(e.salary_17_1)],
      ["perq_17_2", "Perquisites u/s 17(2), item 1(b)", num(e.perquisites)], ["profits_17_3", "Profits in lieu, item 1(c)", num(e.profits_17_3)],
      ["other_employer_salary", "Salary from other employer, item 1(e)", num(e.other_employer_salary)],
      ["exemptions_10", "Exempt allowances, item 2(h)", num(e.exemptions_10)], ["pt", "Professional tax, item 4(c)", num(e.pt)],
      ["employer_nps", "Employer NPS 80CCD(2)", num(e.employer_nps)], ["tds_total", "TDS deducted (Part A total)", num(e.tds)]];
    modal(`Correct the Form 16 of ${e.employer || e.tan || "this employer"}`, `
      <p class="small muted">Type the figure exactly as printed on the Form 16; leave the rest as they are. Gross salary 1(d) is the total used;
        if you change only 1(a) / 1(b) / 1(c), the total becomes their sum. Saved only on this Mac.</p>
      <div class="form-grid">${F.map(([k, l, val, text]) => `<label class="field"><span class="lbl">${esc(l)}</span>
        <input data-k="${k}" ${text ? 'type="text"' : 'inputmode="decimal"'} value="${esc(val)}" data-orig="${esc(val)}"></label>`).join("")}</div>
      <div class="row" style="margin-top:12px"><button class="primary" id="f16save">Save</button>${e.fixed && e.fixed.length ? '<button class="ghost" id="f16reset">Undo my corrections</button>' : ""}</div>`, (m) => {
      const send = async (values) => {
        try { await api("/api/form16/fix", { method: "PUT", body: { key: e.key, values } }); closeModal(); toast("Saved & recalculated"); await refresh(); }
        catch (err) { toast(err.message, true); }
      };
      $("#f16save", m).onclick = () => {
        const values = {};
        $$("input[data-k]", m).forEach((i) => { if (i.value.trim() !== i.dataset.orig || (e.fixed || []).includes(i.dataset.k)) values[i.dataset.k] = i.value.trim(); });
        if (!Object.keys(values).length) { closeModal(); return; }
        send(values);
      };
      if ($("#f16reset", m)) $("#f16reset", m).onclick = () => send({});
    });
  }));
}

// ---- salary: month-by-month with income tax, and the payslip lines
function salaryDetail(c) {
  const sal = c.salary, mt = c.monthly_tax, a = sal.annual, yb = sal.ytd_block;
  const byM = Object.fromEntries((mt?.rows || []).map((r) => [r.month, r]));
  const rows = []; let ytdDone = false;
  sal.months.forEach((m) => {
    if (m.missing) return;
    if (m.kind === "form16") {
      rows.push({ label: m.label, cls: "ytdrow", src: `<span class="chip good" title="Form 16 total spread evenly over its months">Form 16${m.employer ? ` · ${esc(m.employer)}` : ""}</span>`,
        regular: m.regular, bonus: 0, rsu: m.rsu, taxable: (m.gross || 0) + (m.rsu || 0), tax: (byM[m.month] || {}).tax, tds: m.tds, pf: m.pf, pt: m.pt,
        other: 0, net: null, netNote: "" });
      return;
    }
    if (m.kind === "ytd") {
      if (ytdDone) return; ytdDone = true;
      const rs = yb.months.map((k) => byM[k]).filter(Boolean);
      rows.push({ label: yb.label, src: `<span class="chip violet" title="${yb.count} months: YTD column of your ${esc(yb.from)} payslip minus the months you uploaded">from YTD · ${yb.count} months</span>`,
        cls: "ytdrow", regular: yb.regular, bonus: yb.bonus, rsu: yb.rsu, taxable: yb.gross + yb.rsu, tax: rs.reduce((t, r) => t + r.tax, 0),
        tds: yb.tds, pf: yb.pf, pt: yb.pt, other: yb.other_ded, net: yb.net, netNote: "YTD gross − YTD deductions − later months" });
      return;
    }
    const r = byM[m.month] || {};
    rows.push({ label: m.label, cls: m.projected ? "proj" : "",
      src: m.kind === "payslip" ? `<span class="chip ${m.confidence === "high" ? "good" : m.confidence === "medium" ? "warn" : "bad"}">payslip${m.confidence === "high" ? " ✓" : ""}</span>` : '<span class="chip">projected</span>',
      regular: m.regular, bonus: m.bonus, rsu: m.rsu, taxable: (m.gross || 0) + (m.rsu || 0), tax: r.tax, tds: m.tds, pf: m.pf, pt: m.pt,
      other: m.other_ded, net: m.net, netNote: m.kind === "payslip" ? (m.net_source === "payslip" ? "as printed on payslip" : "gross − deductions") : "regular − TDS − PF − PT" });
  });
  const T = (f) => rows.reduce((t, r) => t + (r[f] || 0), 0);
  const regimeName = (k) => (k === "new" ? "New" : "Old");
  const empReg = a.employer_regime;
  return `
    ${empReg ? `<div class="callout ${empReg !== c.regime_chosen ? "warn" : "ok"}">${empReg !== c.regime_chosen
      ? `⚠️ <b>Your employer is deducting TDS under the ${regimeName(empReg)} regime</b> (printed on your payslip), but the <b>${regimeName(c.regime_chosen)} regime</b> gives you lower tax:
         ${regimeName(c.regime_chosen)} ${inr(c.results[c.regime_chosen].net_tax)} vs ${regimeName(empReg)} ${inr(c.results[empReg].net_tax)}. You can still choose ${regimeName(c.regime_chosen)} when you file the ITR. To make TDS match, tell HR/payroll to switch to the ${regimeName(c.regime_chosen)} regime.`
      : `✓ Your employer deducts TDS under the <b>${regimeName(empReg)} regime</b>, the same regime that gives you lower tax.`}</div>` : ""}
    ${mt ? `<div class="grid g2" style="margin-top:14px">
      <div class="formula"><div class="ft">How each month's income tax is worked out (${regimeName(mt.regime)} regime)</div>
        <table class="cells"><tbody>
          <tr><td>① Tax on your salary for the whole year</td><td class="n"><b>${inr(mt.tax)}</b></td></tr>
          <tr><td>② Salary + RSU perquisite for the year</td><td class="n">${inr(mt.pay)}</td></tr>
          <tr class="hl"><td>③ Effective tax rate on salary = ① ÷ ②</td><td class="n"><b>${(mt.rate * 100).toFixed(2)}%</b></td></tr>
          <tr><td>④ Income tax for a month = that month's taxable pay × ③</td><td class="n">see table</td></tr>
          <tr><td>⑤ TDS vs tax = TDS your employer cut − ④ (red = cut too little)</td><td class="n">see table</td></tr>
        </tbody></table>
        <p class="small muted" style="margin:8px 0 0">Projected TDS: ${esc(a.tds_formula || "")}</p></div>
      <div class="formula"><div class="ft">① Tax on salary for the year, step by step</div>
        <table class="cells"><tbody>${mt.lines.map((l) => `<tr class="${l.kind === "item" ? "" : l.kind}"><td>${esc(l.label)}${l.note ? `<div class="small muted">${esc(l.note)}</div>` : ""}</td><td class="n">${inr(l.amount)}</td></tr>`).join("")}</tbody></table></div>
    </div>` : ""}
    <details class="fold" data-fold="months" ${S.open.fold_months ? "open" : ""}><summary><span class="ft">📅 Month by month</span>
      <span class="small muted">${rows.length} rows · income tax ${inr(T("tax"))} vs TDS ${inr(T("tds"))} · net pay ${inr(T("net"))}</span></summary>
    <div class="legend-line"><b>Taxable pay</b> = regular + bonus + RSU · <b class="hlc-text">Income tax</b> = taxable pay × ${mt ? (mt.rate * 100).toFixed(2) : "?"}% ·
      <b>TDS − tax</b> = what your employer cut minus the tax on that month (red = too little) · <b>Net pay</b> = what reached your bank</div>
    <div class="table-wrap"><table class="cells month-table">
      <thead><tr><th>Month</th><th class="n">Regular</th><th class="n">Bonus</th><th class="n">RSU</th>
        <th class="n">Taxable pay</th><th class="n hlc">Income tax</th>
        <th class="n">TDS cut</th><th class="n">TDS − tax</th><th class="n">PF</th><th class="n">PT</th><th class="n">Other ded.</th><th class="n">Net pay</th></tr></thead>
      <tbody>${rows.map((r) => `<tr class="${r.cls}"><td><b>${esc(r.label)}</b><div>${r.src}</div></td><td class="n">${inr(r.regular)}</td>
        <td class="n">${r.bonus ? inr(r.bonus) : "—"}</td><td class="n">${r.rsu ? inr(r.rsu) : "—"}</td><td class="n"><b>${inr(r.taxable)}</b></td>
        <td class="n hlc"><b>${r.tax != null ? inr(r.tax) : "—"}</b></td><td class="n">${inr(r.tds)}</td>
        <td class="n">${r.tax != null ? `<span class="${r.tds - r.tax < -1 ? "neg" : "pos"}">${inr(r.tds - r.tax)}</span>` : "—"}</td>
        <td class="n">${inr(r.pf)}</td><td class="n">${inr(r.pt)}</td><td class="n">${r.other ? inr(r.other) : "—"}</td>
        <td class="n"><b>${r.net != null ? inr(r.net) : "—"}</b><div class="small muted" title="${esc(r.netNote || "")}">${r.cls === "proj" ? "calculated" : r.cls === "ytdrow" ? "from YTD" : "payslip"}</div></td></tr>`).join("")}</tbody>
      <tfoot><tr class="total"><td>Full year</td><td class="n">${inr(T("regular"))}</td><td class="n">${inr(T("bonus"))}</td><td class="n">${inr(T("rsu"))}</td>
        <td class="n">${inr(T("taxable"))}</td><td class="n hlc">${inr(T("tax"))}</td><td class="n">${inr(T("tds"))}</td>
        <td class="n"><span class="${T("tds") - T("tax") < -1 ? "neg" : "pos"}">${inr(T("tds") - T("tax"))}</span></td>
        <td class="n">${inr(T("pf"))}</td><td class="n">${inr(T("pt"))}</td><td class="n">${inr(T("other"))}</td><td class="n">${inr(T("net"))}</td></tr></tfoot>
    </table></div>
    <p class="small muted">Red in "TDS − tax" means your employer cut less TDS than the tax on that month's pay. The gap is what advance tax has to cover (along with your other income).
      Income tax here covers salary only; capital gains, dividends and interest are added on the Dashboard.</p></details>
    ${payslipLines(c)}`;
}
function payslipLines(c) {
  const ps = (c.payslips || []).filter((p) => p.components && p.components.length).sort((x, y) => (x.month < y.month ? 1 : -1));
  if (!ps.length) return "";
  const block = (p) => {
    const earn = p.components.filter((x) => x.kind === "earn" || x.kind === "both"), ded = p.components.filter((x) => x.kind === "ded");
    const hasY = p.components.some((x) => x.ytd != null);
    const desc = (x) => x.field === "other_ded" && /rsu|stock/i.test(x.label) && x.amount < 0 ? "credit back: tax on RSU already paid by shares sold at vest (not income)"
      : x.field === "other_ded" && /espp/i.test(x.label) ? "ESPP contribution: buys company shares (not tax)" : FIELD_NAME[x.field] || x.field;
    const tr = (x) => `<tr><td>${esc(x.label)}<div class="small muted">${esc(desc(x))}</div></td><td class="n">${inr(x.amount)}</td>${hasY ? `<td class="n muted">${x.ytd != null ? inr(x.ytd) : ""}</td>` : ""}</tr>`;
    const head = `<thead><tr><th></th><th class="n">This month</th>${hasY ? '<th class="n">YTD</th>' : ""}</tr></thead>`;
    const ok = p.gross && p.total_deductions && p.net && Math.abs(p.gross - p.total_deductions - p.net) < 2;
    return `<div class="slip"><div class="slip-h"><b>${esc(monthName(p.month))} payslip</b>
        ${p.employer_regime ? `<span class="chip">${p.employer_regime === "new" ? "New" : "Old"} regime (employer)</span>` : ""}
        <span class="chip ${p.confidence === "high" ? "good" : "warn"}">${p.confidence === "high" ? "✓ totals reconcile" : "check numbers"}</span></div>
      <div class="grid g2">
        <div><div class="slip-t">Earnings</div><table class="cells">${head}<tbody>${earn.map(tr).join("")}</tbody>
          <tfoot><tr class="total"><td>Total earnings</td><td class="n">${inr(p.gross)}</td>${hasY ? `<td class="n">${p.ytd ? inr(p.ytd.gross) : ""}</td>` : ""}</tr></tfoot></table></div>
        <div><div class="slip-t">Deductions</div><table class="cells">${head}<tbody>${ded.map(tr).join("")}</tbody>
          <tfoot><tr class="total"><td>Total deductions</td><td class="n">${inr(p.total_deductions)}</td>${hasY ? `<td class="n">${p.ytd ? inr(p.ytd.deductions) : ""}</td>` : ""}</tr></tfoot></table></div>
      </div>
      <div class="callout ${ok ? "ok" : "warn"}" style="margin-top:8px">Net pay ${inr(p.net)} ${ok ? `= total earnings ${inr(p.gross)} − total deductions ${inr(p.total_deductions)} ✓` : "(could not fully reconcile)"}</div></div>`;
  };
  return `<details class="fold" data-fold="slips" ${S.open.fold_slips ? "open" : ""}><summary><span class="ft">🧾 What was read from each payslip</span>
    <span class="small muted">${ps.length} payslip(s): every earning and deduction line, with YTD</span></summary>${ps.map(block).join("")}</details>`;
}
const FIELD_NAME = { basic: "basic salary", hra: "HRA", lta: "LTA", allowance: "allowance (taxable)", bonus: "bonus / one-time pay",
  arrears: "arrears", perq_other: "perquisite", rsu: "RSU / ESPP perquisite (taxable, not paid in cash)", tds: "income tax (TDS)",
  pt: "professional tax", pf: "provident fund (80C)", vpf: "voluntary PF (80C)", nps_employee: "own NPS", employer_nps: "employer NPS (80CCD(2))",
  perq_recovery: "perquisite recovery", other_ded: "other deduction (not tax)", employer_pf: "employer PF" };

// ---- capital gains from Indian brokers + manual entries
const TT = { stcg_111a: ["STCG 111A", "20%", "brand"], ltcg_112a: ["LTCG 112A", "12.5% above ₹1.25L", "good"], stcg_slab: ["STCG", "slab rate", "warn"],
  ltcg_112: ["LTCG 112", "12.5%", "good"], business_spec: ["Intraday", "business · slab", "violet"], business_nonspec: ["F&O", "business · slab", "violet"] };
function tradesCard(c) {
  const T = (c.trades || []).slice().sort((x, y) => (x.sell_date < y.sell_date ? -1 : 1));
  const brokers = [...new Set(T.map((t) => t.broker).filter(Boolean))];
  const typeTotals = {};
  T.forEach((t) => { const k = t.type; typeTotals[k] = typeTotals[k] || { n: 0, sell: 0, cost: 0, gain: 0 };
    typeTotals[k].n++; typeTotals[k].sell += t.sell_value; typeTotals[k].cost += t.cost; typeTotals[k].gain += t.gain; });
  const row = (t) => { const tt = TT[t.type] || [t.type, "", ""]; const stmt = t.reported_pnl;
    const mism = stmt != null && Math.abs(stmt - (t.sell_value - t.buy_value)) > 1;
    return `<tr class="trade-main"><td><b>${esc(t.name || "—")}</b><div class="small muted">${esc(t.broker || "")}${t.isin ? " · " + esc(t.isin) : ""}</div></td>
      <td>${fmtDate(t.buy_date)}</td><td>${fmtDate(t.sell_date)}</td><td class="n">${t.months_held != null ? t.months_held + " mo" : "—"}</td>
      <td class="n">${(+t.qty).toLocaleString("en-IN", { maximumFractionDigits: 4 })}</td><td class="n">${inr(t.buy_value)}</td><td class="n">${inr(t.sell_value)}</td>
      <td class="n">${inr(t.cost)}${t.cost !== t.buy_value ? '<div><span class="chip violet">grandfathered</span></div>' : ""}</td>
      <td class="n gain ${t.type && t.type.startsWith("ltcg") ? "lt" : "st"}${t.gain < 0 ? " loss" : ""}"><b>${inr(t.gain)}</b></td>
      <td><span class="chip ${tt[2]}">${tt[0]}</span><div class="small muted">${tt[1]}</div></td>
      <td class="n">${stmt != null ? `${inr(stmt)}${mism ? '<div><span class="chip warn" title="Statement P&L differs from sell − buy">differs</span></div>' : ""}` : "—"}</td>
      <td><select data-tt="${t.id}" title="Change the tax type if needed"><option value="">Auto</option>${["stcg_111a", "ltcg_112a", "stcg_slab", "ltcg_112"].map((k) => `<option value="${k}" ${t.type_override === k ? "selected" : ""}>${TT[k][0]}</option>`).join("")}</select>
        <button class="danger-ghost sm" data-td="${t.id}">✕</button></td></tr>
      <tr class="trade-why"><td colspan="12">↳ <b>${esc(SEG_NAME[t.segment] || t.segment)}</b> · ${esc(t.rule || "")} · Gain = sell ${inr(t.sell_value)} − cost ${inr(t.cost)}${t.expenses ? ` − expenses ${inr(t.expenses)}` : ""} = <b>${inr(t.gain)}</b>${t.cost_note ? `<br>↳ ${esc(t.cost_note)}` : ""}</td></tr>`; };
  return `<div class="card">
    <div class="card-head"><h3>📈 Other capital gains: Indian shares &amp; mutual funds</h3><span class="sub">${brokers.length ? "from " + brokers.map(esc).join(", ") : "upload P&amp;L statements from Zerodha, Upstox, Groww"}</span>
      <span class="spacer"></span><button class="ghost" data-up="indian">⬆ Upload P&amp;L / dividends</button></div>
    ${T.length ? `
    <div class="facts">${Object.entries(typeTotals).map(([k, v]) => `<div class="fact"><div class="k"><span class="chip ${(TT[k] || [])[2]}">${(TT[k] || [k])[0]}</span> ${v.n} trade(s)</div>
      <div class="v" style="color:${v.gain < 0 ? "var(--bad)" : "inherit"}">${inr(v.gain)}</div><div class="s">sell ${inr(v.sell)} − cost ${inr(v.cost)} · ${(TT[k] || ["", ""])[1]}</div></div>`).join("")}</div>
    <div class="table-wrap" style="margin-top:12px"><table class="cells trades">
      <thead><tr><th>Security</th><th>Bought</th><th>Sold</th><th class="n">Held</th><th class="n">Qty</th><th class="n">Buy value</th><th class="n">Sell value</th>
        <th class="n">Cost used</th><th class="n">Gain</th><th>Tax type</th><th class="n">Statement<br>P&amp;L</th><th>Change</th></tr></thead>
      <tbody>${T.map(row).join("")}</tbody></table></div>
    <p class="small muted">Rules: listed shares &amp; equity funds are long-term after 12 months (LTCG 12.5% on gains above ₹1.25L a year, STCG 20%).
      Debt funds bought from 1-Apr-2023 are always taxed at slab. Other listed securities: long-term after 12 months, unlisted/other funds after 24 months (12.5%).
      Shares bought before 1-Feb-2018 use the 31-Jan-2018 value (grandfathering). Losses are set off automatically in the Dashboard calculation.</p>`
    : `${dropzone(true, "indian")}`}
    <h4 class="subhead">Add a gain yourself (property, unlisted shares, anything not in a statement)</h4>
    <p class="muted small">RSU / foreign-share gains come from RSU / Stocks. Enter a loss as a negative number.</p>
    <table id="dated" class="cells"><thead><tr><th>Type</th><th>Description</th><th>Date</th><th class="n">Gain ₹</th><th></th></tr></thead><tbody></tbody></table>
    <button class="ghost" id="addDated">+ Add a gain</button>
  </div>`;
}
function inrDividendsCard(c) {
  const D = (c.inr_income || []).slice().sort((x, y) => (x.date < y.date ? -1 : 1));
  const tot = (f) => D.reduce((t, r) => t + (+r[f] || 0), 0);
  return `<div class="card"><div class="card-head"><h3>💰 Dividends from Indian shares &amp; funds</h3><span class="sub">taxed at your slab rate · TDS (10% above ₹5,000 per company a year) is credited</span>
      <span class="spacer"></span><button class="ghost" data-up="inr_dividend">⬆ Upload dividend report</button></div>
    ${D.length ? `<div class="table-wrap"><table class="cells"><thead><tr><th>Date</th><th>Company / fund</th><th>Broker</th><th class="n">Shares</th><th class="n">Per share</th><th class="n">Dividend</th><th class="n">TDS</th><th></th></tr></thead>
      <tbody>${D.map((r) => `<tr><td>${fmtDate(r.date)}</td><td><b>${esc(r.name || "—")}</b>${r.isin ? `<div class="small muted">${esc(r.isin)}</div>` : ""}</td><td>${esc(r.broker || "")}</td>
        <td class="n">${r.qty ? (+r.qty).toLocaleString("en-IN") : "—"}</td><td class="n">${r.dps ? "₹" + (+r.dps).toFixed(2) : "—"}</td><td class="n"><b>${inr(r.amount)}</b></td><td class="n">${r.tds ? inr(r.tds) : "—"}</td>
        <td><button class="danger-ghost sm" data-dvd="${r.id}">✕</button></td></tr>`).join("")}</tbody>
      <tfoot><tr class="total"><td colspan="5">Total (added to "Interest, dividends &amp; other")</td><td class="n">${inr(tot("amount"))}</td><td class="n">${inr(tot("tds"))}</td><td></td></tr></tfoot></table></div>`
    : `<p class="muted small">No dividend reports uploaded. RSU / US dividends are on the RSU / Stocks tab. Your AIS is only used to check these: upload the dividend reports or add them below.</p>`}
    <h4 class="subhead">Add a dividend yourself</h4>
    <div class="form-grid dv-add"><label class="field"><span>Date received</span><input type="date" id="dvDate" value="${esc(S.meta.today)}"></label>
      <label class="field"><span>Company / fund</span><input id="dvName" placeholder="e.g. INFOSYS"></label>
      <label class="field"><span>Dividend ₹ (before TDS)</span><input type="number" id="dvAmt" min="0" step="any"></label>
      <label class="field"><span>TDS ₹ (if any)</span><input type="number" id="dvTds" min="0" step="any"></label></div>
    <button class="primary sm" id="dvAdd" style="margin-top:8px">+ Add dividend</button>
    <p class="muted small">Enter the gross dividend (before TDS). Received only one total? Use the date of the last payment.</p></div>`;
}
const SEG_NAME = { equity: "listed equity share", equity_mf: "equity mutual fund / ETF", debt_mf: "debt mutual fund", other_mf: "other fund (gold / intl / hybrid)",
  other: "bond / other security", intraday: "intraday equity", fno: "futures & options" };
const fact = (k, v, s) => `<div class="fact"><div class="k">${esc(k)}</div><div class="v">${inr(v)}</div><div class="s">${esc(s || "")}</div></div>`;
function optField(f, p, cities) {
  let v = getPath(p, f.k);
  if (f.type === "check") return `<label class="field" style="justify-content:flex-end"><span class="row small"><input type="checkbox" data-k="${f.k}" ${v ? "checked" : ""}> ${esc(f.label)}</span>${f.help ? `<span class="help">${esc(f.help)}</span>` : ""}</label>`;
  if (f.type === "select") { const opts = f.options === "cities" ? cities : f.options;
    return `<label class="field"><span>${f.label}${f.help ? ` <span class="help">· ${f.help}</span>` : ""}</span><select data-k="${f.k}">${opts.map(([o, l]) => `<option value="${o}" ${o === (v || "") ? "selected" : ""}>${l}</option>`).join("")}</select></label>`; }
  if (f.type === "text") return `<label class="field"><span>${f.label}${f.help ? `<br><span class="help">${f.help}</span>` : ""}</span><input data-k="${f.k}" data-text="1" value="${esc(v || "")}"></label>`;
  if (f.monthly) v = v ? Math.round(v / 12) : "";
  return `<label class="field"><span>${f.label}${f.help ? `<br><span class="help">${f.help}</span>` : ""}</span><input type="number" step="any" min="0" data-k="${f.k}" ${f.monthly ? 'data-monthly="1"' : ""} value="${v || ""}" placeholder="0"></label>`;
}
const manualField = (k, label) => `<label class="field"><span>${label}</span><input type="number" data-k="${k}" value="${getPath(S.profile, k) || ""}" placeholder="0"></label>`;
async function saveOptional() {
  const p = structuredClone(S.profile);
  $$("#tab-income [data-k]").forEach((i) => {
    let v = i.type === "checkbox" ? i.checked : i.tagName === "SELECT" || i.dataset.text ? i.value.trim() : (i.value === "" ? 0 : +i.value);
    if (i.dataset.monthly) v = v * 12;
    setPath(p, i.dataset.k, v);
  });
  Object.assign(p, readRowTables($("#tab-income")));
  p.dated = $$("#dated tbody tr").map((tr) => { const g = (f) => $(`[data-f=${f}]`, tr).value;
    return { type: g("type"), label: g("label"), date: g("date"), amount: +g("amount") || 0 }; }).filter((d) => d.amount && d.date);
  await api(`/api/profile/${S.fy}`, { method: "PUT", body: p });
  const y = window.scrollY; await refresh(); window.scrollTo(0, y);
  const f = $("#savedFlash"); if (f) { f.classList.add("on"); setTimeout(() => f.classList.remove("on"), 1800); }
}

// ------------------------------------------------------------------ RSU / stocks
const REC_FIELDS = {
  vests: [["kind", "Type", "select", [["RSU", "RSU vest"], ["ESPP", "ESPP purchase"], ["PURCHASE", "Own purchase"]]], ["symbol", "Symbol", "text"], ["vest_date", "Vest date", "date"],
    ["shares", "Shares vested"], ["fmv_usd", "FMV per share (USD)"], ["purchase_price_usd", "Price paid (ESPP, USD)"], ["shares_withheld", "Shares withheld for tax"], ["perq_inr_override", "Perquisite ₹ (from payslip, optional)"]],
  sales: [["symbol", "Symbol", "text"], ["sale_date", "Sale date", "date"], ["shares", "Shares sold"], ["price_usd", "Sale price (USD)"], ["fees_usd", "Fees (USD)"], ["acq_date", "Vest date of these shares (optional)", "date"], ["cost_basis_usd", "Total cost basis (USD), used if the vest isn't uploaded"], ["fx_override", "SBI rate override (₹, optional)"]],
  dividends: [["symbol", "Symbol", "text"], ["pay_date", "Date", "date"], ["gross_usd", "Gross dividend (USD)"], ["tax_withheld_usd", "US tax withheld (USD)"]],
};
function editRecord(table, rec) {
  const fields = REC_FIELDS[table], v = rec || { kind: "RSU", symbol: S.settings.default_symbol || "" };
  modal((rec ? "Edit " : "Add ") + ({ vests: "vest", sales: "sale", dividends: "dividend" }[table]), `<div class="form-grid">${fields.map(([k, l, t, opts]) => t === "select"
    ? `<label class="field"><span>${l}</span><select data-k="${k}">${opts.map(([o, ol]) => `<option value="${o}" ${v[k] === o ? "selected" : ""}>${ol}</option>`).join("")}</select></label>`
    : `<label class="field"><span>${l}</span><input type="${t || "number"}" step="any" data-k="${k}" value="${esc(v[k] ?? "")}"></label>`).join("")}</div>
    <div class="row" style="margin-top:16px"><span class="spacer"></span><button id="mCancel">Cancel</button><button class="primary" id="mSave">Save</button></div>`, (b) => {
    $("#mCancel", b).onclick = closeModal;
    $("#mSave", b).onclick = async () => { const d = {}; $$("[data-k]", b).forEach((i) => (d[i.dataset.k] = i.type === "number" ? (i.value === "" ? null : +i.value) : i.value));
      if (d.symbol) d.symbol = d.symbol.toUpperCase();
      try { rec ? await api(`/api/records/${table}/${rec.id}`, { method: "PUT", body: d }) : await api(`/api/records/${table}`, { method: "POST", body: d });
        closeModal(); toast("Saved"); await refresh(); } catch (e) { toast(e.message, true); } };
  });
}
async function renderRSU() {
  const el = $("#tab-rsu"), c = S.calc, k = c.rsu;
  const [an, vests, sales, divs] = await Promise.all([api("/api/rsu"), api("/api/records/vests"), api("/api/records/sales"), api("/api/records/dividends")]);
  const byId = (a) => Object.fromEntries(a.map((r) => [r.id, r])), V = byId(vests), SA = byId(sales), D = byId(divs);
  const start = `${fySY()}-04-01`, end = `${fySY() + 1}-03-31`, inFY = (d) => d >= start && d <= end;
  const all = !!S.open.rsuAll, show = (d) => all || inFY(d);
  const pieces = {}; an.pieces.forEach((p) => (pieces[p.sale_id] = pieces[p.sale_id] || []).push(p));
  if (!an.lots.length && !sales.length && !divs.length) {
    el.innerHTML = `<div class="empty"><h2>📈 No RSU data yet</h2><p class="muted">Upload your Fidelity / Shareworks transaction summary or release confirmations.</p>${dropzone(false, "stock")}</div>`;
    wireDropzones(el); return;
  }
  el.innerHTML = `
    <div class="row" style="margin-bottom:14px"><h2>RSU / Stocks</h2><span class="spacer"></span>
      <label class="row small"><input type="checkbox" id="rsuAll" ${all ? "checked" : ""}> Show all years</label>
      <button class="ghost" data-up="stock">⬆ Add statement</button></div>
    <div class="grid g5" style="margin-bottom:16px">
      ${fact("RSU perquisite (salary)", k.perquisite_inr, `${qty(k.vested_shares)} shares vested this FY`)}
      ${fact("Short-term gains", k.stcg_inr, "taxed at your slab rate")}
      ${fact("Long-term gains", k.ltcg_inr, "12.5% (held > 24 months)")}
      ${fact("Dividends", k.dividend_inr, "taxed at slab rate")}
      ${fact("US tax withheld", k.dividend_tax_withheld_inr, "claim via Form 67")}
    </div>
    <div class="card"><div class="card-head"><h3>Vests &amp; purchases</h3><span class="sub">perquisite = shares × FMV × SBI rate · this becomes your cost when you sell</span><span class="spacer"></span><button class="ghost" data-add="vests">+ Add</button></div>
      <div class="table-wrap"><table><thead><tr><th>Date</th><th>Type</th><th class="n">Shares</th><th class="n">Withheld</th><th class="n">FMV</th><th class="n">₹ rate</th><th class="n">Perquisite</th><th class="n">Cost / share</th><th class="n">Still held</th><th></th></tr></thead>
      <tbody>${an.lots.filter((l) => show(l.vest_date)).map((l) => `<tr><td>${fmtDate(l.vest_date)}</td><td><span class="chip ${l.kind === "RSU" ? "violet" : ""}">${l.kind}</span> <span class="muted small">${esc(l.symbol)}</span></td>
        <td class="n">${qty(l.shares)}</td><td class="n">${qty(l.shares_withheld)}</td><td class="n">${l.fmv_usd ? usd(l.fmv_usd) : '<span class="chip bad">missing</span>'}</td>
        <td class="n" title="SBI TT buying rate of ${esc(l.fx_rate_date || l.fx_target_date)}">${l.fx_rate ? l.fx_rate.toFixed(2) : '<span class="chip warn">?</span>'}</td>
        <td class="n">${inr(l.perq_inr)}</td><td class="n">${inr(l.cost_per_share_inr)}</td><td class="n">${qty(l.remaining)}</td>
        <td class="n"><button class="ghost sm" data-ev="${l.id}">Edit</button><button class="danger-ghost sm" data-dv="${l.id}">✕</button></td></tr>`).join("") || '<tr><td colspan="10" class="muted">No vests in this FY.</td></tr>'}</tbody></table></div></div>
    <div class="card"><div class="card-head"><h3>Sales</h3><span class="sub">gain = sale value − cost (vest value) − fees, all in ₹</span><span class="spacer"></span><button class="ghost" data-add="sales">+ Add</button></div>
      <div class="info-note">ⓘ <b>Why are the rate dates different from the sold / vest dates?</b> Tax rules (Rule 115, now Rule 206) say to convert dollars at the
        SBI TT buying rate on the <b>last day of the month before</b> the event. Sale value uses the month-end before the sale month, and cost uses the month-end before the vest month.
        If that day was a weekend or holiday, the last published rate before it is used (e.g. 30 Nov 2025 was a Sunday, so 29 Nov).</div>
      <div class="table-wrap"><table class="cells"><thead><tr><th>Sold</th><th class="n">Shares</th><th>Vested / bought</th><th class="n">Buy price<br>(USD)</th><th class="n">Sell price<br>(USD)</th><th class="n">Sale value</th><th class="n">Cost</th><th class="n">Gain &amp; type</th><th></th></tr></thead>
      <tbody>${sales.filter((s) => show(s.sale_date)).map((s) => (pieces[s.id] || [{ shares: s.shares }]).map((p, i) => `<tr>
        <td>${i ? "" : fmtDate(s.sale_date)}</td><td class="n">${(+p.shares).toLocaleString("en-US", { maximumFractionDigits: 4 })}</td>
        <td>${p.acq_date ? fmtDate(p.acq_date) : "—"} ${p.cost_source === "statement" ? "" : p.matched === false ? '<span class="chip bad" title="Cost taken as zero. Upload the vest/release statement or edit the sale to add a cost basis">no cost found</span>' : ""}</td>
        <td class="n">${p.buy_price_usd ? usd(p.buy_price_usd) : "—"}</td><td class="n">${usd(s.price_usd)}</td>
        <td class="n">${inr(p.proceeds_inr)}${calcNote(p.proceeds_usd, p.fx_rate, p.fx_rate_date, "sale")}</td><td class="n">${inr(p.cost_inr)}${calcNote(p.buy_price_usd ? p.buy_price_usd * p.shares : null, p.cost_fx_rate, p.cost_fx_date, "vest")}</td>
        ${gainCell(p)}
        <td class="n">${i ? "" : `<button class="ghost sm" data-es="${s.id}">Edit</button><button class="danger-ghost sm" data-ds="${s.id}">✕</button>`}</td></tr>`).join("")).join("") || '<tr><td colspan="9" class="muted">No sales in this FY.</td></tr>'}</tbody>
      ${salesTotals(sales.filter((s) => show(s.sale_date)).flatMap((s) => pieces[s.id] || []))}</table></div></div>
    <div class="grid g2">
      <div class="card"><div class="card-head"><h3>Dividends</h3><span class="spacer"></span><button class="ghost" data-add="dividends">+ Add</button></div>
        <table><thead><tr><th>Date</th><th class="n">Gross</th><th class="n">US tax</th><th class="n">In ₹</th><th></th></tr></thead>
        <tbody>${an.dividends.filter((d) => show(d.pay_date)).map((d) => `<tr><td>${fmtDate(d.pay_date)}</td><td class="n">${usd(d.gross_usd)}</td><td class="n">${usd(d.tax_withheld_usd)}</td><td class="n">${inr(d.gross_inr)}</td>
          <td class="n"><button class="ghost sm" data-ed="${d.id}">Edit</button><button class="danger-ghost sm" data-dd="${d.id}">✕</button></td></tr>`).join("") || '<tr><td colspan="5" class="muted">None</td></tr>'}</tbody></table></div>
      <div class="card"><div class="card-head"><h3>Shares you hold now</h3></div>
        <table><thead><tr><th>Vested</th><th class="n">Shares</th><th class="n">Cost / share</th><th>Long-term from</th></tr></thead>
        <tbody>${an.holdings_today.map((h) => { const lt = new Date(h.vest_date + "T00:00:00"); lt.setMonth(lt.getMonth() + 24); lt.setDate(lt.getDate() + 1); const isLT = lt <= new Date();
          return `<tr><td>${fmtDate(h.vest_date)}</td><td class="n">${qty(h.shares)}</td><td class="n">${inr(h.cost_per_share_inr)}</td><td>${isLT ? '<span class="chip good">Already long-term</span>' : lt.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}</td></tr>`; }).join("") || '<tr><td colspan="4" class="muted">None</td></tr>'}</tbody></table>
        <p class="muted small">Selling after the long-term date taxes the gain at 12.5% instead of your slab rate.</p></div>
    </div>
    <div class="card"><details id="faBox" ${S.open.fa === false ? "" : "open"}><summary><b>Schedule FA</b>: foreign shares to report in your ITR</summary><div id="faBody" style="margin-top:12px"><span class="spinner"></span></div></details></div>
    <p class="muted small">💱 USD→INR uses the SBI TT buying rate on the last day of the month before each transaction (Rule 115/206), downloaded automatically.
      ${c.fx.latest_date ? `Latest rate: ₹${(+c.fx.latest_rate).toFixed(2)} on ${fmtDate(c.fx.latest_date)}.` : "<b>Rates not downloaded yet: check your internet, then use ⚙ Settings → Update rates.</b>"}</p>`;
  $("#rsuAll").onchange = (e) => { S.open.rsuAll = e.target.checked; renderRSU(); };
  wireUp(el);
  $$("[data-add]", el).forEach((b) => (b.onclick = () => editRecord(b.dataset.add)));
  const del = async (t, id) => { if (confirm("Delete this record?")) { await api(`/api/records/${t}/${id}`, { method: "DELETE" }); await refresh(); } };
  $$("[data-ev]", el).forEach((b) => (b.onclick = () => editRecord("vests", V[b.dataset.ev])));
  $$("[data-dv]", el).forEach((b) => (b.onclick = () => del("vests", b.dataset.dv)));
  $$("[data-es]", el).forEach((b) => (b.onclick = () => editRecord("sales", SA[b.dataset.es])));
  $$("[data-ds]", el).forEach((b) => (b.onclick = () => del("sales", b.dataset.ds)));
  $$("[data-ed]", el).forEach((b) => (b.onclick = () => editRecord("dividends", D[b.dataset.ed])));
  $$("[data-dd]", el).forEach((b) => (b.onclick = () => del("dividends", b.dataset.dd)));
  $("#faBox").ontoggle = (e) => { S.open.fa = e.target.open; if (e.target.open) renderFA(); };
  if ($("#faBox").open) await renderFA();
}
async function renderFA() {
  const box = $("#faBody"); const year = +(S.open.faYear || fySY());
  const d = await api(`/api/fa/${year}`);
  box.innerHTML = `<p class="muted small">Report foreign shares for the <b>calendar year</b> (Jan–Dec). For the ITR of FY ${S.fy}, that's <b>${fySY()}</b>.
    Enter the highest price during the year and the 31-Dec price (from Fidelity / Google Finance).</p>
    <div class="row"><label>Year <select id="faYear">${[fySY() - 1, fySY(), fySY() + 1].map((y) => `<option ${y === year ? "selected" : ""}>${y}</option>`).join("")}</select></label></div>
    <table style="margin-top:8px"><thead><tr><th>Symbol</th><th>Company name</th><th class="n">Peak price $</th><th>Peak date</th><th class="n">31-Dec price $</th></tr></thead><tbody>
    ${d.symbols.map((s) => { const i = d.inputs[s] || {}; return `<tr data-sym="${esc(s)}"><td><b>${esc(s)}</b></td><td><input data-f="entity_name" value="${esc(i.entity_name || "")}"></td>
      <td><input type="number" step="any" data-f="peak_price_usd" value="${i.peak_price_usd ?? ""}" style="width:110px"></td><td><input type="date" data-f="peak_date" value="${esc(i.peak_date || "")}"></td>
      <td><input type="number" step="any" data-f="closing_price_usd" value="${i.closing_price_usd ?? ""}" style="width:110px"></td></tr>`; }).join("")}</tbody></table>
    <div class="table-wrap" style="margin-top:12px"><table><thead><tr><th>Entity</th><th>Acquired</th><th class="n">Shares Jan→Dec</th><th class="n">Initial value</th><th class="n">Peak value</th><th class="n">Closing value</th><th class="n">Sale proceeds</th></tr></thead>
    <tbody>${d.rows.map((r) => `<tr><td>${esc(r.entity_name)}</td><td>${fmtDate(r.acq_date)}</td><td class="n">${qty(r.shares_start)} → ${qty(r.shares_end)}</td><td class="n">${inr(r.initial_value_inr)}</td><td class="n">${inr(r.peak_value_inr)}</td><td class="n">${inr(r.closing_value_inr)}</td><td class="n">${inr(r.sale_proceeds_inr)}</td></tr>`).join("") || '<tr><td colspan="7" class="muted">Nothing held in this year.</td></tr>'}</tbody></table></div>
    <p class="muted small">Country: United States (2) · Nature: Company. Dividends in ${year}: ${Object.entries(d.dividends_inr).map(([s, v]) => `${esc(s)} ${inr(v)}`).join(", ") || "none"}.</p>`;
  $("#faYear").onchange = (e) => { S.open.faYear = e.target.value; renderFA(); };
  $$("[data-f]", box).forEach((i) => (i.onchange = async () => {
    const body = {}; $$("[data-sym]", box).forEach((tr) => { const o = {}; $$("[data-f]", tr).forEach((x) => (o[x.dataset.f] = x.value)); body[tr.dataset.sym] = o; });
    await api(`/api/fa/${year}`, { method: "PUT", body }); renderFA(); }));
}

// ------------------------------------------------------------------ documents
const CHECK = [["payslip", "Payslips"], ["rsu", "RSU statements (Fidelity / Shareworks)"], ["pnl", "Indian broker P&L (if you sold shares / MFs)"], ["inr_dividend", "Dividend reports (Indian shares)"], ["challan", "Advance-tax challans"], ["form16", "Form 16 (after June)"], ["ais", "AIS / TIS (year end)"]];
const GROUP = { payslip: "Payslips", rsu: "RSU / stock statements", ibkr: "Interactive Brokers", pnl: "Indian broker P&L", challan: "Tax challans", form16: "Form 16", form16a: "Form 16A (freelance / other TDS)", ais: "AIS / TIS", tis: "AIS / TIS", "26as": "Form 26AS", inr_dividend: "Indian dividend reports", other: "Other documents" };
async function renderDocuments() {
  const el = $("#tab-documents");
  const all = !!S.open.docsAll;
  const docs = await api(all ? "/api/documents" : `/api/documents?fy=${S.fy}`);
  const types = new Set(docs.filter((d) => d.fy === S.fy).map((d) => (d.doc_type === "tis" ? "ais" : d.doc_type)));
  const groups = {};
  docs.forEach((d) => { const g = `${all ? "FY " + d.fy + " · " : ""}${GROUP[d.doc_type] || d.category || "Other"}`; (groups[g] = groups[g] || []).push(d); });
  el.innerHTML = `<div class="row" style="margin-bottom:12px"><h2>Documents</h2><span class="spacer"></span>
      <label class="row small"><input type="checkbox" id="docsAll" ${all ? "checked" : ""}> Show all years</label><a class="btn" href="/api/backup">⤓ Backup everything</a></div>
    ${dropzone(true)}
    <div class="card"><div class="card-head"><h3>Checklist for FY ${S.fy}</h3></div><div class="checklist">${CHECK.map(([t, l]) => `<div class="${types.has(t) ? "ok" : ""}">${types.has(t) ? "✅" : "⬜️"} ${l}</div>`).join("")}</div></div>
    ${Object.keys(groups).sort().map((g) => `<div class="card"><div class="card-head"><h3>${esc(g)}</h3><span class="sub">${groups[g].length} file(s)</span></div>
      ${groups[g].sort((x, y) => (x.summary || "").localeCompare(y.summary || "")).map((d) => { const s = d.summary ? JSON.parse(d.summary) : {};
        return `<div class="doc-row"><span class="doc-ico">${TYPE_ICON[d.doc_type] || "📄"}</span><div class="doc-main"><div class="nm"><a href="/api/documents/${d.id}/file" target="_blank">${esc(d.original_name)}</a></div>
          <div class="sm">${esc(describe({ type: d.doc_type, summary: s }))} · added ${esc((d.uploaded_at || "").slice(0, 10))}</div></div>
          ${d.status === "warning" ? '<span class="chip warn">check</span>' : ""}
          <select class="sm reread" data-rr="${d.id}" title="Read this file again as a specific document type"><option value="">↻ Re-read as…</option>${UPLOAD_TYPES.map(([k, ico, l]) => `<option value="${k || "auto"}">${ico} ${esc(l)}</option>`).join("")}</select>
          <a class="btn sm" href="/api/documents/${d.id}/file?download=1" title="Download">⤓</a><button class="danger-ghost sm" data-del="${d.id}" title="Delete">✕</button></div>`; }).join("")}</div>`).join("")
      || '<div class="card muted">No documents yet for this FY.</div>'}`;
  wireDropzones(el);
  $("#docsAll").onchange = (e) => { S.open.docsAll = e.target.checked; renderDocuments(); };
  $$("[data-rr]", el).forEach((sel) => (sel.onchange = async () => {
    if (!sel.value) return;
    sel.disabled = true;
    try {
      const r = await api(`/api/documents/${sel.dataset.rr}/reprocess`, { method: "POST", body: { doc_type: sel.value === "auto" ? null : sel.value } });
      const [ico, label] = STATUS[r.status] || STATUS.error;
      toast(`${ico} ${label}: ${describe(r)}${(r.messages || []).length ? " · " + r.messages[0] : ""}`, r.status === "error");
    } catch (e) { toast(e.message, true); }
    await refresh();
  }));
  $$("[data-del]", el).forEach((b) => (b.onclick = async () => {
    if (!confirm("Delete this document? Any numbers read from it are removed from the calculation too.")) return;
    await api(`/api/documents/${b.dataset.del}`, { method: "DELETE" }); toast("Deleted"); await refresh(); }));
}

// ------------------------------------------------------------------ settings
async function openSettings() {
  const s = S.settings = await api("/api/settings");
  const fx = S.calc.fx;
  modal("Settings", `<div class="form-grid" style="grid-template-columns:1fr">
    <label class="field"><span>Saved PDF passwords<br><span class="help">Comma separated. Tried automatically on locked payslips. Stored only on this Mac.</span></span><input data-s="pdf_passwords" value="${esc(s.pdf_passwords)}"></label>
    <label class="field"><span>RSU perquisite exchange-rate date<br><span class="help">Match your payslip if your employer uses the vest-day rate</span></span><select data-s="fx_rule_perquisite">
      <option value="last_day_prev_month" ${s.fx_rule_perquisite !== "on_date" ? "selected" : ""}>Last day of previous month (Rule 115/206)</option><option value="on_date" ${s.fx_rule_perquisite === "on_date" ? "selected" : ""}>Vest date</option></select></label>
    <label class="field"><span>Matching sold shares to vests</span><select data-s="lot_matching">
      <option value="fifo_stc" ${s.lot_matching !== "fifo" ? "selected" : ""}>Oldest first, but sales within 5 days of a vest use that vest (sell-to-cover)</option><option value="fifo" ${s.lot_matching === "fifo" ? "selected" : ""}>Strictly oldest first</option></select></label>
    <label class="field"><span>Stock symbol (if statements don't show it)</span><input data-s="default_symbol" value="${esc(s.default_symbol)}"></label>
    <div class="field"><span>USD→INR rates (SBI TT buying, public archive)</span>
      <div class="row"><span class="muted small" id="fxInfo">${fx.latest_date ? `${fx.count} days loaded · latest ${fmtDate(fx.latest_date)} (₹${(+fx.latest_rate).toFixed(2)})` : "Not downloaded yet"}</span><span class="spacer"></span><button class="sm" id="fxNow">↻ Update rates</button></div>
      <span class="row small"><input type="checkbox" data-s="fx_auto_sync" ${s.fx_auto_sync !== "0" ? "checked" : ""}> Update automatically (downloads public rates only, sends none of your data)</span></div>
  </div><div class="row" style="margin-top:16px"><a class="btn" href="/api/backup">⤓ Backup</a><span class="spacer"></span><button id="sCancel">Cancel</button><button class="primary" id="sSave">Save</button></div>`, (b) => {
    $("#sCancel", b).onclick = closeModal;
    $("#fxNow", b).onclick = async () => { $("#fxInfo").innerHTML = '<span class="spinner"></span> Downloading…';
      const r = await api("/api/fx/sync", { method: "POST" }); $("#fxInfo").textContent = r.status === "ok" ? `Updated: ${r.count} days, latest ${fmtDate(r.latest)}` : `Failed: ${r.error || r.status}`; await refresh(); };
    $("#sSave", b).onclick = async () => { const d = {}; $$("[data-s]", b).forEach((i) => (d[i.dataset.s] = i.type === "checkbox" ? (i.checked ? "1" : "0") : i.value.trim()));
      if (d.default_symbol) d.default_symbol = d.default_symbol.toUpperCase();
      S.settings = await api("/api/settings", { method: "PUT", body: d }); closeModal(); toast("Settings saved"); await refresh(); };
  });
}

const RENDER = { dashboard: renderDashboard, income: renderIncome, rsu: renderRSU, documents: renderDocuments };
boot().catch((e) => { document.querySelector("main").innerHTML = `<div class="card">Failed to start: ${esc(e.message)}</div>`; });
