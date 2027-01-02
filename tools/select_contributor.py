"""Local external JPEG import and explicit, non-transitive NOV reuse."""
import argparse
import csv
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from src.select_addon import parse, require, validate
from tools import select_candidates as sheet, select_propose as io, select_register as reg
from tools.select_levels import observed_levels
from tools.select_review import ReviewSession
from tools.select_review_inputs import load_inputs, save_new_output, state_fingerprint

HEADER = "パック,曲名,アーティスト,枠,マスタLv,撮影,照合候補,chart_key,撮影フォルダ,原本アーカイブ,元ファイル名,JPEG_SHA256,hash16,sx,sy".split(",")


def raw(path):
    return io.read_bytes(path, 64 * 1024 * 1024)


def complete_rows(inputs, payload):
    reader = csv.DictReader(StringIO(payload.decode("utf-8-sig"), newline=""), strict=True)
    require(reader.fieldnames == HEADER, "CSV header mismatch")
    rows, songs, keys, errors = [], set(), set(), []
    for line in reader:
        n = reader.line_num
        require(None not in line and None not in line.values(), f"CSV {n}: column count")
        key, song, slot = line["chart_key"], line["曲名"], line["枠"]
        songs.add(song)
        chart = inputs.charts.get(key)
        if not chart or (song, slot, line["マスタLv"]) != (
                chart["song"], chart["slot"], str(chart["level"])):
            errors.append(f"CSV {n}: 余分または不一致 {song} / {slot} / {key}")
        elif key in keys:
            errors.append(f"CSV {n}: 重複 {song} / {slot} / {key}")
        else:
            keys.add(key)
            rows.append((n, line, chart))
    for key, chart in inputs.charts.items():
        if chart["song"] in songs and key not in keys:
            errors.append(f"不足 {chart['song']} / {chart['slot']} / {key}")
    require(not errors, "台帳不整合:\n" + "\n".join(errors))
    return rows


def reading(row, chart, levels):
    right = row.get("right_check") or {}
    details = row.get("level_details") or []
    states = [d.get("status") for d in details]
    expected = [n or None for n in levels]
    reasons = []
    if row.get("slot") != chart["slot"] or (row.get("slot_details") or {}).get("status") != "matched":
        reasons.append("left_slot_mismatch")
    if (observed_levels(row) != tuple(n for n in expected if n) or
            states != ["recognized" if n else "blank" for n in expected]):
        reasons.append("left_levels_or_blank_mismatch")
    if right.get("status") != "match":
        reasons.append(right.get("reason") or "right_unverified")
    if right.get("matched_slot") != chart["slot"]:
        reasons.append("right_slot_missing_or_mismatch")
    if right.get("matched_level") != chart["level"]:
        reasons.append("right_level_missing_or_mismatch")
    if reasons:
        return dict(expected=dict(slot=chart["slot"], level=chart["level"], levels=expected),
                    measured=dict(slot=row.get("slot"), slot_details=row.get("slot_details"),
                                  levels=row.get("levels"), level_status=states,
                                  right_check={k: right.get(k) for k in (
                                      "status", "reason", "matched_slot", "matched_level",
                                      "slot_details", "level_details")}),
                    reasons=list(dict.fromkeys(reasons + row["reasons"])))


def build(inputs, payload):
    """Structural errors abort; uncertain readings never substitute CSV labels."""
    captures = {r["source"]: r for r in inputs.rows}
    records, rows, seen, digests = {}, [], set(), set()
    originals = set()
    for n, line, chart in complete_rows(inputs, payload):
        where = f"CSV {n}: "
        key = line["chart_key"]
        require(line["撮影"] in ("実写", "未撮影") and
                line["照合候補"] in ("通常候補", "共通ジャケット候補"), where+"classification")
        shared = line["照合候補"] == "共通ジャケット候補"
        rec = records[key] = dict(line=n, key=key, song=chart["song"],
                                  slot=chart["slot"], level=chart["level"], shared=shared)
        if line["撮影"] == "未撮影":
            require(not any(line[k] for k in HEADER[8:]), where+"unexpected capture evidence")
            continue
        source = line["撮影フォルダ"].replace(chr(92), "/").rstrip("/").removeprefix("captures/")
        row = captures.get(source)
        require(row and source not in seen and sheet.external_folder(inputs, source)
                and not row.get("capture_only") and row["meta_sha256"] is None,
                where+"missing/duplicate folder or non-external record")
        scan = reg.scan_capture(inputs.root / source, inputs.root)
        require(sheet.fingerprint(line["JPEG_SHA256"]) and line["JPEG_SHA256"] not in originals
                and sheet.fingerprint(row["digest"])
                and row["digest"] not in digests and scan["digest"] == row["digest"]
                and scan.get("hash") == line["hash16"] == row["hash16"],
                where+"JPEG identity, duplicate PNG digest or hash16 mismatch")
        originals.add(line["JPEG_SHA256"])
        seen.add(source)
        digests.add(row["digest"])
        item = dict(source=source, song=chart["song"], slot=chart["slot"], levels=row["levels"],
                    meta_sha256=None, digest=row["digest"], individual=False, all_no=n,
                    external_jpeg=True, chart_key=key, hash16=row["hash16"])
        require(not row.get("invalid") and row["status"] != "invalid"
                and not row.get("exception_matches"), where+"invalid capture or existing exception")
        rec.update(source=source, digest=row["digest"], jpeg=line["JPEG_SHA256"], value=row["hash16"])
        hold = reading(row, chart, inputs.master["titles"][chart["song"]][3:7])
        if hold:
            rec["hold"] = hold
            continue
        require(sheet.verified(row, item), where+"candidate verification failed")
        if not shared:
            rows.append(item)
    require(records and seen == set(captures), "CSV/capture set mismatch")
    return dict(schema=2, origin="external_jpeg", origin_master_sha256=inputs.header["master"],
                held_sources=[r["source"] for r in records.values() if "hold" in r],
                csv_sha256=sha256(payload).hexdigest(), rows=rows), records


