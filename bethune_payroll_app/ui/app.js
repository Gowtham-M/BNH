/* Bethune Nursing Home — Attendance & Payroll (front-end)
   Every call returns {ok, data|error}. Employees, salaries, waivers and policy
   are stored in SQLite by the Python side; punches are read from the eSSL .mdb. */

"use strict";

const State = {
  employees: [],
  payroll: null,
  config: null,
  filter: "all",
  month: new Date().getMonth() + 1,
  year: new Date().getFullYear(),
  cutoff: null,
  editingId: null,          // null = adding a new employee
};

/* ---------------- API: desktop (PyWebView) or browser (HTTP) ---------------- */
function apiReady() {
  return new Promise((resolve) => {
    if (window.pywebview && window.pywebview.api) return resolve();
    const t = setTimeout(resolve, 400);
    window.addEventListener("pywebviewready", () => { clearTimeout(t); resolve(); }, { once: true });
  });
}
async function call(method, ...args) {
  await apiReady();
  let res;
  if (window.pywebview && window.pywebview.api && window.pywebview.api[method]) {
    res = await window.pywebview.api[method](...args);
  } else {
    const resp = await fetch("/api/" + method, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ args }),
    });
    res = await resp.json();
  }
  if (res && res.ok === false) throw new Error(res.error || "Unknown error");
  return res ? res.data : res;
}

/* ---------------- utils ---------------- */
const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));
const money = (n) => "₹" + (Number(n) || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const MONTHS = ["January","February","March","April","May","June","July","August","September","October","November","December"];

let toastTimer;
function toast(msg, kind = "", ms = 2800) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast " + kind;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add("hidden"), ms);
}

/* ---------------- tabs ---------------- */
$$(".tab").forEach((tab) => tab.addEventListener("click", () => {
  $$(".tab").forEach((t) => t.classList.remove("active"));
  $$(".tab-panel").forEach((p) => p.classList.remove("active"));
  tab.classList.add("active");
  $("#tab-" + tab.dataset.tab).classList.add("active");
  if (tab.dataset.tab === "attendance" && !State.payroll) loadPayroll();
  if (tab.dataset.tab === "policy") loadBalances();
  fitTables();
}));

/* main tables stretch down to the bottom of the window */
function fitTables() {
  $$(".tab-panel.active > .table-wrap").forEach((w) => {
    const top = w.getBoundingClientRect().top + window.scrollY;
    const hint = w.nextElementSibling && w.nextElementSibling.classList.contains("muted-note") ? 34 : 0;
    w.style.maxHeight = Math.max(260, window.innerHeight - top - 24 - hint) + "px";
  });
}
window.addEventListener("resize", fitTables);
new ResizeObserver(fitTables).observe(document.body);

/* ---------------- status badge ---------------- */
const fmtDateTime = (iso) => {
  const d = new Date(iso);
  return d.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) + ", " +
         d.toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });
};

async function refreshStatus() {
  try {
    const s = await call("get_status");
    $("#syncBadge").className = "sync-badge " + (s.demo ? "sync-demo" : s.ok ? "sync-ok" : "sync-err");
    $("#syncText").textContent = s.demo ? "DEMO DATA — .mdb not found" : s.ok ? "eSSL DB Connected" : "eSSL DB Error";
    // who is logged in
    $("#userChip").classList.toggle("hidden", !s.user);
    if (s.user) {
      $("#userName").textContent = s.user;
      $("#userAvatar").textContent = s.user.slice(0, 1).toUpperCase();
      $("#userChip").classList.toggle("warn", !!s.default_password);
      $("#userChip").title = s.default_password
        ? "Still using the default password admin / admin — change it in Policy & Leaves → Other settings → Users"
        : "Logged in as " + s.user;
    }
    // last punch in eSSL = when the device was last synced
    const lp = $("#lastPunch");
    lp.classList.toggle("hidden", !!s.demo);
    if (s.last_punch) {
      const n = s.days_since_punch;
      $("#lastPunchTime").textContent = fmtDateTime(s.last_punch);
      $("#lastPunchAge").textContent = n === 0 ? "today" : n === 1 ? "1 day ago" : `${n} days ago`;
      lp.className = "last-punch " + (n === 0 ? "fresh" : n === 1 ? "stale" : "old");
    } else if (!s.demo) {
      $("#lastPunchTime").textContent = "no punches found";
      $("#lastPunchAge").textContent = "";
      lp.className = "last-punch old";
    }
    $("#lastPunchFile").textContent = s.mdb_modified ? `eSSL database file last saved ${fmtDateTime(s.mdb_modified)}` : "";
    reportSync(s.sync);
  } catch (e) {
    $("#syncBadge").className = "sync-badge sync-err";
    $("#syncText").textContent = "Backend error";
  }
}

