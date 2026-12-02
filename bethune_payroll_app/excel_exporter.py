"""
excel_exporter.py
=================
Salary export (OpenPyXL). Two tabs:

  * "Attendance & Payroll" -> exactly the app's columns:
        Employee ID | Name | ATTENDANCE | ADV | ADV DEDUCTION | ADV BALANCE |
        PF | ESI | P TAX | ATTENDANCE DEDUCTION | LATE DEDUCTION | NET AMOUNT
     ADV / ADV DEDUCTION / ADV BALANCE are left empty (shaded) for manual
     entry. NET AMOUNT is a live formula:
        salary - ADV DEDUCTION - PF - ESI - P TAX - ATTENDANCE DED - LATE DED
     so typing an advance deduction (or correcting any deduction) updates it.
  * "Daily Attendance" -> every day's punch behind the deductions.
"""

from __future__ import annotations

from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

_NAVY = "1F3A5F"
_HEAD_FILL = PatternFill("solid", fgColor=_NAVY)
_MANUAL_FILL = PatternFill("solid", fgColor="FFF6DA")
_HEAD_FONT = Font(color="FFFFFF", bold=True, size=10)
_MANUAL_HEAD = Font(color="7A5B00", bold=True, size=10)
_TITLE = Font(color=_NAVY, bold=True, size=14)
_SUB = Font(color="555555", size=9, italic=True)
_MONEY = "#,##0"
_RED = Font(color="B00020", bold=True)
_GREEN = Font(color="1B7F3B", bold=True)
_THIN = Side(style="thin", color="D0D0D0")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_C = Alignment(horizontal="center", vertical="center")
_L = Alignment(horizontal="left", vertical="center")
_R = Alignment(horizontal="right", vertical="center")

HEADERS = ["Employee ID", "Name", "ATTENDANCE", "ADV", "ADV DEDUCTION",
           "ADV BALANCE", "PF", "ESI", "P TAX", "ATTENDANCE DEDUCTION",
           "LATE DEDUCTION", "NET AMOUNT"]
MANUAL_COLS = (4, 5, 6)          # ADV, ADV DEDUCTION, ADV BALANCE
MONEY_COLS = (4, 5, 6, 7, 8, 9, 10, 11, 12)


def policy_text(cfg: dict) -> str:
    return (f"Policy: morning {cfg['morning_entry']}, evening {cfg['evening_entry']} · "
            f"first {cfg.get('free_leaves', 0)} leaves/month paid, then "
            f"leaves ≤{cfg['leave_tier1_max']} → ₹{cfg['leave_tier1_rate']}/day · "
            f"≤{cfg['leave_tier2_max']} → ₹{cfg['leave_tier2_rate']}/day · "
            f">{cfg['leave_tier2_max']} → salary/{cfg['leave_tier3_divisor']} per day · "
            f"every {cfg['late_block_days']} late days → ₹{cfg['late_block_penalty']} · "
            f"late-exempt staff late only {cfg.get('late_exempt_minutes', 60)} min after entry")


def _autofit(ws, max_width=34):
    for col in ws.columns:
        width = max((len(str(c.value)) for c in col
                     if c.value is not None and not str(c.value).startswith("=")), default=0)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(max(width + 2, 10), max_width)


