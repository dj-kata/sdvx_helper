"""Synthetic full-catalogue review-model benchmark, without image decode or Qt."""
from __future__ import annotations
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import tracemalloc
from src.select_addon import catalog
from tools.select_review import ReviewSession
from tools.select_review_inputs import Inputs


def digest(text):
    return sha256(text.encode()).hexdigest()


def measure(duplicate):
    tracemalloc.start()
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        root = base / "captures"
        root.mkdir()
        report = base / "report" / "proposals.json"
        report.parent.mkdir()
        report.touch()
        calibration = base / "calibration.json"
        calibration.touch()
        master = {"titles": {f"song{i:04d}": [f"Artificial {i:04d}", "", "", 3, 8, 14,
                                               17 if i < 1690 else 0]
                             for i in range(2313)}, "jacket": {}}
        charts = catalog(master["titles"])
        start = perf_counter()
        rows = []
        for i, (key, c) in enumerate(charts.items()):
            source = f"chart_{i:05d}"
            chosen = next(iter(charts)) if duplicate else key
            chart = charts[chosen]
            rows.append({"source": source, "digest": digest("same" if duplicate else source),
                         "hash16": digest("same_jacket" if duplicate else source),
                         "status": "direct", "proposal_key": chosen, "proposal_song": chart["song"],
                         "proposal_title": chart["title"], "slot": chart["slot"],
                         "right_check": {"status": "match", "visual_review_required": False},
                         "reasons": [], "duplicate_of": "chart_00000" if duplicate and i else None})
        inputs = Inputs(root, report, calibration, None, None, calibration, rows, charts, master,
                        {}, None, {"synthetic_benchmark": True}, (root, report, calibration))
        session = ReviewSession(inputs, base / "review")
        before_groups = perf_counter()
        groups = session.groups()
        ledger = session.ledger()
        prepared = perf_counter()
        for query in ("Artificial 0123", "song2000", "nothing", ""):
            session.groups(query=query)
        searched = perf_counter()
        # Save a realistic fully populated local state without mass approval.
        for row in rows:
            session.decisions[row["source"]] = session._entry(row["proposal_key"],"pending",False,
                                                             False,"",False)
        session.save()
        saved = perf_counter()
        peak = tracemalloc.get_traced_memory()[1]
        size = (base / "review/review_state.json").stat().st_size
        result = {"captures":len(rows),"charts":len(charts),"groups":len(groups),
                  "catalogue_and_session_seconds":before_groups-start,
                  "group_and_ledger_seconds":prepared-before_groups,
                  "four_search_seconds":searched-prepared,
                  "populate_and_save_seconds":saved-searched,
                  "state_bytes":size,"peak_python_mib":peak/2**20,
                  "ledger_total":ledger["counts"]["total"]["total"]}
    tracemalloc.stop()
    return result


if __name__ == "__main__":
    print(json.dumps({"scope":"synthetic verified-row model only; no PNG/PR4 recalculation/GUI",
                      "duplicate":measure(True),"distinct":measure(False)},indent=2))