// tell the user once when an eSSL sync added or flagged someone
let lastSyncShown = null;
function reportSync(r) {
  if (!r || r.skipped || !r.at || r.at === lastSyncShown) return;
  lastSyncShown = r.at;
  const parts = [];
  if (r.added && r.added.length) parts.push(`${r.added.length} new employee${r.added.length > 1 ? "s" : ""} added (ID ${r.added.join(", ")}) — fill in salary`);
  if (r.removed && r.removed.length) parts.push(`${r.removed.length} removed in eSSL (ID ${r.removed.join(", ")})`);
  if (r.restored && r.restored.length) parts.push(`${r.restored.length} back in eSSL (ID ${r.restored.join(", ")})`);
  if (parts.length) { toast("eSSL sync: " + parts.join(" · "), "ok", 8000); loadEmployees().catch(() => {}); }
}

/* ===================================================================== */
/* TAB 1: Employees & Salaries (SQLite CRUD)                             */
/* ===================================================================== */
// unsaved inline edits, keyed by the employee's saved ID
State.edits = {};

async function loadEmployees() {
  State.employees = await call("list_employees");
  // keep unsaved edits for rows that still exist (e.g. after adding someone)
  const ids = new Set(State.employees.map((e) => String(e.employee_id)));
  State.edits = Object.fromEntries(Object.entries(State.edits).filter(([k]) => ids.has(k)));
  renderEmployees();
}

const current = (e) => State.edits[e.employee_id] || e;   // edited values win

function renderEmployees() {
  const q = ($("#empSearch").value || "").toLowerCase();
  const rows = State.employees.filter((e) => {
    const c = current(e);
    return !q || String(e.employee_id).toLowerCase().includes(q) || String(c.name).toLowerCase().includes(q);
  });
  const body = $("#empTableBody");
  if (!State.employees.length) {
    body.innerHTML = `<tr><td colspan="8" class="empty">No employees yet. They are copied from eSSL automatically — check the .mdb path in Policy &amp; Leaves → Other settings, then click <b>↻ Refresh Data</b>.</td></tr>`;
  } else if (!rows.length) {
    body.innerHTML = `<tr><td colspan="8" class="empty">No match for “${esc(q)}”.</td></tr>`;
  } else {
    const num = (v) => (v === "" || v == null) ? "" : v;
    body.innerHTML = rows.map((e) => {
      const c = current(e), dirty = !!State.edits[e.employee_id];
      const noSalary = !(Number(c.salary) > 0);
      const removed = e.essl_status === "removed";
      return `
      <tr data-id="${esc(e.employee_id)}" class="${dirty ? "row-dirty" : ""} ${removed ? "row-removed" : ""}">
        <td class="strong" title="Employee ID = eSSL Employee Code (change it in eTimeTrackLite)">${esc(e.employee_id)}</td>
        <td><input class="cell-edit js-f" data-f="name" value="${esc(c.name)}" style="width:100%;min-width:200px"></td>
        <td class="num"><input class="cell-edit js-f num ${noSalary ? "missing" : ""}" data-f="salary" type="number" min="0" step="100"
             value="${noSalary && !dirty ? "" : num(c.salary)}" placeholder="required" style="width:110px"></td>
        <td><input class="cell-edit js-f" data-f="bank_account" value="${esc(c.bank_account || "")}" placeholder="—" style="width:140px"></td>
        <td class="num"><input class="cell-edit js-f num" data-f="pf" type="number" min="0" value="${num(c.pf)}" style="width:80px"></td>
        <td class="num"><input class="cell-edit js-f num" data-f="esi" type="number" min="0" value="${num(c.esi)}" style="width:72px"></td>
        <td class="num"><input class="cell-edit js-f num" data-f="ptax" type="number" min="0" value="${num(c.ptax)}" style="width:72px"></td>
        <td class="essl-cell">${removed
          ? `<span class="pill-cell p-red" title="No longer in eSSL. Salary and leave history are kept.">Removed</span> <button class="btn btn-sm btn-danger js-del" title="Delete from this app">Delete</button>`
          : `<span class="pill-cell p-green" title="Present in eSSL">✓ In eSSL</span>`}</td>
      </tr>`;
    }).join("");
    body.querySelectorAll("tr[data-id]").forEach((tr) => {
      const id = tr.dataset.id;
      tr.querySelectorAll(".js-f").forEach((inp) => inp.addEventListener("input", () => {
        const orig = State.employees.find((x) => String(x.employee_id) === id);
        const val = {};
        tr.querySelectorAll(".js-f").forEach((i) => { val[i.dataset.f] = i.type === "number" ? i.value : i.value.trim(); });
        val.name = tr.querySelector('[data-f="name"]').value;
        const same = (f) => ["salary", "pf", "esi", "ptax"].includes(f)
          ? Number(val[f] || 0) === Number(orig[f] || 0)
          : String(val[f] ?? "") === String(orig[f] ?? "");
        const changed = !Object.keys(val).every(same);
        if (changed) State.edits[id] = val; else delete State.edits[id];
        tr.classList.toggle("row-dirty", changed);
        tr.querySelector('[data-f="salary"]').classList.toggle("missing", !(Number(val.salary) > 0));
        updateEmpFooter();
      }));
      const del = tr.querySelector(".js-del");
      if (del) del.onclick = () => deleteEmployee(id);
    });
  }
  updateEmpFooter();
}