def reviewed(inputs, records, decisions, group):
    """Construct only actual capture evidence, never an inferred decision."""
    sources, songs, normal, confirmed = {}, set(), {}, {}
    for key, rec in records.items():
        if "source" not in rec:
            continue
        source = rec["source"]
        d = decisions.get(source, {})
        require(d.get("key") == key and d.get("digest") == rec["digest"]
                and d.get("status") == ("example" if rec["shared"] else "approved")
                and (rec["shared"] or d.get("stable_normal") is True),
                f"CSV {rec['line']}: missing approval or wrong evidence")
        if rec["shared"]:
            sources[source] = rec["digest"]
            songs.add(rec["song"])
            confirmed[key] = group
        else:
            normal[key] = rec["value"]
    require(len(decisions) == len(sources)+len(normal), "unexpected decisions")
    require(all(r["shared"] == (r["song"] in songs) for r in records.values()),
            "mixed or unwitnessed shared group")
    require(bool(group) == bool(sources) and group not in inputs.addon["exceptions"],
            "specify one new shared group only for verified examples")
    groups = {}
    if sources:
        groups[group] = dict(kind="shared", condition="all", songs=sorted(songs),
                             incomplete=True, approved_sources=sources)
    return normal, confirmed, groups


def reuse(records, existing, exclusions):
    nov = {r["song"]: r for r in records.values()
           if r["slot"] == "nov" and not r["shared"] and "source" in r}
    rows, additions = [], {}
    for key, target in records.items():
        if "source" in target or target["shared"]:
            continue
        source = nov.get(target["song"])
        require(source and target["slot"] != "nov" and key not in existing,
                f"CSV {target['line']}: no eligible NOV or destination already registered")
        excluded = target["line"] in exclusions
        rows.append(dict(target=target, origin=source, value=source["value"],
                         status="excluded" if excluded else "pending",
                         reason="owner_excluded" if excluded else "requires_same_art_confirmation"))
        if not excluded:
            additions[key] = source["value"]
    require(exclusions <= {r["target"]["line"] for r in rows}, "unknown exclusion")
    return rows, additions


def plan(inputs, records, decisions, export, group, exclusions):
    normal, confirmed, groups = reviewed(inputs, records, decisions, group)
    base = inputs.addon
    require(not records.keys() & base["normal"].keys(), "existing normal key in CSV")
    rows, additions = reuse(records, base["normal"], exclusions)
    # Run the unchanged registration transaction in scratch, with original
    # decisions only. Check its result before considering any derived values.
    with TemporaryDirectory() as tmp:
        stage = Path(tmp)
        for name in ("export.json", "decisions.json"):
            (stage/name).write_bytes(raw(export/name))
        reg.write(stage/"exceptions.json", groups)
        reg.run(inputs.root, stage, [inputs.addon_path])
        candidate = parse(raw(stage/"addon.json"))
        history = parse(raw(stage/"local_approvals.json"))
    require(candidate["normal"] == base["normal"] | normal and
            all(candidate["exceptions"][k] == dict(v, samples=sorted(set(v["samples"]))) for k, v in base["exceptions"].items()),
            "registration mismatch")
    candidate["exceptions"].update(base["exceptions"])  # preserve even the original sample order
    candidate["normal"].update(additions)
    validate(candidate, inputs.header, inputs.charts)
    diagnostics = []
    _, conflicts, near = reg.merge(candidate["normal"].items(), candidate["exceptions"],
                                   inputs.charts, confirmed=confirmed, diagnostics=diagnostics)
    require(not conflicts, "reuse conflict: "+str(sorted(conflicts))+str(diagnostics))
    require(all(history[r["source"]] == {r["digest"]: k} for k, r in records.items()
                if k in normal) and len(history) == len(normal), "unexpected approval history")
    counts = dict(actual=len(normal), reuse_candidates=len(rows), excluded=len(exclusions),
                  shared_actual=len(confirmed), shared_missing=sum(
                      r["shared"] and "source" not in r for r in records.values()),
                  held=len(additions), failed=0, reused=0)
    ledger = dict(schema="select-reuse-v1", counts=counts, master=inputs.header["master"],
                  input_id=state_fingerprint(inputs.identity), export_id=sha256(raw(export/"export.json")).hexdigest(),
                  records=list(records.values()), rows=rows, exceptions=groups, near=near,
                  result_id=state_fingerprint(candidate))
    return ledger, candidate, history


