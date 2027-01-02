"""Offline truth only. Never use evaluated jacket pixels, tab winners or model predictions."""
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter_ns
import unicodedata

import numpy as np

from src.select_addon import SLOTS, require
from tools.select_levels import matches, physical_levels
from tools.select_portal_text import portal_display
from tools.select_propose_image import levels_measure, right_measure, title_features


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def name_key(title):
    return "".join(x for x in unicodedata.normalize("NFKC", portal_display(title)).casefold()
                   if x.isalnum())


def features(parts):
    return title_features({name+".png": parts[name] for name in ("title", "title_right")})


def title_id(parts):
    vectors = features(parts)
    return sha256(b"".join(v.tobytes() for v in vectors)).hexdigest() if vectors else None


def text_vector(parts):
    vectors = features(parts)
    if not vectors:
        return None
    small = []
    for v in vectors:
        pooled = v[:(v.size//128)*128].reshape(128, -1).mean(axis=1, dtype=np.float32)
        norm = np.linalg.norm(pooled)
        if norm < 1e-6:
            return None
        small.append(pooled/norm)
    return np.concatenate(small)


class References:
    def __init__(self, master, charts):
        self.charts = charts
        self.titles = master["titles"]
        self.names = Counter(name_key(row[0]) for row in self.titles.values())
        self.lookup = {(c["song"], c["slot"]): k for k,c in charts.items()}
        self.exact = defaultdict(set)
        self.common_ns = self.rank_ns = 0
        self.verified = set()
        self.samples = []
        self.vectors = []
        self.files = {}
        self.aliases = set()
        self.stamps, self.ids = set(), set()

    def add(self, source, decision, parts):
        key = decision["key"]
        song = self.charts[key]["song"]
        self.files[source] = dict(key=key, digest=decision["digest"])
        if decision.get("alias"):
            self.aliases.add(key)
        vector = text_vector(parts)
        if vector is None:
            return
        normal = decision["status"] == "approved" and self.charts[key]["registered"]
        if normal:
            self.exact[title_id(parts)].add(song)
            self.verified.add(key)
        self.vectors.append(vector)
        self.samples.append((song, key, source, normal))

    def freeze(self):
        require(self.vectors, "No verified text references")
        self.matrix = np.stack(self.vectors)
        self.vectors.clear()
        normal_songs = {c["song"] for c in self.charts.values() if c["registered"]}
        self.complete = {self.charts[k]["song"] for k in self.verified} == normal_songs

    def rank(self, vector):
        if vector is None:
            return []
        # Compare ALL references first. A second slot of the winner is not a runner-up.
        regions = np.einsum("nri,ri->nr", self.matrix.reshape(-1,3,128), vector.reshape(3,128))
        scores = regions.mean(axis=1)
        ranked, seen = [], set()
        for i in np.argsort(-scores, kind="stable"):
            song, key, source, normal = self.samples[i]
            if song not in seen:
                ranked.append(dict(song=song, reference=source, ref_key=key, normal=normal,
                                   cosine=float(scores[i]), regions=regions[i].tolist()))
                seen.add(song)
                if len(ranked) == 3:
                    break
        return ranked

    def measure(self, parts, cal):
        start = perf_counter_ns()
        badge = right_measure(parts["difficulty"], cal["right"], None, None)
        slot, level = badge["matched_slot"], badge["matched_level"]
        levels, details, errors = levels_measure(parts["levels"], cal["digits"])
        observed = physical_levels(slot, levels, details[3]["status"] == "blank")
        exact = self.exact.get(title_id(parts), set())
        rank_start = perf_counter_ns()
        top = self.rank(text_vector(parts))
        gap = top[0]["cosine"] - top[1]["cosine"] if len(top) > 1 else None
        reasons = []
        if not self.complete:
            reasons.append("incomplete_references")
        if gap is None or gap <= 0:
            reasons.append("no_distinct_runner_or_tie")
        if slot not in SLOTS or not level:
            reasons.append("right_unverified")
        if not observed or errors:
            reasons.append("level_read")
        candidate = old = None
        if len(exact) == 1 and slot in SLOTS and level and not errors:
            song = next(iter(exact))
            if levels == list(self.titles[song][3:7]) and levels[list(SLOTS).index(slot)] == level:
                old = self.lookup.get((song, slot))
        if top:
            song = top[0]["song"]
            candidate = self.lookup.get((song, slot))
            if not top[0]["normal"] or candidate not in self.verified:
                reasons.append("not_confirmed_normal")
            if (self.names[name_key(self.titles[song][0])] != 1 or candidate in self.aliases
                    or top[0]["ref_key"] in self.aliases or (exact and exact != {song})):
                reasons.append("alias_or_ambiguous")
            if not matches(observed, self.titles[song][3:7]) or (
                    slot in SLOTS and levels[list(SLOTS).index(slot)] != level):
                reasons.append("level_conflict")
        else:
            reasons.append("missing_text")
        self.common_ns += rank_start-start
        self.rank_ns += perf_counter_ns()-rank_start
        return dict(top=top, gap=gap, right_slot=slot, right_level=level, levels=levels,
                    old=old, exact_in_reference=bool(exact), exact=bool(top and exact == {top[0]["song"]}),
                    candidate=candidate, reasons=reasons, order="not_verified")


def decide(e, limits=None):
    reasons = e["reasons"].copy()
    if not reasons:
        # Uncalibrated proximity is never truth. Exact matches must also be unique.
        if not e["exact"] and not limits:
            reasons.append("uncalibrated")
        else:
            minimum, gap = limits or (0.99999, 0.01)
            if e["top"][0]["cosine"] < minimum or min(e["top"][0]["regions"]) < 0.93:
                reasons.append("weak_text")
            if e["gap"] < gap:
                reasons.append("close_other_song")
    return (None if reasons else e["candidate"]), reasons


def check_order(rows, order):
    """Optional owner-verified ALL song list. Veto only. Never fill a gap."""
    if not order:
        return
    require(isinstance(order, list) and all(isinstance(x,str) for x in order)
            and len(order) == len(set(order)), "Bad ALL order")
    positions = {s:i for i,s in enumerate(order)}
    trials = defaultdict(list)
    for source, r in rows.items():
        if r["test"] == "T1":
            trials[Path(source).parent].append(r)
    for trial in trials.values():
        previous = None
        seen = set()
        for r in sorted(trial, key=lambda row: row["stamp"]):
            e = r["evidence"]
            if not r["auto"] or e["top"][0]["song"] not in positions:
                previous = None
                continue
            pos = positions[e["top"][0]["song"]]
            now = datetime.fromisoformat(r["stamp"]).timestamp()
            e["order"] = "trial_or_gap"
            if previous and 0 < now - previous[0] <= 30:
                before = previous[1]
                if pos not in (before, before+1) or r["auto"] in seen:
                    for target in (previous[2], r):
                        target["evidence"]["order"] = "conflict"
                        target["auto"] = None
                        target["hold"] = ["order_conflict"]
                    previous = None
                    continue
                e["order"] = "consistent"
            else:
                seen.clear()
            seen.add(r["auto"])
            previous = now, pos, r


def initial(plan, sha):
    return dict(plan=sha, scope={}, rows={
        s: dict(seal=r["seal"], key=r["auto"], method="auto" if r["auto"] else "hold",
                reason=("exact" if r["evidence"]["exact"] else "calibrated") if r["auto"] else "unconfirmed")
        for s,r in plan["rows"].items()})


def validate(plan, sha, answer, charts):
    require(isinstance(answer,dict) and set(answer)=={"plan","scope","rows"} and answer["plan"]==sha
            and isinstance(answer["rows"],dict) and answer["rows"].keys()==plan["rows"].keys()
            and isinstance(answer["scope"],dict), "Wrong plan or truth set")
    seed = initial(plan, sha)
    for s,d in answer["rows"].items():
        r = plan["rows"][s]
        require(isinstance(d,dict) and set(d)=={"seal","method","key","reason"}
                and d["seal"]==r["seal"] and isinstance(d["reason"],str) and d["reason"].strip(),
                "Invalid evidence")
        if d["method"] == "auto":
            require(r["test"]=="T1" and not plan["practice"] and d==seed["rows"][s]
                    and d["key"] in charts, "Unconfirmed automatic label")
        else:
            require((d["method"]=="hold" and d["key"] is None)
                    or (d["method"]=="manual" and d["key"] in charts), "Invalid truth decision")
    return {s:d["key"] for s,d in answer["rows"].items()}


def summary(rows, answers=None, limits=None, charts=None):
    results = Counter()
    holds = Counter()
    gaps = []
    for source, row in rows.items():
        if row["test"] != "T1":
            continue
        e = row["evidence"]
        key, why = decide(e, limits) if limits else (row["auto"], row["hold"])
        results["total"] += 1
        results["exact_in_reference"] += int(e.get("exact_in_reference",False))
        results["old_auto"] += int(bool(e["old"]))
        results["old_visual"] += int(not e["old"])
        results["proposed_auto"] += int(bool(key))
        results["visual"] += int(not key)
        if e["gap"] is not None:
            gaps.append(e["gap"])
        holds.update(why)
        if answers is not None and answers[source]["method"]=="manual":
            expected = answers[source]["key"]
            results["human_checked"] += 1
            results["old_wrong"] += int(bool(e["old"]) and e["old"] != expected)
            results["auto_wrong"] += int(bool(key) and key != expected)
            results["first_chart_correct"] += int(e["candidate"] == expected)
            results["first_song_correct"] += int(bool(e["top"]) and e["top"][0]["song"] == charts[expected]["song"])
            results["outside_top3"] += int(not any(c["song"]==charts[expected]["song"] for c in e["top"]))
    return dict(results, holds=dict(holds), min_gap=min(gaps, default=None),
                median_gap=float(np.median(gaps)) if gaps else None,
                unchecked=results["total"]-results["human_checked"])


GRID = [(score, margin) for score in (0.999,0.995,0.99,0.98,0.97) for margin in (0.05,0.03,0.02,0.01)]


def calibrate(rows, answers, charts):
    """Fit on a separate manually checked set, never on final T1 or proxy labels."""
    require(rows and rows.keys()==answers.keys()
            and len({r["stamp"] for r in rows.values()}) == len(rows)
            and len({Path(s).name for s in rows}) == len(rows)
            and all(r["test"]=="T1" and answers[s]["method"]=="manual"
                    and answers[s]["key"] in charts and answers[s]["seal"]==r["seal"]
                         for s,r in rows.items()), "All practice rows need manual truth")
    best = None
    for limits in GRID:
        accepted = defaultdict(set)
        for s,r in rows.items():
            key, _ = decide(r["evidence"], limits)
            if key and key != answers[s]["key"]:
                break
            if key:
                accepted[charts[key]["slot"]].add(key)
        else:
            if all(len(accepted[k]) >= 50 for k in SLOTS):
                score = sum(map(len,accepted.values()))
                if best is None or score > best[0]:
                    best = score, limits
    return best[1] if best else None