function updateEmpFooter() {
  const n = Object.keys(State.edits).length;
  $("#saveEmpBtn").disabled = n === 0;
  $("#saveEmpBtn").textContent = n ? `Save Changes (${n})` : "Save Changes";
  const total = State.employees.reduce((s, e) => s + (Number(current(e).salary) || 0), 0);
  const noSalary = State.employees.filter((e) => !(Number(current(e).salary) > 0)).length;
  const removed = State.employees.filter((e) => e.essl_status === "removed").length;
  $("#empHint").textContent = `${State.employees.length} employees · total monthly salary ${money(total)}` +
    (removed ? ` · ${removed} removed in eSSL` : "") +
    (noSalary ? ` · ${noSalary} still need a salary (required)` : "") +
    (n ? ` · ${n} unsaved change${n > 1 ? "s" : ""}` : "");
}
$("#empSearch").addEventListener("input", renderEmployees);

$("#saveEmpBtn").onclick = async () => {
  const changes = Object.entries(State.edits).map(([orig, v]) => ({ original_id: orig, ...v }));
  if (!changes.length) return;
  try {
    const r = await call("save_employees", changes);
    const failed = r.errors.map((e) => e.original_id);
    if (r.errors.length) {
      alert("Some rows were not saved:\n\n" + r.errors.map((e) => `ID ${e.original_id}: ${e.error}`).join("\n"));
    }
    toast(`Saved ${r.saved} employee${r.saved === 1 ? "" : "s"}`, r.errors.length ? "err" : "ok");
    const keep = Object.fromEntries(Object.entries(State.edits).filter(([k]) => failed.includes(k)));
    State.employees = await call("list_employees");
    State.edits = keep;                       // failed rows stay highlighted for fixing
    State.payroll = null;
    renderEmployees();
  } catch (e) { toast("Save failed: " + e.message, "err"); }
};

window.addEventListener("beforeunload", (ev) => {
  if (Object.keys(State.edits).length) { ev.preventDefault(); ev.returnValue = ""; }
});

async function deleteEmployee(id) {
  const e = State.employees.find((x) => String(x.employee_id) === String(id));
  if (!confirm(`Delete employee ${id} — ${e ? e.name : ""}?\n\nThey were removed in eSSL. This also deletes their salary details and leave history from this app.`)) return;
  try {
    await call("delete_employee", id);
    toast(`Deleted employee ${id}`, "ok");
    State.payroll = null;
    await loadEmployees();
  } catch (err) { toast("Delete failed: " + err.message, "err"); }
}

/* ===================================================================== */
/* TAB 2: Attendance & Payroll                                           */
/* ===================================================================== */
function initPickers() {
  // one date box: month + year + "up to" day in a single pick
  $("#uptoDate").onchange = () => {
    const v = $("#uptoDate").value;            // "YYYY-MM-DD"
    if (!v) return;
    const [y, m, d] = v.split("-").map(Number);
    State.year = y; State.month = m; State.cutoff = d;
    loadPayroll();
  };
  const step = (delta) => {
    let m = State.month + delta, y = State.year;
    if (m < 1) { m = 12; y--; } else if (m > 12) { m = 1; y++; }
    State.month = m; State.year = y;
    State.cutoff = null;                       // full month (or up to today for the current month)
    loadPayroll();
  };
  $("#prevMonth").onclick = () => step(-1);
  $("#nextMonth").onclick = () => step(1);
}

let payrollSeq = 0;
async function loadPayroll() {
  const seq = ++payrollSeq;               // ignore answers to older filter choices
  $("#attTableBody").innerHTML = `<tr><td colspan="13" class="empty">Calculating…</td></tr>`;
  try {
    const d = await call("get_payroll", State.month, State.year, State.cutoff);
    if (seq !== payrollSeq) return;
    State.payroll = d;
    State.cutoff = d.cutoff_day;
    $("#uptoDate").value = `${d.year}-${String(d.month).padStart(2, "0")}-${String(d.cutoff_day).padStart(2, "0")}`;
    const k = d.kpis;
    $("#kpiStaff").textContent = k.total_staff;
    $("#kpiSalary").textContent = money(k.total_salary);
    $("#kpiDeduct").textContent = money(k.total_deductions);
    $("#kpiNet").textContent = money(k.net_total_payable);
    $(".period").title = `${MONTHS[d.month - 1]} ${d.year} · days 1–${d.cutoff_day} of ${d.days_in_month} — click a row for daily punches`;
    renderPayroll();
  } catch (e) {
    if (seq !== payrollSeq) return;
    $("#attTableBody").innerHTML = `<tr><td colspan="13" class="empty">Error: ${esc(e.message)}</td></tr>`;
  }
}

