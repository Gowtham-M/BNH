# CLAUDE.md — Bethune Nursing Home Attendance & Payroll

Instructions for Claude Code (and humans) working on this repo, especially on
**Windows, to build `BethunePayroll.exe`**. The app was written and tested on macOS
only; the Windows build has **never been run yet**, so expect to debug it.

## What the app is

- Reads biometric punches from the eSSL **eTimeTrackLite** database (`.mdb`).
  The `.mdb` is **read-only for us**: never write to it, move it, or delete it.
- Employees, salaries, leave entries, waivers, policy, users and paid-month locks
  live in a local **SQLite** file the app creates:
  `%APPDATA%\BethunePayroll\bethune_store.sqlite` on Windows.
- Everything lives in `bethune_payroll_app/`. See `bethune_payroll_app/README.md`
  for features, rules and the calculation.

| File | Role |
|---|---|
| `main.py` | Backend API class `Api` + desktop window (pywebview). **Current exe entry point** |
| `server.py` | Same API served in the browser at http://127.0.0.1:8765 with Basic Auth login |
| `db_adapter.py` | Reads the `.mdb`: pyodbc + Access ODBC driver on Windows, mdbtools on Mac |
| `local_store.py` | SQLite store (employees, leave, users, config…) |
| `payroll_engine.py`, `leave_engine.py` | Pure calculation logic |
| `excel_exporter.py` | Salary sheet `.xlsx` |
| `ui/` | `index.html`, `app.js`, `styles.css` (works with both entry points) |
| `build_windows.bat` | PyInstaller one-file build → `dist\BethunePayroll.exe` |

## Rules

- **Never write to the eSSL `.mdb`.** The adapter copies it to the system temp
  folder and reads the copy.
- **Never commit real data:** `exports/`, `*.mdb`, `*.sqlite`, `*.xlsx`, and
  `BNH_mdb_viewer.html` (staff names) are in `.gitignore`; keep it that way.
- Don't commit or push unless the user asks.
- The user prefers things that just work, explained simply, without detours.

## Windows setup (one time)

1. **Python 3.12, 64-bit** from https://www.python.org/downloads/windows/.
   Tick **"Add python.exe to PATH"**. Avoid 3.13/3.14 for now: pywebview's Windows
   backend (pythonnet) and pyodbc wheels may lag behind the newest Python.
   Check: `python --version` and
   `python -c "import struct; print(struct.calcsize('P')*8, 'bit')"`.
2. **Microsoft Access ODBC driver**, the same bitness as Python:
   - Check what's installed:
     `python -c "import pyodbc; print(pyodbc.drivers())"` (after step 4).
     You need `Microsoft Access Driver (*.mdb, *.accdb)` in the list.
   - If it's missing, install the **Microsoft Access Database Engine 2016
     Redistributable** (`AccessDatabaseEngine_X64.exe` for 64-bit Python).
   - If 32-bit MS Office is installed, the 64-bit engine refuses to install.
     Either use **32-bit Python** with the 32-bit engine, or run
     `AccessDatabaseEngine_X64.exe /quiet` from an admin command prompt.
   - The driver must also be installed on **every PC that runs the exe**.
3. **Microsoft Edge WebView2 Runtime**, needed by the desktop window. It's built
   into Windows 11 and most updated Windows 10 PCs. If the window is blank or
   fails to open, install it from Microsoft ("Evergreen Bootstrapper").
4. Create the virtual environment and install the packages, in a command prompt:
   ```bat
   cd bethune_payroll_app
   python -m venv .venv
   .venv\Scripts\activate
   python -m pip install --upgrade pip
   pip install -r requirements.txt
   ```

## Run from source first (before building)

```bat
cd bethune_payroll_app
.venv\Scripts\activate
python server.py        :: browser version, login admin / admin
python main.py          :: desktop window version (what the exe runs)
```

- In **Policy & Leaves → Other settings**, set the `.mdb` path, for example
  `C:\Program Files (x86)\eTimeTrackLite\eTimeTrackLite1.mdb`, and click
  **Test Connection**.
- Self-tests (built-in checks; an error means something is wrong):
  `python local_store.py`, `python leave_engine.py`, `python payroll_engine.py`,
  `python excel_exporter.py`. `python db_adapter.py` tries a real mdb read.

## Build the exe

```bat
cd bethune_payroll_app
build_windows.bat
```

This makes the venv if needed, installs requirements, and runs PyInstaller
(`--onefile --windowed --add-data "ui;ui" --hidden-import pyodbc --collect-all webview main.py`).
The output is **`bethune_payroll_app\dist\BethunePayroll.exe`**. Copy just that
file to the nursing home PC; the SQLite store is created there on first run.

To debug a build, temporarily remove `--windowed` so a console shows errors, or
run `dist\BethunePayroll.exe --debug` (opens the WebView dev tools).

## Likely Windows problems and fixes

| Symptom | Cause / fix |
|---|---|
| `Data source name not found and no default driver specified` | Access ODBC driver missing or the wrong bitness (step 2) |
| Blank window / `WebView2` error | Install the WebView2 Runtime (step 3) |
| `pythonnet` / `clr` install fails | Python too new; use 3.12 |
| Antivirus deletes or quarantines the exe | Common with PyInstaller one-file builds; whitelist `dist\` or the exe |
| `Not a valid password` reading the mdb | Set the mdb password in Other settings (`db_password`) |
| "No space" error while reading | The mdb (~250 MB) is copied to `%TEMP%` for every read; free up C: |
| Can't find `ui\index.html` in the exe | Check the `--add-data "ui;ui"` line (Windows uses `;`) |

## Known open items (not done yet; confirm with the user before changing)

1. **The exe has no login.** `build_windows.bat` builds `main.py` (pywebview
   desktop window, which calls Python directly). The Basic Auth login and the
   users screen only apply to `server.py`. Option: build `server.py` instead, so
   the exe starts the local server and opens the browser; then add a small way
   to see and stop it (for example, keep a console window or add a tray icon).
2. **Temp-copy fix in `db_adapter.py` `_temp_copy`.** All reads share one temp
   name (`%TEMP%\bnh_essl_<pid>_<mdbname>`) and each table read makes a fresh
   ~250 MB copy. Use unique names, reuse one copy per mdb change (mtime), delete
   leftover `bnh_essl_*` files at startup, and make `_safe_remove` refuse to
   delete the configured mdb path.
3. **Driver fallback.** If `Microsoft Access Driver (*.mdb, *.accdb)` isn't
   present, try the old built-in 32-bit `Microsoft Access Driver (*.mdb)`
   (32-bit Python only).
4. `pandas` is in `requirements.txt` but nothing imports it; remove it to
   shrink the exe.
5. **eSSL ID reuse.** If an employee code is given to a new person in eSSL, the
   app treats them as the same employee. Idea: flag a name change in eSSL and
   ask "Same person / Different person".

Still to confirm with the user: the nursing home PC's Windows version,
32/64-bit, and whether MS Office is installed (this decides the driver and
Python bitness).
