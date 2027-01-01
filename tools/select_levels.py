"""Physical observations never modify the catalogue."""
from src.select_addon import SLOTS


def observed_levels(row):
    levels = row.get("levels")
    if not isinstance(levels, (list, tuple)) or len(levels) != 4 or row.get("slot") not in SLOTS:
        return None
    if levels[3] is None:
        details = row.get("level_details") or ()
        if len(details) != 4 or details[3].get("status") != "blank" or row["slot"] == "APPEND":
            return None
        levels = levels[:3]
    if all(type(v) is int and v > 0 for v in levels):
        return tuple(levels)


def compatible(row, levels):
    measured = observed_levels(row)
    return measured is not None and measured == tuple(levels)[:len(measured)]