def export_payout(path, rows, month, year, daily_logs=None, cfg=None,
                  org_name="Bethune Nursing Home", cutoff_day=None):
    """rows: EmployeePayroll.to_summary() dicts. daily_logs: {employee_id: [day rows]}."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Attendance & Payroll"
    ws.sheet_view.showGridLines = False

    period = datetime(year, month, 1).strftime("%B %Y")
    if cutoff_day:
        period += f" (days 1–{cutoff_day})"
    ws.cell(row=1, column=1, value=org_name).font = _TITLE
    ws.cell(row=2, column=1,
            value=f"Attendance & Payroll — {period}   ·   generated {datetime.now():%d-%m-%Y %H:%M}").font = _SUB
    if cfg:
        ws.cell(row=3, column=1, value=policy_text(cfg)).font = _SUB

    H = 5
    for col, text in enumerate(HEADERS, start=1):
        c = ws.cell(row=H, column=col, value=text)
        manual = col in MANUAL_COLS
        c.fill = _MANUAL_FILL if manual else _HEAD_FILL
        c.font = _MANUAL_HEAD if manual else _HEAD_FONT
        c.alignment, c.border = Alignment(horizontal="center", vertical="center", wrap_text=True), _BORDER
    ws.row_dimensions[H].height = 30

    first = H + 1
    r = H
    for row in rows:
        r += 1
        values = {1: row["employee_id"], 2: row["name"], 3: row["present_days"],
                  4: None, 5: None, 6: None,
                  7: row["pf"], 8: row["esi"], 9: row["ptax"],
                  10: row["attendance_deduction"], 11: row["late_deduction"]}
        for col, v in values.items():
            c = ws.cell(row=r, column=col, value=v)
            c.border = _BORDER
            c.alignment = _L if col == 2 else (_R if col in MONEY_COLS else _C)
            if col in MONEY_COLS:
                c.number_format = _MONEY
            if col in MANUAL_COLS:
                c.fill = _MANUAL_FILL
            if col in (10, 11) and (v or 0) > 0:
                c.font = _RED
        salary = row["salary"]
        net = ws.cell(row=r, column=12,
                      value=f"=MAX(0,{salary:g}-E{r}-G{r}-H{r}-I{r}-J{r}-K{r})")
        net.number_format, net.alignment, net.border, net.font = _MONEY, _R, _BORDER, _GREEN
    last = max(r, first)

    r += 1
    ws.cell(row=r, column=2, value="TOTAL").font = Font(bold=True)
    for col in MONEY_COLS:
        L = get_column_letter(col)
        c = ws.cell(row=r, column=col, value=f"=SUM({L}{first}:{L}{last})")
        c.number_format, c.font, c.alignment, c.border = _MONEY, Font(bold=True), _R, _BORDER
    ws.cell(row=r + 2, column=2,
            value="Shaded ADV columns are for manual entry — NET AMOUNT subtracts "
                  "ADV DEDUCTION automatically.").font = _SUB
    _autofit(ws)
    ws.column_dimensions["B"].width = 28
    ws.freeze_panes = ws.cell(row=first, column=3)

    # ---- Daily Attendance ----
    ws2 = wb.create_sheet("Daily Attendance")
    ws2.sheet_view.showGridLines = False
    ws2.cell(row=1, column=1, value=f"{org_name} — Daily Attendance — {period}").font = _TITLE
    for col, text in enumerate(["Employee ID", "Name", "Date", "Shift", "Check-In",
                                "Check-Out", "Minutes Late", "Status"], start=1):
        c = ws2.cell(row=3, column=col, value=text)
        c.fill, c.font, c.alignment, c.border = _HEAD_FILL, _HEAD_FONT, _C, _BORDER
    names = {x["employee_id"]: x["name"] for x in rows}
    ar = 3
    for eid, logs in (daily_logs or {}).items():
        for d in logs:
            ar += 1
            vals = [eid, names.get(eid, ""), d["date"], d["shift"], d["check_in"],
                    d["check_out"], d["late_minutes"], d["status"]]
            for col, v in enumerate(vals, start=1):
                c = ws2.cell(row=ar, column=col, value=v)
                c.border, c.alignment = _BORDER, (_L if col == 2 else _C)
                if col == 8 and v == "Late":
                    c.font = _RED
    _autofit(ws2)
    ws2.freeze_panes = ws2.cell(row=4, column=1)

    wb.save(path)
    return path


if __name__ == "__main__":
    import os, tempfile
    from openpyxl import load_workbook
    from payroll_engine import merge_config
    rows = [{"employee_id": "53", "name": "G MARIYAMMA", "salary": 15000, "present_days": 20,
             "pf": 1800, "esi": 113, "ptax": 150,
             "attendance_deduction": 300, "late_deduction": 50}]
    logs = {"53": [{"date": "2026-11-02", "shift": "Morning", "check_in": "09:40",
                    "check_out": "", "late_minutes": 15, "status": "Late"}]}
    out = os.path.join(tempfile.gettempdir(), "_bnh_export_test.xlsx")
    export_payout(out, rows, 11, 2026, logs, merge_config(None), cutoff_day=16)
    ws = load_workbook(out)["Attendance & Payroll"]
    assert [c.value for c in ws[5]] == HEADERS, [c.value for c in ws[5]]
    assert ws["L6"].value == "=MAX(0,15000-E6-G6-H6-I6-J6-K6)", ws["L6"].value
    assert ws["D6"].value is None and ws["E6"].value is None and ws["F6"].value is None
    print("excel_exporter self-test OK ->", out)
