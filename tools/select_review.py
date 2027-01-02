"""Local operator review of unapproved PR4 proposals. Registration is separate."""
from __future__ import annotations

import argparse
from copy import deepcopy
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from src.select_addon import parse, require, valid_hash
from tools.select_review_inputs import (
    load_inputs, create_work, load_state, save_state, save_new_output, work_lock, state_fingerprint,
)
from tools.select_review_ledger import build_ledger, assignment_keys, collaboration_payload
from tools.select_propose import read_bytes, safe_path
from tools.select_propose_match import NearHashIndex
from tools.select_levels import compatible
from tools.select_progress import progress, cli_progress
from tools.select_review_single import single_root_failure, can_alias
from tools import select_candidates as candidates
from tools.select_portal_text import master_artist, portal_search_text

STATUSES = {"pending", "approved", "rejected", "example", "reshoot"}
HARD_REASONS = {"transition", "invalid_meta", "flat_jacket", "jacket_unavailable",
                "known_exception", "right_conflict", "title_song_conflict",
                "batch_near_other_song", "addon_near_other_song"}
RESOLVABLE = {"batch_near_other_song", "title_song_conflict"}
EXAMPLE_HINT = "先に『曲・枠を訂正』で曲と譜面を指定してください"
NORMAL = {"direct", "inferred"}


