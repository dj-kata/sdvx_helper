"""Local operator review of unapproved PR4 proposals. Registration is separate."""
from __future__ import annotations

import argparse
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
from tools.select_portal_text import master_artist, portal_search_text

STATUSES = {"pending", "approved", "rejected", "example", "reshoot"}
HARD_REASONS = {"transition", "invalid_meta", "flat_jacket", "jacket_unavailable",
                "known_exception", "right_conflict", "title_song_conflict",
                "batch_near_other_song", "addon_near_other_song"}
NORMAL = {"direct", "inferred"}


class ReviewSession:
    def __init__(self, inputs, work, *, resume=False):
        self.inputs = inputs
        self.work = Path(work).absolute()
        self.rows = {r["source"]: r for r in inputs.rows}
        self.state = load_state(inputs, self.work) if resume else create_work(inputs, self.work)
        self.decisions = self.state["decisions"]
        self._saved_fingerprint = state_fingerprint(self.state)
        self._roots = defaultdict(set)
        self._dependents = defaultdict(set)
        self._hash_sources = defaultdict(list)
        self._hash_songs_cache = {}
        self._conflict_cache = {}
        for r in inputs.rows:
            if valid_hash(r.get('hash16')):
                self._hash_sources[r['hash16']].append(r['source'])
            if r["status"] == "direct":
                self._roots[r["proposal_song"]].add(r["source"])
            if r["status"] == "inferred":
                self._dependents[r["proposal_song"]].add(r["source"])
        self._addon_hash_songs = defaultdict(set)
        for key, value in (inputs.addon or {}).get("normal", {}).items():
            self._addon_hash_songs[value].add(inputs.charts[key]["song"])
        self._near_index = NearHashIndex(int(v, 16) for v in
                                         (self._hash_sources.keys() | self._addon_hash_songs.keys()))
        self._validate()

    def effective_key(self, source):
        d = self.decisions.get(source)
        return d["key"] if d is not None else self.rows[source].get("proposal_key")

    def _basis(self, source):
        row = self.rows[source]
        if row["status"] != "inferred":
            return None
        # Hash normalized root decisions. Approval of an unchanged direct
        # attribution is not a change of evidence. Explicit holds and
        # corrections are. Persist the basis even for manual re-confirmation.
        roots = []
        for root in sorted(self._roots[row["proposal_song"]]):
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
        # PR4 evidence samples may be truncated. Conservatively recheck all
        # inferences for the original song if ANY direct seed was altered.
        roots = self._roots[r["proposal_song"]]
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

    def _hard(self, source, key):
        r = self.rows[source]
        reasons = set(r.get("reasons", ()))
        failures = sorted(reasons & HARD_REASONS)
        if r.get("invalid") or r["status"] == "invalid" or not valid_hash(r.get("hash16")):
            failures.append("無効・不安定な画像")
        if r.get("exception_matches"):
            failures.append("既知例外（別経路）")
        if self._shared_conflict(source,key):
            failures.append("異曲同一・近似ジャケットの未解決競合")
        chart = self.inputs.charts.get(key)
        if chart is None:
            failures.append("実在譜面を選択してください")
            return failures
        right = r.get("right_check") or {}
        if right.get("matched_slot") not in (None, chart["slot"]):
            failures.append("右欄の難易度矛盾")
        if right.get("matched_level") not in (None, chart["level"]):
            failures.append("右欄のレベル矛盾")
        if r.get("capture_only"):
            from src.select_addon import SLOTS
            master_levels = self.inputs.master["titles"][chart["song"]][3:7]
            if (r.get("slot") != chart["slot"] or
                    tuple(r.get("levels") or ()) != tuple(v or None for v in master_levels)):
                failures.append("手動紐付けの難易度・全レベル列矛盾")
        if r.get("slot") is not None and r["slot"] != chart["slot"]:
            failures.append("左欄の難易度矛盾")
        # A verified selected level cannot be overridden via normal approval.
        if r.get("slot") == chart["slot"] and r.get("levels"):
            from src.select_addon import SLOTS
            level = r["levels"][list(SLOTS).index(chart["slot"])]
            if level is not None and level != chart["level"]:
                failures.append("左欄のレベル矛盾")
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

    def _batch_eligibility_reasons(self, source):
        # Persistent eligibility, shared by the button and the validation of
        # already-approved rows. A saved status is not evidence by itself.
        r = self.rows[source]
        key = self.effective_key(source)
        failures = self._hard(source, key)
        if r.get("capture_only") or r["status"] not in NORMAL or self.warnings(source):
            failures.append("個別確認が必要")
        if r["status"] == "inferred" and any(
                self._priority(s) and not (
                    self.decisions.get(s, {}).get("status") == "approved"
                    and self.decisions[s].get("manual") is True
                ) for s in self._roots[r["proposal_song"]]):
            failures.append("直接根拠も個別確認が必要")
        if (r.get("right_check") or {}).get("status") != "match":
            failures.append("右欄未照合")
        if r.get("duplicate_of") and self.rows.get(r["duplicate_of"], {}).get("digest") == r.get("digest"):
            # Choose which duplicate is representative explicitly rather
            # than letting the batch approve multiple copies.
            failures.append("重複撮影は個別に代表選択")
        return list(dict.fromkeys(failures))

    def _normal_reasons(self, source):
        failures = self._batch_eligibility_reasons(source)
        if self.decisions.get(source, {}).get("status") in {"approved", "rejected", "example", "reshoot"} or self.decisions.get(source, {}).get("manual"):
            failures.append("処理済み")
        return list(dict.fromkeys(failures))

    def batch_preview(self, sources):
        sources = list(sources)
        require(len(sources) == len(set(sources)) and all(s in self.rows for s in sources),
                "unknown or duplicate selection")
        eligible, excluded, changes = [], {}, []
        temp = dict(self.decisions)
        songs = {self.inputs.charts[self.effective_key(s)]["song"] for s in sources
                 if self.effective_key(s) in self.inputs.charts}
        selected_keys = Counter(self.effective_key(s) for s in sources)
        for s in sources:
            key = self.effective_key(s)
            reasons = self._normal_reasons(s)
            if len(songs) != 1:
                reasons.append("一括承認は同じ曲のみ")
            if key is not None and selected_keys[key] > 1:
                reasons.append("同一譜面の複数撮影から代表を1件選んでください")
            if not reasons:
                temp[s] = self._entry(key, "approved", True, False, "", False)
                try:
                    self._check_collisions(temp)
                except ValueError as exc:
                    reasons.append(str(exc))
                    temp.pop(s, None)
                    if s in self.decisions:
                        temp[s] = self.decisions[s]
            if reasons:
                excluded[s] = reasons
            else:
                chart = self.inputs.charts[key]
                eligible.append(s)
                changes.append(dict(source=s, key=key, title=chart["title"], slot=chart["slot"],
                                    level=chart["level"], previous=self.decisions.get(s),
                                    status="approved"))
        return dict(eligible=eligible, excluded=excluded, changes=changes)

    @staticmethod
    def _entry(key, status, stable_normal, manual, reason, recheck, basis=None):
        return dict(key=key, status=status, stable_normal=stable_normal, manual=manual,
                    reason=reason, recheck=recheck, basis=basis)

    def _validate(self):
        self._hash_songs_cache.clear()
        self._conflict_cache.clear()
        for source, d in self.decisions.items():
            require(source in self.rows and isinstance(d, dict), "unknown decision source")
            require(set(d) == {"key", "status", "stable_normal", "manual", "reason", "recheck", "basis"}
                    and d["status"] in STATUSES and (d["key"] is None or d["key"] in self.inputs.charts)
                    and type(d["stable_normal"]) is bool and type(d["manual"]) is bool
                    and type(d["recheck"]) is bool and isinstance(d["reason"], str) and (d["basis"] is None or isinstance(d["basis"], str)),
                    "invalid review decision")
            if self.rows[source].get("capture_only"):
                require(d["manual"] is True and d["status"] != "example",
                        "撮影のみ素材は個別紐付け・保留・却下・再撮影のみ")
            if d["status"] != "approved":
                require(not d["stable_normal"] and d["basis"] is None, "unapproved stable_normal/basis flag")
        for source, d in self.decisions.items():
            if d["status"] != "approved":
                continue
            require(d["stable_normal"] and not d["recheck"] and d["basis"] == self._basis(source) and not self._hard(source, d["key"]),
                    "unsafe approval")
            if d["manual"]:
                require(bool(d["reason"].strip()), "individual confirmation required")
                if self.rows[source].get("capture_only"):
                    # Re-read even when merely editing/saving an existing
                    # confirmation. A frozen recording changed out-of-band
                    # cannot become an approved local decision.
                    from tools.select_review_ui import approval_images
                    approval_images(self.inputs, self.rows[source])
            else:
                reasons = self._batch_eligibility_reasons(source)
                require(d["key"] == self.rows[source].get("proposal_key") and not reasons,
                        "approval requires fresh individual confirmation: " + " / ".join(reasons))
        self._check_collisions(self.decisions)

    def approve_batch(self, sources):
        preview = self.batch_preview(sources)
        require(bool(preview["eligible"]) and not preview["excluded"],
                "承認対象外が含まれています。対象を選び直してください")
        previous = dict(self.decisions)
        try:
            for source in preview["eligible"]:
                self.decisions[source] = self._entry(self.effective_key(source), "approved", True, False, "", False, self._basis(source))
            self._validate()
        except Exception:
            self.decisions.clear()
            self.decisions.update(previous)
            self._hash_songs_cache.clear()
            self._conflict_cache.clear()
            raise

    def decide(self, source, key, status, *, stable_normal=False, manual=False, reason=""):
        require(source in self.rows and status in STATUSES and
                (key is None or key in self.inputs.charts), "unknown source/key/status")
        require(type(stable_normal) is bool and type(manual) is bool and isinstance(reason, str),
                "invalid decision")
        require(status != "approved" or (manual and stable_normal and reason.strip()),
                "個別承認には画像・曲・枠・警告・安定通常画像の明示確認が必要")
        require(status == "approved" or not stable_normal, "未承認の通常フラグ")
        if status == "approved":
            require(not self._hard(source, key), "承認不可: " + ", ".join(self._hard(source, key)))
        previous = dict(self.decisions)
        self._hash_songs_cache.clear()
        self._conflict_cache.clear()
        self.decisions[source] = self._entry(key, status, stable_normal, manual, reason, False, self._basis(source) if status == "approved" else None)
        row = self.rows[source]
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
        except Exception:
            self.decisions.clear()
            self.decisions.update(previous)
            self._hash_songs_cache.clear()
            self._conflict_cache.clear()
            raise

    def save(self):
        self._validate()
        self.state = save_state(self.inputs, self.work, self.state, self.state["revision"],
                                expected_fingerprint=self._saved_fingerprint)
        self._saved_fingerprint = state_fingerprint(self.state)
        self.decisions = self.state["decisions"]

    def _export_decisions(self):
        self._validate()
        result = {}
        for source, d in self.decisions.items():
            row = self.rows[source]
            if d["key"] is None or d["status"] == "reshoot" or (
                    row.get("capture_only") and d["status"] != "approved"):
                continue
            if row.get("digest") is None:
                continue
            result[source] = dict(key=d["key"], digest=row["digest"], status=d["status"])
            if d["status"] == "approved":
                result[source]["stable_normal"] = True
                if row.get("capture_only"):
                    result[source].update(capture_only=True, manual=True, reason=d["reason"])
        return result

    def _manifest(self, result):
        return {"schema": "select-jacket-review-export-v1", "identity": self.inputs.identity,
                "revision": self.state["revision"], "decisions": result,
                "synthetic": self.inputs.synthetic}

    def export(self, out):
        # An explicit save is required; the lock covers the expensive
        # revalidation and output creation, not just the first revision read.
        with work_lock(self.inputs, self.work):
            disk = load_state(self.inputs, self.work)
            require(state_fingerprint(disk) == state_fingerprint(self.state), "保存または再開して最新状態を確認してください")
            result = self._export_decisions()
            files = {"export.json": self._manifest(result)}
            marker = "demo-decisions.json" if self.inputs.synthetic else "decisions.json"
            files[marker] = result
            if self.inputs.synthetic:
                files["DEMO"] = "Synthetic master: not for registration.\n"
            save_new_output(self.inputs, out, files, extra=(self.work,), success_marker=marker)
            return result

    def read_export(self, path):
        # Private manifest is not a shareable result. An edited or superseded
        # export cannot be used to report current registration coverage.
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
                            Path(registration)), success_marker="assignment.json")
            return keys

    def ledger(self, *, exported=None, registration=None):
        self._validate()
        # A manual-source approval is never valid after provenance changes;
        # a ledger built without registration must also revalidate it.
        if any(r.get("capture_only") for r in self.inputs.rows):
            self.inputs.revalidate()
        return build_ledger(self.inputs, self.decisions, exported=exported, registration=registration)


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
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--export", type=Path, help="明示的な保存済み状態の書き出し（新規先）")
    actions.add_argument("--ledger-out", type=Path, help="私用台帳の書き出し（新規先）")
    actions.add_argument("--assignment-out", type=Path, help="共有用不足キーの書き出し（新規先）")
    parser.add_argument("--export-manifest", type=Path, help="当該回の export.json")
    parser.add_argument("--registration", type=Path, help="明示的に成功した当該回の PR1 作業先")
    parser.add_argument("--assign", type=Path, help="PR1 missing.json から選んだキーのテキスト")
    args = parser.parse_args()
    try:
        inputs = load_inputs(args.root, args.report, args.calibration, addon=args.addon,
                             condition=args.condition, synthetic_master=args.synthetic_master)
        session = ReviewSession(inputs, args.work, resume=args.resume)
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
                save_new_output(inputs, dest, files, extra=tuple(extra), success_marker=marker)
                print(json.dumps(ledger["counts"]["total"], ensure_ascii=False))
        else:
            require(not (args.export_manifest or args.registration or args.assign),
                    "ledger/assignment inputs require an output action")
            from tools.select_review_ui import run_ui
            run_ui(session)
    except (OSError, ValueError, TypeError, KeyError, UnicodeError) as exc:
        parser.exit(1, f"Review stopped: {exc}\n")


if __name__ == "__main__":
    main()
