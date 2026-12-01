# Bethune Nursing Home — Attendance & Payroll

Reads biometric punches from the eSSL **eTimeTrackLite** database (`.mdb`,
read-only) and calculates monthly salary deductions for leaves and late days.
Employees, salaries, waivers and the policy live in a local **SQLite** file that
the app creates automatically.

## Run it

```bash
cd bethune_payroll_app
.venv/bin/python server.py        # opens http://127.0.0.1:8765 in your browser
```

**Login:** the browser asks for a username and password (Basic Authentication).
First run: `admin` / `admin` — change it in **Policy & Leaves → Other settings → Users**,
where you can also add more users. The logged-in name shows top-right.

First-time setup on a new machine:

```bash
brew install mdbtools                       # macOS only (reads the .mdb)
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Desktop window instead of the browser: `.venv/bin/python main.py`.
Windows executable: run `build_windows.bat` on a Windows PC -> `dist\BethunePayroll.exe`.
Full Windows setup, build steps and known issues: see `../CLAUDE.md`.

## Where the data lives

| Data | Stored in |
|---|---|
| Employees (ID, Name, Salary, Bank Account, PF, ESI, P TAX) | SQLite `employees` table |
| Excused days (waivers) | SQLite `waivers` table |
| Leave / day entries (Sick, Absent, Partially Absent, Compensatory Off) | SQLite `leave_entries` table |
| Paid (locked) months | SQLite `payroll_locks` table |
| Policy settings + `.mdb` path | SQLite `config` table |
| App logins (hashed passwords) | SQLite `users` table |
| Punches (timestamps) | eSSL `.mdb`, read-only |

SQLite file: `%APPDATA%\BethunePayroll\bethune_store.sqlite` (Windows) or
`~/.config/BethunePayroll/bethune_store.sqlite` (macOS). Back it up by copying
that one file.

## The three tabs

**Header:** logged-in user, and **Last punch synced** — the newest punch in the
eSSL database and how many days ago it was (green today, amber 1 day, red older).
Hover the ⓘ: sync the device in eTimeTrackLite before calculating.

**Live updates:** the page checks the `.mdb` every 20 seconds (just its modified time,
no database read). When eTimeTrackLite saves new punches or employees, the page reloads
its data by itself within about half a minute — no refresh button.

1. **Employees & Salaries** — Employee ID, Name, Salary (required), Bank Account
   (optional), PF, ESI, P TAX, eSSL status. Name and money cells are editable in
   place; changed rows turn yellow and **Save Changes** writes them to SQLite.
   The Employee ID is the eSSL Employee Code and is read-only.
2. **Attendance & Payroll** — Employee ID, Name, ATTENDANCE, ADV, ADV DEDUCTION,
   ADV BALANCE, PF, ESI, P TAX, ATTENDANCE DEDUCTION, LATE DEDUCTION, NET AMOUNT,
   plus a **📅 Mark** button per row (leave / absence pop-up). The three ADV columns
   are left empty for manual entry in the exported Excel (NET AMOUNT there
   subtracts ADV DEDUCTION automatically). Click a row for daily punches;
   **Waive** excuses a day; 📅 on a day marks leave for that date.
3. **Policy & Leaves** — (a) morning shift entry, (b) evening shift entry,
   (c) first 3 leaves a month paid, (d) up to 4 leaves ₹100/day, (e) up to 7 leaves ₹200/day, (f) more than 7
   leaves salary ÷ 30 per day, (g) every 3 late days ₹50. Under *Other settings*:
   grace minutes, paid weekly offs, `.mdb` path, Users.

## Employees are synced from eSSL

There is no Add / Import any more: eTimeTrackLite is the master list. Whenever the
`.mdb` changes the app compares employee codes:

| In eSSL | What the app does |
|---|---|
| New employee code | Added, salary blank (shown red "required") — fill it in |
| Still there | Nothing changes. The name follows eSSL only if it was never edited here |
| Deleted (or "del_") | Marked **Removed** — salary + leave history kept, still paid for the days they punched; a **Delete** button appears |
| Came back | Marked active again with all their old data |
| Code changed | Seen as one removed + one new employee (move the salary across) |

Salary, bank account, PF, ESI, P TAX, leave entries and waivers are never touched
by a sync, and a failed or empty read of the `.mdb` changes nothing.

## Leave: EL, ML, Compensatory Off

**📅 Mark** on an Attendance & Payroll row (or 📅 on a day in the daily view) opens
**Mark Leave or Absence**: the person's EL / ML / Compensatory Off balances, the
date being marked, the biometric punches on that date, and four choices.
Saving recalculates the Attendance & Payroll sheet straight away.

| Status | Balance | Pay |
|---|---|---|
| **Sick** | ML −1.0 | paid — or **1.0 LOP** (with a warning) if ML is 0 |
| **Absent** | none, or EL −1.0 | **1.0 LOP**, or paid from EL (LOP + warning if EL < 1) |
| **Partially Absent** (first / second half) | EL −0.5 or ML −0.5 | paid — or **0.5 LOP** if you pick LOP, or if that balance is 0 (warning) |
| **Compensatory Off** | Credit +1.0 / Redeem −1.0 | paid (redeem is refused with no balance) |

Plus optional remarks.

* **Quotas** (Policy & Leaves tab → Leave Quotas): EL and ML days per **year** (granted 1 Jan)
  or per **month** (builds up). Leave year = Jan–Dec. Compensatory Off has no quota.
* **Balances are always recalculated from the entries**, so editing or removing an
  entry gives the EL / ML / Compensatory Off back automatically. All balances are listed in
  the Policy & Leaves tab.
* **Override priority:** a day with an entry ignores the biometric rules for that
  day — no late penalty and not counted as a biometric leave — and only its LOP
  (if any) is charged. Every other day uses the biometric rules as before.
* **LOP** = salary ÷ 30 per LOP day (editable), added into ATTENDANCE DEDUCTION.
* **Paid months:** Attendance & Payroll tab → **🔒 Mark month as paid** locks that month; its
  entries and waivers can't be added, changed or removed until it's unlocked.

## Calculation

```
ATTENDANCE            = days with at least one punch
Late day              = first punch after shift entry time (+ grace)
Leaves                = days WITHOUT a leave entry - their attendance - paid weekly offs - waived days
ATTENDANCE DEDUCTION  = (leaves - 3 paid leaves, min 0) x rate
                        (rate picked by total leaves: <=4 -> 100, <=7 -> 200, >7 -> salary/30)
                        + LOP days x salary/30   (LOP from leave entries)
LATE DEDUCTION        = floor(late days / 3) x 50
NET AMOUNT            = salary - PF - ESI - P TAX - ATTENDANCE DED - LATE DED
                        (- ADV DEDUCTION, entered in the Excel export)
```

## Files

```
main.py             backend API (+ desktop window)
server.py           runs the same app in the browser
local_store.py      SQLite: employees, waivers, leave entries, locks, config
leave_engine.py     EL / ML / Compensatory Off rules and balances (pure logic)
payroll_engine.py   attendance + deduction rules (pure logic)
employee_import.py  reads employees from Excel or CSV
db_adapter.py       reads punches from the eSSL .mdb (mdbtools on Mac, ODBC on Windows)
excel_exporter.py   salary sheet export
ui/                 index.html, styles.css, app.js
```