class ReviewSession:
    def __init__(self, inputs, work, *, resume=False):
        self.inputs = inputs
        self._reading_holds = set(inputs.identity.get("contributor_holds", ()))
        self.work = Path(work).absolute()
        self.rows = {r["source"]: r for r in inputs.rows}
        self.state = load_state(inputs, self.work) if resume else create_work(inputs, self.work)
        self._reading_holds.update(self.state.get("reading_holds", ()))
        self.decisions = self.state["decisions"]
        # Keep a legacy unlinked sample verbatim, never as an exportable decision.
        # Its original on-disk fingerprint still protects against concurrent edits.
        self._unlinked = {
            s: d.copy() for s, d in self.decisions.items()
            if isinstance(d, dict) and d.get("status") == "example" and d.get("key") is None
        }
        self.chart_keys = {(c["song"], c["slot"]): k for k, c in inputs.charts.items()}
        self.digest_counts = Counter(r.get("digest") for r in inputs.rows)
        self.undo = {}
        self._key_counts = Counter()
        self._saved_fingerprint = state_fingerprint(self.state)
        self._sheets = self._sheet_fingerprint()
        self._dependents = defaultdict(set)
        self._proposal_groups = defaultdict(list)
        self._hash_sources = defaultdict(list)
        self._hash_songs_cache = {}
        self._conflict_cache = {}
        for r in inputs.rows:
            if r.get("proposal_song") is not None:
                self._proposal_groups[r["proposal_song"]].append(r["source"])
            if valid_hash(r.get('hash16')):
                self._hash_sources[r['hash16']].append(r['source'])
            if r["status"] == "inferred":
                self._dependents[r["proposal_song"]].add(r["source"])
        self._title_members = defaultdict(set)
        for source, root in (getattr(inputs, "title_links", None) or {}).items():
            self._title_members[root].add(source)
        self._addon_hash_songs = defaultdict(set)
        for key, value in (inputs.addon or {}).get("normal", {}).items():
            self._addon_hash_songs[value].add(inputs.charts[key]["song"])
        self._near_index = NearHashIndex(int(v, 16) for v in
                                         (self._hash_sources.keys() | self._addon_hash_songs.keys()))
        self._validate(draft=self.unverified)
        if self.state.get("candidate_files"):
            try:
                self._check_sheets()
            except ValueError:
                if not self.inputs.changed:
                    raise

    @property
    def unverified(self):
        return bool(self.inputs.problem or self.state.get("unverified"))

    def mark_changed(self, reason="原本を再照合してください"):
        self.inputs.mark_changed(reason)

    def dirty(self):
        return (state_fingerprint(self.state) != self._saved_fingerprint
                or (self.inputs.changed and not self.state.get("unverified")))

    def _sheet_fingerprint(self):
        return state_fingerprint([self.state.get(k, {}) for k in
                                  ("imports", "individual", "candidate_files", "reading_holds")])

    def _add_reading_holds(self, data):
        if isinstance(data, dict) and data.get("schema") == 2:
            sources = data.get("held_sources", [])
            require(isinstance(sources, list) and all(
                isinstance(s, str) and s in self.rows for s in sources), "読取保留一覧が不正です")
            self._reading_holds.update(sources)

    def _require_no_reading_holds(self):
        require(not self._reading_holds,
                f"読取保留 {len(self._reading_holds)} 件のため登録用の書き出しはできません。"
                "校正・参照画像を確認し、新しい作業先で再解析してください。")

    def _check_sheets(self):
        require(self._sheets == self._sheet_fingerprint(), "候補表の取込結果が変化しました")
        linked = self.state.get("candidate_files", {})
        available = set()
        for path, digest in linked.items():
            try:
                location = Path(path)
                require(location.is_absolute() and not str(location).startswith(("//", chr(92)*2))
                        and location.suffix.lower() == ".json", "候補表パス不正")
                raw = read_bytes(location, 16 * 1024 * 1024)
                require(sha256(raw).hexdigest() == digest, "候補表の指紋不一致")
                data = parse(raw)
                self._add_reading_holds(data)
                available.update(state_fingerprint(row) for row in data["rows"])
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.mark_changed(f"候補表の変更・読込失敗: {path}")
                raise ValueError(self.inputs.problem) from exc
        if linked:
            for group in ("imports", "individual"):
                require(all(state_fingerprint(item) in available for item in self.state[group].values()),
                        "候補表と下書きの不一致")

    def check_memory(self, *, draft=False):
        self.inputs.check_memory(draft=draft)
        require(len(self.rows) == len(self.inputs.rows) and all(
            self.rows.get(row["source"]) is row for row in self.inputs.rows), "提案行が変更されました")
        require(self.state["decisions"] is self.decisions, "判断一覧が変更されました")
        require(self._sheets == self._sheet_fingerprint(), "取込内容が変更されました")
        if not draft:
            require(not self.unverified, "要再確認：原本を再照合してください")
            self._check_sheets()

    def revalidate(self):
        self.inputs.revalidate()
        self._check_sheets()
        self._validate()
        self.state.pop("unverified", None)

    def _latest(self):
        self.check_memory()
        self._require_no_reading_holds()
        require(self._saved_fingerprint == state_fingerprint(self.state)
                == state_fingerprint(load_state(self.inputs, self.work)), "保存または再開して最新状態を確認してください")

    def apply_candidates(self, data, preview, *, path=None, expected_digest=None):
        self.check_memory()
        if path is not None:
            path = safe_path(path)
            require(path.suffix.lower() == ".json", "JSON候補表を選択してください")
            raw = read_bytes(path, 16 * 1024 * 1024)
            require(expected_digest is None or sha256(raw).hexdigest() == expected_digest,
                    "確認後に候補表ファイルが変化しました")
            require(state_fingerprint(parse(raw)) == state_fingerprint(data), "確認後に候補表が変化しました")
        data = deepcopy(data)
        require(candidates.preview(self, data) == preview, "候補が変化しました")
        old_files = self.state.get("candidate_files")
        prior_holds = self._reading_holds.copy()
        saved_holds = self.state.get("reading_holds")
        prior = self.decisions.copy(), self.state["imports"].copy(), self.state["individual"].copy()
        try:
            self._add_reading_holds(data)
            # Also persist restrictions for an in-memory sheet without a linked file.
            if self._reading_holds:
                self.state["reading_holds"] = sorted(self._reading_holds)
            for index, (item, (status, key)) in enumerate(zip(data["rows"], preview, strict=True)):
                progress("候補表取込", index, len(preview))
                if (status in {"一致済み", "個別確認"} and item["individual"]
                        and self.decisions.get(item["source"], {}).get("status") != "approved"):
                    self.state["individual"][item["source"]] = item
                if status not in {"新規", "個別確認"}:
                    continue
                source = item["source"]
                self.state["imports"][source] = dict(item)
                self.decisions[source] = self._entry(key, "pending", False, True, status, False)
            if path is not None:
                self.state["candidate_files"] = {**(old_files or {}), str(path): sha256(raw).hexdigest()}
            self._sheets = self._sheet_fingerprint()
            self._check_sheets()
            self._validate()
            progress("候補表取込", len(preview), len(preview))
        except Exception:
            self._reading_holds = prior_holds
            if saved_holds is None:
                self.state.pop("reading_holds", None)
            else:
                self.state["reading_holds"] = saved_holds
            if old_files is None:
                self.state.pop("candidate_files", None)
            else:
                self.state["candidate_files"] = old_files
            self.decisions.clear()
            self.decisions.update(prior[0])
            self.state["imports"] = prior[1]
            self.state["individual"] = prior[2]
            self._sheets = self._sheet_fingerprint()
            self._validate()
            raise

    def effective_key(self, source):
        d = self.decisions.get(source)
        return d["key"] if d is not None else self.rows[source].get("proposal_key")

    def example_warning(self):
        sources = [s for s, d in self.decisions.items() if d["status"] == "example" and d["key"] is None]
        if sources:
            return ("未紐付けの追加見本: " + "、".join(sources) + "。"
                    + EXAMPLE_HINT + "。追加見本を再確認し、保存してから書き出してください。")
        return ""

    def evidence(self, source):
        return [s for s in self._original_roots(source)
                if self.decisions.get(s, {}).get("status") != "example"]

    def _original_roots(self, source):
        row = self.rows[source]
        roots = []
        slots, digests = set(), set()
        for item in row.get("evidence", []):
            root = self.rows.get(item["source"])
            if (not root or root["status"] != "direct" or root["proposal_song"] != row["proposal_song"]
                    or root["digest"] != item["digest"] or root["digest"] in digests
                    or root["slot"] == row["slot"] or root["slot"] in slots):
                continue
            slots.add(root["slot"])
            digests.add(root["digest"])
            roots.append(root["source"])
        return roots

    def _basis(self, source):
        row = self.rows[source]
        if row["status"] != "inferred":
            return None
        # Hash normalized root decisions. Approval of an unchanged direct
        # attribution is not a change of evidence. Explicit holds and
        # corrections are. Persist the basis even for manual re-confirmation.
        roots = []
        for root in sorted(self._original_roots(source)):
            original = self.rows[root]["proposal_key"]
            d = self.decisions.get(root)
            if d is None or (d["key"] == original and d["status"] == "approved"):
                roots.append((root, original, "original"))
            else:
                roots.append((root, d["key"], d["status"], d["recheck"]))
        return sha256(json.dumps(roots, separators=(",", ":")).encode()).hexdigest()

    def _lost(self, source):
        r = self.rows[source]
        if r["status"] != "inferred":
            return False
        roots = self._original_roots(source)
        return not roots or any(
            s in self.decisions and
            (self.decisions[s]["key"] != self.rows[s]["proposal_key"] or
             self.decisions[s]["status"] in {"pending", "rejected", "reshoot", "example"} or
             self.decisions[s].get("recheck"))
            for s in roots
        )

    def _near_values(self, value):
        if not valid_hash(value):
            return ()
        return (f"{number:064x}" for number, _ in self._near_index.near(int(value, 16)))

    def _associated_capture(self, source):
        status = self.decisions.get(source, {}).get("status")
        return (not self.rows[source].get("invalid")
                and status not in {"rejected", "reshoot"}
                and (not self.rows[source].get("capture_only") or status == "approved"))

    def _associated_songs(self, value):
        if value not in self._hash_songs_cache:
            counts = Counter(self._addon_hash_songs.get(value, ()))
            for other in self._hash_sources.get(value, ()):
                if not self._associated_capture(other):
                    continue
                associated = self.inputs.charts.get(self.effective_key(other))
                if associated is not None:
                    counts[associated["song"]] += 1
            self._hash_songs_cache[value] = counts
        return self._hash_songs_cache[value]

    def _shared_conflict(self, source, key):
        pair = source, key
        if pair not in self._conflict_cache:
            self._conflict_cache[pair] = self._uncached_shared_conflict(source, key)
        return self._conflict_cache[pair]

    def _uncached_shared_conflict(self, source, key):
        chart = self.inputs.charts.get(key)
        if chart is None:
            return False
        value = self.rows[source].get("hash16")
        own = self.inputs.charts.get(self.effective_key(source), {}).get("song")
        included = self._associated_capture(source)
        for neighbor in self._near_values(value):
            for song, count in self._associated_songs(neighbor).items():
                # For a correction, the source's own OLD assignment is not a
                # rival. Other sources and baseline addon values remain.
                self_count = int(neighbor == value and included and own == song)
                if song != chart["song"] and count > self_count:
                    return True
        return False

    def needs_resolution(self, source):
        return bool(RESOLVABLE.intersection(self.rows[source].get("reasons", ())))

    def _related(self, source):
        """Expand the union of actual title conflicts and all near jackets.

        A connected component is a veto set, never evidence of identity.
        More than four observations cannot be distinct slots of one song.
        """
        links = getattr(self.inputs, "title_links", None) or {}
        seen, todo = set(), {source}
        while todo:
            current = todo.pop()
            seen.add(current)
            row = self.rows[current]
            peers = set(self._title_members.get(links.get(current), ()))
            if "title_song_conflict" in row["reasons"]:
                require(peers - {current}, "曲名競合の根拠不足")
            near = {s for h in self._near_values(row.get("hash16"))
                    for s in self._hash_sources.get(h, ())}
            if "batch_near_other_song" in row["reasons"]:
                require(near - {current}, "近似競合の根拠不足")
            peers.update(near)
            peers.update(row.get("conflict_sources", ()))
            require(peers <= self.rows.keys(), "競合相手が見つかりません")
            todo.update(peers - seen)
            require(len(seen) + len(todo) <= 4, "競合が4枠を超えています（共通画像・重複を確認）")
        require(len(seen) >= 2, "競合相手が未確認です")
        return [source, *sorted(seen - {source})]

    def resolution_rows(self, source, key):
        if not self.needs_resolution(source):
            return [(self.rows[source], key)]
        require(key in self.inputs.charts and key == self.effective_key(source),
                "先に「曲・枠を訂正」で承認先を指定してください")
        song = self.inputs.charts[key]["song"]
        slots, result = set(), []
        for other in self._related(source):
            d = self.decisions.get(other, {})
            row = self.rows[other]
            k = d.get("key")
            require(k in self.inputs.charts and not d["recheck"] and (
                (d["status"] == "pending" and d["manual"] and d.get("corrected") is True)
                or (d["status"] == "approved" and d["stable_normal"])),
                f"{other}: 曲・枠を訂正して保留にしてください")
            chart = self.inputs.charts[k]
            require(chart["song"] == song and chart["slot"] not in slots,
                    f"{other}: 別曲または同枠の競合")
            slots.add(chart["slot"])
            require(not row.get("capture_only") and valid_hash(row.get("digest"))
                    and not row.get("duplicate_of") and self.digest_counts[row["digest"]] == 1
                    and not {"same_slot_conflict", "addon_same_key_conflict"}.intersection(row["reasons"]),
                    f"{other}: 重複または対象外の撮影")
            failures = self._hard(other, k, resolving=True)
            require(not failures, f"{other}: " + " / ".join(failures))
            existing = (self.inputs.addon or {}).get("normal", {}).get(k)
            require(existing in (None, row["hash16"]), "既存登録と別値")
            result.append((row, k))
        keys = {k for _, k in result}
        members = {r["source"] for r, _ in result}
        for other in self.rows:
            if other not in members and self.effective_key(other) in keys:
                require(self.decisions.get(other, {}).get("status") in {"rejected", "reshoot"},
                        f"{other}: 訂正先の譜面が重複しています")
        return result

    def _resolution_stamp(self, source, key, reason):
        evidence = [(r["source"], k, r["digest"], r["hash16"], r["reasons"],
                     self.state["aliases"].get(r["source"]))
                    for r, k in self.resolution_rows(source, key)]
        return state_fingerprint(["same-song-v1", evidence, reason])

    def _hard(self, source, key, *, example=False, resolving=False):
        r = self.rows[source]
        reasons = set(r.get("reasons", ()))
        if example:
            # A sample describes the conflict itself; it is not a normal approval.
            reasons -= {"known_exception", "batch_near_other_song", "addon_near_other_song"}
        if resolving and not example:
            reasons -= RESOLVABLE
        failures = sorted(reasons & HARD_REASONS)
        if r.get("invalid") or r["status"] == "invalid" or not valid_hash(r.get("hash16")):
            failures.append("無効・不安定な画像")
        if not example and r.get("exception_matches"):
            failures.append("既知例外（別経路）")
        if not example and self._shared_conflict(source,key):
            failures.append("異曲同一・近似ジャケットの未解決競合")
        chart = self.inputs.charts.get(key)
        if chart is None:
            failures.append("実在譜面を選択してください")
            return failures
        right = r.get("right_check") or {}
        if right.get("status") == "conflict" or right.get("matched_slot") not in (None, chart["slot"]):
            failures.append("右欄の難易度矛盾")
        if right.get("matched_level") not in (None, chart["level"]):
            failures.append("右欄のレベル矛盾")
        if r.get("slot") != chart["slot"] or not compatible(r, self.inputs.master["titles"][chart["song"]][3:7]):
            failures.append("難易度・全レベル列矛盾")
        return failures

    def warnings(self, source):
        r = self.rows[source]
        warnings = list(r.get("reasons", ()))
        if r.get("capture_only"):
            warnings.append("撮影のみ・個別紐付け必須（一括承認・他枠推定不可）")
        if (r.get("right_check") or {}).get("visual_review_required", True):
            warnings.append("右欄未照合・要目視確認")
        if self._lost(source) or self.decisions.get(source, {}).get("recheck"):
            warnings.append("推定根拠喪失・再確認")
        if self._shared_conflict(source,self.effective_key(source)):
            warnings.append("異曲同一・近似ジャケットの未解決競合")
        if self.state["aliases"].get(source):
            warnings.append("譜面別表示名・個別確認")
        if source in self.state["individual"]:
            warnings.append("対応表で個別確認指定")
        if self.effective_key(source) != r.get("proposal_key"):
            warnings.append("個別訂正")
        return list(dict.fromkeys(warnings))

    def _priority(self, source):
        r = self.rows[source]
        d = self.decisions.get(source, {})
        return (r["status"] in {"review", "invalid"} or
                (r.get("right_check") or {}).get("visual_review_required", True) or
                self._lost(source) or d.get("recheck", False) or self._shared_conflict(source,self.effective_key(source)))

    def groups(self, priority=False, query="", filter_name=""):
        groups = defaultdict(list)
        query = query.casefold().strip()
        for source, r in self.rows.items():
            key = self.effective_key(source)
            chart = self.inputs.charts.get(key, {})
            d = self.decisions.get(source, {})
            reasons = r.get("reasons", [])
            flags = {
                "unprocessed": not d or d["status"] == "pending" or d.get("recheck"),
                "right_unverified": (r.get("right_check") or {}).get("visual_review_required", True),
                "review": r["status"] == "review", "invalid": r["status"] == "invalid",
                "capture_only": bool(r.get("capture_only")),
                "manual_unlinked": (bool(r.get("capture_only")) and not r.get("invalid")
                                    and d.get("status") not in {"approved", "rejected", "reshoot"}),
                "conflict": any("conflict" in v or "ambiguous" in v for v in reasons) or self._lost(source) or self._shared_conflict(source,key),
                "near": any("near" in v or "distance" in v for v in reasons) or self._shared_conflict(source,key),
                "exception": bool(r.get("exception_matches")),
                "unregistered": key is None or self.inputs.addon is None or key not in self.inputs.addon["normal"],
                "direct": r["status"] == "direct", "inferred": r["status"] == "inferred",
                "corrected": bool(d) and d["key"] != r.get("proposal_key"),
            }
            if priority and not self._priority(source):
                continue
            if filter_name and not flags.get(filter_name, False):
                continue
            # Only the ephemeral search string contains decoded display text.
            # The original song key still defines the group and decisions.
            haystack = " ".join(str(v) for v in (source, key, chart.get("title"),
                                                chart.get("song"), r.get("proposal_title"),
                                                r.get("proposal_song"), r.get("group_id"))).casefold()
            if query:
                master = self.inputs.master
                haystack += " " + portal_search_text(
                    chart.get("title"), chart.get("song"), r.get("proposal_title"),
                    r.get("proposal_song"), master_artist(master, chart.get("song")),
                    master_artist(master, r.get("proposal_song")))
            if query and query not in haystack:
                continue
            group = (chart.get("song") if not r.get("capture_only") or d.get("status") == "approved"
                     else None) or r.get("group_id") or source
            groups[group].append(r)
        return dict(sorted(groups.items(), key=lambda item: (
            not any(self._priority(r["source"]) for r in item[1]), item[0])))

    def _check_collisions(self, decisions):
        # Every candidate has its own measured hash. Never transfer hashes
        # from a direct seed or choose a representative for the operator.
        keys = {}
        hashes = {}
        exception_hashes = {v for group in (self.inputs.addon or {}).get("exceptions", {}).values()
                            for v in group["samples"]}
        for key, value in (self.inputs.addon or {}).get("normal", {}).items():
            keys[key] = (value, None)
            song = self.inputs.charts[key]["song"]
            require(value not in hashes or hashes[value] == song, "既存addonに異曲同値の競合")
            require(value not in exception_hashes, "既存addonの通常値と例外が競合")
            hashes[value] = song
        local = set()
        for source, d in decisions.items():
            if d["status"] != "approved":
                continue
            key = d["key"]
            value = self.rows[source]["hash16"]
            require(key not in local, "同一譜面の代表は1件だけ。追加見本はexampleにしてください")
            local.add(key)
            if key in keys:
                require(keys[key][0] == value, "既存正常登録と同一キー別値")
            song = self.inputs.charts[key]["song"]
            require(value not in hashes or hashes[value] == song, "異曲で同一ジャケット値")
            require(value not in exception_hashes, "例外と同一ジャケット値")
            keys[key] = (value, source)
            hashes[value] = song

    def _batch_eligibility_reasons(self, source, selected=(), imported=False, *, historical=False):
        r = self.rows[source]
        key = self.effective_key(source)
        failures = self._hard(source, key)
        if source in self._reading_holds and not historical:
            failures.append("外部画像の読取保留・再解析が必要です")
        item = self.state["imports"].get(source)
        if imported:
            if (not item or source in self.state["individual"] or item["individual"]
                    or self.state["aliases"].get(source) or not candidates.weak_only(r, item["song"])
                    or key != self.chart_keys.get((item["song"], item["slot"]))):
                failures.append("通常の手動候補ではありません")
        elif item or r.get("capture_only") or r["status"] not in NORMAL or self.warnings(source):
            failures.append("個別確認が必要")
        if r["status"] == "inferred":
            roots = [s for s in self.evidence(source) if s in selected or
                     self.decisions.get(s, {}).get("status") == "approved"]
            if not imported and r.get("evidence_count") == 1:
                failure = single_root_failure(self, source, selected)
                if failure:
                    failures.append(failure)
            elif len(roots) < 2 or self._lost(source) or any(
                    self.warnings(s) and not self.decisions.get(s, {}).get("manual") for s in roots):
                failures.append("承認対象の直接根拠が2枠未満または変更済み")
        if (r.get("right_check") or {}).get("status") != "match":
            failures.append("右欄未照合")
        if self.digest_counts[r.get("digest")] > 1 or r.get("duplicate_of") or (key and self._key_counts[key] > 1):
            failures.append("重複撮影は個別に代表選択")
        return failures

    def batch_preview(self, sources, *, imported=False):
        sources = list(sources)
        require(len(sources) == len(set(sources)) and all(s in self.rows for s in sources),
                "unknown or duplicate selection")
        eligible, excluded, changes = [], {}, []
        selected = set()
        baseline = (self.inputs.addon or {}).get("normal", {})
        for index, s in enumerate(sorted(sources, key=lambda s: self.rows[s]["status"] == "inferred")):
            progress("一括候補確認", index, len(sources))
            key = self.effective_key(s)
            reasons = self._batch_eligibility_reasons(s, selected, imported)
            d = self.decisions.get(s)
            if d and not (imported and d["status"] == "pending" and d["reason"] == "新規"
                          and not d["recheck"]):
                reasons.append("処理済み")
            if key in baseline and baseline[key] != self.rows[s]["hash16"]:
                reasons.append("既存正常登録と同一キー別値")
            if reasons:
                excluded[s] = reasons
            else:
                chart = self.inputs.charts[key]
                eligible.append(s)
                selected.add(s)
                changes.append(dict(source=s, key=key, title=chart["title"], slot=chart["slot"],
                                    level=chart["level"], previous=d, status="approved"))
                row = self.rows[s]
                if row["status"] == "inferred" and row.get("evidence_count") == 1:
                    changes[-1]["single_root"] = row["evidence"][0]["source"]
        return dict(eligible=eligible, excluded=excluded, changes=changes)

    @staticmethod
    def _entry(key, status, stable_normal, manual, reason, recheck, basis=None):
        return dict(key=key, status=status, stable_normal=stable_normal, manual=manual,
                    reason=reason, recheck=recheck, basis=basis)

    def _validate(self, *, draft=False):
        self._hash_songs_cache.clear()
        self._conflict_cache.clear()
        self._key_counts = Counter(self.effective_key(s) for s in self.rows)
        for source, alias in self.state["aliases"].items():
            require(source in self.rows and isinstance(alias, str), "invalid display alias")
        for source, item in self.state["individual"].items():
            require(source in self.rows and candidates.resolve(
                        item, self.inputs.master["titles"], self.chart_keys, jpeg=candidates.external(item))
                    and item["individual"] and candidates.verified(self.rows[source], item), "invalid individual flag")
        for source, item in self.state["imports"].items():
            require(source in self.decisions and candidates.resolve(
                        item, self.inputs.master["titles"], self.chart_keys, jpeg=candidates.external(item))
                    and candidates.verified(self.rows[source], item), "invalid imported candidate")
        for source, d in self.decisions.items():
            require(source in self.rows and isinstance(d, dict), "unknown decision source")
            extra = set()
            if "corrected" in d:
                require(d["corrected"] is True
                        and d.get("status") == "pending" and d.get("manual") and d.get("key"),
                        "invalid correction")
                extra.add("corrected")
            if "resolution" in d:
                require(self.needs_resolution(source) and d.get("status") == "approved"
                        and d.get("manual") and valid_hash(d["resolution"]), "invalid resolution")
                extra.add("resolution")
            require(set(d) - extra == {"key", "status", "stable_normal", "manual", "reason", "recheck", "basis"}
                    and d["status"] in STATUSES and (d["key"] is None or d["key"] in self.inputs.charts)
                    and type(d["stable_normal"]) is bool and type(d["manual"]) is bool
                    and type(d["recheck"]) is bool and isinstance(d["reason"], str) and (d["basis"] is None or isinstance(d["basis"], str)),
                    "invalid review decision")
            if self.rows[source].get("capture_only"):
                require(d["manual"] is True and d["status"] != "example",
                        "撮影のみ素材は個別紐付け・保留・却下・再撮影のみ")
            if d["status"] == "example" and self._unlinked.get(source) != d:
                require(d["key"] is not None, EXAMPLE_HINT)
                require(d["manual"] and d["reason"].strip() and not d["recheck"]
                        and valid_hash(self.rows[source].get("digest")),
                        "追加見本には個別確認の根拠・撮影指紋が必要です")
                failures = self._hard(source, d["key"], example=True)
                require(not failures, "追加見本不可: " + " / ".join(failures))
            if d["status"] != "approved":
                require(not d["stable_normal"] and d["basis"] is None, "unapproved stable_normal/basis flag")
        for source, d in self.decisions.items():
            if d["status"] != "approved":
                continue
            resolved = self.needs_resolution(source)
            if resolved:
                require(d["manual"] and d.get("resolution") == self._resolution_stamp(
                    source, d["key"], d["reason"]), "競合の確認内容が変わりました。先に承認を保留へ戻してください")
            require(d["stable_normal"] and not d["recheck"] and d["basis"] == self._basis(source)
                    and not self._hard(source, d["key"], resolving=resolved),
                    "unsafe approval")
            if d["manual"]:
                require(bool(d["reason"].strip()), "individual confirmation required")
                if self.rows[source].get("capture_only"):
                    # Re-read even when merely editing/saving an existing
                    # confirmation. A frozen recording changed out-of-band
                    # cannot become an approved local decision.
                    from tools.select_review_ui import approval_images
                    try:
                        approval_images(self.inputs, self.rows[source])
                    except (OSError, ValueError) as exc:
                        self.mark_changed(str(exc))
                        if not draft:
                            raise
            else:
                imported = source in self.state["imports"]
                # A later sheet can quarantine an old approval. Keep its history
                # editable, but never export a session with unresolved readings.
                reasons = self._batch_eligibility_reasons(source, imported=imported, historical=True)
                require((imported or d["key"] == self.rows[source].get("proposal_key")) and not reasons,
                        "approval requires fresh individual confirmation: " + " / ".join(reasons))
        self._check_collisions(self.decisions)

    def approve_batch(self, sources, *, imported=False):
        self.check_memory()
        preview = self.batch_preview(sources, imported=imported)
        require(bool(preview["eligible"]) and not preview["excluded"],
                "承認対象外が含まれています。対象を選び直してください")
        previous = dict(self.decisions)
        try:
            for index, source in enumerate(preview["eligible"]):
                progress("一括承認", index, len(preview["eligible"]))
                self.decisions[source] = self._entry(self.effective_key(source), "approved", True, False, "", False, self._basis(source))
            self._validate()
            progress("一括承認", len(preview["eligible"]), len(preview["eligible"]))
            self.undo = {s: (previous.get(s), self.decisions[s]) for s in preview["eligible"]}
        except Exception:
            self.decisions.clear()
            self.decisions.update(previous)
            self._key_counts = Counter(self.effective_key(s) for s in self.rows)
            self._hash_songs_cache.clear()
            self._conflict_cache.clear()
            raise

    def undo_batch(self):
        self.check_memory()
        require(self.undo and all(self.decisions.get(s) == new for s, (_, new) in self.undo.items()),
                "取消対象がないか個別変更されています")
        previous = self.decisions.copy()
        for s, (old, _) in self.undo.items():
            if old is None:
                self.decisions.pop(s)
            else:
                self.decisions[s] = old
        try:
            self._validate()
            progress("取消")
        except Exception:
            self.decisions.update(previous)
            self._validate()
            raise
        self.undo.clear()

    def decide(self, source, key, status, *, stable_normal=False, manual=False, reason="",
               corrected=False, confirmed_same_song=False):
        self.check_memory()
        require(source in self.rows and status in STATUSES and
                (key is None or key in self.inputs.charts), "unknown source/key/status")
        require(source not in self._reading_holds or status not in {"approved", "example"},
                "読取保留のため承認・追加見本指定はできません。"
                "校正・参照画像を確認し、新しい作業先で再解析してください。")
        require(type(stable_normal) is bool and type(manual) is bool and isinstance(reason, str),
                "invalid decision")
        require(status != "approved" or (manual and stable_normal and reason.strip()),
                "個別承認には画像・曲・枠・警告・安定通常画像の明示確認が必要")
        require(status == "approved" or not stable_normal, "未承認の通常フラグ")
        stamp = None
        if status == "approved" and self.needs_resolution(source):
            require(confirmed_same_song is True, "競合相手と同一曲の別枠であることを確認してください")
            from tools.select_review_ui import approval_images
            for row, _ in self.resolution_rows(source, key):
                approval_images(self.inputs, row)
            stamp = self._resolution_stamp(source, key, reason)
        elif status == "approved":
            require(not self._hard(source, key), "承認不可: " + ", ".join(self._hard(source, key)))
        if status == "example":
            require(key is not None, EXAMPLE_HINT)
            require(not self.rows[source].get("capture_only"), "撮影のみ素材は追加見本にできません")
            from tools.select_review_ui import approval_images
            approval_images(self.inputs, self.rows[source])
        previous = dict(self.decisions)
        self._hash_songs_cache.clear()
        self._conflict_cache.clear()
        self.decisions[source] = self._entry(key, status, stable_normal, manual, reason, False, self._basis(source) if status == "approved" else None)
        row = self.rows[source]
        if status == "pending" and (corrected is True or (
                previous.get(source, {}).get("resolution") and previous[source]["key"] == key and manual)):
            self.decisions[source]["corrected"] = True
        if stamp:
            self.decisions[source]["resolution"] = stamp
        # No propagation of the operator's corrected attribution. A changed
        # direct decision invalidates prior approvals of dependent rows.
        if row["status"] == "direct":
            for dependent in self._dependents[row["proposal_song"]]:
                old = self.decisions.get(dependent)
                if old is not None and old["status"] == "approved" and old["basis"] != self._basis(dependent):
                    self.decisions[dependent] = self._entry(old["key"], "pending", False,
                                                            old["manual"], old["reason"], True)
        # A newly identified shared image makes previous normal approvals
        # unsafe even when the newly assigned row itself is only pending.
        if status != "approved":
            for neighbor in self._near_values(row.get("hash16")):
                for other in self._hash_sources.get(neighbor, ()):
                    old = self.decisions.get(other)
                    if old and old["status"] == "approved" and self._shared_conflict(other, old["key"]):
                        self.decisions[other] = self._entry(old["key"], "pending", False,
                                                            old["manual"], old["reason"], True)
            # A demoted direct root may invalidate other inferences as well.
            for other, old in list(self.decisions.items()):
                if old["status"] == "approved" and old["basis"] != self._basis(other):
                    self.decisions[other] = self._entry(old["key"], "pending", False,
                                                        old["manual"], old["reason"], True)
        try:
            self._validate()
            progress("個別判断")
        except Exception:
            self.decisions.clear()
            self.decisions.update(previous)
            self._key_counts = Counter(self.effective_key(s) for s in self.rows)
            self._hash_songs_cache.clear()
            self._conflict_cache.clear()
            raise

    def set_alias(self, source, alias):
        require(source in self.rows and isinstance(alias, str), "invalid display alias")
        alias = alias.strip()
        if alias == self.state["aliases"].get(source, ""):
            return
        require(not alias or can_alias(self, source), "同じ曲の1枠根拠による一括承認を先に解除してください")
        for other, decision in self.decisions.items():
            if other != source and decision.get("resolution") and source in self._related(other):
                raise ValueError("競合相手の承認を保留に戻してから実機表示名を変更してください")
        if self.decisions.get(source, {}).get("status") in {"approved", "example"}:
            self.decide(source, self.effective_key(source), "pending", manual=True,
                        reason="実機表示名変更・再確認")
        aliases = self.state["aliases"]
        previous = aliases.copy()
        aliases[source] = alias
        try:
            self._validate()
        except Exception:
            self.state["aliases"] = previous
            raise

    def save(self):
        self.check_memory(draft=True)
        try:
            self._check_sheets()
        except ValueError:
            if not self.inputs.changed:
                raise
        self._validate(draft=True)
        from tools.select_review_ui import approval_images
        checked = set()
        for source, decision in self.decisions.items():
            if decision.get("resolution") and not self.inputs.changed:
                for other in self._related(source):
                    if other not in checked:
                        try:
                            approval_images(self.inputs, self.rows[other])
                        except (OSError, ValueError) as exc:
                            self.mark_changed(exc)
                            break
                        checked.add(other)
        if self.inputs.changed:
            self.state["unverified"] = True
        if not self.dirty():
            with work_lock(self.inputs, self.work):
                require(state_fingerprint(load_state(self.inputs, self.work)) == self._saved_fingerprint,
                        "review state changed in another process")
            return
        # Freeze the exact payload. A newer in-memory edit must remain dirty.
        pending = deepcopy(self.state)
        saved = save_state(self.inputs, self.work, pending, pending["revision"],
                           expected_fingerprint=self._saved_fingerprint)
        self._saved_fingerprint = state_fingerprint(saved)
        self.state["revision"] = saved["revision"]

    def _export_decisions(self):
        self._require_no_reading_holds()
        self._validate()
        warning = self.example_warning()
        require(not warning, warning)
        result = {}
        for source, d in self.decisions.items():
            row = self.rows[source]
            if d["key"] is None or d["status"] == "reshoot" or (
                    row.get("capture_only") and d["status"] != "approved"):
                continue
            if row.get("digest") is None:
                continue
            result[source] = dict(key=d["key"], digest=row["digest"], status=d["status"])
            if d["status"] == "example":
                result[source].update(reason=d["reason"], alias=self.state["aliases"].get(source))
            if d["status"] == "approved":
                result[source]["stable_normal"] = True
                if row.get("capture_only"):
                    result[source].update(capture_only=True, manual=True, reason=d["reason"])
        return result

    def _manifest(self, result):
        from tools.select_propose_image import TITLE_BOXES
        observations = {}
        for s, decision in result.items():
            r = self.rows[s]
            chart = self.inputs.charts[decision["key"]]
            observations[s] = dict(song=chart["song"], slot=r["slot"], levels=r["levels"],
                                   blank_fourth=bool(r.get("level_details") and
                                                     r["level_details"][-1]["status"] == "blank"),
                                   alias=self.state["aliases"].get(s), meta_sha256=r.get("meta_sha256"),
                                   invalid=r.get("invalid", False), digest=r["digest"], exceptions=r.get("exception_matches", []),
                                   reason=self.decisions[s]["reason"])
        return {"schema": "select-jacket-review-export-v1", "identity": self.inputs.identity,
                "observations": observations, "title_regions": [[name, list(box)] for name, box in TITLE_BOXES],
                "revision": self.state["revision"], "decisions": result,
                "synthetic": self.inputs.synthetic}

    def export(self, out):
        # An explicit save is required; the lock covers the expensive
        # revalidation and output creation, not just the first revision read.
        with work_lock(self.inputs, self.work):
            self._latest()
            result = self._export_decisions()
            files = {"export.json": self._manifest(result)}
            marker = "demo-decisions.json" if self.inputs.synthetic else "decisions.json"
            files[marker] = result
            if self.inputs.synthetic:
                files["DEMO"] = "Synthetic master: not for registration.\n"
            save_new_output(self.inputs, out, files, extra=(self.work,), success_marker=marker,
                            final_check=self._latest)
            return result

    def read_export(self, path):
        # Private manifest is not a shareable result. An edited or superseded
        # export cannot be used to report current registration coverage.
        self._latest()
        path = safe_path(path)
        current = self._export_decisions()
        require(state_fingerprint(load_state(self.inputs, self.work)) == state_fingerprint(self.state),
                "save or reopen the current review first")
        require(state_fingerprint(parse(read_bytes(path, 64 * 1024 * 1024))) == state_fingerprint(self._manifest(current)),
                "export manifest is stale, edited or from a different review")
        marker = "demo-decisions.json" if self.inputs.synthetic else "decisions.json"
        require(state_fingerprint(parse(read_bytes(path.parent / marker, 64 * 1024 * 1024))) == state_fingerprint(current),
                "export decision file changed")
        self.inputs.revalidate()
        self._latest()
        return current

    def write_assignment(self, out, *, export_path, registration, selected):
        require(not self.inputs.synthetic, "synthetic assignments must not be distributed")
        with work_lock(self.inputs, self.work):
            exported = self.read_export(export_path)
            ledger = self.ledger(exported=exported, registration=registration)
            require(ledger["registration_state"] == "verified_registration",
                    "registration not verified: " + str(ledger.get("registration_error")))
            keys = assignment_keys(ledger, selected)
            require(bool(keys), "select at least one missing chart")
            files = {"keys.txt": "\n".join(keys) + "\n",
                     "assignment.json": collaboration_payload(ledger, keys)}
            save_new_output(self.inputs, out, files, extra=(self.work, Path(export_path).parent,
                            Path(registration)), success_marker="assignment.json", final_check=self._latest)
            return keys

    def ledger(self, *, exported=None, registration=None):
        self.check_memory()
        self._validate()
        # A manual-source approval is never valid after provenance changes;
        # a ledger built without registration must also revalidate it.
        if registration is None:
            self.inputs.revalidate()
        return build_ledger(self.inputs, self.decisions, exported=exported, registration=registration)