function renderPayroll() {
  const all = State.payroll.rows;
  const q = ($("#attSearch").value || "").trim().toLowerCase();
  const rows = all.filter((r) => {
    if (q && !String(r.employee_id).toLowerCase().includes(q) && !String(r.name).toLowerCase().includes(q)) return false;
    const policyDed = r.attendance_deduction + r.late_deduction;
    if (State.filter === "deducted") return policyDed > 0;
    if (State.filter === "late") return r.late_deduction > 0;
    if (State.filter === "clean") return policyDed === 0;
    return true;
  });
  const body = $("#attTableBody");
  if (!all.length) {
    body.innerHTML = `<tr><td colspan="13" class="empty">No employees yet — add them in the Employees &amp; Salaries tab.</td></tr>`;
    return;
  }
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="13" class="empty">${q ? `No match for “${esc(q)}”` : "No staff match this filter."}</td></tr>`;
    return;
  }
  body.innerHTML = rows.map((r) => `
    <tr class="clickable ${r.present_days === 0 ? "row-zero" : ""} ${r.removed ? "row-removed" : ""}" data-id="${esc(r.employee_id)}"
        title="Salary ${money(r.salary)} · ${r.leaves} leave(s) · ${r.late_count} late day(s) — click for daily punches">
      <td class="strong">${esc(r.employee_id)}</td>
      <td>${esc(r.name)}${r.salary > 0 ? "" : ' <span class="req">no salary</span>'}${r.removed ? ' <span class="req">removed in eSSL</span>' : ""}</td>
      <td class="num"><span class="pill-cell ${r.present_days ? "p-green" : "p-red"}">${r.present_days}</span></td>
      <td class="num blank"></td><td class="num blank"></td><td class="num blank"></td>
      <td class="num">${money(r.pf)}</td>
      <td class="num">${money(r.esi)}</td>
      <td class="num">${money(r.ptax)}</td>
      <td class="num ${r.attendance_deduction ? "neg" : ""}" title="${r.leaves} leave(s) × ${money(r.leave_rate)}">${money(r.attendance_deduction)}</td>
      <td class="num ${r.late_deduction ? "neg" : ""}" title="${r.late_count} late day(s)">${money(r.late_deduction)}</td>
      <td class="num net-cell">${money(r.net_amount)}</td>
      <td class="act-col"><button class="btn btn-sm js-mark" title="Mark leave or absence">📅 Mark</button></td>
    </tr>`).join("");
  body.querySelectorAll("tr[data-id]").forEach((tr) => {
    tr.onclick = () => openDrawer(tr.dataset.id);
    tr.querySelector(".js-mark").onclick = (ev) => { ev.stopPropagation(); openLeave(tr.dataset.id, defaultMarkDate()); };
  });
}

$$("#statusPills .pill").forEach((p) => p.addEventListener("click", () => {
  $$("#statusPills .pill").forEach((x) => x.classList.remove("active"));
  p.classList.add("active");
  State.filter = p.dataset.filter;
  if (State.payroll) renderPayroll();
}));

$("#attSearch").addEventListener("input", () => { if (State.payroll) renderPayroll(); });

$("#exportXlsxBtn").onclick = async () => {
  const btn = $("#exportXlsxBtn");
  btn.disabled = true;
  try {
    toast("Generating salary sheet…");
    const r = await call("export_payout_sheet", State.month, State.year, State.cutoff);
    if (r.cancelled) return;
    if (r.url) {
      const a = document.createElement("a");
      a.href = r.url; a.download = r.name || ""; document.body.appendChild(a); a.click(); a.remove();
      toast("Downloaded " + (r.name || "salary sheet"), "ok");
    } else {
      toast("Saved: " + r.path, "ok", 5000);
    }
  } catch (e) { toast("Export failed: " + e.message, "err"); }
  finally { btn.disabled = false; }
};

/* daily drawer + waivers */
async function openDrawer(id) {
  try {
    const d = await call("get_employee_daily", id, State.month, State.year, State.cutoff);
    State.drawerId = String(id);
    $("#drawerName").textContent = `${d.name || ""} (${id})`;
    $("#drawerSub").textContent = `${MONTHS[State.month - 1]} ${State.year} · waive a day to excuse a late or a leave · 📅 marks a leave or absence`;
    const body = $("#drawerBody");
    body.innerHTML = d.rows.length ? d.rows.map((r) => `
      <tr>
        <td>${esc(r.date)}</td><td>${esc(r.shift)}</td>
        <td>${esc(r.check_in) || "—"}</td><td>${esc(r.check_out) || "—"}</td>
        <td class="num">${r.late_minutes || 0}</td>
        <td><span class="pill-cell ${r.override ? (r.status.includes("LOP") ? "p-red" : "p-blue")
                                   : r.status === "Late" ? "p-red" : r.status === "Excused" ? "p-amber" : "p-green"}"
                 title="${r.override ? "Admin entry — biometric rules don't apply to this day" : ""}">${esc(r.status)}</span></td>
        <td><label class="toggle"><input type="checkbox" data-date="${esc(r.date)}" ${r.waived ? "checked" : ""}><span class="slider"></span></label></td>
        <td><button class="btn btn-sm js-day" data-date="${esc(r.date)}" title="Mark leave or absence on ${esc(r.date)}">📅</button></td>
      </tr>`).join("")
      : `<tr><td colspan="8" class="empty">No punches for this employee in this period.</td></tr>`;
    body.querySelectorAll(".js-day").forEach((b) => b.onclick = () => openLeave(id, b.dataset.date));
    body.querySelectorAll("input[data-date]").forEach((cb) => cb.onchange = async () => {
      try {
        await call("set_waiver", id, cb.dataset.date, cb.checked);
        toast("Waiver saved — recalculating", "ok");
        await loadPayroll();
      } catch (e) { toast("Waiver failed: " + e.message, "err"); }
    });
    $("#drawer").classList.remove("hidden");
    $("#drawerOverlay").classList.remove("hidden");
  } catch (e) { toast("Could not load daily punches: " + e.message, "err"); }
}
function closeDrawer() { State.drawerId = null; $("#drawer").classList.add("hidden"); $("#drawerOverlay").classList.add("hidden"); }
$("#drawerMark").onclick = () => { if (State.drawerId) openLeave(State.drawerId, defaultMarkDate()); };
$("#drawerClose").onclick = closeDrawer;
$("#drawerOverlay").onclick = closeDrawer;

/* ===================================================================== */
/* TAB 3: Policy & Leaves (SQLite)                                       */
/* ===================================================================== */
const POLICY_FIELDS = {
  morningEntry: ["morning_entry", "time"], eveningEntry: ["evening_entry", "time"],
  graceMinutes: ["grace_minutes", "num"],
  t1Max: ["leave_tier1_max", "num"], t1Rate: ["leave_tier1_rate", "num"],
  t2Max: ["leave_tier2_max", "num"], t2Rate: ["leave_tier2_rate", "num"],
  t3Div: ["leave_tier3_divisor", "num"], weeklyOffs: ["paid_weekly_offs", "num"],
  lateBlock: ["late_block_days", "num"], latePenalty: ["late_block_penalty", "num"],
  elQuota: ["el_quota", "num"], elPeriod: ["el_quota_period", "text"],
  mlQuota: ["ml_quota", "num"], mlPeriod: ["ml_quota_period", "text"],
  lopDivisor: ["lop_divisor", "num"],
  dbPath: ["db_path", "text"], dbPassword: ["db_password", "text"],
};

function policyLine(c) {
  return `Policy: leaves ≤${c.leave_tier1_max} → ₹${c.leave_tier1_rate}/day · ≤${c.leave_tier2_max} → ₹${c.leave_tier2_rate}/day · ` +
         `more → salary ÷ ${c.leave_tier3_divisor}/day · every ${c.late_block_days} late days → ₹${c.late_block_penalty} · ` +
         `morning ${c.morning_entry}, evening ${c.evening_entry}`;
}

async function loadConfig() {
  const c = await call("get_config");
  State.config = c;
  for (const [id, [key]] of Object.entries(POLICY_FIELDS)) $("#" + id).value = c[key] ?? "";
  $("#t2MaxEcho").textContent = c.leave_tier2_max;
  $("#policyLine").textContent = policyLine(c);
}
// fill the boxes with factory defaults; nothing changes until Save is clicked
$("#resetPolicyBtn").onclick = async () => {
  try {
    const d = await call("get_default_config");
    for (const [id, [key]] of Object.entries(POLICY_FIELDS)) if (key in d) $("#" + id).value = d[key];
    $("#t2MaxEcho").textContent = d.leave_tier2_max;
    $("#policySaved").textContent = "Defaults filled in — click Save & Recalculate to apply";
  } catch (e) { toast(e.message, "err"); }
};

// rule (e) reads "> N leaves", where N is the limit typed in rule (d)
$("#t2Max").addEventListener("input", () => { $("#t2MaxEcho").textContent = $("#t2Max").value || "?"; });

$("#savePolicyBtn").onclick = async () => {
  const cfg = {};
  for (const [id, [key, kind]] of Object.entries(POLICY_FIELDS)) {
    const v = $("#" + id).value;
    cfg[key] = kind === "num" ? (v === "" ? null : Number(v)) : v.trim();
  }
  if (cfg.leave_tier2_max !== null && cfg.leave_tier1_max !== null && cfg.leave_tier2_max < cfg.leave_tier1_max) {
    toast("The second leave slab must be ≥ the first", "err"); return;
  }
  try {
    State.config = await call("save_config", cfg);
    $("#policyLine").textContent = policyLine(State.config);
    $("#policySaved").textContent = "Saved ✓ " + new Date().toLocaleTimeString();
    State.payroll = null;
    await refreshStatus();
    toast("Policy saved", "ok");
    loadBalances();
  } catch (e) { toast("Save failed: " + e.message, "err"); }
};

$("#saveOtherBtn").onclick = () => $("#savePolicyBtn").click();

$("#testConnBtn").onclick = async () => {
  const el = $("#connResult");
  el.className = "conn-result show"; el.textContent = "Testing…";
  try {
    const r = await call("test_connection", $("#dbPath").value.trim(), $("#dbPassword").value);
    el.className = "conn-result show " + (r.ok ? "conn-ok" : "conn-err");
    el.textContent = (r.ok ? "✓ " : "✗ ") + r.message;
  } catch (e) { el.className = "conn-result show conn-err"; el.textContent = "✗ " + e.message; }
};

$("#pickMdbBtn").onclick = async () => {
  try {
    const r = await call("pick_mdb");
    if (r.path) $("#dbPath").value = r.path;
    else toast("Type or paste the full .mdb path into the box", "", 4000);
  } catch (e) { toast(e.message, "err"); }
};

/* ---------------- users (Policy & Leaves → Other settings) ---------------- */
async function loadUsers() {
  try {
    const d = await call("list_users");
    $("#usersList").innerHTML = d.users.map((u) => `
      <div class="user-row" data-user="${esc(u)}">
        <span class="user-avatar">${esc(u.slice(0, 1).toUpperCase())}</span>
        <b>${esc(u)}</b>${d.me && d.me.toLowerCase() === u.toLowerCase() ? ' <span class="muted-note">(you)</span>' : ""}
        <div class="toolbar-spacer"></div>
        <button class="btn btn-sm js-pw">Change password</button>
        ${d.me && d.me.toLowerCase() === u.toLowerCase() ? "" : '<button class="btn btn-sm btn-danger js-del">Delete</button>'}
      </div>`).join("");
    $$("#usersList .js-pw").forEach((b) => b.onclick = async () => {
      const u = b.closest(".user-row").dataset.user;
      const pw = prompt(`New password for ${u} (at least 4 characters):`);
      if (pw === null) return;
      try {
        await call("set_password", u, pw);
        toast(`Password changed for ${u}` + (d.me && d.me.toLowerCase() === u.toLowerCase() ? " — log in again with the new password" : ""), "ok", 5000);
        refreshStatus();
      } catch (e) { toast(e.message, "err"); }
    });
    $$("#usersList .js-del").forEach((b) => b.onclick = async () => {
      const u = b.closest(".user-row").dataset.user;
      if (!confirm(`Delete user ${u}? They won't be able to log in.`)) return;
      try { await call("delete_user", u); toast(`Deleted user ${u}`, "ok"); loadUsers(); } catch (e) { toast(e.message, "err"); }
    });
  } catch (e) { $("#usersList").innerHTML = `<div class="muted-note">${esc(e.message)}</div>`; }
}
$("#addUserBtn").onclick = async () => {
  try {
    await call("add_user", $("#newUser").value, $("#newUserPw").value);
    toast(`Added user ${$("#newUser").value.trim()}`, "ok");
    $("#newUser").value = ""; $("#newUserPw").value = "";
    loadUsers();
  } catch (e) { toast(e.message, "err"); }
};
$("#userChip").onclick = () => {
  $('.tab[data-tab="policy"]').click();
  const box = $(".other-settings"); box.open = true;
  setTimeout(() => $(".users-box").scrollIntoView({ behavior: "smooth", block: "center" }), 50);
};