def run(inputs, csv_path, out, *, work=None, export=None, group=None, exclude=(),
        preview=None, apply=None, official=False):
    require(not inputs.synthetic and inputs.addon is not None and inputs.condition == "jp", "fixed master and existing addon required")
    payload = raw(csv_path)
    table, records = build(inputs, payload)
    holds = [r for r in records.values() if "hold" in r]
    extra = [csv_path]
    inputs.revalidate()

    def current():
        require(raw(csv_path) == payload, "CSV changed")
        if work:
            session.read_export(export/"export.json")
            require(sha256(raw(export/"export.json")).hexdigest() == ledger["export_id"],
                    "export changed during operation")
        if preview:
            require(raw(preview) == original, "preview changed")

    if not work:
        require(not any((export, group, exclude, preview, apply, official)), "unexpected registration options")
        shared = sum(r["shared"] and "source" in r and "hold" not in r for r in records.values())
        files = {"candidates.json": table, "inventory.json": list(records.values()), "holds.json": holds}
        save_new_output(inputs, out, files,
                        extra=extra, success_marker="candidates.json", final_check=current)
        print(f"正常候補 {len(table['rows'])} / 共通実写（読取済） {shared} / 読取保留 {len(holds)}")
        print("診断: 指定出力先の holds.json", "統合不可・要再解析" if holds else "未承認")
        return len(table["rows"])
    require(not holds, f"読取保留 {len(holds)} 件。統合不可。新規先で再解析してください")
    require(export and len(set(exclude)) == len(exclude), "export or duplicate exclusions")
    extra.extend([work, export])
    session = ReviewSession(inputs, work, resume=True)
    decisions = session.read_export(export/"export.json")
    ledger, candidate, history = plan(inputs, records, decisions, export, group, set(exclude))
    ledger["csv_sha256"] = table["csv_sha256"]
    if not apply:
        require(not preview and not official, "preview first")
        save_new_output(inputs, out, {"preview.json": ledger}, extra=extra,
                        success_marker="preview.json", final_check=current)
        return ledger["counts"]
    require(preview and official, "explicit official site confirmation and preview required")
    original = raw(preview)
    require(sha256(original).hexdigest() == apply and
            state_fingerprint(parse(original)) == state_fingerprint(ledger), "preview changed; review again")
    extra.append(preview.parent)
    ledger["approved_preview_sha256"] = apply
    for row in ledger["rows"]:
        if row["status"] == "pending":
            row.update(status="approved", reason="official_site_confirmed")
    counts = ledger["counts"]
    counts.update(reused=counts["held"], held=0)
    save_new_output(inputs, out, {"reuse.json": ledger, "addon.json": candidate,
                    "local_approvals.json": history, "exceptions.json": ledger["exceptions"]},
                    extra=extra, success_marker="addon.json", final_check=current)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "report", "calibration", "addon", "csv", "out"):
        parser.add_argument("--"+name, required=True, type=Path)
    for name in ("work", "export", "preview"):
        parser.add_argument("--"+name, type=Path)
    parser.add_argument("--group")
    parser.add_argument("--exclude", action="append", type=int, default=[])
    parser.add_argument("--apply", metavar="PREVIEW_SHA256")
    parser.add_argument("--official-site-confirmed", action="store_true")
    a = parser.parse_args()
    try:
        inputs = load_inputs(a.root, a.report, a.calibration, addon=a.addon, condition="jp")
        print(run(inputs, a.csv, a.out, work=a.work, export=a.export, group=a.group,
                  exclude=a.exclude, preview=a.preview, apply=a.apply, official=a.official_site_confirmed))
    except (ValueError, KeyError, TypeError, OSError, csv.Error) as exc:
        parser.exit(1, f"STOP (failed=1, no publication): {exc}\n")


if __name__ == "__main__":
    main()
