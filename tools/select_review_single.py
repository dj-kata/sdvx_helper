"""One original direct slot exception for ordinary batch review (not inference)."""
import math

from src.select_addon import SLOTS, valid_hash
from tools.select_levels import observed_levels
from tools.select_propose_match import strong_global


def _complete_group(session, song, levels):
    """Use only original song identities and physical slots, never title text."""
    members = session._proposal_groups[song]
    expected = dict(zip(SLOTS, levels))
    if len(members) != len(expected):
        return False
    baseline = (session.inputs.addon or {}).get("normal", {})
    for source in members:
        row = session.rows[source]
        slot, key = row["slot"], row["proposal_key"]
        right = row.get("right_check") or {}
        decision = session.decisions.get(source)
        if (slot not in expected or observed_levels(row) != levels
                or row["proposal_song"] != song or row["status"] not in {"direct", "inferred"}
                or not key or key != session.chart_keys.get((song, slot))
                or session.effective_key(source) != key or session._key_counts[key] != 1
                or row.get("duplicate_of") or not valid_hash(row.get("digest"))
                or session.digest_counts[row["digest"]] != 1 or row.get("capture_only")
                or source in session.state["imports"] or row.get("conflict_sources")
                or right.get("status") != "match" or right.get("matched_slot") != slot
                or right.get("matched_level") != expected[slot]
                or (decision and decision["status"] != "approved")
                or (key in baseline and baseline[key] != row["hash16"])
                or session.warnings(source) or session._hard(source, key)):
            return False
        del expected[slot]
    return not expected


def single_root_failure(session, source, selected):
    row = session.rows[source]
    evidence = row.get("evidence") or ()
    if len(evidence) != 1 or session._original_roots(source) != [evidence[0]["source"]]:
        return "直接根拠の撮影ID・指紋・枠が不一致"
    item = evidence[0]
    root = item["source"]
    direct = session.rows[root]
    key = direct["proposal_key"]
    song = row["proposal_song"]
    if item.get("key") != key or not strong_global(direct, song, key):
        return "1枠根拠の譜面キー・同枠全体の首位／距離／次点差が条件外"
    scores = item.get("similarities")
    if (not isinstance(scores, (tuple, list)) or len(scores) != 3
            or not all(type(v) in (int, float) and 0.999 <= v <= 1 and math.isfinite(v)
                       for v in scores)):
        return "1枠根拠と左曲名・アーティスト・右曲名が各0.999以上でない、または未照合"
    levels = observed_levels(row)
    if not levels or not _complete_group(session, song, levels):
        return "1枠根拠の曲に実機全枠の正常な提案が各1件揃わないか、個別確認・変更あり"
    decision = session.decisions.get(root)
    if root not in selected and not (decision and decision["status"] == "approved"
                                     and decision["stable_normal"] and not decision["recheck"]):
        return f"直接根拠 {root} が未承認・選択外または一括対象外"
    return None


def can_alias(session, source):
    """An unapproved sibling can still be required for slot completeness."""
    song = session.rows[source].get("proposal_song")
    for sibling in session._proposal_groups.get(song, ()):
        row = session.rows[sibling]
        decision = session.decisions.get(sibling)
        if (sibling != source and row["status"] == "inferred" and row.get("evidence_count") == 1
                and decision and decision["status"] == "approved" and not decision["manual"]
                and source not in session._original_roots(sibling)):
            # decide() demotes direct dependents, but not unrelated siblings.
            return False
    return True