/* ---------------- live updates: follow the eSSL .mdb ---------------- */
// Every 20 s ask the server for the .mdb's modified-time stamp (no database read).
// When eTimeTrackLite saves new punches / employees the stamp changes; we wait until
// it has stopped changing (eSSL may still be writing), then reload everything.
const LIVE_MS = 20000;
let liveStamp = null, liveBusy = false;

async function liveCheck() {
  if (liveBusy) return;
  liveBusy = true;
  try {
    let stamp = await call("get_mdb_stamp");
    if (liveStamp === null) { liveStamp = stamp; return; }
    if (stamp === liveStamp) return;
    await new Promise((r) => setTimeout(r, 5000));          // let eSSL finish writing
    const again = await call("get_mdb_stamp");
    if (again !== stamp) return;                              // still changing: next round
    liveStamp = stamp;
    await liveRefresh();
  } catch (e) { /* server briefly unavailable — try again next round */ }
  finally { liveBusy = false; }
}

async function liveRefresh() {
  await refreshStatus();                                      // re-syncs employees from eSSL
  // don't redraw the Employees table under someone who is typing in it
  const typing = document.activeElement && document.activeElement.closest("#empTableBody");
  if (!typing) await loadEmployees();
  if (State.payroll) await loadPayroll();                     // keeps search, filter and date
  if (State.drawerId) await openDrawer(State.drawerId);
  toast("New data from eSSL — updated", "ok");
}

