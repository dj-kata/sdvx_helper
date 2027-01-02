"""Offline jacket proposals only; no application or registration writes."""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from heapq import nsmallest
import re

import numpy as np
from tools.select_progress import progress
from tools.select_portal_text import portal_display
from tools.select_levels import compatible, observed_levels
from src.select_addon import SLOTS

MAX_OLD_DISTANCE = 9
MIN_OLD_GAP = 4
MIN_TITLE_SIMILARITY = 0.96
NEAR_NEW_DISTANCE = 16
EVIDENCE_LIMIT = 8
TITLE_BLOCK = 64
EDGE_CACHE_LIMIT = 50_000
# Presentation-only unknown groups use complete-link, bounded for dense data.
MAX_GROUP_FEATURES = 64


def _hash_number(value, length):
    if not isinstance(value, str) or not re.fullmatch(rf"[0-9a-f]{{{length}}}", value):
        return None
    return int(value, 16)


def _add(rows, indexes, reason, other=None):
    for i in indexes:
        row = rows[i]
        if reason not in row["reasons"]:
            row["reasons"].append(reason)
        if other is not None:
            sources = row.setdefault("conflict_sources", [])
            if other != row["source"] and other not in sources and len(sources) < EVIDENCE_LIMIT:
                sources.append(other)


def _master_levels(master, song):
    return tuple(v if v else None for v in master["titles"][song][3:7])


def _legacy_index(master, charts, exclude_songs):
    excluded = set(exclude_songs)
    index = {slot: [] for slot in SLOTS}
    slots = {slot: master["jacket"].get(slot, {}) for slot in SLOTS}
    if any(not isinstance(values, dict) for values in slots.values()):
        raise ValueError("invalid legacy jacket map")
    for key, chart in sorted(charts.items()):
        song, slot = chart["song"], chart["slot"]
        if song in excluded:
            continue
        raw = slots[slot].get(song)
        # imagehash.hex_to_hash accepts case-insensitive legacy hex. New
        # proposal output remains canonical lowercase.
        value = _hash_number(raw.lower() if isinstance(raw, str) else raw, 16)
        if value is not None:
            index[slot].append((song, key, value))
    return index


def _ranking(index, slot, observed):
    if slot not in index or observed is None:
        return []
    # Rank distinct keys in the requested bucket. Deterministic ordering of
    # ties does not resolve them; a zero gap blocks direct proposals.
    scores = nsmallest(3, (((observed ^ value).bit_count(), song, key)
                           for song, key, value in index[slot]))
    return [{"distance": d, "song": song, "key": key} for d, song, key in scores]


def _global_check(ranked, song, key):
    """Require independent separation in the same slot before level filtering."""
    if len(ranked) < 2:
        return "no_global_runner_up"
    first, second = ranked[:2]
    if first.get("song") != song or first.get("key") != key:
        return "global_leader_mismatch"
    a, b = first.get("distance"), second.get("distance")
    if (not second.get("song") or second["song"] == song
            or type(a) is not int or type(b) is not int or not 0 <= a <= b <= 64):
        return "invalid_global_ranking"
    if a > MAX_OLD_DISTANCE:
        return "global_distance"
    return "passed" if b - a >= MIN_OLD_GAP else "global_ambiguous"


def strong_global(row, song, key):
    return _global_check(row.get("global_candidates") or [], song, key) == "passed"


class NearHashIndex:
    """Exact Hamming radius search without a pairwise matrix."""
    def __init__(self, values):
        self.tables = [{} for _ in range(17)]
        for value in sorted(set(values)):
            for table, chunk in zip(self.tables, self._chunks(value)):
                table.setdefault(chunk, []).append(value)

    @staticmethod
    def _chunks(value):
        # Radius <=16 implies an exact match in at least one of 17 blocks.
        yield value & 0xffff
        value >>= 16
        for _ in range(16):
            yield value & 0x7fff
            value >>= 15

    def near(self, observed):
        possible = set()
        for table, chunk in zip(self.tables, self._chunks(observed)):
            possible.update(table.get(chunk, ()))
        for value in sorted(possible):
            distance = (value ^ observed).bit_count()
            if distance <= NEAR_NEW_DISTANCE:
                yield value, distance


