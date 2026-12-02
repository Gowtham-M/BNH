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
    return s;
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

// Late exemption limit: entry time + N minutes (default 60) -> "10:25 AM"
function exemptInfo(c = State.config || {}, minsOverride) {
  const raw = minsOverride ?? c.late_exempt_minutes;
  const mins = Math.max(0, Number(raw === null || raw === undefined || raw === "" ? 60 : raw) || 0);
  const at = (hhmm) => {
    const [h, m] = String(hhmm || "").split(":").map(Number);
    if (Number.isNaN(h)) return "?";
    const t = (h * 60 + (m || 0) + mins) % 1440, hh = Math.floor(t / 60), mm = t % 60;
    return `${((hh + 11) % 12) + 1}:${String(mm).padStart(2, "0")} ${hh < 12 ? "AM" : "PM"}`;
  };
  const dur = mins % 60 === 0 && mins ? `${mins / 60} hr` : mins > 60 ? `${Math.floor(mins / 60)} hr ${mins % 60} min` : `${mins} min`;
  return { mins, dur, morning: at(c.morning_entry || "09:25"), evening: at(c.evening_entry || "21:00") };
}
function exemptTitle() {
  const x = exemptInfo();
  return `Late exempt: ${x.dur} extra after the shift entry. Late only after ${x.morning} (morning) ` +
         `or ${x.evening} (evening). Change the limit in Policy & Leaves.`;
}

