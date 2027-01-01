"""Confirmed Konasute differences. Keys are exact v2 titles and chart slots."""
from src.classes import difficulty

EVERLASTING = "Everlasting Message"
# This one is a different chart, never a score migration.
GRV = 19
ULT = 20

# Only these same-chart changes allow combining historical levels.
REVISIONS = {
    ("Ganymede kamome mix", difficulty.exhaust): (18, 17),
    ("Gate of Atlantis", difficulty.exhaust): (16, 15),
    ("Chant du Cygne", difficulty.exhaust): (18, 17),
    ("Shanghai Wu Long ～上海舞龍～", difficulty.exhaust): (18, 17),
    ("Verse IV", difficulty.exhaust): (18, 17),
    ("BabeL ～Next Story～", difficulty.exhaust): (18, 17),
    ("НУМЛ", difficulty.exhaust): (16, 15),
    ("Pure Evil (Kobaryo FTN-Remix)", difficulty.exhaust): (18, 17),
    ("Fiat Lux", difficulty.exhaust): (18, 17),
    ("Black Out", difficulty.maximum): (19, 18),
    ("rhythmology study", difficulty.maximum): (18, 17),
}
ARTISTS = {"Finally Dive -kors k Remix-", "ハレ トキドキ メランコリック"}


def is_everlasting_append(title, diff):
    return title == EVERLASTING and diff == difficulty.maximum


def pending(title, diff, level):
    return is_everlasting_append(title, diff) and level != GRV


def ambiguous_append(title, name, level=None):
    """Rival imports collapse chart names, so reject ambiguous rows first."""
    if title != EVERLASTING or name in ("NOV", "ADV", "EXH", "NOVICE", "ADVANCED", "EXHAUST"):
        return False
    if name == "ULT":
        return True
    return level != GRV if level else name not in ("GRV", "GRAVITY")


def effective_level(title, diff, level):
    revision = REVISIONS.get((title, diff))
    if revision and level in (None, revision[0]):
        return revision[1]
    return level


def correct_titles(titles):
    """Replace only confirmed old cells. Do not mutate shared v1 rows."""
    def replace(title, index, old, new):
        row = titles.get(title)
        if row and len(row) > index and row[index] == old:
            updated = list(row)
            updated[index] = new
            titles[title] = updated

    for (title, diff), (old, new) in REVISIONS.items():
        replace(title, 3 + diff.value, old, new)
    replace(EVERLASTING, 6, ULT, GRV)
    for title in ARTISTS:
        replace(title, 1, "ここなつ2.0", "ここなつ")


def portal_charts(music):
    """Keep normal slots and the actual GRV, never substitute AC-only ULT."""
    for chart in music.get("charts") or ():
        name = chart.get("difficulty")
        if music.get("title") == EVERLASTING and name not in ("NOV", "ADV", "EXH"):
            if name != "GRV" or str(chart.get("level")) != str(GRV):
                continue
        yield chart