setInterval(liveCheck, LIVE_MS);
document.addEventListener("visibilitychange", () => { if (!document.hidden) liveCheck(); });

/* ===================================================================== */
/* Leave modal: EL / ML / Comp-Off + day overrides                       */
/* ===================================================================== */
const LV = { id: null, summary: null, day: null };
const radio = (name) => (document.querySelector(`input[name="${name}"]:checked`) || {}).value || "";
const setRadio = (name, v) => document.querySelectorAll(`input[name="${name}"]`).forEach((r) => { r.checked = r.value === v; });
const fmtN = (n) => (Math.round(Number(n) * 100) / 100).toString();
const todayIso = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);

// date offered when marking from the Attendance tab: today if it's in the period shown, else the period's last day
function defaultMarkDate() {
  const upto = $("#uptoDate").value, today = todayIso();
  if (!upto) return today;
  return today.slice(0, 7) === upto.slice(0, 7) && today <= upto ? today : upto;
}

async function openLeave(id, iso = null) {
  LV.id = String(id);
  LV.changed = false;
  $("#lvMsg").textContent = "";
  $("#lvRemarks").value = "";
  setRadio("lvStatus", ""); setRadio("lvHalf", ""); setRadio("lvCharge", ""); setRadio("lvCo", ""); setRadio("lvAbsCharge", "");
  syncSub();
  $("#lvDate").value = iso || todayIso();   // set BEFORE any await so a date typed meanwhile isn't overwritten
  $("#lvTitle").textContent = "Loading…";
  $("#leaveModal").classList.remove("hidden");
  await Promise.all([refreshLeaveSummary(), loadDay()]);
}
function closeLeave() {
  $("#leaveModal").classList.add("hidden");
  if ($("#tab-policy").classList.contains("active")) loadBalances();
  if (LV.changed) refreshAfterLeaveChange();
}
// an entry changed: recalculate the Attendance & Payroll sheet (and the open daily view)
function refreshAfterLeaveChange() {
  if (State.payroll || $("#tab-attendance").classList.contains("active")) loadPayroll();
  if (State.drawerId) openDrawer(State.drawerId);
}
$("#lvClose").onclick = closeLeave;
$("#lvDone").onclick = closeLeave;