function renderEmployees() {
  const q = ($("#empSearch").value || "").toLowerCase();
  const rows = State.employees.filter((e) => {
    const c = current(e);
    return !q || String(e.employee_id).toLowerCase().includes(q) || String(c.name).toLowerCase().includes(q);
  });
  const body = $("#empTableBody");
  if (!State.employees.length) {
    body.innerHTML = `<tr><td colspan="9" class="empty">No employees yet. They are copied from eSSL automatically — check the .mdb path in Policy &amp; Leaves → Other settings, then click <b>↻ Refresh Data</b>.</td></tr>`;
  } else if (!rows.length) {
    body.innerHTML = `<tr><td colspan="9" class="empty">No match for “${esc(q)}”.</td></tr>`;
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
        <td class="exempt-cell" title="${esc(exemptTitle())}"><label class="toggle"><input class="js-f" data-f="late_exempt" type="checkbox" ${c.late_exempt ? "checked" : ""}><span class="slider"></span></label>
          <span class="exempt-limit ${Number(c.late_exempt) ? "" : "hidden"}">ⓘ till ${esc(exemptInfo().morning)} / ${esc(exemptInfo().evening)}</span></td>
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
        tr.querySelectorAll(".js-f").forEach((i) => {
          val[i.dataset.f] = i.type === "checkbox" ? (i.checked ? 1 : 0) : i.type === "number" ? i.value : i.value.trim();
        });
        val.name = tr.querySelector('[data-f="name"]').value;
        const same = (f) => ["salary", "pf", "esi", "ptax", "late_exempt"].includes(f)
          ? Number(val[f] || 0) === Number(orig[f] || 0)
          : String(val[f] ?? "") === String(orig[f] ?? "");
        const changed = !Object.keys(val).every(same);
        if (changed) State.edits[id] = val; else delete State.edits[id];
        tr.classList.toggle("row-dirty", changed);
        tr.querySelector(".exempt-limit")?.classList.toggle("hidden", !val.late_exempt);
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

/* ---------------- import employees from Excel / CSV ---------------- */
$("#importXlsxBtn").onclick = () => {
  if (Object.keys(State.edits).length &&
      !confirm("You have unsaved changes in the table. Importing won't touch them, but to avoid confusion save or discard them first.\n\nImport anyway?")) return;
  $("#importFile").value = "";   // allow re-picking the same file
  $("#importFile").click();
};

$("#importFile").onchange = async (ev) => {
  const file = ev.target.files && ev.target.files[0];
  if (!file) return;
  const btn = $("#importXlsxBtn");
  btn.disabled = true;
  try {
    toast(`Reading ${file.name}…`);
    const data_b64 = await fileToBase64(file);
    const r = await call("import_employees_file", file.name, data_b64);
    const bits = [];
    if (r.added) bits.push(`${r.added} added`);
    if (r.updated) bits.push(`${r.updated} updated`);
    const msg = `Imported from “${r.sheet}”: ${bits.length ? bits.join(", ") : "no changes"} (${r.rows_read} row${r.rows_read === 1 ? "" : "s"} read)`;
    if (r.skipped && r.skipped.length) {
      alert(msg + "\n\nSome rows were skipped:\n\n" +
        r.skipped.map((s) => `Row ${s.row}: ${s.reason}`).join("\n"));
    }
    toast(msg, r.skipped && r.skipped.length ? "err" : "ok", 6000);
    State.payroll = null;          // salaries changed → recompute payroll next time
    await loadEmployees();
  } catch (e) {
    toast("Import failed: " + e.message, "err", 6000);
  } finally {
    btn.disabled = false;
  }
};

// read a File as base64 (no data-URL prefix) for the Python side
function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("Could not read the file."));
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
    reader.readAsDataURL(file);
  });
}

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
      <td class="num ${r.attendance_deduction ? "neg" : ""}" title="${r.leaves} leave(s), ${r.paid_leaves} paid · ${r.leaves - r.paid_leaves} × ${money(r.leave_rate)}${r.lop_days ? ` + ${r.lop_days} LOP` : ""}">${money(r.attendance_deduction)}</td>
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
                                   : r.holiday ? "p-blue"
                                   : r.status === "Late" ? "p-red" : r.status === "Absent" ? "p-red"
                                   : r.status === "Excused" ? "p-amber" : "p-green"}"
                 title="${r.override ? "Admin entry — biometric rules don't apply to this day"
                        : r.holiday ? "Holiday — paid, never counted absent"
                        : r.status === "Absent" ? "No biometric punch — counted as a leave. Use 📅 to mark Sick / Absent / Leave." : ""}">${esc(r.status)}</span></td>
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
  graceMinutes: ["grace_minutes", "num"], lateExemptMin: ["late_exempt_minutes", "num"],
  freeLeaves: ["free_leaves", "num"],
  t1Max: ["leave_tier1_max", "num"], t1Rate: ["leave_tier1_rate", "num"],
  t2Max: ["leave_tier2_max", "num"], t2Rate: ["leave_tier2_rate", "num"],
  t3Div: ["leave_tier3_divisor", "num"],
  lateBlock: ["late_block_days", "num"], latePenalty: ["late_block_penalty", "num"],
  elQuota: ["el_quota", "num"], elPeriod: ["el_quota_period", "text"],
  mlQuota: ["ml_quota", "num"], mlPeriod: ["ml_quota_period", "text"],
  lopDivisor: ["lop_divisor", "num"],
  dbPath: ["db_path", "text"], dbPassword: ["db_password", "text"],
};

function policyLine(c) {
  return `Policy: first ${c.free_leaves} leaves/month paid · then leaves ≤${c.leave_tier1_max} → ₹${c.leave_tier1_rate}/day · ≤${c.leave_tier2_max} → ₹${c.leave_tier2_rate}/day · ` +
         `more → salary ÷ ${c.leave_tier3_divisor}/day · every ${c.late_block_days} late days → ₹${c.late_block_penalty} · ` +
         `morning ${c.morning_entry}, evening ${c.evening_entry}`;
}

async function loadConfig() {
  const c = await call("get_config");
  State.config = c;
  for (const [id, [key]] of Object.entries(POLICY_FIELDS)) $("#" + id).value = c[key] ?? "";
  const offs = new Set((c.weekly_off_days || []).map(Number));
  $$("#weeklyOffDays input[type=checkbox]").forEach((cb) => { cb.checked = offs.has(Number(cb.value)); });
  $("#t2MaxEcho").textContent = c.leave_tier2_max;
  $("#policyLine").textContent = policyLine(c);
  updateExemptEcho();
  if (State.employees) renderEmployees();   // config may arrive after the employee list
  loadHolidays();
}

