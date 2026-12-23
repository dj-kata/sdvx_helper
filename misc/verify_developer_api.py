"""Run SDVX's local developer API verification without a game or OBS."""
from contextlib import chdir
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]


def main():
    sys.path.insert(0, str(ROOT))
    with TemporaryDirectory(prefix="sdvx-api-") as temp, chdir(temp):
        suite = unittest.defaultTestLoader.loadTestsFromNames((
            "misc.test_developer_api_transport",
            "misc.test_sdvx_developer_api_state",
            "misc.test_sdvx_review_settlement",
            "misc.test_sdvx_review_recovery",
            "misc.test_developer_api_config",
            "misc.test_developer_api_client",
            "misc.test_sdvx_live_api",
            "misc.test_play_score_reader",
            "misc.test_sdvx_ex_only",
            "misc.test_sdvx_sustained_jump",
        ))
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        print(f"SDVX API verification: {result.testsRun} tests")
        return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
