"""
payroll_engine.py
=================
Attendance + salary-deduction calculator for Bethune Nursing Home.
Pure functions only (no I/O), so everything here is unit-testable.

ATTENDANCE (single-punch model)
-------------------------------
Most BNH staff punch the biometric terminal once, on arrival. So:
  * Present  = the employee punched at all that day.
  * Late     = time of the day's first punch vs the shift entry time (+ grace).
  * Shift    = Morning if the day has a daytime punch (06:00-16:59),
               otherwise Evening if it has a punch at/after 17:00.
Punches are never paired across midnight, so a next-morning punch can't turn
into a false "late" or "absent".

DEDUCTION POLICY (all values editable in the Policy tab)
--------------------------------------------------------
Leaves = working days in the period with no punch
         (minus paid weekly offs and management-waived days).

  Leave deduction (per month; the first 3 leaves are paid):
    charged = leaves - 3 (never below 0)
    the slab is picked by the month's TOTAL leaves and applies to every charged day:
    leaves <= 4          -> charged x Rs 100     (4 leaves -> 1 x 100)
    leaves 5 .. 7        -> charged x Rs 200     (6 leaves -> 3 x 200)
    leaves  > 7          -> charged x (salary / 30)

  Late deduction:
    every 3 late days    -> Rs 50     i.e. floor(late_days / 3) x 50

  NET AMOUNT = Salary - PF - ESI - P TAX - Attendance deduction - Late deduction
               (never below 0; PF/ESI/P TAX are per-employee amounts from the
               Employees table; advances are entered by hand in the Excel export)
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, date, timedelta
from typing import Iterable


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

DEFAULT_CONFIG = {
    # Database
    "db_path": r"C:\Program Files (x86)\eSSL\eTimeTrackLite\eTimeTrackLite.mdb",
    "db_password": "",

    # Shift entry times (HH:MM, 24h)
    "morning_entry": "09:25",
    "evening_entry": "21:00",

    # Clock windows used to classify a day's punches
    "morning_window": ["06:00", "17:00"],   # daytime punch -> Morning shift
    "evening_window": ["17:00", "23:59"],   # punch >= 17:00 -> Evening shift

    # Attendance
    "grace_minutes": 0,          # minutes after entry time still counted on time
    "debounce_minutes": 5,       # ignore repeat taps within N minutes
    "weekly_off_days": [6],      # weekdays that are paid weekly holidays (Mon=0 … Sun=6)

    # Leave deduction slabs
    "free_leaves": 3,            # first 3 leaves a month are paid; penalty from the 4th
    "leave_tier1_max": 4,       # up to 4 leaves ...
    "leave_tier1_rate": 100,     #   ... Rs 100 per leave day
    "leave_tier2_max": 7,        # 5 to 7 leaves ...
    "leave_tier2_rate": 200,     #   ... Rs 200 per leave day
    "leave_tier3_divisor": 30,   # more than 7 -> salary / 30 per leave day

    # Late penalty
    "late_block_days": 3,        # every 3 late days ...
    "late_block_penalty": 50,    #   ... Rs 50
    "late_exempt_minutes": 60,   # late-exempt staff: late only this long after entry

    # Leave quotas (EL / ML), leave year = calendar year
    "el_quota": 12,              # Earned Leave days ...
    "el_quota_period": "annual", #   ... per "annual" (granted 1 Jan) or "monthly" (accrues)
    "ml_quota": 12,              # Medical Leave days ...
    "ml_quota_period": "annual",
    "lop_divisor": 30,           # 1 day Loss of Pay = salary / 30
}


def merge_config(user_cfg: dict | None) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if user_cfg:
        cfg.update({k: v for k, v in user_cfg.items() if v is not None})
    return cfg


# --------------------------------------------------------------------------- #
# Time helpers
# --------------------------------------------------------------------------- #

def _hhmm_to_minutes(hhmm: str) -> int:
    h, m = str(hhmm).strip().split(":")[:2]
    return int(h) * 60 + int(m)


def _minutes_of_day(dt: datetime) -> int:
    return dt.hour * 60 + dt.minute


def _fmt_time(dt: datetime | None) -> str:
    return dt.strftime("%H:%M") if dt else ""


# --------------------------------------------------------------------------- #
# Data structures
# --------------------------------------------------------------------------- #

@dataclass
class DaySession:
    """One resolved duty for one employee on one calendar day."""
    duty_date: date
    shift: str                     # "Morning" | "Evening"
    check_in: datetime | None
    check_out: datetime | None
    late_minutes: int = 0
    is_late: bool = False
    waived: bool = False           # management "Excuse / Waive"
    override: str | None = None    # admin day entry label (replaces biometric rules)
    holiday: bool = False          # weekly off or public holiday (paid, not a leave)

    def status(self) -> str:
        if self.override:
            return self.override
        if self.holiday:
            return "Holiday"
        if self.waived:
            return "Excused"
        return "Late" if self.is_late else "On Time"

    def to_row(self) -> dict:
        return {
            "date": self.duty_date.isoformat(),
            "shift": self.shift,
            "check_in": _fmt_time(self.check_in),
            "check_out": _fmt_time(self.check_out),
            "late_minutes": self.late_minutes,
            "is_late": bool(self.is_late and not self.waived and not self.override and not self.holiday),
            "waived": self.waived,
            "override": self.override,
            "holiday": self.holiday,
            "status": self.status(),
        }


@dataclass
class EmployeePayroll:
    employee_id: str
    name: str
    salary: float
    present_days: int              # ATTENDANCE
    leaves: int
    paid_leaves: int               # of those, free (first N per month)
    late_count: int
    waived_days: int
    leave_rate: float              # Rs per leave day under the slab that applied
    attendance_deduction: float    # leave slabs + Loss of Pay
    late_deduction: float          # every N late days -> Rs X
    leave_slab_deduction: float    # biometric leaves x slab rate
    lop_days: float                # from admin entries (Absent / Sick without ML / ...)
    lop_deduction: float           # lop_days x salary / lop_divisor
    override_days: int             # days decided by an admin entry
    pf: float                      # from the Employees table
    esi: float
    ptax: float
    total_deduction: float         # pf + esi + ptax + attendance + late
    net_amount: float              # salary - total_deduction (advance is manual, in Excel)
    sessions: list[DaySession] = field(default_factory=list)
    override_labels: dict = field(default_factory=dict)   # iso date -> label
    period_start: date | None = None                      # first day of the period
    period_cutoff: date | None = None                     # last day counted (cutoff)
    waived_dates: set = field(default_factory=set)        # all of this employee's waived iso dates
    holiday_dates: set = field(default_factory=set)       # period iso dates that are holidays (weekly off / public)

    def to_summary(self) -> dict:
        return {k: v for k, v in asdict(self).items()
                if k not in ("sessions", "override_labels", "period_start",
                             "period_cutoff", "waived_dates", "holiday_dates")}

    def daily_rows(self, include_absent: bool = False, descending: bool = False) -> list[dict]:
        """One row per day. By default (Excel) only punch + admin-entry days, oldest
        first. With include_absent, every day in the period with no punch and no entry
        is shown as 'Absent' ('Excused' if waived) so an admin can mark it."""
        rows = [s.to_row() for s in self.sessions]
        seen = {r["date"] for r in rows}
        # admin-entry days with no punch still get a row
        for iso, label in self.override_labels.items():
            if iso not in seen:
                rows.append({"date": iso, "shift": "—", "check_in": "", "check_out": "",
                             "late_minutes": 0, "is_late": False, "waived": False,
                             "override": label, "status": label})
                seen.add(iso)
        # fill in no-punch, no-entry days: Holiday > Excused (waived) > Absent
        if include_absent and self.period_start and self.period_cutoff:
            d = self.period_start
            while d <= self.period_cutoff:
                iso = d.isoformat()
                if iso not in seen:
                    holiday = iso in self.holiday_dates
                    waived = iso in self.waived_dates
                    status = "Holiday" if holiday else "Excused" if waived else "Absent"
                    rows.append({"date": iso, "shift": "—", "check_in": "", "check_out": "",
                                 "late_minutes": 0, "is_late": False, "waived": waived,
                                 "override": None, "holiday": holiday, "status": status})
                d += timedelta(days=1)
        return sorted(rows, key=lambda r: r["date"], reverse=descending)


# --------------------------------------------------------------------------- #
# Punch -> daily sessions
# --------------------------------------------------------------------------- #

def _debounce(punches: list[datetime], minutes: int) -> list[datetime]:
    """Drop punches within `minutes` of the previously kept punch."""
    if not punches:
        return []
    kept = [punches[0]]
    gap = timedelta(minutes=minutes)
    for p in punches[1:]:
        if p - kept[-1] >= gap:
            kept.append(p)
    return kept


def late_exempt_minutes(cfg: dict) -> int:
    """Minutes after shift entry a late-exempt employee may arrive before counting late."""
    v = cfg.get("late_exempt_minutes")
    return max(0, int(60 if v is None or v == "" else v))


def detect_sessions(punches: Iterable[datetime], cfg: dict) -> list[DaySession]:
    """Resolve raw punches into one session per calendar day."""
    morning_entry = _hhmm_to_minutes(cfg["morning_entry"])
    evening_entry = _hhmm_to_minutes(cfg["evening_entry"])
    grace = int(cfg.get("grace_minutes", 0) or 0)
    evening_start = _hhmm_to_minutes(cfg["evening_window"][0])   # 17:00
    morning_start = _hhmm_to_minutes(cfg["morning_window"][0])   # 06:00

    punches = _debounce(sorted(set(punches)), int(cfg.get("debounce_minutes", 5) or 0))

    by_date: dict[date, list[datetime]] = {}
    for p in punches:
        by_date.setdefault(p.date(), []).append(p)

    sessions: list[DaySession] = []
    for d, day in by_date.items():
        day.sort()
        daytime = [p for p in day if _minutes_of_day(p) < evening_start]
        evening = [p for p in day if _minutes_of_day(p) >= evening_start]

        if daytime:
            shift, entry = "Morning", morning_entry
            in_window = [p for p in daytime if _minutes_of_day(p) >= morning_start]
            check_in = min(in_window or daytime)
            # a pre-dawn-only punch (e.g. 05:30) is on time, not "20 hours late"
            late = max(0, _minutes_of_day(check_in) - entry) if in_window else 0
        else:
            shift, entry = "Evening", evening_entry
            check_in = min(evening)
            late = max(0, _minutes_of_day(check_in) - entry)

        last = max(day)
        sessions.append(DaySession(
            duty_date=d, shift=shift,
            check_in=check_in, check_out=last if last > check_in else None,
            late_minutes=late, is_late=late > grace,
        ))

    sessions.sort(key=lambda s: s.duty_date)
    return sessions


# --------------------------------------------------------------------------- #
# Deduction rules
# --------------------------------------------------------------------------- #

def leave_rate(leaves: int, salary: float, cfg: dict) -> float:
    """Rs per leave day under the slab that this many leaves falls into."""
    if leaves <= 0:
        return 0.0
    if leaves <= int(cfg["leave_tier1_max"]):
        return float(cfg["leave_tier1_rate"])
    if leaves <= int(cfg["leave_tier2_max"]):
        return float(cfg["leave_tier2_rate"])
    divisor = float(cfg.get("leave_tier3_divisor") or 30)
    return float(salary) / divisor


def late_penalty(late_count: int, cfg: dict) -> float:
    block = max(1, int(cfg["late_block_days"]))
    return float((late_count // block) * float(cfg["late_block_penalty"]))


# --------------------------------------------------------------------------- #
# Monthly payroll
# --------------------------------------------------------------------------- #

def compute_employee_payroll(
    employee: dict,
    punches: list[datetime],
    cfg: dict,
    month: int,
    year: int,
    cutoff_day: int,
    waived_dates: set[str] | None = None,
    overrides: dict[str, dict] | None = None,
    holiday_dates: set[str] | None = None,
) -> EmployeePayroll:
    """
    employee:  {employee_id, name, salary, pf, esi, ptax}
    punches:   this employee's raw punch datetimes (any range; filtered here)
    overrides: admin day entries {iso_date: entry} (see leave_engine.py)
    Period:    day 1 .. cutoff_day of month/year.

    Override priority: a day with an admin entry is decided ONLY by that entry
    (its LOP, if any). It is removed from the biometric leave count and its
    late punch is ignored, so nothing is charged twice. All other days use the
    biometric rules as before.
    """
    from leave_engine import describe   # local import keeps the engines independent

    waived_dates = waived_dates or set()
    overrides = overrides or {}
    salary = float(employee.get("salary") or 0)
    start, cutoff = date(year, month, 1), date(year, month, cutoff_day)

    # admin entries inside the period
    period_overrides = {iso: e for iso, e in overrides.items()
                        if start <= date.fromisoformat(iso) <= cutoff}
    override_dates = {date.fromisoformat(iso) for iso in period_overrides}

    # holidays in the period = stored holidays + the configured weekly-off weekdays,
    # all paid and never counted as a leave (org-wide, same for every employee)
    weekly_off_days = set(cfg.get("weekly_off_days") or [])
    holiday_set = {hd for iso in (holiday_dates or set())
                   for hd in [date.fromisoformat(iso)] if start <= hd <= cutoff}
    d = start
    while d <= cutoff:
        if d.weekday() in weekly_off_days:
            holiday_set.add(d)
        d += timedelta(days=1)
    holiday_iso = {d.isoformat() for d in holiday_set}

    month_punches = [p for p in punches if start <= p.date() <= cutoff]
    sessions = detect_sessions(month_punches, cfg)
    for s in sessions:
        iso = s.duty_date.isoformat()
        if iso in waived_dates:
            s.waived = True
        if s.duty_date in holiday_set:
            s.holiday = True
        if iso in period_overrides:
            s.override = describe(period_overrides[iso])

    # per-employee late exemption: extra allowance past the shift entry time
    # (default 60 min: morning 09:25 -> late after 10:25, evening 21:00 -> after 22:00)
    if employee.get("late_exempt"):
        allowance = max(int(cfg.get("grace_minutes", 0) or 0), late_exempt_minutes(cfg))
        for s in sessions:
            s.is_late = s.late_minutes > allowance

    present_days = len({s.duty_date for s in sessions})            # ATTENDANCE (raw punches)
    bio_sessions = [s for s in sessions if s.duty_date not in override_dates]
    bio_present = {s.duty_date for s in bio_sessions}
    # a holiday never incurs a late penalty, even when worked
    late_count = sum(1 for s in bio_sessions if s.is_late and not s.waived and not s.holiday)

    # classify each day in the period: a LEAVE is a day that is not an admin entry,
    # not worked, not a holiday, and not excused (waived)
    leaves = waived_absent = 0
    d = start
    while d <= cutoff:
        if not (d in override_dates or d in bio_present or d in holiday_set):
            if d.isoformat() in waived_dates:
                waived_absent += 1
            else:
                leaves += 1
        d += timedelta(days=1)

    paid_leaves = min(leaves, max(0, int(cfg.get("free_leaves", 0) or 0)))
    rate = leave_rate(leaves, salary, cfg)          # slab picked by total leaves
    slab_ded = round((leaves - paid_leaves) * rate, 2)
    lop_days = round(sum(float(e.get("lop") or 0) for e in period_overrides.values()), 2)
    lop_ded = round(lop_days * salary / float(cfg.get("lop_divisor") or 30), 2)
    att_ded = round(slab_ded + lop_ded, 2)
    late_ded = round(late_penalty(late_count, cfg), 2)
    pf = float(employee.get("pf") or 0)
    esi = float(employee.get("esi") or 0)
    ptax = float(employee.get("ptax") or 0)
    total = round(pf + esi + ptax + att_ded + late_ded, 2)
    net = max(0.0, round(salary - total, 2))

    return EmployeePayroll(
        employee_id=str(employee.get("employee_id", "")),
        name=employee.get("name", ""),
        salary=round(salary, 2),
        present_days=present_days,
        leaves=leaves,
        paid_leaves=paid_leaves,
        late_count=late_count,
        waived_days=waived_absent,
        leave_rate=round(rate, 2),
        attendance_deduction=att_ded,
        late_deduction=late_ded,
        leave_slab_deduction=slab_ded,
        lop_days=lop_days,
        lop_deduction=lop_ded,
        override_days=len(override_dates),
        pf=pf, esi=esi, ptax=ptax,
        total_deduction=total,
        net_amount=net,
        sessions=sessions,
        override_labels={iso: describe(e) for iso, e in period_overrides.items()},
        period_start=start,
        period_cutoff=cutoff,
        waived_dates=set(waived_dates),
        holiday_dates=holiday_iso,
    )


def build_kpis(rows: list[EmployeePayroll]) -> dict:
    return {
        "total_staff": len(rows),
        "total_salary": round(sum(r.salary for r in rows), 2),
        "total_deductions": round(sum(r.total_deduction for r in rows), 2),
        "net_total_payable": round(sum(r.net_amount for r in rows), 2),
    }


# --------------------------------------------------------------------------- #
# Self-test
# --------------------------------------------------------------------------- #

if __name__ == "__main__":
    cfg = merge_config(None)

    # slabs: salary 30000
    assert leave_rate(0, 30000, cfg) == 0
    assert leave_rate(3, 30000, cfg) == 100      # <=4  -> 100/day
    assert leave_rate(4, 30000, cfg) == 100
    assert leave_rate(5, 30000, cfg) == 200      # 5-7  -> 200/day
    assert leave_rate(7, 30000, cfg) == 200
    assert leave_rate(8, 30000, cfg) == 1000     # >7   -> 30000/30
    # late: every 3 -> 50
    assert late_penalty(2, cfg) == 0
    assert late_penalty(3, cfg) == 50
    assert late_penalty(7, cfg) == 100

    # shifts
    D = lambda h, m, day=1: datetime(2026, 11, day, h, m)  # noqa: E731
    s = detect_sessions([D(9, 40)], cfg)[0]
    assert s.shift == "Morning" and s.is_late and s.late_minutes == 15
    s = detect_sessions([D(21, 10)], cfg)[0]
    assert s.shift == "Evening" and s.is_late
    s = detect_sessions([D(5, 30)], cfg)[0]
    assert s.shift == "Morning" and not s.is_late

    # Weekly offs are now actual dates, not a count. Turn them off for the plain
    # arithmetic tests below, then test holidays on their own.
    cfg0 = merge_config({"weekly_off_days": []})

    # full month: 10 days elapsed, punched 6 days (1-3 late), no holidays
    emp = {"employee_id": "53", "name": "Test", "salary": 30000, "pf": 1800, "esi": 0, "ptax": 200}
    punches = [D(10, 0, d) for d in (1, 2, 3)] + [D(9, 0, d) for d in (4, 5, 6)]
    pr = compute_employee_payroll(emp, punches, cfg0, 11, 2026, 10)
    # present 6 -> leaves = days 7,8,9,10 = 4 -> first 3 paid -> 1 x 100 = 100 ; 3 lates -> 50
    assert pr.leaves == 4 and pr.paid_leaves == 3 and pr.attendance_deduction == 100, pr
    assert pr.late_count == 3 and pr.late_deduction == 50, pr
    assert pr.net_amount == 30000 - 1800 - 200 - 100 - 50, pr          # 27850

    # first 3 leaves paid, penalty from the 4th (slab picked by total leaves)
    def leave_ded(n_leaves, salary=30000):
        # 14 days elapsed, no weekly offs -> leaves = 14 - present
        ps = [D(8, 0, d) for d in range(1, 14 - n_leaves + 1)]
        return compute_employee_payroll({"employee_id": "x", "salary": salary}, ps, cfg0,
                                        11, 2026, 14).leave_slab_deduction
    assert leave_ded(3) == 0          # 3 leaves  -> all paid
    assert leave_ded(4) == 100        # 4 leaves  -> 1 x 100
    assert leave_ded(5) == 400        # 5 leaves  -> 2 x 200
    assert leave_ded(7) == 800        # 7 leaves  -> 4 x 200
    assert leave_ded(8) == 5000       # 8 leaves  -> 5 x 30000/30
    # the arithmetic tests below were written without free leaves
    cfg0 = merge_config({"weekly_off_days": [], "free_leaves": 0})
    # --- admin overrides: priority + no double penalty ---
    # punches days 1-6, days 1-3 late; admin: day 2 Absent (punched!), day 8 Sick (no punch)
    ov = {"2026-11-02": {"date": "2026-11-02", "status": "absent", "lop": 1.0, "charge": "LOP"},
          "2026-11-08": {"date": "2026-11-08", "status": "sick", "ml_used": 1.0, "lop": 0.0, "charge": "ML"}}
    emp2 = {"employee_id": "9", "name": "T", "salary": 30000}
    pr = compute_employee_payroll(emp2, punches, cfg0, 11, 2026, 10, overrides=ov)
    # present 1,3,4,5,6 ; overrides 2,8 -> leaves = days 7,9,10 = 3 -> 3 x 100 = 300
    # lates: days 1 and 3 (day 2 ignored) -> 0 penalty ; LOP 1 day (day 2) = 1000 -> att 1300
    assert pr.leaves == 3 and pr.leave_slab_deduction == 300, pr
    assert pr.late_count == 2 and pr.late_deduction == 0, pr
    assert pr.lop_days == 1 and pr.lop_deduction == 1000 and pr.attendance_deduction == 1300, pr
    rows = {r["date"]: r for r in pr.daily_rows()}
    assert rows["2026-11-02"]["status"] == "Absent (LOP)" and not rows["2026-11-02"]["is_late"]
    assert rows["2026-11-08"]["status"] == "Sick (ML)" and rows["2026-11-08"]["shift"] == "—"

    # --- per-employee late exemption: on time up to 60 min after entry ---
    emp3 = {"employee_id": "5", "name": "Exempt", "salary": 30000, "late_exempt": 1}
    pr3 = compute_employee_payroll(emp3, punches, cfg0, 11, 2026, 10)  # days 1-3 at 10:00 (35 min)
    assert pr3.late_count == 0 and pr3.late_deduction == 0, pr3
    assert all(not r["is_late"] for r in pr3.daily_rows()), pr3.daily_rows()
    # past the limit the exempt person IS late: morning 09:25 -> after 10:25, evening 21:00 -> after 22:00
    ex = [D(10, 25, 1), D(10, 26, 2), D(10, 40, 3), D(21, 59, 4), D(22, 1, 5), D(22, 30, 6)]
    prx = compute_employee_payroll(emp3, ex, cfg0, 11, 2026, 10)
    lates = {r["date"][-2:] for r in prx.daily_rows() if r["is_late"]}
    assert lates == {"02", "03", "05", "06"}, lates
    assert prx.late_count == 4 and prx.late_deduction == 50, prx        # 4 late -> 1 block of 3
    # the limit is a setting (days 1-3 of `punches` are 10:00 = 35 min after 09:25)
    assert compute_employee_payroll(emp3, punches, merge_config({**cfg0, "late_exempt_minutes": 40}),
                                    11, 2026, 10).late_count == 0
    assert compute_employee_payroll(emp3, punches, merge_config({**cfg0, "late_exempt_minutes": 30}),
                                    11, 2026, 10).late_count == 3
    # a normal (not exempt) employee is still late at 10:00
    assert compute_employee_payroll({**emp3, "late_exempt": 0}, punches, cfg0, 11, 2026, 10).late_count == 3

    # --- include_absent + descending: every no-punch day shows, newest first ---
    full = pr3.daily_rows(include_absent=True, descending=True)
    assert full[0]["date"] > full[-1]["date"], full                   # newest first
    assert len(full) == 10, full                                       # days 1..10 all present
    assert full[-1]["date"] == "2026-11-01"                            # day 1 last (oldest)
    absent = {r["date"]: r for r in full}
    assert absent["2026-11-07"]["status"] == "Absent" and absent["2026-11-07"]["shift"] == "—"

    # --- holidays: weekly off (Sunday) + an explicit public holiday ---
    # Nov 2026 Sundays = 1, 8, 15, 22, 29 ; cfg weekly_off_days defaults to [6] (Sunday)
    emp4 = {"employee_id": "6", "name": "H", "salary": 30000}
    p4 = [D(9, 0, d) for d in (2, 3, 4, 5, 6, 7)]                      # worked Mon-Sat days 2-7
    pr4 = compute_employee_payroll(emp4, p4, cfg, 11, 2026, 10, holiday_dates={"2026-11-07"})
    hr = {r["date"]: r for r in pr4.daily_rows(include_absent=True)}
    assert hr["2026-11-01"]["status"] == "Holiday" and hr["2026-11-08"]["status"] == "Holiday", hr
    assert hr["2026-11-07"]["status"] == "Holiday" and not hr["2026-11-07"]["is_late"], hr["2026-11-07"]
    # leaves = no-punch, non-holiday days: only 9 and 10 (1,8 are Sundays) = 2
    assert pr4.leaves == 2, pr4
    # a late punch on a Sunday is never counted late
    pr5 = compute_employee_payroll(emp4, [D(10, 0, 1)], cfg, 11, 2026, 1)   # day 1 = Sunday
    assert pr5.late_count == 0 and pr5.sessions[0].holiday, pr5
    print("payroll_engine self-test OK:", pr.to_summary())