// which weekday numbers (Mon=0..Sun=6) are ticked as weekly holidays
function readWeeklyOffDays() {
  return $$("#weeklyOffDays input[type=checkbox]:checked").map((cb) => Number(cb.value)).sort((a, b) => a - b);
}
// fill the boxes with factory defaults; nothing changes until Save is clicked
$("#resetPolicyBtn").onclick = async () => {
  try {
    const d = await call("get_default_config");
    for (const [id, [key]] of Object.entries(POLICY_FIELDS)) if (key in d) $("#" + id).value = d[key];
    const offs = new Set((d.weekly_off_days || []).map(Number));
    $$("#weeklyOffDays input[type=checkbox]").forEach((cb) => { cb.checked = offs.has(Number(cb.value)); });
    $("#t2MaxEcho").textContent = d.leave_tier2_max;
    $("#policySaved").textContent = "Defaults filled in — click Save & Recalculate to apply";
  } catch (e) { toast(e.message, "err"); }
};

// rule (e) reads "> N leaves", where N is the limit typed in rule (d)
$("#t2Max").addEventListener("input", () => { $("#t2MaxEcho").textContent = $("#t2Max").value || "?"; });

// live preview of the late-exempt cut-off times while typing in the Policy tab
function updateExemptEcho() {
  const x = exemptInfo({ ...(State.config || {}),
    morning_entry: $("#morningEntry").value || State.config?.morning_entry,
    evening_entry: $("#eveningEntry").value || State.config?.evening_entry },
    $("#lateExemptMin").value);
  $("#exMorning").textContent = x.morning;
  $("#exEvening").textContent = x.evening;
}
["#lateExemptMin", "#morningEntry", "#eveningEntry"].forEach((s) => $(s).addEventListener("input", updateExemptEcho));

$("#savePolicyBtn").onclick = async () => {
  const cfg = { weekly_off_days: readWeeklyOffDays() };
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
    updateExemptEcho();
    if (State.employees) renderEmployees();   // refresh the "till 10:25 AM" hints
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

/* ---------------- live updates: re-read the eSSL .mdb on a timer ---------------- */
// We can't trust the .mdb's modified-time: while eTimeTrackLite holds the database
// open during a sync, Windows may not flush the file's timestamp, so watching it can
// miss new punches until the app restarts. Instead we force an actual re-read of the
// database every few minutes. Each read copies the whole (~250 MB) .mdb, so the
// interval is deliberately generous.
const LIVE_MS = 180000;          // 3 minutes
let liveBusy = false, lastPunchSeen, lastVisibleRefresh = 0;

async function liveTick() {
  if (liveBusy) return;
  liveBusy = true;
  try {
    await call("refresh_now");                               // drop cached reads -> next read hits the live file
    if (await liveRefresh()) toast("New data from eSSL — updated", "ok");
  } catch (e) { /* backend briefly unavailable — try again next round */ }
  finally { liveBusy = false; }
}

// reload everything; return true only when the latest punch actually moved (so an
// idle re-read stays silent)
async function liveRefresh() {
  const s = await refreshStatus();                            // re-syncs employees, updates the last-punch header
  const stamp = s ? `${s.last_punch || ""}|${s.employees || 0}` : null;
  const changed = lastPunchSeen !== undefined && stamp !== null && stamp !== lastPunchSeen;
  if (stamp !== null) lastPunchSeen = stamp;
  // don't redraw the Employees table under someone who is typing in it
  const typing = document.activeElement && document.activeElement.closest("#empTableBody");
  if (!typing) await loadEmployees();
  if (State.payroll) await loadPayroll();                     // keeps search, filter and date
  if (State.drawerId) await openDrawer(State.drawerId);
  return changed;
}

setInterval(liveTick, LIVE_MS);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  const now = Date.now();
  if (now - lastVisibleRefresh < 60000) return;               // at most once a minute on focus
  lastVisibleRefresh = now;
  liveTick();
});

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
    let hol = "";
    if (d.weekly_off) {
      hol = `<div class="lv-holiday">🎉 Weekly holiday (${esc(d.holiday_name || "weekly off")}) — change it in Policy &amp; Leaves.</div>`;
    } else if (d.holiday_marked) {
      hol = `<div class="lv-holiday">🎉 Holiday: <b>${esc(d.holiday_name)}</b>${d.locked ? "" : ' <button id="lvHolToggle" class="btn btn-sm" data-on="0">Remove holiday</button>'}</div>`;
    } else if (!d.locked) {
      hol = `<div class="lv-holiday"><button id="lvHolToggle" class="btn btn-sm" data-on="1">Mark this date a holiday (all staff)</button></div>`;
    }
    $("#lvDayInfo").innerHTML = `${esc(punches)}${ex}${hol}${lock}`;
    const ht = $("#lvHolToggle");
    if (ht) ht.onclick = () => toggleDayHoliday(iso, ht.dataset.on === "1");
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

