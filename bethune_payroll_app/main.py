"""
main.py
=======
Backend API for the Bethune Nursing Home Attendance & Payroll app, plus the
desktop (PyWebView) entry point.

Data flow:
  * Employees (ID, Name, Salary), waivers and policy -> SQLite (local_store.py)
  * Punches                                          -> eSSL .mdb, read-only (db_adapter.py)
  * Calculation                                      -> payroll_engine.py

Run as a desktop window:   python main.py
Run in the browser:        python server.py   (see server.py)
"""

from __future__ import annotations

import base64
import calendar
import os
import shutil
import sys
import tempfile
import traceback
import threading
from datetime import date, datetime

from db_adapter import get_adapter
from employee_import import read_employee_file
from holidays_in import INDIAN_HOLIDAYS
from excel_exporter import export_payout
from leave_engine import balances as leave_balances, describe, resolve_entry
from local_store import LocalStore
from payroll_engine import DEFAULT_CONFIG, build_kpis, compute_employee_payroll

HERE = os.path.dirname(os.path.abspath(__file__))
UI_DIR = os.path.join(HERE, "ui")
ORG_NAME = "Bethune Nursing Home"


def _api_safe(fn):
    """Return {"ok": True, "data": ...} or {"ok": False, "error": "..."}."""
    def wrapper(*args, **kwargs):
        try:
            return {"ok": True, "data": fn(*args, **kwargs)}
        except Exception as exc:  # noqa: BLE001
            if not isinstance(exc, ValueError):
                traceback.print_exc()
            return {"ok": False, "error": str(exc)}
    wrapper.__name__ = fn.__name__
    return wrapper


def _punch_key(x) -> str:
    """Normalise an ID so '053', '53' and 53.0 all match."""
    s = str(x).strip()
    try:
        return str(int(float(s)))
    except ValueError:
        return s.upper()