def _feature_data(features):
    if not isinstance(features, (list, tuple)) or len(features) != 3:
        return None
    result = tuple(np.asarray(v).reshape(-1) for v in features)
    if not all(v.size and np.issubdtype(v.dtype, np.number) and
               np.isfinite(v).all() and np.any(v) for v in result):
        return None
    return result


def _norm_sq(v):
    a = v.astype(np.float64, copy=False)
    return float(a @ a)


def _similarity(left, right, left_norm=None, right_norm=None, *, allow_scroll=False):
    """Compare every region independently. Integer threshold check is exact."""
    values = []
    for j, (a, b) in enumerate(zip(left, right, strict=True)):
        if a.shape != b.shape:
            return None
        a64 = a.astype(np.float64, copy=False)
        b64 = b.astype(np.float64, copy=False)
        dot = float(a64 @ b64)
        na = left_norm[j] if left_norm is not None else _norm_sq(a)
        nb = right_norm[j] if right_norm is not None else _norm_sq(b)
        if not na or not nb:
            return None
        value = dot / np.sqrt(na * nb)
        # cos >= 24/25, for integer pixels. Python ints avoid overflow.
        if allow_scroll and j == 1:
            pass
        elif np.issubdtype(a.dtype, np.integer) and np.issubdtype(b.dtype, np.integer):
            if dot < 0 or int(dot)**2 * 625 < int(na) * int(nb) * 576:
                return None
        elif value < MIN_TITLE_SIMILARITY:
            return None
        values.append(float(min(1.0, value)))
    return values