async function refreshLeaveSummary() {
  try {
    const s = await call("get_leave_summary", LV.id);
    LV.summary = s;
    $("#lvTitle").textContent = `${s.employee.name} (${s.employee.employee_id})`;
    // balances for the picked date come from loadDay(); only show year totals with no date
    if (!$("#lvDate").value) renderBalances(s.balances, `${s.year} so far`);
    const h = $("#lvHistory");
    h.innerHTML = s.entries.length ? s.entries.slice().reverse().map((e) => {
      const locked = s.locks.includes(e.date.slice(0, 7));
      return `<div class="lv-entry" data-date="${e.date}">
        <div><b>${e.date}</b> · ${esc(e.label)}${e.remarks ? `<div class="muted-note">${esc(e.remarks)}</div>` : ""}</div>
        <div class="lv-entry-btns">${locked ? '<span class="muted-note">🔒 paid</span>' :
          '<button class="btn btn-sm js-ed">Edit</button> <button class="btn btn-sm btn-danger js-rm">✕</button>'}</div>
      </div>`;
    }).join("") : `<div class="muted-note" style="padding:10px">No entries yet this year.</div>`;
    h.querySelectorAll(".js-ed").forEach((b) => b.onclick = async () => {
      $("#lvDate").value = b.closest(".lv-entry").dataset.date; await loadDay();
    });
    h.querySelectorAll(".js-rm").forEach((b) => b.onclick = () => removeEntry(b.closest(".lv-entry").dataset.date));
  } catch (e) { $("#lvMsg").textContent = e.message; }
}

function renderBalances(b, caption) {
  const card = (title, x, verb) => `<div class="bal-card">
      <div class="bal-title">${title}</div>
      <div class="bal-left ${x.remaining <= 0 ? "zero" : ""}">${fmtN(x.remaining)}</div>
      <div class="muted-note">${fmtN(x.allocated)} ${verb} · ${fmtN(x.used)} used</div></div>`;
  $("#lvBalances").innerHTML = card("Earned Leave (EL)", b.el, "allocated") +
    card("Medical Leave (ML)", b.ml, "allocated") + card("Compensatory Off", b.compoff, "credited") +
    `<div class="bal-caption muted-note">${caption}</div>`;
}

async function loadDay() {
  const iso = $("#lvDate").value;
  $("#lvMsg").textContent = "";
  if (!iso) { $("#lvDayInfo").textContent = "Pick a date."; return; }
  $("#lvDayInfo").textContent = "Loading…";
  $("#leaveModal").dataset.loading = "1";
  $("#lvSave").disabled = true;              // no saving until this date has loaded
  try {
    const d = await call("get_day_info", LV.id, iso);
    if ($("#lvDate").value !== iso) return;  // date changed while loading; the newer call wins
    LV.day = d;
    const punches = d.punches.length ? "Punches: " + d.punches.join(", ") : "No biometric punch on this date";
    const lock = d.locked ? `<div class="lock-inline">🔒 ${MONTHS[+iso.slice(5, 7) - 1]} ${iso.slice(0, 4)} is paid &amp; locked — this date can't be changed.</div>` : "";
    const ex = d.entry ? `<div class="lv-existing">Already marked: <b>${esc(d.entry.label)}</b> — saving will replace it.</div>` : "";
    $("#lvDayInfo").innerHTML = `${esc(punches)}${ex}${lock}`;
    renderBalances(d.balances, `as of ${MONTHS[+iso.slice(5, 7) - 1]} ${iso.slice(0, 4)}`);
    // load the existing entry into the form (edit mode)
    if (d.entry) {
      setRadio("lvStatus", d.entry.status);
      setRadio("lvHalf", d.entry.half || "");
      setRadio("lvCharge", d.entry.status === "partial" ? (d.entry.el_used ? "EL" : d.entry.ml_used ? "ML" : "LOP") : "");
      setRadio("lvCo", d.entry.co_action || "");
      setRadio("lvAbsCharge", d.entry.status === "absent" ? (d.entry.el_used ? "EL" : "LOP") : "");
      $("#lvRemarks").value = d.entry.remarks || "";
    } else {
      setRadio("lvStatus", ""); setRadio("lvHalf", ""); setRadio("lvCharge", ""); setRadio("lvCo", ""); setRadio("lvAbsCharge", "");
      $("#lvRemarks").value = "";
    }
    syncSub();
    $("#lvRemove").classList.toggle("hidden", !d.entry || d.locked);
    $("#lvSave").disabled = d.locked;
    $$("#leaveModal input[type=radio], #lvRemarks").forEach((el) => { el.disabled = d.locked; });
    $("#leaveModal").dataset.loading = "";
  } catch (e) {
    $("#lvDayInfo").textContent = ""; $("#lvMsg").textContent = e.message;
    $("#leaveModal").dataset.loading = "";
  }
}
$("#lvDate").addEventListener("change", loadDay);

