"""Diagnostic-only reference coverage of an expected horizontal destination.

These values explain unavailable local evidence; they never authorize a
candidate, change recognition thresholds or modify calibration. The expected
chart comes from the fixed source point, not the currently visible left tab.
"""
from tools.select_propose_image import SLOTS, right_reference_coverage


def expected_badge_coverage(detector, source, key, up="RIGHT", down="LEFT"):
    if key not in (up, down):
        return None
    old_slot = getattr(source, "slot", None)
    levels = getattr(source, "levels", ()) or ()
    expected = (old_slot + (1 if key == up else -1)
                if type(old_slot) is int and 0 <= old_slot < len(SLOTS) else None)
    name = SLOTS[expected] if expected is not None and 0 <= expected < len(SLOTS) else None
    level = levels[expected] if name is not None and expected < len(levels) else None
    components = right_reference_coverage(detector.calibration["right"], name, level)
    statuses = {value["coverage_status"] for value in components.values()}
    if name is None or level is None:
        status = "expected_destination_unavailable"
    elif "outside_calibration" in statuses:
        status = "outside_calibration"
    elif "calibration_incomplete" in statuses:
        status = "calibration_incomplete"
    else:
        status = "covered"
    return dict(status=status, **components)


def observed_badge_diagnostic(coverage, measurement=None, *, reason="badge_not_observed"):
    """Keep expected calibration, measured value and absent-data causes separate."""
    if coverage is None:
        return None
    result = {"status": coverage["status"], "measurement_status": (
        measurement["status"] if measurement is not None else "not_observed")}
    for name in ("slot", "level"):
        row = dict(coverage[name])
        details = measurement[name + "_details"] if measurement is not None else None
        measured = details["value"] if details is not None else None
        read_status = details["status"] if details is not None else "not_observed"
        read_reason = details["reason"] if details is not None else reason
        if row["coverage_status"] != "covered":
            destination_status = row["coverage_status"]
            unconfirmed_reason = row["coverage_reason"]
        elif measured is None:
            destination_status = "unverified"
            unconfirmed_reason = read_reason or "right_unverified"
        elif measured != row["expected"]:
            destination_status = "different"
            unconfirmed_reason = "measured_other_label"
        else:
            destination_status = "match"
            unconfirmed_reason = None
        row.update(measured=measured, measurement_status=read_status,
                   measurement_reason=read_reason, destination_status=destination_status,
                   unconfirmed_reason=unconfirmed_reason)
        result[name] = row
    return result


def apply_badge_calibration_summary(summary, detector, source, key, up, down):
    """Separate structurally untestable C/D cases from arrival-time misses.

    Preserve stronger safety outcomes (sticky vetoes, interruption, observation
    gaps) and independent B/A outcomes. Observation unavailable remains
    observation unavailable even if the expected label also lacks coverage.
    This classification only changes the comparison report, not its proof.
    """
    coverage = expected_badge_coverage(detector, source, key, up, down)
    if coverage is None:
        return
    summary["right_badge_calibration"] = coverage
    status = coverage["status"]
    if status not in ("outside_calibration", "calibration_incomplete"):
        return
    blocker = ("expected_right_reference_unavailable" if status == "outside_calibration"
               else "right_calibration_incomplete")
    for name, profile in summary["profiles"].items():
        if not name.startswith(("C", "D")) or profile.get("candidate_at") is not None:
            continue
        if profile.get("first_failure") is not None:
            continue
        if profile["status"] in ("undetected", "observation_unavailable"):
            profile["arrival_blocker"] = blocker
        if profile["status"] == "undetected":
            profile["status"] = ("calibration_outside" if status == "outside_calibration"
                                 else "calibration_incomplete")
            profile["reason"] = blocker
