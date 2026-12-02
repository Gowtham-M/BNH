"""
holidays_in.py
==============
A preset list of Indian holidays for 2025-2027 used to seed the app's holiday
list (Policy & Leaves -> Holidays -> "Add Indian holidays").

These are a convenience starting point, NOT an authority:
  * The 3 fixed national holidays (Republic Day 26 Jan, Independence Day 15 Aug,
    Gandhi Jayanti 2 Oct) are certain.
  * Festival dates follow the lunar calendar and can shift by a day with the moon
    sighting, and several are state-specific. Islamic dates (Eid, Bakrid, Muharram)
    are especially approximate.

Everything seeded here is editable in the app: the admin can delete any date or
add their own, and seeding never overwrites a date that already exists. Weekly
offs (e.g. every Sunday) are handled separately in the policy, not here.
"""

from __future__ import annotations

# (ISO date, name)
INDIAN_HOLIDAYS: list[dict] = [{"date": d, "name": n} for d, n in [
    # ---- 2025 ----
    ("2025-01-26", "Republic Day"),
    ("2025-01-14", "Makar Sankranti / Pongal"),
    ("2025-02-26", "Maha Shivaratri"),
    ("2025-03-14", "Holi"),
    ("2025-03-31", "Eid al-Fitr (Ramzan)"),
    ("2025-04-06", "Ram Navami"),
    ("2025-04-10", "Mahavir Jayanti"),
    ("2025-04-18", "Good Friday"),
    ("2025-05-12", "Buddha Purnima"),
    ("2025-06-07", "Bakrid (Eid al-Adha)"),
    ("2025-07-06", "Muharram"),
    ("2025-08-15", "Independence Day"),
    ("2025-08-16", "Janmashtami"),
    ("2025-08-27", "Ganesh Chaturthi"),
    ("2025-10-02", "Gandhi Jayanti & Dussehra"),
    ("2025-10-20", "Diwali"),
    ("2025-11-05", "Guru Nanak Jayanti"),
    ("2025-12-25", "Christmas"),

    # ---- 2026 ----
    ("2026-01-26", "Republic Day"),
    ("2026-01-14", "Makar Sankranti / Pongal"),
    ("2026-02-15", "Maha Shivaratri"),
    ("2026-03-04", "Holi"),
    ("2026-03-21", "Eid al-Fitr (Ramzan)"),
    ("2026-03-26", "Ram Navami"),
    ("2026-04-03", "Good Friday"),
    ("2026-05-01", "Buddha Purnima"),
    ("2026-05-27", "Bakrid (Eid al-Adha)"),
    ("2026-08-15", "Independence Day"),
    ("2026-09-04", "Janmashtami"),
    ("2026-09-14", "Ganesh Chaturthi"),
    ("2026-10-02", "Gandhi Jayanti"),
    ("2026-10-20", "Dussehra"),
    ("2026-11-08", "Diwali"),
    ("2026-11-24", "Guru Nanak Jayanti"),
    ("2026-12-25", "Christmas"),

    # ---- 2027 (dates most likely to shift — verify before relying on them) ----
    ("2027-01-26", "Republic Day"),
    ("2027-01-14", "Makar Sankranti / Pongal"),
    ("2027-03-23", "Holi"),
    ("2027-03-26", "Good Friday"),
    ("2027-04-15", "Ram Navami"),
    ("2027-05-20", "Buddha Purnima"),
    ("2027-08-15", "Independence Day"),
    ("2027-08-25", "Janmashtami"),
    ("2027-09-04", "Ganesh Chaturthi"),
    ("2027-10-02", "Gandhi Jayanti"),
    ("2027-10-09", "Dussehra"),
    ("2027-10-29", "Diwali"),
    ("2027-11-14", "Guru Nanak Jayanti"),
    ("2027-12-25", "Christmas"),
]]


if __name__ == "__main__":
    from datetime import date
    seen = set()
    for h in INDIAN_HOLIDAYS:
        date.fromisoformat(h["date"])          # validates format
        assert h["date"] not in seen, f"duplicate {h['date']}"
        seen.add(h["date"])
    print(f"holidays_in self-test OK: {len(INDIAN_HOLIDAYS)} holidays, "
          f"{min(seen)} .. {max(seen)}")
