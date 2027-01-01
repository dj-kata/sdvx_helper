"""Physical observations never modify the catalogue."""
from src.select_addon import SLOTS


def observed_levels(row):
    levels = row.get("levels")
    details = row.get("level_details") or ()
    blank = len(details) == 4 and details[3].get("status") == "blank"
    return physical_levels(row.get("slot"), levels, blank)


def physical_levels(slot, levels, blank):
    if (not isinstance(levels, (list, tuple)) or len(levels) != 4 or slot not in SLOTS
            or (levels[3] is None) != blank):
        return None
    if levels[3] is None:
        if slot == "APPEND":
            return None
        levels = levels[:3]
    if all(type(v) is int and v > 0 for v in levels):
        return tuple(levels)


def compatible(row, levels):
    return matches(observed_levels(row), levels)


def matches(measured, levels):
    return measured is not None and measured == tuple(levels)[:len(measured)]
