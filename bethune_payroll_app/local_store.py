"""
local_store.py
==============
SQLite storage for everything the app owns (the eSSL .mdb is only ever READ,
for punches):

  employees  -> Employee ID, Name, Salary (mandatory), Bank Account (optional),
                PF, ESI, P TAX                 (add / edit incl. ID / delete / import)
  waivers    -> days management has excused, per employee
  config     -> Policy tab settings (shift times, leave slabs, late penalty, DB path)
  users      -> app logins (username + salted PBKDF2 password hash)

Employees are synced FROM eSSL (see sync_from_essl): new eSSL codes are added,
codes no longer in eSSL are flagged essl_status='removed' (never deleted
automatically), and salary / bank / PF / ESI / P TAX / leave are never touched.

The database is a single file, created automatically on first run:
  Windows: %APPDATA%\\BethunePayroll\\bethune_store.sqlite
  macOS:   ~/.config/BethunePayroll/bethune_store.sqlite
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
from datetime import date, datetime

from payroll_engine import merge_config

EMP_COLUMNS = ("employee_id", "name", "salary", "bank_account", "pf", "esi", "ptax", "late_exempt")
OPTIONAL_FIELDS = ("bank_account", "pf", "esi", "ptax", "late_exempt")


DEFAULT_USER, DEFAULT_PASSWORD = "admin", "admin"
LIST_COLUMNS = EMP_COLUMNS + ("essl_status",)


def _hash_pw(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                               bytes.fromhex(salt), 120_000).hex()


def default_store_path() -> str:
    if os.name == "nt":
        base = os.environ.get("APPDATA", os.path.expanduser("~"))
    else:
        base = os.path.join(os.path.expanduser("~"), ".config")
    folder = os.path.join(base, "BethunePayroll")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "bethune_store.sqlite")


def _id_sort_key(emp_id: str):
    s = str(emp_id)
    return (0, int(s), "") if s.isdigit() else (1, 0, s)


def _text_id(v) -> str:
    """53, 53.0, '53 ' -> '53' (Excel often stores numbers as floats)."""
    s = str(v if v is not None else "").strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return s


def _amount(v, label: str, eid: str) -> float:
    """Optional money field: blank -> 0; must be a number >= 0."""
    if v in (None, ""):
        return 0.0
    try:
        x = float(str(v).replace(",", "").strip())
    except ValueError:
        raise ValueError(f"{label} must be a number (Employee ID {eid})") from None
    if x < 0:
        raise ValueError(f"{label} cannot be negative (Employee ID {eid})")
    return round(x, 2)


def _clean(emp: dict) -> dict:
    """Validate a full employee record; raises ValueError with a readable message.
    Salary is mandatory (> 0); Bank Account is optional; PF/ESI/P TAX default to 0."""
    eid = _text_id(emp.get("employee_id"))
    if not eid:
        raise ValueError("Employee ID is required")
    name = " ".join(str(emp.get("name") or "").split())
    if not name:
        raise ValueError(f"Name is required (Employee ID {eid})")
    if emp.get("salary") in (None, ""):
        raise ValueError(f"Salary is required (Employee ID {eid})")
    salary = _amount(emp.get("salary"), "Salary", eid)
    if salary <= 0:
        raise ValueError(f"Salary is required and must be more than 0 (Employee ID {eid})")
    return {
        "employee_id": eid,
        "name": name,
        "salary": salary,
        "bank_account": _text_id(emp.get("bank_account")),
        "pf": _amount(emp.get("pf"), "PF", eid),
        "esi": _amount(emp.get("esi"), "ESI", eid),
        "ptax": _amount(emp.get("ptax"), "P TAX", eid),
        "late_exempt": 1 if emp.get("late_exempt") else 0,
    }


class LocalStore:
    def __init__(self, path: str | None = None):
        self.path = path or default_store_path()
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS employees (
                    employee_id  TEXT PRIMARY KEY,
                    name         TEXT NOT NULL,
                    salary       REAL NOT NULL DEFAULT 0,
                    bank_account TEXT NOT NULL DEFAULT '',
                    pf           REAL NOT NULL DEFAULT 0,
                    esi          REAL NOT NULL DEFAULT 0,
                    ptax         REAL NOT NULL DEFAULT 0,
                    late_exempt  INTEGER NOT NULL DEFAULT 0,
                    created_at   TEXT,
                    updated_at   TEXT
                );
                CREATE TABLE IF NOT EXISTS waivers (
                    employee_code TEXT NOT NULL,
                    duty_date     TEXT NOT NULL,
                    PRIMARY KEY (employee_code, duty_date)
                );
                CREATE TABLE IF NOT EXISTS config (
                    key   TEXT PRIMARY KEY,
                    value TEXT
                );
                -- admin day entries: one per employee per day (see leave_engine.py)
                CREATE TABLE IF NOT EXISTS leave_entries (
                    employee_id TEXT NOT NULL,
                    date        TEXT NOT NULL,          -- ISO yyyy-mm-dd
                    status      TEXT NOT NULL,          -- sick | absent | partial | compoff
                    half        TEXT,                   -- first | second (partial only)
                    charge      TEXT,                   -- EL | ML | LOP (what was deducted)
                    co_action   TEXT,                   -- credit | redeem (compoff only)
                    el_used     REAL NOT NULL DEFAULT 0,
                    ml_used     REAL NOT NULL DEFAULT 0,
                    co_delta    REAL NOT NULL DEFAULT 0,
                    lop         REAL NOT NULL DEFAULT 0,
                    remarks     TEXT NOT NULL DEFAULT '',
                    created_at  TEXT,
                    updated_at  TEXT,
                    PRIMARY KEY (employee_id, date)
                );
                -- months whose salary has been paid: entries/waivers there are frozen
                CREATE TABLE IF NOT EXISTS users (
                    username   TEXT PRIMARY KEY COLLATE NOCASE,
                    pw_hash    TEXT NOT NULL,
                    salt       TEXT NOT NULL,
                    created_at TEXT
                );
                CREATE TABLE IF NOT EXISTS payroll_locks (
                    year      INTEGER NOT NULL,
                    month     INTEGER NOT NULL,
                    locked_at TEXT,
                    PRIMARY KEY (year, month)
                );
                -- public / marked holidays (org-wide, one row per date)
                CREATE TABLE IF NOT EXISTS holidays (
                    date TEXT PRIMARY KEY,               -- ISO yyyy-mm-dd
                    name TEXT NOT NULL DEFAULT ''
                );
                """
            )
            # upgrade stores created before Bank Account / PF / ESI / P TAX existed
            have = {r["name"] for r in self._conn.execute("PRAGMA table_info(employees)")}
            for col, ddl in (("bank_account", "TEXT NOT NULL DEFAULT ''"),
                             ("pf", "REAL NOT NULL DEFAULT 0"),
                             ("esi", "REAL NOT NULL DEFAULT 0"),
                             ("ptax", "REAL NOT NULL DEFAULT 0"),
                             # a few staff never incur the late penalty
                             ("late_exempt", "INTEGER NOT NULL DEFAULT 0"),
                             # eSSL sync: 'active' = in eSSL, 'removed' = deleted there
                             ("essl_status", "TEXT NOT NULL DEFAULT 'active'"),
                             ("essl_name", "TEXT NOT NULL DEFAULT ''")):
                if col not in have:
                    self._conn.execute(f"ALTER TABLE employees ADD COLUMN {col} {ddl}")
            # first run: one login so the app can be opened (change it in the app)
            if not self._conn.execute("SELECT 1 FROM users").fetchone():
                salt = secrets.token_hex(16)
                self._conn.execute(
                    "INSERT INTO users (username, pw_hash, salt, created_at) VALUES (?, ?, ?, ?)",
                    (DEFAULT_USER, _hash_pw(DEFAULT_PASSWORD, salt), salt, self._now()))

    @staticmethod
    def _now() -> str:
        return datetime.now().isoformat(timespec="seconds")

    # ------------------------------------------------------------------ #
    # Employees
    # ------------------------------------------------------------------ #
    def list_employees(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {', '.join(LIST_COLUMNS)} FROM employees").fetchall()
        out = [dict(r) for r in rows]
        out.sort(key=lambda r: _id_sort_key(r["employee_id"]))
        return out

    def _get(self, eid: str) -> dict | None:
        r = self._conn.execute(
            f"SELECT {', '.join(EMP_COLUMNS)} FROM employees WHERE employee_id = ?",
            (eid,)).fetchone()
        return dict(r) if r else None

    def _insert(self, e: dict) -> None:
        now = self._now()
        self._conn.execute(
            "INSERT INTO employees (employee_id, name, salary, bank_account, pf, esi, ptax, "
            "late_exempt, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (e["employee_id"], e["name"], e["salary"], e["bank_account"],
             e["pf"], e["esi"], e["ptax"], e["late_exempt"], now, now))

    def add_employee(self, emp: dict) -> dict:
        e = _clean(emp)
        with self._lock, self._conn:
            if self._get(e["employee_id"]):
                raise ValueError(f"Employee ID {e['employee_id']} already exists")
            self._insert(e)
        return e

    def update_employee(self, original_id, emp: dict) -> dict:
        """Update a record (the Employee ID itself may change). Fields missing
        from `emp` keep their saved value."""
        old = _text_id(original_id)
        with self._lock, self._conn:
            cur = self._get(old)
            if not cur:
                raise ValueError(f"Employee ID {old} not found")
            e = _clean({**cur, **{k: v for k, v in emp.items() if k in EMP_COLUMNS}})
            if e["employee_id"] != old and self._get(e["employee_id"]):
                raise ValueError(f"Employee ID {e['employee_id']} already exists")
            self._conn.execute(
                "UPDATE employees SET employee_id=?, name=?, salary=?, bank_account=?, "
                "pf=?, esi=?, ptax=?, late_exempt=?, updated_at=? WHERE employee_id=?",
                (e["employee_id"], e["name"], e["salary"], e["bank_account"],
                 e["pf"], e["esi"], e["ptax"], e["late_exempt"], self._now(), old))
            if e["employee_id"] != old:   # keep this person's waivers + leave on the new ID
                self._conn.execute(
                    "UPDATE OR REPLACE waivers SET employee_code=? WHERE employee_code=?",
                    (e["employee_id"], old))
                self._conn.execute(
                    "UPDATE OR REPLACE leave_entries SET employee_id=? WHERE employee_id=?",
                    (e["employee_id"], old))
        return e

    def delete_employee(self, employee_id, only_removed: bool = False) -> None:
        eid = _text_id(employee_id)
        with self._lock, self._conn:
            if only_removed:
                r = self._conn.execute("SELECT essl_status FROM employees WHERE employee_id=?",
                                       (eid,)).fetchone()
                if r and r["essl_status"] != "removed":
                    raise ValueError(f"Employee {eid} is still in eSSL. Delete them in "
                                     "eTimeTrackLite first; they will then show as removed here.")
            if self._conn.execute("DELETE FROM employees WHERE employee_id=?", (eid,)).rowcount == 0:
                raise ValueError(f"Employee ID {eid} not found")
            self._conn.execute("DELETE FROM waivers WHERE employee_code=?", (eid,))
            self._conn.execute("DELETE FROM leave_entries WHERE employee_id=?", (eid,))

    def upsert_employees(self, rows: list[dict]) -> dict:
        """Excel import: add new IDs, update existing ones; nothing is deleted.
        Optional columns that aren't in the file keep their saved values."""
        added = updated = 0
        skipped: list[dict] = []
        seen: set[str] = set()
        with self._lock, self._conn:
            for r in rows:
                eid = _text_id(r.get("employee_id"))
                if eid in seen:
                    skipped.append({"row": r.get("_row"), "reason": f"Duplicate Employee ID {eid} in file"})
                    continue
                cur = self._get(eid) if eid else None
                try:
                    e = _clean({**(cur or {}), **{k: v for k, v in r.items() if k in EMP_COLUMNS}})
                except ValueError as exc:
                    skipped.append({"row": r.get("_row"), "reason": str(exc)})
                    continue
                seen.add(eid)
                if cur:
                    self._conn.execute(
                        "UPDATE employees SET name=?, salary=?, bank_account=?, pf=?, esi=?, "
                        "ptax=?, late_exempt=?, updated_at=? WHERE employee_id=?",
                        (e["name"], e["salary"], e["bank_account"], e["pf"], e["esi"],
                         e["ptax"], e["late_exempt"], self._now(), eid))
                    updated += 1
                else:
                    self._insert(e)
                    added += 1
        return {"added": added, "updated": updated, "skipped": skipped}

    def add_missing_employees(self, rows: list[dict]) -> dict:
        """eSSL import: add only IDs that aren't in SQLite yet (salary left at 0
        for the user to fill in); existing records are never touched."""
        added, existing = [], 0
        with self._lock, self._conn:
            now = self._now()
            for r in rows:
                eid = _text_id(r.get("employee_id"))
                if not eid:
                    continue
                if self._get(eid):
                    existing += 1
                    continue
                name = " ".join(str(r.get("name") or "").split()) or f"Employee {eid}"
                self._conn.execute(
                    "INSERT INTO employees (employee_id, name, salary, created_at, updated_at) "
                    "VALUES (?, ?, 0, ?, ?)", (eid, name, now, now))
                added.append(eid)
        return {"added": len(added), "existing": existing, "added_ids": added}

    def sync_from_essl(self, essl_rows: list[dict]) -> dict:
        """Bring the employee list in line with eSSL without disturbing our data.
        essl_rows: ACTIVE eSSL employees [{employee_id, name}].
          * new code in eSSL          -> added (salary blank, to be filled in)
          * code still in eSSL        -> marked active; name updated only if it was
                                         never edited here (still equals the eSSL name)
          * code no longer in eSSL    -> marked 'removed' (kept with salary + leave
                                         history; can then be deleted by the admin)
        Salary, bank, PF, ESI, P TAX, leave entries and waivers are never changed."""
        incoming: dict[str, str] = {}
        for r in essl_rows:
            eid = _text_id(r.get("employee_id"))
            if eid:
                incoming[eid] = " ".join(str(r.get("name") or "").split())
        if not incoming:          # never treat an empty/failed read as "everyone left"
            return {"added": [], "removed": [], "restored": [], "renamed": [], "skipped": True}
        added, removed, restored, renamed = [], [], [], []
        with self._lock, self._conn:
            now = self._now()
            have = {r["employee_id"]: dict(r) for r in self._conn.execute(
                "SELECT employee_id, name, essl_status, essl_name FROM employees")}
            for eid, name in incoming.items():
                cur = have.get(eid)
                if cur is None:
                    self._conn.execute(
                        "INSERT INTO employees (employee_id, name, salary, essl_status, essl_name, "
                        "created_at, updated_at) VALUES (?, ?, 0, 'active', ?, ?, ?)",
                        (eid, name or f"Employee {eid}", name, now, now))
                    added.append(eid)
                    continue
                if cur["essl_status"] != "active":
                    restored.append(eid)
                new_name = cur["name"]
                # first sync of an existing record only remembers the eSSL name
                untouched = (cur["essl_name"] and cur["name"] == cur["essl_name"]) \
                    or cur["name"] == f"Employee {eid}"
                if name and name != cur["essl_name"] and untouched and name != cur["name"]:
                    new_name = name
                    renamed.append(eid)
                self._conn.execute(
                    "UPDATE employees SET essl_status='active', essl_name=?, name=? WHERE employee_id=?",
                    (name, new_name, eid))
            for eid, cur in have.items():
                if eid not in incoming and cur["essl_status"] != "removed":
                    self._conn.execute(
                        "UPDATE employees SET essl_status='removed' WHERE employee_id=?", (eid,))
                    removed.append(eid)
        return {"added": added, "removed": removed, "restored": restored,
                "renamed": renamed, "skipped": False}

    # ------------------------------------------------------------------ #
    # Users (Basic Auth logins)
    # ------------------------------------------------------------------ #
    def list_users(self) -> list[str]:
        with self._lock:
            return [r["username"] for r in self._conn.execute(
                "SELECT username FROM users ORDER BY username COLLATE NOCASE")]

    def verify_user(self, username: str, password: str) -> str | None:
        """Returns the stored username if the password is right, else None."""
        with self._lock:
            r = self._conn.execute("SELECT username, pw_hash, salt FROM users WHERE username=?",
                                   (str(username or ""),)).fetchone()
        if r and hmac.compare_digest(r["pw_hash"], _hash_pw(str(password or ""), r["salt"])):
            return r["username"]
        return None

    def set_user(self, username: str, password: str, create: bool) -> None:
        name = str(username or "").strip()
        if not name or ":" in name or len(name) > 40:
            raise ValueError("Username is required (no ':' and at most 40 characters)")
        if len(str(password or "")) < 4:
            raise ValueError("Password must be at least 4 characters")
        salt = secrets.token_hex(16)
        with self._lock, self._conn:
            exists = self._conn.execute("SELECT 1 FROM users WHERE username=?", (name,)).fetchone()
            if create and exists:
                raise ValueError(f"User '{name}' already exists")
            if not create and not exists:
                raise ValueError(f"User '{name}' not found")
            self._conn.execute(
                "INSERT INTO users (username, pw_hash, salt, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(username) DO UPDATE SET pw_hash=excluded.pw_hash, salt=excluded.salt",
                (name, _hash_pw(str(password), salt), salt, self._now()))

    def delete_user(self, username: str) -> None:
        with self._lock, self._conn:
            if self._conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] <= 1:
                raise ValueError("Can't delete the last user")
            if self._conn.execute("DELETE FROM users WHERE username=?",
                                  (str(username),)).rowcount == 0:
                raise ValueError(f"User '{username}' not found")

    # ------------------------------------------------------------------ #
    # Waivers
    # ------------------------------------------------------------------ #
    def get_waivers(self) -> dict[str, set[str]]:
        with self._lock:
            rows = self._conn.execute("SELECT employee_code, duty_date FROM waivers").fetchall()
        out: dict[str, set[str]] = {}
        for r in rows:
            out.setdefault(r["employee_code"], set()).add(r["duty_date"])
        return out

    def set_waiver(self, employee_id: str, duty_date: str, waived: bool) -> None:
        date.fromisoformat(duty_date)  # validate
        with self._lock, self._conn:
            if waived:
                self._conn.execute(
                    "INSERT OR IGNORE INTO waivers (employee_code, duty_date) VALUES (?, ?)",
                    (employee_id, duty_date))
            else:
                self._conn.execute(
                    "DELETE FROM waivers WHERE employee_code=? AND duty_date=?",
                    (employee_id, duty_date))

    # ------------------------------------------------------------------ #
    # Holidays (org-wide: weekly offs come from policy; these are extra dates)
    # ------------------------------------------------------------------ #
    def get_holiday_dates(self) -> set[str]:
        with self._lock:
            rows = self._conn.execute("SELECT date FROM holidays").fetchall()
        return {r["date"] for r in rows}

    def list_holidays(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT date, name FROM holidays ORDER BY date").fetchall()
        return [dict(r) for r in rows]

    def set_holiday(self, iso_date: str, name: str, on: bool) -> None:
        date.fromisoformat(iso_date)  # validate
        with self._lock, self._conn:
            if on:
                self._conn.execute(
                    "INSERT INTO holidays (date, name) VALUES (?, ?) "
                    "ON CONFLICT(date) DO UPDATE SET name=excluded.name",
                    (iso_date, " ".join(str(name or "").split()) or "Holiday"))
            else:
                self._conn.execute("DELETE FROM holidays WHERE date=?", (iso_date,))

    def add_holidays(self, rows: list[dict]) -> dict:
        """Bulk add (seed) holidays; existing dates are kept as-is. Returns how many
        new dates were added."""
        added = 0
        with self._lock, self._conn:
            for r in rows or []:
                iso = str(r.get("date") or "")
                try:
                    date.fromisoformat(iso)
                except ValueError:
                    continue
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO holidays (date, name) VALUES (?, ?)",
                    (iso, " ".join(str(r.get("name") or "").split()) or "Holiday"))
                added += cur.rowcount
        return {"added": added}

    # ------------------------------------------------------------------ #
    # Leave entries (admin day overrides)
    # ------------------------------------------------------------------ #
    _LEAVE_COLS = ("employee_id", "date", "status", "half", "charge", "co_action",
                   "el_used", "ml_used", "co_delta", "lop", "remarks", "updated_at")

    def list_leave_entries(self, employee_id: str | None = None) -> list[dict]:
        sql = f"SELECT {', '.join(self._LEAVE_COLS)} FROM leave_entries"
        args: tuple = ()
        if employee_id is not None:
            sql += " WHERE employee_id = ?"
            args = (str(employee_id),)
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY date", args).fetchall()
        return [dict(r) for r in rows]

    def get_leave_entry(self, employee_id: str, iso_date: str) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                f"SELECT {', '.join(self._LEAVE_COLS)} FROM leave_entries "
                "WHERE employee_id=? AND date=?", (str(employee_id), iso_date)).fetchone()
        return dict(r) if r else None

    def save_leave_entry(self, e: dict) -> None:
        """Insert or replace the entry for (employee_id, date). `e` is already resolved."""
        now = self._now()
        with self._lock, self._conn:
            if not self._get(str(e["employee_id"])):
                raise ValueError(f"Employee ID {e['employee_id']} not found")
            self._conn.execute(
                "INSERT INTO leave_entries (employee_id, date, status, half, charge, co_action, "
                "el_used, ml_used, co_delta, lop, remarks, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(employee_id, date) DO UPDATE SET status=excluded.status, "
                "half=excluded.half, charge=excluded.charge, co_action=excluded.co_action, "
                "el_used=excluded.el_used, ml_used=excluded.ml_used, co_delta=excluded.co_delta, "
                "lop=excluded.lop, remarks=excluded.remarks, updated_at=excluded.updated_at",
                (str(e["employee_id"]), e["date"], e["status"], e.get("half"), e.get("charge"),
                 e.get("co_action"), e.get("el_used", 0), e.get("ml_used", 0), e.get("co_delta", 0),
                 e.get("lop", 0), e.get("remarks", ""), now, now))

    def delete_leave_entry(self, employee_id: str, iso_date: str) -> bool:
        with self._lock, self._conn:
            return self._conn.execute(
                "DELETE FROM leave_entries WHERE employee_id=? AND date=?",
                (str(employee_id), iso_date)).rowcount > 0

    # ------------------------------------------------------------------ #
    # Payroll locks (paid months)
    # ------------------------------------------------------------------ #
    def list_locks(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT year, month, locked_at FROM payroll_locks ORDER BY year, month").fetchall()
        return [dict(r) for r in rows]

    def is_locked(self, year: int, month: int) -> bool:
        with self._lock:
            return self._conn.execute("SELECT 1 FROM payroll_locks WHERE year=? AND month=?",
                                      (int(year), int(month))).fetchone() is not None

    def set_lock(self, year: int, month: int, locked: bool) -> None:
        with self._lock, self._conn:
            if locked:
                self._conn.execute(
                    "INSERT OR IGNORE INTO payroll_locks (year, month, locked_at) VALUES (?, ?, ?)",
                    (int(year), int(month), self._now()))
            else:
                self._conn.execute("DELETE FROM payroll_locks WHERE year=? AND month=?",
                                   (int(year), int(month)))

    # ------------------------------------------------------------------ #
    # Config / policy
    # ------------------------------------------------------------------ #
    def get_config(self) -> dict:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM config").fetchall()
        return merge_config({r["key"]: json.loads(r["value"]) for r in rows})

    def save_config(self, cfg: dict) -> dict:
        merged = merge_config({**self.get_config(), **(cfg or {})})
        with self._lock, self._conn:
            for key, value in merged.items():
                self._conn.execute(
                    "INSERT INTO config (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(value)))
        return merged

    def close(self) -> None:
        with self._lock:
            self._conn.close()


if __name__ == "__main__":
    import tempfile
    p = os.path.join(tempfile.gettempdir(), "_bnh_store_selftest.sqlite")
    if os.path.exists(p):
        os.remove(p)
    s = LocalStore(p)
    s.add_employee({"employee_id": "53", "name": "G Draksha Valli", "salary": 15000,
                    "bank_account": 43848973158.0, "pf": 1800, "esi": 113, "ptax": 150})
    for bad, why in (({"employee_id": "54", "name": "x"}, "required"),
                     ({"employee_id": "54", "name": "x", "salary": 0}, "more than 0"),
                     ({"employee_id": "53", "name": "x", "salary": 1}, "exists"),
                     ({"employee_id": "54", "name": "x", "salary": 1, "pf": -5}, "negative")):
        try:
            s.add_employee(bad)
            raise AssertionError(f"accepted bad row {bad}")
        except ValueError as exc:
            assert why in str(exc), exc
    e = s.list_employees()[0]
    assert e["bank_account"] == "43848973158" and e["pf"] == 1800, e
    s.set_waiver("53", "2026-11-02", True)
    s.update_employee("53", {"employee_id": "153", "pf": 1700})      # partial edit + ID change
    e = s.list_employees()[0]
    assert e["employee_id"] == "153" and e["pf"] == 1700 and e["salary"] == 15000, e
    assert e["late_exempt"] == 0, e
    s.update_employee("153", {"late_exempt": True})                 # flag late-exempt
    assert s.list_employees()[0]["late_exempt"] == 1
    s.update_employee("153", {"late_exempt": False})                # and clear it again
    assert s.list_employees()[0]["late_exempt"] == 0
    assert s.get_waivers() == {"153": {"2026-11-02"}}
    r = s.add_missing_employees([{"employee_id": "7", "name": "Mitta"}, {"employee_id": "153", "name": "x"}])
    assert r["added"] == 1 and r["existing"] == 1
    r = s.upsert_employees([{"employee_id": "7", "name": "Mitta Koteswari", "salary": 18500, "_row": 2},
                            {"employee_id": "9", "name": "No Salary", "_row": 3}])
    assert r["updated"] == 1 and len(r["skipped"]) == 1, r
    # eSSL sync
    r = s.sync_from_essl([{"employee_id": "7", "name": "Mitta Koteswari"},
                          {"employee_id": "20", "name": "New Person"}])
    assert r["added"] == ["20"] and r["removed"] == ["153"], r
    st = {e["employee_id"]: e for e in s.list_employees()}
    assert st["153"]["essl_status"] == "removed" and st["153"]["salary"] == 15000, st
    assert st["7"]["salary"] == 18500 and st["20"]["salary"] == 0
    assert s.sync_from_essl([])["skipped"] and s.list_employees()   # empty read changes nothing
    try:
        s.delete_employee("7", only_removed=True); raise AssertionError("deleted active")
    except ValueError:
        pass
    s.delete_employee("153", only_removed=True)
    s.update_employee("20", {"name": "Edited Here", "salary": 9000})
    s.sync_from_essl([{"employee_id": "7", "name": "M Koteswari"}, {"employee_id": "20", "name": "Renamed In eSSL"}])
    st = {e["employee_id"]: e for e in s.list_employees()}
    # 7 was never renamed here -> follows eSSL; 20 was edited here -> kept
    assert st["7"]["name"] == "M Koteswari" and st["20"]["name"] == "Edited Here", st
    # users
    assert s.verify_user("admin", "admin") == "admin" and s.verify_user("admin", "x") is None
    s.set_user("Office", "pass1234", create=True)
    assert s.verify_user("office", "pass1234") == "Office"
    s.delete_user("admin")
    try:
        s.delete_user("Office"); raise AssertionError("deleted last user")
    except ValueError:
        pass
    # holidays
    s.set_holiday("2026-01-26", "Republic Day", True)
    s.set_holiday("2026-12-25", "Christmas", True)
    assert s.get_holiday_dates() == {"2026-01-26", "2026-12-25"}
    r = s.add_holidays([{"date": "2026-12-25", "name": "dup"}, {"date": "2026-08-15", "name": "Independence Day"}])
    assert r["added"] == 1 and len(s.list_holidays()) == 3, (r, s.list_holidays())
    s.set_holiday("2026-12-25", "", False)
    assert "2026-12-25" not in s.get_holiday_dates()
    print("local_store self-test OK:", s.list_employees())