def contributor_inputs(inputs, path):
    """Block even a plausible direct match to a different chart before sheet import."""
    from dataclasses import replace
    from tools.select_contributor import build, raw
    table, _ = build(inputs, raw(path))
    inputs.revalidate()
    if not table["held_sources"]:
        return inputs
    # A partial review may not be reopened as an ordinary, unrestricted session.
    identity = dict(inputs.identity, contributor_holds=table["held_sources"],
                    contributor_csv=table["csv_sha256"])
    return replace(inputs, identity=identity)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("--calibration", type=Path, required=True)
    parser.add_argument("--addon", type=Path)
    parser.add_argument("--condition")
    parser.add_argument("--synthetic-master", type=Path)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--contributor-csv", type=Path, help="候補表取込前から外部画像の読取保留を一括承認から除外")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--export", type=Path, help="明示的な保存済み状態の書き出し（新規先）")
    actions.add_argument("--ledger-out", type=Path, help="私用台帳の書き出し（新規先）")
    actions.add_argument("--assignment-out", type=Path, help="共有用不足キーの書き出し（新規先）")
    parser.add_argument("--export-manifest", type=Path, help="当該回の export.json")
    parser.add_argument("--registration", type=Path, help="明示的に成功した当該回の PR1 作業先")
    parser.add_argument("--assign", type=Path, help="PR1 missing.json から選んだキーのテキスト")
    args = parser.parse_args()
    def start():
        progress("提案の独立再検証")
        inputs = load_inputs(args.root, args.report, args.calibration, addon=args.addon,
                             condition=args.condition, synthetic_master=args.synthetic_master)
        if args.contributor_csv:
            inputs = contributor_inputs(inputs, args.contributor_csv)
        return ReviewSession(inputs, args.work, resume=args.resume)

    try:
        if not (args.export or args.ledger_out or args.assignment_out):
            require(not (args.export_manifest or args.registration or args.assign),
                    "ledger/assignment inputs require an output action")
            from tools.select_review_ui import run_ui
            return run_ui(loader=start)
        with cli_progress():
            session = start()
            inputs = session.inputs
            if args.export:
                require(args.resume, "export requires --resume")
                result = session.export(args.export)
                print(f"Exported {len(result)} decisions; registration not performed.")
            elif args.ledger_out or args.assignment_out:
                require(args.resume, "ledger/assignment requires --resume")
                require(args.registration is None or args.export_manifest is not None,
                        "registration verification requires the matching export manifest")
                with work_lock(inputs, session.work):
                    exported = session.read_export(args.export_manifest) if args.export_manifest else None
                    if exported is None:
                        require(load_state(inputs, session.work) == session.state, "review changed")
                    ledger = session.ledger(exported=exported, registration=args.registration)
                    require(ledger["registration_state"] != "registration_failed",
                            "registration not verified: " + str(ledger.get("registration_error")))
                    files = {}
                    if args.assignment_out:
                        require(not inputs.synthetic and args.assign is not None and args.registration,
                                "assignment requires real-master verified PR1 result and selected keys")
                        selected = read_bytes(args.assign, 1024 * 1024).decode("utf-8-sig").split()
                        keys = assignment_keys(ledger, selected)
                        require(bool(keys), "select at least one missing chart")
                        files = {"keys.txt": "\n".join(keys) + "\n",
                                 "assignment.json": collaboration_payload(ledger, keys)}
                        dest, marker = args.assignment_out, "assignment.json"
                    else:
                        files = {"ledger.json": ledger}
                        dest, marker = args.ledger_out, "ledger.json"
                        if inputs.synthetic:
                            files["DEMO"] = "Synthetic ledger; do not distribute.\n"
                    extra = [session.work]
                    if args.registration:
                        extra.append(args.registration)
                    if args.export_manifest:
                        extra.append(args.export_manifest.parent)
                    if args.assign:
                        extra.append(args.assign)
                    save_new_output(inputs, dest, files, extra=tuple(extra), success_marker=marker, final_check=session._latest)
                    print(json.dumps(ledger["counts"]["total"], ensure_ascii=False))
    except (OSError, ValueError, TypeError, KeyError, UnicodeError) as exc:
        parser.exit(1, f"Review stopped: {exc}\n")


if __name__ == "__main__":
    main()