class TitleIndex:
    """Compare unique title pixels within equal-level buckets using bounded
    blocks. Cauchy-Schwarz on disjoint block norms gives a safe upper bound.
    """
    def __init__(self, rows, eligible, ambiguous=()):
        self.ambiguous = ambiguous
        self.rows = rows
        self.groups = []
        self.group_by_row = {}
        self.buckets = defaultdict(list)
        self.features = []
        self.norms = []
        self.projections = []
        unique = {}
        for i in eligible:
            row = rows[i]
            features = _feature_data(row.get("features"))
            if features is None:
                continue
            hashes = tuple((v.dtype.str, v.shape, sha256(v.tobytes()).digest()) for v in features)
            identity = (tuple(row["levels"]), hashes)
            g = unique.get(identity)
            if g is None:
                g = len(self.groups)
                unique[identity] = g
                self.groups.append([])
                self.features.append(features)
                norms = tuple(_norm_sq(v) for v in features)
                self.norms.append(norms)
                self.projections.append(tuple(self._projection(v, n) for v, n in zip(features, norms)))
                self.buckets[(identity[0], tuple(v.shape for v in features))].append(g)
            self.groups[g].append(i)
            self.group_by_row[i] = g
        self._cache = None

    @staticmethod
    def _projection(v, norm):
        a = v.astype(np.float64, copy=False)
        return np.sqrt(np.add.reduceat(a*a, np.arange(0, len(a), 128)) / norm)

    def compare(self, a, b):
        if a == b:
            return [1.0, 1.0, 1.0]
        args = self.features[a], self.features[b], self.norms[a], self.norms[b]
        exact = _similarity(*args)
        if exact is not None:
            return exact
        # A group can contain several different jackets. The relaxed edge
        # must be valid for EVERY pair it will represent.
        left, right = self.groups[a], self.groups[b]
        levels = observed_levels(self.rows[left[0]])
        if not levels or levels in self.ambiguous or levels != observed_levels(self.rows[right[0]]):
            return None
        values = _similarity(*args, allow_scroll=True)
        if values and all((int(self.rows[i]["hash16"], 16) ^ int(self.rows[j]["hash16"], 16)).bit_count()
                          <= NEAR_NEW_DISTANCE for i in left for j in right):
            return values

    def _block_matrix(self, ids, region, *, projection=False):
        if projection:
            return np.stack([self.projections[i][region] for i in ids])
        return np.stack([self.features[i][region].astype(np.float64) /
                         np.sqrt(self.norms[i][region]) for i in ids])

    def _stream(self):
        for bucket in self.buckets.values():
            for left_pos in range(0, len(bucket), TITLE_BLOCK):
                progress("曲名画像の比較")
                left = bucket[left_pos:left_pos+TITLE_BLOCK]
                left_proj = [self._block_matrix(left, r, projection=True) for r in range(3)]
                left_full = {}
                for right_pos in range(left_pos, len(bucket), TITLE_BLOCK):
                    right = bucket[right_pos:right_pos+TITLE_BLOCK]
                    mask = np.ones((len(left), len(right)), dtype=bool)
                    if left_pos == right_pos:
                        mask = np.triu(mask)
                    for region in (0, 2):
                        # Numerical cushion only in prefilters; exact scalar
                        # check below decides all surviving pairs.
                        upper = left_proj[region] @ self._block_matrix(right, region, projection=True).T
                        mask &= upper >= MIN_TITLE_SIMILARITY - 1e-12
                        if not mask.any():
                            break
                    if not mask.any():
                        continue
                    if np.count_nonzero(mask) > max(8, mask.size // 12):
                        for region in (0, 2):
                            if region not in left_full:
                                left_full[region] = self._block_matrix(left, region)
                            dots = left_full[region] @ self._block_matrix(right, region).T
                            mask &= dots >= MIN_TITLE_SIMILARITY - 1e-12
                            if not mask.any():
                                break
                    for ai, bi in np.argwhere(mask):
                        a, b = left[int(ai)], right[int(bi)]
                        values = self.compare(a, b)
                        if values is not None:
                            yield a, b, values

    def pairs(self):
        if self._cache is not None:
            yield from self._cache
            return
        cache = []
        for pair in self._stream():
            if cache is not None:
                if len(cache) < EDGE_CACHE_LIMIT:
                    cache.append(pair)
                else:
                    cache = None
            yield pair
        self._cache = cache


# Session-only side channel. Never trust the truncated report examples
# as a complete list of title conflicts, or change the PR4 report format.
_title_trace = ContextVar("title_trace", default=None)


@contextmanager
def title_trace():
    parents = {}
    token = _title_trace.set(parents)
    try:
        yield parents
    finally:
        _title_trace.reset(token)


def _root(parents, source):
    parents.setdefault(source, source)
    while parents[source] != source:
        parents[source] = parents[parents[source]]
        source = parents[source]
    return source


def title_components(parents):
    return {s: _root(parents, s) for s in parents}


def _title_conflicts(rows, index, direct, eligible):
    by_group = []
    for group in index.groups:
        slots = defaultdict(list)
        seeds = defaultdict(list)
        for i in group:
            if i in eligible:
                slots[rows[i]["slot"]].append(i)
            if i in direct:
                seeds[direct[i][0]].append(i)
        by_group.append((slots, seeds))
    for a, b, _ in index.pairs():
        left_slots, left_seeds = by_group[a]
        right_slots, right_seeds = by_group[b]
        if left_seeds and right_seeds and len(left_seeds.keys() | right_seeds.keys()) > 1:
            li = [i for seed in left_seeds.values() for i in seed]
            ri = [i for seed in right_seeds.values() for i in seed]
            parents = _title_trace.get()
            if parents is not None:
                root = _root(parents, rows[li[0]]["source"])
                for i in li + ri:
                    parents[_root(parents, rows[i]["source"])] = root
            _add(rows, li, "title_song_conflict", rows[ri[0]]["source"])
            _add(rows, ri, "title_song_conflict", rows[li[0]]["source"])
        for slot in left_slots.keys() & right_slots.keys():
            li, ri = left_slots[slot], right_slots[slot]
            if len({rows[i]["hash16"] for i in li + ri}) > 1:
                _add(rows, li, "same_slot_conflict", rows[ri[0]]["source"])
                _add(rows, ri, "same_slot_conflict", rows[li[0]]["source"])


def _check_exceptions(rows, addon, condition):
    if addon is None:
        return
    samples = defaultdict(list)
    for name, group in sorted(addon["exceptions"].items()):
        if condition not in (None, "all") and group["condition"] not in ("all", condition):
            continue
        for value in group["samples"]:
            samples[int(value, 16)].append((name, group))
    near = NearHashIndex(samples)
    for row in rows:
        h = _hash_number(row.get("hash16"), 64)
        if h is None:
            continue
        found = {}
        for value, distance in near.near(h):
            for name, group in samples[value]:
                match = {"name": name, "kind": group["kind"], "condition": group["condition"],
                         "distance": distance, "incomplete": group["incomplete"],
                         "songs": sorted(group["songs"])[:32], "song_count": len(group["songs"])}
                if name not in found or distance < found[name]["distance"]:
                    found[name] = match
        row["exception_matches"] = [found[k] for k in sorted(found)]
        if found and "known_exception" not in row["reasons"]:
            row["reasons"].append("known_exception")


def _addon_conflicts(rows, charts, addon, proposals):
    if addon is None:
        return
    normals = addon["normal"]
    by_hash = defaultdict(set)
    for key, value in normals.items():
        by_hash[int(value, 16)].add(charts[key]["song"])
    index = NearHashIndex(by_hash)
    for i, (song, key) in proposals.items():
        value = rows[i]["hash16"]
        if key in normals and normals[key] != value:
            _add(rows, [i], "addon_same_key_conflict")
        for h, _ in index.near(int(value, 16)):
            if by_hash[h] - {song}:
                _add(rows, [i], "addon_near_other_song")
                break


def _batch_conflicts(rows, title_index, eligible, proposals):
    # Unknown captures with incompatible titles/levels also indicate a
    # potentially shared jacket. Invalid captures cannot supply evidence.
    by_hash = defaultdict(lambda: defaultdict(list))
    by_key = defaultdict(list)
    for i in eligible:
        row = rows[i]
        song, key = proposals.get(i, (None, None))
        by_hash[int(row["hash16"], 16)][(song, title_index.group_by_row[i])].append(i)
        if key is not None:
            by_key[key].append(i)
    for indexes in by_key.values():
        if len({rows[i]["hash16"] for i in indexes}) > 1:
            _add(rows, indexes, "batch_same_key_conflict")
    near = NearHashIndex(by_hash)

    def different(left, right):
        (song_a, group_a), li = left
        (song_b, group_b), ri = right
        if song_a is not None and song_b is not None and song_a != song_b:
            return True
        # The same hypothesized song does not prove identity: two unknown
        # common-image captures can both rank to one old hash while their
        # observed titles disagree. Hold that contradiction as well.
        if group_a == group_b:
            return False
        first, second = rows[li[0]], rows[ri[0]]
        return (first["levels"] != second["levels"] or
                title_index.compare(group_a, group_b) is None)

    def hold_pending(left, right):
        for left_group in left.items():
            li = left_group[1]
            if all("batch_near_other_song" in rows[i]["reasons"] for i in li):
                continue
            for right_group in right.items():
                if different(left_group, right_group):
                    ri = right_group[1]
                    _add(rows, li, "batch_near_other_song", rows[ri[0]]["source"])
                    _add(rows, ri, "batch_near_other_song", rows[li[0]]["source"])
                    break

    for h in sorted(by_hash):
        left = by_hash[h]
        for other, _ in near.near(h):
            if other < h:
                continue
            right = by_hash[other]
            hold_pending(left, right)
            if h != other:
                hold_pending(right, left)


def _infer(rows, master, title_index, direct, targets, chart_by_song_slot):
    # Deduplicate by PNG digest; meta-invalid rows never enter direct.
    seen = set()
    seeds = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for i, (song, _) in sorted(direct.items()):
        row = rows[i]
        identity = (row["digest"], song, row["slot"])
        if identity in seen:
            continue
        seen.add(identity)
        seeds[title_index.group_by_row[i]][row["slot"]][song].append(i)
    slots = defaultdict(set)
    for i in targets:
        slots[title_index.group_by_row[i]].add(rows[i]["slot"])
    # Bounded sample and count of distinct source digests; at most two song
    # candidates need to be retained to prove an ambiguity.
    evidence = defaultdict(dict)

    def collect(target, source, similarities):
        if target not in slots or source not in seeds:
            return
        for slot in sorted(slots[target]):
            found = evidence[target, slot]
            for source_slot, songs in sorted(seeds[source].items()):
                if source_slot == slot:
                    continue
                for song, indexes in sorted(songs.items()):
                    if song not in found and len(found) >= 2:
                        continue
                    entry = found.setdefault(song, {"count": 0, "samples": []})
                    if source_slot in entry.setdefault("slots", set()):
                        continue
                    for i in indexes:
                        row = rows[i]
                        if row["digest"] in entry.setdefault("digests", set()):
                            continue
                        entry["slots"].add(source_slot)
                        entry["digests"].add(row["digest"])
                        entry["count"] += 1
                        entry["samples"].append({"source": row["source"], "digest": row["digest"],
                                                 "key": direct[i][1], "similarities": similarities})
                        break

    for a, b, similarities in title_index.pairs():
        collect(a, b, similarities)
        if a != b:
            collect(b, a, similarities)
    inferred = {}
    for i in sorted(targets):
        row = rows[i]
        found = evidence[title_index.group_by_row[i], row["slot"]]
        if len(found) > 1:
            _add(rows, [i], "ambiguous_title_evidence")
            continue
        if not found:
            continue
        song, entry = next(iter(found.items()))
        # A near legacy match for a different song must not be overridden.
        if any(c["song"] != song and c["distance"] <= MAX_OLD_DISTANCE for c in row["candidates"] + row["global_candidates"]):
            _add(rows, [i], "strong_legacy_conflict")
            continue
        key = chart_by_song_slot.get((song, row["slot"]))
        if key is None:
            _add(rows, [i], "inferred_chart_missing")
            continue
        if not compatible(row, _master_levels(master, song)):
            _add(rows, [i], "inferred_level_mismatch")
            continue
        inferred[i] = (song, key)
        row["evidence"] = sorted(entry["samples"], key=lambda item: item["source"])
        row["evidence_count"] = entry["count"]
    return inferred


def _group(rows, index):
    # Known proposals grouped by song. Unknowns are display-only,
    # complete-link groups: no A--B--C transitive claim.
    for row in rows:
        if row["proposal_song"] is not None:
            row["group_id"] = "song-" + sha256(row["proposal_song"].encode()).hexdigest()
    unknown = {g: [i for i in indexes if rows[i]["group_id"] is None]
               for g, indexes in enumerate(index.groups)}
    assignment = {}
    clusters = []

    def create(g):
        cluster = len(clusters)
        clusters.append([g])
        assignment[g] = cluster
        return cluster

    for a, b, _ in index.pairs():
        if a == b or not unknown[a] or not unknown[b]:
            continue
        if a not in assignment and b not in assignment:
            assignment[b] = create(a)
            clusters[assignment[a]].append(b)
        elif (a in assignment) != (b in assignment):
            anchor, new = (a, b) if a in assignment else (b, a)
            members = clusters[assignment[anchor]]
            if len(members) < MAX_GROUP_FEATURES and all(index.compare(new, g) is not None for g in members):
                assignment[new] = assignment[anchor]
                members.append(new)
    for g, indexes in unknown.items():
        if indexes and g not in assignment:
            create(g)
    for members in clusters:
        indexes = [i for g in members for i in unknown[g]]
        if indexes:
            group_id = "review-" + sha256(min(rows[i]["source"] for i in indexes).encode()).hexdigest()
            for i in indexes:
                rows[i]["group_id"] = group_id
    for row in rows:
        if row["group_id"] is None:
            row["group_id"] = "review-" + sha256(row["source"].encode()).hexdigest()


def propose(rows, master, charts, addon=None, condition=None, exclude_songs=()):
    """Mutate and return rows with deterministic results by relative source.

    exclude_songs is a negative-evaluation hook: it excludes all legacy
    entries of those songs, not their captured images or catalogue.
    The addon must have passed select_addon.validate.
    """
    rows.sort(key=lambda row: row["source"])
    legacy = _legacy_index(master, charts, exclude_songs)
    chart_by_song_slot = {(c["song"], c["slot"]): key for key, c in charts.items()}
    buckets = defaultdict(list)
    ambiguous = set()
    names = set()
    for song, info in master["titles"].items():
        levels = _master_levels(master, song)
        for prefix in (levels, levels[:3]):
            identity = prefix, portal_display(info[0]).casefold()
            if identity in names:
                ambiguous.add(prefix)
            names.add(identity)
    shared = set()
    for slot, entries in legacy.items():
        seen = {}
        for song, key, value in entries:
            if value in seen:
                shared.update((seen[value], key))
            seen[value] = key
        for song, key, value in entries:
            levels = _master_levels(master, song)
            for prefix in (levels, levels[:3]):
                buckets[slot, prefix].append((song, key, value))
    rank_cache, duplicate = {}, {}
    eligible, direct, legacy_reasons = set(), {}, {}
    for i, row in enumerate(rows):
        progress("候補順位", i, len(rows))
        row["reasons"] = list(dict.fromkeys(row.get("reasons", ())))
        row.update(status="invalid" if row.get("invalid") else "review",
                   proposal_key=None, proposal_song=None, proposal_title=None, group_id=None,
                   evidence=[], evidence_count=0, exception_matches=[], conflict_sources=[],
                   addon_checked=addon is not None)
        digest = row.get("digest")
        # Pending manual images never provide ordinary proposal evidence.
        # Deduplicate only exact PNG sets (not their metadata); keep this
        # separate from the normal capture namespace and preserve row identity.
        identity = (("manual", row.get("capture_provenance", {}).get("png_digest"))
                    if row.get("capture_only") and digest is not None else digest)
        row["duplicate_of"] = duplicate.get(identity) if digest is not None else None
        if digest is not None:
            duplicate.setdefault(identity, row["source"])
        slot, observed = row.get("slot"), _hash_number(row.get("hash8"), 16)
        measured = observed_levels(row)
        global_key = slot, observed
        if global_key not in rank_cache:
            rank_cache[global_key] = _ranking(legacy, slot, observed)
        row["global_candidates"] = rank_cache[global_key]
        cache_key = slot, observed, measured
        if cache_key not in rank_cache:
            rank_cache[cache_key] = _ranking(buckets, (slot, measured), observed)
        candidates = [dict(c, title=charts[c["key"]]["title"], level=charts[c["key"]]["level"])
                      for c in rank_cache[cache_key]]
        gap = candidates[1]["distance"] - candidates[0]["distance"] if len(candidates) > 1 else None
        ranked = row["global_candidates"]
        check = (_global_check(ranked, candidates[0]["song"], candidates[0]["key"])
                 if len(candidates) == 1 else None)
        row.update(candidates=candidates, candidate_gap=gap, candidate_tie=gap == 0,
                   global_gap=(ranked[1]["distance"] - ranked[0]["distance"]
                               if len(ranked) >= 2 else None), single_candidate_check=check)
        new_hash = _hash_number(row.get("hash16"), 64)
        levels = row.get("levels")
        if slot not in SLOTS:
            _add(rows, [i], "slot_unavailable")
        if observed is None or not new_hash:
            _add(rows, [i], "jacket_unavailable")
        if not isinstance(levels, (tuple, list)) or len(levels) != 4 or any(
                v is not None and (type(v) is not int or v <= 0) for v in levels):
            _add(rows, [i], "levels_unavailable")
        elif slot in SLOTS and levels[list(SLOTS).index(slot)] is None:
            _add(rows, [i], "selected_level_blank")
        if not measured:
            _add(rows, [i], "levels_unavailable")
        if _feature_data(row.get("features")) is None:
            _add(rows, [i], "title_unavailable")
        if row.get("capture_only"):
            _add(rows, [i], "manual_link_required")
            continue
        if row.get("invalid") or row["reasons"]:
            continue
        eligible.add(i)
        global_top = row["global_candidates"]
        # Keep strong contradictions visible, including exact legacy hashes
        # shared by different songs across incompatible level buckets.
        if global_top and global_top[0]["distance"] <= MAX_OLD_DISTANCE and (
                not candidates or (global_top[0]["song"] != candidates[0]["song"]
                and (global_top[0]["distance"] == 0 or
                     candidates[0]["distance"] - global_top[0]["distance"] >= MIN_OLD_GAP))):
            _add(rows, [i], "legacy_level_mismatch")
        elif candidates and candidates[0]["key"] in shared and candidates[0]["distance"] <= MAX_OLD_DISTANCE:
            legacy_reasons[i] = "shared_legacy_hash"
        elif candidates and any(c["song"] != candidates[0]["song"] and c["distance"] == candidates[0]["distance"]
                                for c in global_top if c["distance"] <= MAX_OLD_DISTANCE):
            legacy_reasons[i] = "legacy_ambiguous"
        elif not candidates:
            legacy_reasons[i] = "legacy_no_candidate"
        elif candidates[0]["distance"] > MAX_OLD_DISTANCE:
            legacy_reasons[i] = "legacy_distance"
        elif gap is None:
            if check == "passed":
                direct[i] = candidates[0]["song"], candidates[0]["key"]
            else:
                legacy_reasons[i] = "legacy_no_runner_up"
        elif gap < MIN_OLD_GAP:
            legacy_reasons[i] = "legacy_ambiguous"
        else:
            direct[i] = candidates[0]["song"], candidates[0]["key"]

    _check_exceptions(rows, addon, condition)
    index = TitleIndex(rows, sorted(eligible), ambiguous)
    direct = {i: value for i, value in direct.items() if i in eligible and not rows[i]["reasons"]}
    _title_conflicts(rows, index, direct, eligible)
    _addon_conflicts(rows, charts, addon, direct)
    _batch_conflicts(rows, index, eligible, direct)
    direct = {i: value for i, value in direct.items() if not rows[i]["reasons"]}

    # Monotonic disqualification: never resurrect a conflicting row.
    # If a direct seed becomes ineligible, re-evaluate remaining inferences.
    while True:
        targets = {i for i in eligible if i not in direct and not rows[i]["reasons"]}
        for i in targets:
            rows[i]["evidence"] = []
            rows[i]["evidence_count"] = 0
        inferred = _infer(rows, master, index, direct, targets, chart_by_song_slot)
        proposed = {**direct, **inferred}
        _addon_conflicts(rows, charts, addon, inferred)
        _batch_conflicts(rows, index, eligible, proposed)
        remaining = {i: value for i, value in direct.items() if not rows[i]["reasons"]}
        if len(remaining) == len(direct):
            break
        direct = remaining
    for i, row in enumerate(rows):
        if not row["reasons"] and (i in direct or i in inferred):
            song, key = direct.get(i, inferred.get(i))
            row.update(status="direct" if i in direct else "inferred",
                       proposal_key=key, proposal_song=song, proposal_title=charts[key]["title"])
        else:
            row["evidence"] = []
            row["evidence_count"] = 0
            if i in legacy_reasons:
                _add(rows, [i], legacy_reasons[i])
            if not row["reasons"]:
                _add(rows, [i], "no_eligible_direct_evidence")
        row["conflict_sources"].sort()
        row["reasons"] = sorted(set(row["reasons"]))
    _group(rows, index)
    return rows
