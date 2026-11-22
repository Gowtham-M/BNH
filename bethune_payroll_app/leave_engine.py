"""
leave_engine.py
===============
Earned Leave (EL), Medical Leave (ML) and Compensatory Off rules. Pure functions, no I/O.

Admin day entries (one per employee per calendar day):

  status      | what it records                        | balance effect          | pay effect
  ------------+----------------------------------------+-------------------------+-------------
  sick        | full day sick                          | ML -1.0                 | paid
              |   ...if ML balance < 1.0               | none                    | 1.0 LOP  (warning)
  absent      | full day absent, charged to:           |                         |
              |   LOP (default)                        | none                    | 1.0 LOP
              |   EL                                   | EL -1.0                 | paid
              |   ...EL chosen but balance < 1.0       | none                    | 1.0 LOP  (warning)
  partial     | first/second half absent, charged to:  |                         |
              |   EL                                   | EL -0.5                 | paid
              |   ML                                   | ML -0.5                 | paid
              |   LOP                                  | none                    | 0.5 LOP
              |   ...EL/ML chosen but balance < 0.5    | none                    | 0.5 LOP  (warning)
  compoff     | Compensatory Off, action "credit"  (worked an extra day) | Comp-Off +1.0           | paid
              | action "redeem"  (paid day off)        | Comp-Off -1.0           | paid
              |   ...redeem with balance < 1.0         | refused

Balances are never stored; they are always recomputed from the saved entries:
  EL/ML allocated = quota for the leave year (calendar year), either granted in
                    full on 1 Jan ("annual") or accrued per month ("monthly",
                    quota x months elapsed up to the month in question)
  EL/ML used      = sum of el_used / ml_used on that year's entries
  Comp-Off        = credits - redemptions (all time; no expiry)
so editing or deleting an entry automatically refunds the balance.
"""

from __future__ import annotations

from datetime import date

STATUSES = ("sick", "absent", "partial", "compoff")
STATUS_LABELS = {"sick": "Sick", "absent": "Absent", "partial": "Partially Absent", "compoff": "Compensatory Off"}


def allocated(kind: str, year: int, upto_month: int, cfg: dict) -> float:
    """EL/ML allocated in `year` as of `upto_month` (1-12)."""
    quota = float(cfg.get(f"{kind}_quota", 0) or 0)
    if cfg.get(f"{kind}_quota_period", "annual") == "monthly":
        return round(quota * max(0, min(12, upto_month)), 2)
    return round(quota, 2)


def balances(entries: list[dict], year: int, upto_month: int, cfg: dict,
             exclude_date: str | None = None) -> dict:
    """
    entries: ALL of one employee's saved entries (any year).
    Returns allocated/used/remaining for EL and ML in `year` (allocation as of
    `upto_month`) and the all-time Comp-Off balance. `exclude_date` leaves one
    entry out (used while editing that entry, so its own usage is refunded first).
    """
    out = {}
    for kind in ("el", "ml"):
        used = sum(float(e.get(f"{kind}_used") or 0) for e in entries
                   if e["date"][:4] == str(year) and e["date"] != exclude_date)
        alloc = allocated(kind, year, upto_month, cfg)
        out[kind] = {"allocated": alloc, "used": round(used, 2), "remaining": round(alloc - used, 2)}
    credit = sum(float(e.get("co_delta") or 0) for e in entries
                 if float(e.get("co_delta") or 0) > 0 and e["date"] != exclude_date)
    redeem = -sum(float(e.get("co_delta") or 0) for e in entries
                  if float(e.get("co_delta") or 0) < 0 and e["date"] != exclude_date)
    out["compoff"] = {"allocated": round(credit, 2), "used": round(redeem, 2),
                      "remaining": round(credit - redeem, 2)}
    return out