function syncSub() {
  const st = radio("lvStatus");
  $("#lvPartial").classList.toggle("hidden", st !== "partial");
  $("#lvAbsent").classList.toggle("hidden", st !== "absent");
  if (st === "absent" && !radio("lvAbsCharge")) setRadio("lvAbsCharge", "LOP");
  $("#lvCompoff").classList.toggle("hidden", st !== "compoff");
}
document.querySelectorAll('input[name="lvStatus"]').forEach((r) => r.addEventListener("change", syncSub));

$("#lvSave").onclick = async () => {
  const entry = { employee_id: LV.id, date: $("#lvDate").value, status: radio("lvStatus"),
                  half: radio("lvHalf"), co_action: radio("lvCo"),
                  charge: radio("lvStatus") === "absent" ? radio("lvAbsCharge") : radio("lvCharge"),
                  remarks: $("#lvRemarks").value };
  $("#lvMsg").textContent = "";
  try {
    const r = await call("save_leave_entry", entry);
    if (r.warnings.length) {
      $("#lvMsg").textContent = "⚠ " + r.warnings.join(" ");
      toast("Saved as Loss of Pay — see warning", "err", 5000);
    } else {
      toast(`Saved: ${r.entry.date} — ${r.entry.label}`, "ok");
    }
    LV.changed = true;
    refreshAfterLeaveChange();
    await refreshLeaveSummary();
    await loadDay();
    if (r.warnings.length) $("#lvMsg").textContent = "⚠ " + r.warnings.join(" ");
  } catch (e) { $("#lvMsg").textContent = e.message; }
};

async function removeEntry(iso) {
  if (!confirm(`Remove the entry on ${iso}?\nAny EL / ML / Compensatory Off it used is given back, and that day goes back to normal biometric rules.`)) return;
  try {
    await call("delete_leave_entry", LV.id, iso);
    toast(`Removed ${iso} — balance refunded`, "ok");
    LV.changed = true;
    refreshAfterLeaveChange();
    await refreshLeaveSummary();
    if ($("#lvDate").value === iso) await loadDay();
  } catch (e) { $("#lvMsg").textContent = e.message; }
}
$("#lvRemove").onclick = () => removeEntry($("#lvDate").value);


/* ===================================================================== */
/* Leave balances table (Policy & Leaves tab)                            */
/* ===================================================================== */
async function loadBalances() {
  try {
    const d = await call("get_leave_balances");
    State.balances = d;
    $("#balYear").textContent = `— ${d.year} so far`;
    renderBalanceTable();
  } catch (e) { $("#balBody").innerHTML = `<tr><td colspan="11" class="empty">${esc(e.message)}</td></tr>`; }
}
function renderBalanceTable() {
  if (!State.balances) return;
  const q = ($("#balSearch").value || "").toLowerCase();
  const rows = State.balances.rows.filter((r) => !q || r.employee_id.toLowerCase().includes(q) || r.name.toLowerCase().includes(q));
  // red "Left" only when an EL/ML quota exists and is used up; zero Comp-Off is normal
  const cells = (x, warn) => `<td class="num">${fmtN(x.allocated)}</td><td class="num">${fmtN(x.used)}</td>` +
                       `<td class="num strong ${warn && x.allocated > 0 && x.remaining <= 0 ? "neg" : ""}">${fmtN(x.remaining)}</td>`;
  $("#balBody").innerHTML = rows.length ? rows.map((r) => `<tr class="clickable" data-id="${esc(r.employee_id)}">
      <td class="strong">${esc(r.employee_id)}</td><td>${esc(r.name)}</td>${cells(r.el, true)}${cells(r.ml, true)}${cells(r.compoff, false)}</tr>`).join("")
    : `<tr><td colspan="11" class="empty">No employees.</td></tr>`;
  $("#balBody").querySelectorAll("tr[data-id]").forEach((tr) => tr.onclick = () => openLeave(tr.dataset.id));
}
$("#balSearch").addEventListener("input", renderBalanceTable);

async function boot() {
  initPickers();
  await Promise.all([refreshStatus(), loadConfig(), loadEmployees(), loadUsers()]);
  liveCheck();                                                // remember the current .mdb stamp
}
apiReady().then(boot);