// mark / unmark this date as an org-wide holiday (affects every employee)
async function toggleDayHoliday(iso, on) {
  let name = "Holiday";
  if (on) {
    name = prompt("Holiday name (e.g. Diwali):", "Holiday");
    if (name === null) return;                 // cancelled
  }
  try {
    await call("set_holiday", iso, name || "Holiday", on);
    toast(on ? `Marked ${iso} a holiday (all staff)` : `Removed holiday ${iso}`, "ok");
    LV.changed = true;
    await loadDay();
    if (typeof loadHolidays === "function") loadHolidays();
    refreshAfterLeaveChange();
  } catch (e) { $("#lvMsg").textContent = e.message; }
}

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

/* ===================================================================== */
/* Holidays manager (Policy & Leaves)                                    */
/* ===================================================================== */
const WDAY = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const fmtHolidayDate = (iso) => `${iso} · ${WDAY[new Date(iso + "T00:00:00").getDay()]}`;

// a holiday was added/removed: refresh the list + any open attendance view
async function afterHolidayChange() {
  State.payroll = null;
  await loadHolidays();
  if ($("#tab-attendance").classList.contains("active") || State.payroll) await loadPayroll();
  if (State.drawerId) await openDrawer(State.drawerId);
}

async function loadHolidays() {
  try {
    const d = await call("list_holidays");
    const list = d.holidays || [];
    const el = $("#holidayList");
    el.innerHTML = list.length ? list.map((h) => `
      <div class="holiday-row" data-date="${esc(h.date)}">
        <span class="hol-date">${esc(fmtHolidayDate(h.date))}</span>
        <span class="hol-name">${esc(h.name)}</span>
        <button class="btn btn-sm btn-danger js-delhol" title="Remove this holiday">✕</button>
      </div>`).join("")
      : `<div class="muted-note" style="padding:8px">No extra holiday dates yet. Weekly offs are set above; use “Add Indian holidays” to preload festivals.</div>`;
    el.querySelectorAll(".js-delhol").forEach((b) => b.onclick = () => removeHoliday(b.closest(".holiday-row").dataset.date));
  } catch (e) { $("#holidayList").innerHTML = `<div class="muted-note">${esc(e.message)}</div>`; }
}

async function removeHoliday(iso) {
  try {
    await call("set_holiday", iso, "", false);
    toast(`Removed holiday ${iso} — recalculating`, "ok");
    await afterHolidayChange();
  } catch (e) { toast(e.message, "err"); }
}

$("#addHolidayBtn").onclick = async () => {
  const iso = $("#holDate").value, name = $("#holName").value.trim();
  if (!iso) { toast("Pick a date for the holiday", "err"); return; }
  try {
    await call("set_holiday", iso, name || "Holiday", true);
    toast(`Added holiday ${iso}`, "ok");
    $("#holDate").value = ""; $("#holName").value = "";
    await afterHolidayChange();
  } catch (e) { toast(e.message, "err"); }
};

$("#seedHolidaysBtn").onclick = async () => {
  if (!confirm("Add the preset Indian national + festival holidays for 2025–2027?\n\nExisting dates are kept. Festival dates are approximate — review and edit them.")) return;
  try {
    const r = await call("seed_indian_holidays");
    toast(`Added ${r.added} holiday${r.added === 1 ? "" : "s"}`, "ok");
    await afterHolidayChange();
  } catch (e) { toast(e.message, "err"); }
};

async function boot() {
  initPickers();
  await Promise.all([refreshStatus(), loadConfig(), loadEmployees()]);
}
apiReady().then(boot);