class Api:
    def __init__(self, store: LocalStore | None = None):
        self.store = store or LocalStore()
        self._window = None
        self._logs_cache: dict = {}
        self._logs_lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._synced_key = None          # (.mdb path, mtime) last synced into SQLite
        self._last_sync: dict = {}
        self._request = threading.local()  # server.py puts the logged-in user here

    # ------------------------------------------------------------------ #
    # Logged-in user (Basic Auth in server.py; the desktop window has none)
    # ------------------------------------------------------------------ #
    def _user(self) -> str | None:
        return getattr(self._request, "user", None)

    @_api_safe
    def list_users(self):
        return {"users": self.store.list_users(), "me": self._user()}

    @_api_safe
    def add_user(self, username, password):
        self.store.set_user(username, password, create=True)
        return {"added": str(username).strip()}

    @_api_safe
    def set_password(self, username, password):
        self.store.set_user(username, password, create=False)
        return {"updated": str(username).strip()}

    @_api_safe
    def delete_user(self, username):
        if self._user() and str(username).lower() == self._user().lower():
            raise ValueError("You can't delete the user you're logged in as")
        self.store.delete_user(username)
        return {"deleted": str(username)}

    # ------------------------------------------------------------------ #
    # eSSL -> SQLite employee sync (automatic, whenever the .mdb changes)
    # ------------------------------------------------------------------ #
    def _mdb_key(self):
        cfg = self.store.get_config()
        path = cfg.get("db_path", "")
        try:
            return cfg, (path, os.path.getmtime(path))
        except OSError:
            return cfg, None

    def _sync_employees(self, force: bool = False) -> dict:
        """Add new eSSL employees and flag removed ones (see LocalStore.sync_from_essl).
        Runs once per .mdb change; a failed or demo read changes nothing."""
        cfg, key = self._mdb_key()
        if key is None:
            return {"skipped": True, "reason": "eSSL .mdb not found"}
        with self._sync_lock:
            if not force and key == self._synced_key:
                return self._last_sync
            adapter = get_adapter(cfg)
            if getattr(adapter, "is_demo", False):
                return {"skipped": True, "reason": "eSSL .mdb not found"}
            try:
                rows = [{"employee_id": e["employee_code"], "name": e["employee_name"]}
                        for e in adapter.get_employees()]
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                return {"skipped": True, "reason": f"Could not read eSSL employees: {exc}"}
            result = self.store.sync_from_essl(rows)
            result["at"] = datetime.now().isoformat(timespec="seconds")
            result["in_essl"] = len(rows)
            self._synced_key, self._last_sync = key, result
            return result

    def _last_punch(self) -> datetime | None:
        """Latest punch in the .mdb (this month, else up to 2 months back)."""
        today = date.today()
        y, m = today.year, today.month
        for _ in range(3):
            latest = max((p for plist in self._punches(m, y).values() for p in plist
                          if p.date() <= today), default=None)
            if latest:
                return latest
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)
        return None

    def set_window(self, window):
        self._window = window

    # ------------------------------------------------------------------ #
    # Status / policy
    # ------------------------------------------------------------------ #
    @_api_safe
    def get_status(self):
        cfg = self.store.get_config()
        adapter = get_adapter(cfg)
        status = adapter.test_connection()
        now = datetime.now()
        demo = getattr(adapter, "is_demo", False)
        sync = {} if demo else self._sync_employees()
        last = None if demo or not status.get("ok") else self._last_punch()
        _, key = self._mdb_key()
        status.update({
            "user": self._user(),
            "default_password": bool(self._user()) and self.store.verify_user("admin", "admin") is not None,
            "last_punch": last.isoformat(timespec="minutes") if last else None,
            "days_since_punch": (date.today() - last.date()).days if last else None,
            "mdb_modified": datetime.fromtimestamp(key[1]).isoformat(timespec="minutes") if key else None,
            "sync": sync,
            "demo": demo,
            "employees": len(self.store.list_employees()),
            "store_path": self.store.path,
            "current_month": now.month, "current_year": now.year,
        })
        return status

    @_api_safe
    def refresh_now(self):
        """Drop the cached punch reads so the next compute re-reads the live .mdb.
        The file's modified-time can lag while eTimeTrackLite holds it open, so the
        UI calls this on a timer to pick up new punches without a restart."""
        from db_adapter import invalidate_copies
        invalidate_copies()              # force a fresh copy of the live .mdb
        with self._logs_lock:
            self._logs_cache.clear()
        self._synced_key = None          # re-sync employees from eSSL on the next read
        return {"refreshed": True}

    @_api_safe
    def get_mdb_stamp(self):
        """Cheap change check for live updates: the .mdb's modified time + size
        (no database read). Changes whenever eTimeTrackLite saves new punches."""
        path = self.store.get_config().get("db_path", "")
        try:
            st = os.stat(path)
            return f"{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            return None

    @_api_safe
    def get_config(self):
        return self.store.get_config()

    @_api_safe
    def save_config(self, cfg):
        return self.store.save_config(cfg or {})

    @_api_safe
    def get_default_config(self):
        """Factory defaults for the policy (not saved until the user clicks Save)."""
        return {k: v for k, v in DEFAULT_CONFIG.items() if k not in ("db_path", "db_password")}

    @_api_safe
    def test_connection(self, path=None, password=None):
        cfg = self.store.get_config()
        if path:
            cfg["db_path"] = path
        if password is not None:
            cfg["db_password"] = password
        if not os.path.exists(cfg["db_path"]):
            return {"ok": False, "message": f"File not found: {cfg['db_path']}"}
        return get_adapter(cfg).test_connection()

    # ------------------------------------------------------------------ #
    # Employees (SQLite)
    # ------------------------------------------------------------------ #
    @_api_safe
    def list_employees(self):
        self._sync_employees()
        return self.store.list_employees()

    @_api_safe
    def sync_employees(self):
        """Re-read the eSSL employee list now (Refresh Data)."""
        return self._sync_employees(force=True)

    @_api_safe
    def add_employee(self, emp):
        return self.store.add_employee(emp or {})

    @_api_safe
    def update_employee(self, original_id, emp):
        return self.store.update_employee(original_id, emp or {})

    @_api_safe
    def delete_employee(self, employee_id):
        # only staff already removed in eSSL; anyone else would come straight back on sync
        self.store.delete_employee(employee_id, only_removed=True)
        return {"deleted": str(employee_id)}

    @_api_safe
    def import_from_essl(self):
        """Copy employee IDs + names from the eSSL .mdb into SQLite (new IDs only)."""
        cfg = self.store.get_config()
        adapter = get_adapter(cfg)
        if getattr(adapter, "is_demo", False):
            raise ValueError(f"eSSL database not found at {cfg.get('db_path')}. "
                             "Set the .mdb path in the Policy tab first.")
        rows = [{"employee_id": e["employee_code"], "name": e["employee_name"], "salary": 0}
                for e in adapter.get_employees()]
        result = self.store.add_missing_employees(rows)
        result["in_essl"] = len(rows)
        return result

    @_api_safe
    def save_employees(self, changes):
        """Save inline edits. changes: [{original_id, employee_id, name, salary,
        bank_account, pf, esi, ptax}]. Each row is saved on its own so one bad
        row doesn't block the rest."""
        saved, errors = 0, []
        for c in changes or []:
            try:
                self.store.update_employee(c.get("original_id"),
                                           {k: v for k, v in c.items() if k != "original_id"})
                saved += 1
            except ValueError as exc:
                errors.append({"original_id": c.get("original_id"), "error": str(exc)})
        return {"saved": saved, "errors": errors}

    @_api_safe
    def import_employees_file(self, filename, data_b64):
        """Import an uploaded Excel/CSV (sent as base64) into SQLite."""
        ext = os.path.splitext(filename or "")[1].lower()
        tmpdir = tempfile.mkdtemp(prefix="bnh_import_")
        try:
            path = os.path.join(tmpdir, "upload" + ext)
            with open(path, "wb") as f:
                f.write(base64.b64decode(data_b64))
            parsed = read_employee_file(path)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        result = self.store.upsert_employees(parsed["rows"])
        result.update({"sheet": parsed["sheet"], "rows_read": len(parsed["rows"])})
        return result

    # ------------------------------------------------------------------ #
    # Attendance & deductions
    # ------------------------------------------------------------------ #
    @staticmethod
    def _cutoff(month, year, cutoff_day):
        ndays = calendar.monthrange(year, month)[1]
        if not cutoff_day:
            now = datetime.now()
            if (year, month) == (now.year, now.month):
                cutoff_day = now.day
            elif (year, month) > (now.year, now.month):
                cutoff_day = 1
            else:
                cutoff_day = ndays
        return max(1, min(int(cutoff_day), ndays)), ndays

    def _punches(self, month, year) -> dict[str, list]:
        """{normalised employee id: [punch datetimes]} for one month.
        Cached until the .mdb file changes, because every read copies the
        whole (200+ MB) database first."""
        cfg = self.store.get_config()
        path = cfg.get("db_path", "")
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = None
        key = (path, mtime, int(month), int(year))
        with self._logs_lock:
            if key not in self._logs_cache:
                logs = get_adapter(cfg).get_device_logs(int(month), int(year))
                by_id: dict[str, list] = {}
                for uid, plist in logs.items():
                    by_id.setdefault(_punch_key(uid), []).extend(plist)
                if len(self._logs_cache) > 24:
                    self._logs_cache.clear()
                self._logs_cache[key] = by_id
            return self._logs_cache[key]

    def _overrides_by_employee(self) -> dict[str, dict[str, dict]]:
        out: dict[str, dict[str, dict]] = {}
        for e in self.store.list_leave_entries():
            out.setdefault(e["employee_id"], {})[e["date"]] = e
        return out

    def _compute(self, month, year, cutoff_day):
        self._sync_employees()
        cfg = self.store.get_config()
        punches_by_id = self._punches(month, year)
        waivers = self.store.get_waivers()
        overrides = self._overrides_by_employee()
        holidays = self.store.get_holiday_dates()
        prefix = f"{int(year)}-{int(month):02d}-"
        results = []
        for emp in self.store.list_employees():
            # staff removed in eSSL only appear for months they still have punches/entries in
            if emp.get("essl_status") == "removed" \
                    and not punches_by_id.get(_punch_key(emp["employee_id"])) \
                    and not any(k.startswith(prefix) for k in overrides.get(emp["employee_id"], {})):
                continue
            results.append(compute_employee_payroll(
                emp, punches_by_id.get(_punch_key(emp["employee_id"]), []),
                cfg, month, year, cutoff_day,
                waived_dates=waivers.get(emp["employee_id"], set()),
                overrides=overrides.get(emp["employee_id"], {}),
                holiday_dates=holidays,
            ))
        return results, cfg

    @_api_safe
    def get_payroll(self, month, year, cutoff_day=None):
        month, year = int(month), int(year)
        cutoff_day, ndays = self._cutoff(month, year, cutoff_day)
        results, _ = self._compute(month, year, cutoff_day)
        removed = {e["employee_id"] for e in self.store.list_employees()
                   if e.get("essl_status") == "removed"}
        return {
            "rows": [{**r.to_summary(), "removed": r.employee_id in removed} for r in results],
            "kpis": build_kpis(results),
            "month": month, "year": year,
            "cutoff_day": cutoff_day, "days_in_month": ndays,
            "locked": self.store.is_locked(year, month),
        }

    @_api_safe
    def get_employee_daily(self, employee_id, month, year, cutoff_day=None):
        month, year = int(month), int(year)
        cutoff_day, _ = self._cutoff(month, year, cutoff_day)
        results, _ = self._compute(month, year, cutoff_day)
        for r in results:
            if r.employee_id == str(employee_id):
                return {"employee_id": r.employee_id, "name": r.name,
                        "rows": r.daily_rows(include_absent=True, descending=True)}
        return {"employee_id": str(employee_id), "name": "", "rows": []}

    @_api_safe
    def set_waiver(self, employee_id, duty_date, waived):
        self._check_unlocked(str(duty_date))
        self.store.set_waiver(str(employee_id), str(duty_date), bool(waived))
        return {"employee_id": employee_id, "duty_date": duty_date, "waived": bool(waived)}

    # ------------------------------------------------------------------ #
    # Holidays (org-wide; weekly offs come from the policy)
    # ------------------------------------------------------------------ #
    @_api_safe
    def list_holidays(self):
        cfg = self.store.get_config()
        return {"holidays": self.store.list_holidays(),
                "weekly_off_days": cfg.get("weekly_off_days") or []}

    @_api_safe
    def set_holiday(self, iso_date, name=None, on=True):
        iso = str(iso_date or "")
        try:
            date.fromisoformat(iso)
        except ValueError:
            raise ValueError("Pick a valid date") from None
        self._check_unlocked(iso)
        self.store.set_holiday(iso, name or "Holiday", bool(on))
        return {"date": iso, "on": bool(on)}

    @_api_safe
    def seed_indian_holidays(self):
        """Add the preset Indian national + festival holidays (2025-2027).
        Existing dates are kept; nothing is overwritten."""
        return self.store.add_holidays(INDIAN_HOLIDAYS)

    @_api_safe
    def export_payout_sheet(self, month, year, cutoff_day=None):
        month, year = int(month), int(year)
        cutoff_day, _ = self._cutoff(month, year, cutoff_day)
        results, cfg = self._compute(month, year, cutoff_day)
        path = self._save_dialog(f"BNH_Salary_{year}_{month:02d}.xlsx")
        if not path:
            return {"cancelled": True}
        export_payout(path, [r.to_summary() for r in results], month, year,
                      {r.employee_id: r.daily_rows() for r in results}, cfg,
                      ORG_NAME, cutoff_day)
        return {"path": path}

    # ------------------------------------------------------------------ #
    # Leave: EL / ML / Comp-Off day entries (admin overrides)
    # ------------------------------------------------------------------ #
    def _check_unlocked(self, iso_date: str):
        d = date.fromisoformat(iso_date)
        if self.store.is_locked(d.year, d.month):
            raise ValueError(f"{d:%B %Y} payroll is locked (already paid). "
                             "Unlock the month in Attendance & Payroll to change it.")

    def _emp(self, employee_id) -> dict:
        eid = str(employee_id)
        for e in self.store.list_employees():
            if e["employee_id"] == eid:
                return e
        raise ValueError(f"Employee ID {eid} not found")

    @staticmethod
    def _label(e: dict) -> dict:
        return {**e, "label": describe(e)}

    @_api_safe
    def get_leave_summary(self, employee_id, year=None):
        """Balances (as of this month for the current year, else year-end) + entries."""
        emp = self._emp(employee_id)
        now = datetime.now()
        year = int(year or now.year)
        upto = now.month if year == now.year else 12
        entries = self.store.list_leave_entries(emp["employee_id"])
        cfg = self.store.get_config()
        return {
            "employee": emp, "year": year,
            "balances": leave_balances(entries, year, upto, cfg),
            "entries": [self._label(e) for e in entries if e["date"][:4] == str(year)],
            "locks": [f"{l['year']}-{l['month']:02d}" for l in self.store.list_locks()],
            "quota": {"el": cfg["el_quota"], "el_period": cfg["el_quota_period"],
                      "ml": cfg["ml_quota"], "ml_period": cfg["ml_quota_period"]},
        }

    @_api_safe
    def get_day_info(self, employee_id, iso_date):
        """Punches recorded on that date, the existing entry (if any), lock state
        and the balances available for that date."""
        emp = self._emp(employee_id)
        d = date.fromisoformat(iso_date)
        punches = [p for p in self._punches(d.month, d.year).get(_punch_key(emp["employee_id"]), [])
                   if p.date() == d]
        entries = self.store.list_leave_entries(emp["employee_id"])
        existing = next((e for e in entries if e["date"] == iso_date), None)
        cfg = self.store.get_config()
        holidays = {h["date"]: h["name"] for h in self.store.list_holidays()}
        weekly = d.weekday() in set(cfg.get("weekly_off_days") or [])
        return {
            "date": iso_date,
            "punches": [p.strftime("%H:%M:%S") for p in sorted(punches)],
            "entry": self._label(existing) if existing else None,
            "locked": self.store.is_locked(d.year, d.month),
            "balances": leave_balances(entries, d.year, d.month, cfg),
            "holiday": iso_date in holidays or weekly,
            "holiday_name": holidays.get(iso_date, "Weekly off" if weekly else ""),
            "holiday_marked": iso_date in holidays,     # a stored date (not just the weekly rule)
            "weekly_off": weekly,
        }

    @_api_safe
    def save_leave_entry(self, entry):
        entry = dict(entry or {})
        emp = self._emp(entry.get("employee_id"))
        entry["employee_id"] = emp["employee_id"]
        iso = str(entry.get("date") or "")
        try:
            date.fromisoformat(iso)
        except ValueError:
            raise ValueError("Pick a date") from None
        self._check_unlocked(iso)
        existing = self.store.list_leave_entries(emp["employee_id"])
        resolved, warnings = resolve_entry(entry, existing, self.store.get_config())
        self.store.save_leave_entry(resolved)
        return {"entry": self._label(resolved), "warnings": warnings}

    @_api_safe
    def delete_leave_entry(self, employee_id, iso_date):
        self._check_unlocked(str(iso_date))
        if not self.store.delete_leave_entry(str(employee_id), str(iso_date)):
            raise ValueError("No entry on that date")
        return {"deleted": str(iso_date)}

    @_api_safe
    def get_leave_balances(self, year=None):
        """Allocated / used / remaining EL, ML, Comp-Off for every employee."""
        now = datetime.now()
        year = int(year or now.year)
        upto = now.month if year == now.year else 12
        cfg = self.store.get_config()
        by_emp: dict[str, list] = {}
        for e in self.store.list_leave_entries():
            by_emp.setdefault(e["employee_id"], []).append(e)
        return {"year": year, "rows": [
            {"employee_id": emp["employee_id"], "name": emp["name"],
             **leave_balances(by_emp.get(emp["employee_id"], []), year, upto, cfg)}
            for emp in self.store.list_employees()]}

    @_api_safe
    def list_locks(self):
        return self.store.list_locks()

    @_api_safe
    def set_lock(self, year, month, locked):
        year, month = int(year), int(month)
        if not (1 <= month <= 12) or not (2000 <= year <= 2100):
            raise ValueError(f"Invalid month {month}/{year}")
        self.store.set_lock(year, month, bool(locked))
        return {"year": int(year), "month": int(month), "locked": bool(locked)}

    # ------------------------------------------------------------------ #
    # File dialogs (desktop mode; server.py overrides these for the browser)
    # ------------------------------------------------------------------ #
    @_api_safe
    def pick_mdb(self):
        paths = self._open_dialog(("Access Database (*.mdb;*.accdb)", "All files (*.*)"))
        return {"path": paths[0] if paths else None}

    def _save_dialog(self, default_name):
        import webview
        win = self._window or (webview.windows[0] if webview.windows else None)
        if win is None:
            return os.path.join(os.path.expanduser("~"), default_name)
        result = win.create_file_dialog(webview.SAVE_DIALOG,
                                        directory=os.path.expanduser("~"),
                                        save_filename=default_name)
        if isinstance(result, (list, tuple)):
            return result[0] if result else None
        return result

    def _open_dialog(self, file_types=("All files (*.*)",)):
        import webview
        win = self._window or (webview.windows[0] if webview.windows else None)
        if win is None:
            return None
        result = win.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False,
                                        file_types=file_types)
        return list(result) if result else None


def main():
    import webview
    api = Api()
    window = webview.create_window(
        title=f"{ORG_NAME} — Attendance & Payroll",
        url=os.path.join(UI_DIR, "index.html"),
        js_api=api, width=1280, height=820, min_size=(1120, 720),
    )
    api.set_window(window)
    webview.start(debug=("--debug" in sys.argv))


if __name__ == "__main__":
    main()
