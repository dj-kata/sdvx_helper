"""Private candidate sheet. It conveys no approval or direct evidence."""
from collections import Counter, defaultdict
import re

from src.select_addon import SLOTS, require
from tools.select_levels import compatible, physical_levels, matches
from tools.select_propose_match import MAX_OLD_DISTANCE

FIELDS = {"source", "digest", "meta_sha256", "song", "slot", "levels", "all_no", "individual"}
WEAK = {"legacy_distance", "legacy_ambiguous", "legacy_no_candidate",
        "legacy_no_runner_up", "no_eligible_direct_evidence"}


def fingerprint(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


EXTERNAL = FIELDS | {"external_jpeg", "chart_key", "hash16"}


def external(item):
    return isinstance(item, dict) and set(item) == EXTERNAL and item["external_jpeg"] is True


def resolve(item, titles, keys, *, jpeg=False):
    if not (isinstance(item, dict) and (external(item) if jpeg else set(item) == FIELDS)
            and all(isinstance(item[k], str) and item[k] for k in ("source", "song", "slot"))
            and fingerprint(item["digest"])
            and (item["meta_sha256"] is None if jpeg else fingerprint(item["meta_sha256"]))
            and type(item["individual"]) is bool and type(item["all_no"]) is int
            and item["all_no"] > 0 and item["slot"] in SLOTS and item["song"] in titles
            and isinstance(item["levels"], list)):
        return None
    # Preliminary catalogue check only. The actual blank must be measured below.
    levels = item["levels"]
    measured = physical_levels(item["slot"], levels, len(levels) == 4 and levels[3] is None)
    if jpeg and measured != tuple(n for n in titles[item["song"]][3:7] if n):
        return None
    if not matches(measured, titles[item["song"]][3:7]):
        return None
    key = keys.get((item["song"], item["slot"]))
    if jpeg and (item["chart_key"] != key or not fingerprint(item["hash16"])):
        return None
    return key


def verified(row, item):
    right = row.get("right_check") or {}
    return ((not external(item) or (row.get("hash16") == item["hash16"]
                                    and "meta_sha256" in row and row["meta_sha256"] is None))
            and not row.get("capture_only") and not row.get("invalid")
            and row["status"] != "invalid" and not row.get("exception_matches")
            and all(row.get(k) == item[k] for k in ("source", "digest", "meta_sha256", "slot", "levels"))
            and compatible(row, item["levels"]) and right.get("status") == "match"
            and right.get("matched_slot") == item["slot"]
            and right.get("matched_level") == item["levels"][list(SLOTS).index(item["slot"])])


def weak_only(row, song):
    return not (set(row["reasons"]) - WEAK) and not any(
        c["song"] != song and c["distance"] <= MAX_OLD_DISTANCE
        for c in row.get("global_candidates", []) + row.get("candidates", []))


def preview(session, data):
    require(isinstance(data, dict) and type(data.get("schema")) is int and data["schema"] in (1, 2)
            and fingerprint(data.get("origin_master_sha256")) and isinstance(data.get("rows"), list),
            "候補表の形式が不正です")
    items = data["rows"]
    jpeg = data["schema"] == 2
    if jpeg:
        require(data.get("origin") == "external_jpeg" and fingerprint(data.get("csv_sha256")) and
                data["origin_master_sha256"] == session.inputs.header["master"],
                "外部画像の出所またはマスタが不一致です")
        session.inputs.revalidate()
    keys = [resolve(item, session.inputs.master["titles"], session.chart_keys, jpeg=jpeg)
            for item in items]
    counts = Counter(keys)
    sources = Counter(i["source"] for i in items if isinstance(i, dict) and isinstance(i.get("source"), str))
    digests = Counter(i["digest"] for i in items if isinstance(i, dict) and fingerprint(i.get("digest")))
    existing = Counter(session.effective_key(s) for s in session.rows)
    proposed = defaultdict(set)
    for i, k in zip(items, keys):
        if k and i["source"] in session.rows:
            proposed[session.rows[i["source"]].get("hash16")].add(i["song"])
    results = []
    for i, key in zip(items, keys):
        source = i["source"] if key else None
        r = session.rows.get(source)
        current = session.effective_key(source) if r else None
        if (not key or not r or not verified(r, i)
                or jpeg and not external_folder(session.inputs, source)):
            verdict = "無効"
        elif (counts[key] > 1 or sources[source] > 1 or digests[i["digest"]] > 1
              or session.digest_counts[r["digest"]] > 1 or existing[key] > int(current == key)
              or current not in (None, key) or r.get("proposal_key") not in (None, key)
              or session._hard(source, key)
              or any(proposed.get(h, set()) - {i["song"]} for h in session._near_values(r["hash16"]))):
            verdict = "競合"
        elif current == key:
            verdict = "一致済み"
        elif source in session.decisions:
            verdict = "競合"
        elif i["individual"] or not weak_only(r, i["song"]):
            verdict = "個別確認"
        else:
            verdict = "新規"
        results.append((verdict, key))
    return results


def external_folder(inputs, source):
    from tools.select_propose import SIZES, safe_path
    folder = safe_path(inputs.root / source)
    return {p.name for p in folder.iterdir()} == set(SIZES)