def resolve_entry(entry: dict, existing: list[dict], cfg: dict) -> tuple[dict, list[str]]:
    """
    Turn an admin's choice into concrete deductions, applying the zero-balance
    rule. `existing` = all of this employee's saved entries (the one being
    edited, if any, is ignored via its date).
    Returns (resolved_entry, warnings). Raises ValueError for invalid input.
    """
    status = entry.get("status")
    if status not in STATUSES:
        raise ValueError("Choose a status: Sick, Absent, Partially Absent or Compensatory Off")
    d = date.fromisoformat(entry["date"])
    bal = balances(existing, d.year, d.month, cfg, exclude_date=entry["date"])
    warnings: list[str] = []
    r = {"employee_id": entry["employee_id"], "date": entry["date"], "status": status,
         "half": None, "charge": None, "co_action": None,
         "el_used": 0.0, "ml_used": 0.0, "co_delta": 0.0, "lop": 0.0,
         "remarks": (entry.get("remarks") or "").strip()}

    if status == "sick":
        if bal["ml"]["remaining"] >= 1.0:
            r["ml_used"], r["charge"] = 1.0, "ML"
        else:
            r["lop"], r["charge"] = 1.0, "LOP"
            warnings.append(f"ML balance is {bal['ml']['remaining']:g} — this sick day is "
                            f"recorded as Loss of Pay (1.0 LOP).")

    elif status == "absent":
        charge = (entry.get("charge") or "LOP").upper()
        if charge not in ("EL", "LOP"):
            raise ValueError("Absent can be deducted from LOP or EL")
        if charge == "EL" and bal["el"]["remaining"] >= 1.0:
            r["el_used"], r["charge"] = 1.0, "EL"
        else:
            r["lop"], r["charge"] = 1.0, "LOP"
            if charge == "EL":
                warnings.append(f"EL balance is {bal['el']['remaining']:g} — this absent day is "
                                f"recorded as Loss of Pay (1.0 LOP).")

    elif status == "partial":
        half = entry.get("half")
        if half not in ("first", "second"):
            raise ValueError("Choose First Half or Second Half")
        charge = (entry.get("charge") or "").upper()
        if charge not in ("EL", "ML", "LOP"):
            raise ValueError("Choose what to deduct the half day from: EL, ML or LOP")
        r["half"] = half
        if charge in ("EL", "ML"):
            kind = charge.lower()
            if bal[kind]["remaining"] >= 0.5:
                r[f"{kind}_used"], r["charge"] = 0.5, charge
            else:
                r["lop"], r["charge"] = 0.5, "LOP"
                warnings.append(f"{charge} balance is {bal[kind]['remaining']:g} — this half day "
                                f"is recorded as Loss of Pay (0.5 LOP).")
        else:
            r["lop"], r["charge"] = 0.5, "LOP"

    elif status == "compoff":
        action = entry.get("co_action")
        if action == "credit":
            r["co_delta"], r["co_action"] = 1.0, "credit"
        elif action == "redeem":
            if bal["compoff"]["remaining"] < 1.0:
                raise ValueError(f"No Compensatory Off to redeem (balance {bal['compoff']['remaining']:g}).")
            r["co_delta"], r["co_action"] = -1.0, "redeem"
        else:
            raise ValueError("Choose Credit (+1) or Redeem (-1) for Compensatory Off")

    return r, warnings


def describe(e: dict) -> str:
    """Short human label, e.g. 'Partially Absent (first half, EL)'."""
    s = e["status"]
    if s == "sick":
        return "Sick (ML)" if e.get("ml_used") else "Sick (LOP — no ML)"
    if s == "absent":
        return "Absent (EL)" if e.get("el_used") else "Absent (LOP)"
    if s == "partial":
        return f"Partially Absent ({e.get('half')} half, {e.get('charge')})"
    if s == "compoff":
        return ("Compensatory Off credited (+1)" if e.get("co_action") == "credit"
                else "Compensatory Off redeemed (paid day)")
    return s


if __name__ == "__main__":
    cfg = {"el_quota": 12, "el_quota_period": "annual", "ml_quota": 1, "ml_quota_period": "monthly"}
    E = lambda d, **k: {"employee_id": "7", "date": d, **k}  # noqa: E731
    saved: list[dict] = []

    def save(entry):
        r, w = resolve_entry(entry, saved, cfg)
        saved[:] = [x for x in saved if x["date"] != r["date"]] + [r]
        return r, w

    # monthly ML accrual: by March, 3 ML allocated
    assert balances([], 2026, 3, cfg)["ml"]["allocated"] == 3
    r, w = save(E("2026-03-02", status="sick"))
    assert r["ml_used"] == 1 and not w
    save(E("2026-03-03", status="sick")); save(E("2026-03-04", status="sick"))
    r, w = save(E("2026-03-05", status="sick"))                     # 4th sick day, ML = 0
    assert r["lop"] == 1 and r["ml_used"] == 0 and w, (r, w)
    # partial EL
    r, w = save(E("2026-03-10", status="partial", half="first", charge="EL"))
    assert r["el_used"] == 0.5 and not w
    # comp-off: redeem without credit refused, then credit + redeem
    try:
        save(E("2026-03-11", status="compoff", co_action="redeem"))
        raise AssertionError("redeem without balance accepted")
    except ValueError:
        pass
    save(E("2026-03-14", status="compoff", co_action="credit"))
    r, _ = save(E("2026-03-15", status="compoff", co_action="redeem"))
    assert r["co_delta"] == -1
    # absent: LOP by default, EL when chosen, LOP + warning when EL can't cover it
    r, w = save(E("2026-03-16", status="absent"))
    assert r["lop"] == 1 and r["charge"] == "LOP" and not w
    r, w = save(E("2026-03-17", status="absent", charge="EL"))
    assert r["el_used"] == 1 and r["lop"] == 0 and not w and describe(r) == "Absent (EL)"
    saved[:] = [x for x in saved if x["date"] not in ("2026-03-16", "2026-03-17")]
    b = balances(saved, 2026, 3, cfg)
    assert b["ml"] == {"allocated": 3, "used": 3, "remaining": 0}, b
    assert b["el"]["remaining"] == 11.5 and b["compoff"]["remaining"] == 0, b
    # reversible: deleting a sick day refunds ML
    saved[:] = [x for x in saved if x["date"] != "2026-03-02"]
    assert balances(saved, 2026, 3, cfg)["ml"]["remaining"] == 1
    print("leave_engine self-test OK:", b)
