"""Read-only report for a trusted local copy of one score store. No app or Portal."""
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
import argparse
import sqlite3

from src.classes import detect_mode, difficulty
from src.konaste import EVERLASTING, GRV, ULT, REVISIONS, effective_level
from src.result import OneBestData, personal_result_from_row


def report(path):
    targets = {key: new for key, (_, new) in REVISIONS.items()}
    append = (EVERLASTING, difficulty.maximum)
    targets[append] = GRV
    titles = {title for title, _ in targets}
    by_level = defaultdict(Counter)
    bests = defaultdict(OneBestData)
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        print("rows", db.execute("SELECT count(*) FROM personal_results").fetchone()[0])
        for row in db.execute("SELECT * FROM personal_results"):
            if row["title"] not in titles:
                continue
            key = row["title"], difficulty(row["difficulty"])
            if key not in targets:
                continue
            by_level[key][row["level"]] += 1
            if effective_level(*key, row["level"]) != targets[key]:
                continue
            result = personal_result_from_row(row)
            if result.detect_mode not in (detect_mode.init, detect_mode.play, detect_mode.detect):
                bests[key].update(result)
    print("pending_20", by_level[append][ULT], "pending_unset", by_level[append][None])
    for key, levels in by_level.items():
        best = bests.get(key)
        print(*key, dict(levels), "->", targets[key],
              (best.play_count, best.best_score, best.best_exscore, str(best.best_lamp), best.vf)
              if best else "no eligible score")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("copy", type=Path)
    report(parser.parse_args().copy)
