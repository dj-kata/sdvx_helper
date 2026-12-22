"""Record local SDVX API v1 events and check the R12 detect-to-play handoff."""
import argparse
import asyncio
import json
from pathlib import Path
import time

TOPICS = ("screen", "select", "play", "result")


def chart(music):
    if not isinstance(music, dict):
        return None
    title = music.get("title")
    difficulty = music.get("difficulty")
    if not title or difficulty not in ("NOV", "ADV", "EXH", "MXM"):
        return None
    return tuple(music.get(key) for key in ("title", "difficulty", "level", "source"))


class HandoffCheck:
    def __init__(self):
        self.results = []
        self.plays = set()
        self.confirmations = {}
        self.chart_checks = []
        self._seen_confirmed = set()
        self._identity_seen = set()
        self._identity_confirmed = set()
        self._identity_errors = []
        self._identity_linked = set()
        self.new_connection()

    def new_connection(self):
        # Snapshots may describe a play already under way. They do not prove
        # that we witnessed the corresponding decision or first active event.
        self.session = None
        self.mode = self.candidate = self.exit_at = self.capture_gap = None
        self.witnessed_detect = False
        self.sequences = {}
        self._identity_episode = {}
        self._identity_last_scored = None
        self._identity_snapshot_play = None

    def _identity_event(self, event, snapshot):
        kind, data = event["type"], event["data"]
        key = event["session_id"], event.get("play_id")
        if snapshot:
            if kind == "play" and data["active"]:
                self._identity_snapshot_play = key
            return
        if kind == "screen" and (not data["capture_ready"] or data["mode"] in ("select", "detect")):
            self._identity_episode = {}
            self._identity_last_scored = None
        elif (kind == "play" and key[1] is not None and data["active"]
              and key != self._identity_snapshot_play):
            self._identity_episode.setdefault(key, False)
            if any(data.get(field + "_valid") is True and data.get(field) is not None
                   for field in ("score", "ex_score")):
                self._identity_episode[key] = True
                self._identity_last_scored = key
        elif kind == "result" and data["status"] in ("pending", "confirmed"):
            if (key in self._identity_episode and not self._identity_episode[key]
                    and self._identity_last_scored is not None
                    and self._identity_last_scored != key):
                problem = ("empty_terminal_id", self._identity_last_scored[1], key[1], key[0])
                if problem not in self._identity_errors:
                    self._identity_errors.append(problem)
            if data["status"] != "confirmed" or data.get("confirmation_sequence") is None:
                return
            confirmation = (key[0], data["confirmation_sequence"])
            if confirmation in self._identity_seen:
                return
            self._identity_seen.add(confirmation)
            if self._identity_last_scored is not None and key not in self._identity_episode:
                self._identity_errors.append(("unlinked_result", self._identity_last_scored[1], key[1], key[0]))
            if key[1] is not None and key in self._identity_confirmed:
                self._identity_errors.append(("duplicate_confirmation", key[1], key[1], key[0]))
            if key[1] is not None:
                self._identity_confirmed.add(key)
            if key in self._identity_episode:
                self._identity_linked.add(key)
            # An actual result settlement, unlike a pending event, ends this
            # episode. Unlinked startup results are not counted.
            self._identity_episode = {}
            self._identity_last_scored = None

    def identity_report(self, minimum):
        linked = len(self._identity_linked)
        verdict = ("fail" if self._identity_errors else
                   "pass" if linked >= minimum else "inconclusive")
        return dict(verdict=verdict, linked_confirmations=linked,
                    problems=[dict(reason=r, live_id=a, result_id=b, session_id=session)
                              for r, a, b, session in self._identity_errors])

    def observe(self, event, *, snapshot=False):
        kind = event["type"]
        session = event["session_id"]
        if session != self.session:
            self.new_connection()
            self.session = session
        seq = event["sequence"]
        if seq <= self.sequences.get(kind, -1):
            return None
        self.sequences[kind] = seq
        data, at = event["data"], event["timestamp_ms"]
        self._identity_event(event, snapshot)
        if kind == "screen":
            mode = data["mode"]
            if not data["capture_ready"]:
                # A readiness notification isn't the timestamp of the last
                # fresh capture. Don't infer the application's 2 s gap from
                # API events or grade a possibly invalidated candidate.
                self.capture_gap = at
                self.candidate = self.exit_at = None
            else:
                self.capture_gap = None
            if mode == "select" or mode == "detect" and self.mode != mode:
                self.candidate = self.exit_at = None
                self.witnessed_detect = mode == "detect" and not snapshot
            elif self.mode == "detect" and mode in ("init", "result") and self.exit_at is None:
                self.exit_at = at
            self.mode = mode
        elif kind == "select" and not snapshot:
            candidate = chart(data.get("music"))
            if candidate and candidate[-1] == "detect" and self.mode == "detect" and self.witnessed_detect and self.capture_gap is None:
                self.candidate = candidate
        elif kind == "result" and not snapshot:
            status = data["status"]
            if status == "confirmed" or status == "pending" and event.get("play_id") is not None:
                self.candidate = self.exit_at = None
                self.witnessed_detect = False
            if status == "confirmed" and data.get("confirmation_sequence") is not None:
                confirmation_key = session, data["confirmation_sequence"]
                if confirmation_key not in self._seen_confirmed:
                    self._seen_confirmed.add(confirmation_key)
                    key = session, event.get("play_id")
                    result = chart(data.get("music"))
                    first = self.confirmations.get(key)
                    # Join only by an explicitly assigned ID, never by time.
                    self.chart_checks.append(dict(
                        session_id=session, play_id=key[1], link_observed=first is not None,
                        detect=first["expected"] if first else None,
                        play=first["actual"] if first else None, result=result,
                        chart_changed=data.get("chart_changed"),
                    ))
        elif kind == "play" and data["active"] and event.get("play_id"):
            key = session, event["play_id"]
            if key in self.plays:
                return None
            self.plays.add(key)
            actual = chart(data.get("music"))
            expected = self.candidate
            age = at - self.exit_at if self.exit_at is not None else None
            if snapshot:
                verdict, reason = "inconclusive", "already active when connected"
            elif expected is None:
                verdict, reason = "inconclusive", "no observed valid detect for this play"
            elif self.capture_gap is not None or age is not None and not 0 <= age < 8000:
                verdict, reason = "inconclusive", "capture not ready or outside handoff window"
            elif actual == expected:
                verdict, reason = "pass", "first active play matches detect"
            else:
                verdict, reason = "fail", "first active play does not match detect"
            self.candidate = self.exit_at = None
            self.witnessed_detect = False
            outcome = dict(session_id=session, play_id=key[1], verdict=verdict, reason=reason,
                           expected=expected, actual=actual, detect_exit_to_play_ms=age)
            self.results.append(outcome)
            self.confirmations[key] = outcome
            return outcome
        return None

    def passed(self, minimum):
        return len(self.results) >= minimum and all(r["verdict"] == "pass" for r in self.results)


    def chart_report(self, expected_difficulty=None):
        checks = []
        for row in self.chart_checks:
            result = row["result"]
            # A fallback chart is not independent evidence of actual chart.
            independent = result if result and result[-1] == "result" else None
            row = dict(row)
            for key in ("detect", "play", "result"):
                value = row[key]
                row[key + "_vs_expected_difficulty"] = (
                    ("match" if value[1] == expected_difficulty else "mismatch")
                    if expected_difficulty and value else "unknown"
                )
                if key != "result":
                    row[key + "_vs_confirmed"] = (
                        ("match" if value[:3] == independent[:3] else "mismatch")
                        if independent and value else "unknown"
                    )
            checks.append(row)
        return checks


def write_event(output, kind, **fields):
    output.write(json.dumps(dict(kind=kind, received_unix_ms=time.time_ns() // 1_000_000, **fields),
                            ensure_ascii=False) + "\n")
    output.flush()


async def record(args, output, check):
    from websockets.asyncio.client import connect
    from websockets.exceptions import WebSocketException

    uri = f"ws://127.0.0.1:{args.port}/api/v1?topics=" + ",".join(TOPICS)
    while True:
        try:
            async with connect(uri, proxy=None, open_timeout=3) as wire:
                check.new_connection()
                write_event(output, "connected")
                # API sends one latest snapshot per requested topic, in request order.
                for topic in TOPICS:
                    event = json.loads(await asyncio.wait_for(wire.recv(), timeout=5))
                    if event.get("version") != 1 or event.get("type") != topic:
                        raise ValueError("unexpected API snapshot")
                    consume(output, check, event, snapshot=True)
                print("Connected. Start at song selection. Ctrl+C after the confirmed results.", flush=True)
                async for raw in wire:
                    event = json.loads(raw)
                    if event.get("version") != 1 or event.get("type") not in TOPICS:
                        raise ValueError("unexpected API event")
                    consume(output, check, event)
                    if (args.stop_after_confirmed and len(check.results) >= args.expected_plays
                            and check.identity_report(args.expected_plays)["linked_confirmations"] >= args.expected_plays):
                        return
        except (OSError, TimeoutError, WebSocketException, ValueError, KeyError) as exc:
            write_event(output, "connection_error", error=type(exc).__name__)
            await asyncio.sleep(1)
        else:
            write_event(output, "disconnected")
            await asyncio.sleep(1)


def consume(output, check, event, *, snapshot=False):
    write_event(output, "api", snapshot=snapshot, event=event)
    outcome = check.observe(event, snapshot=snapshot)
    if outcome:
        print(f"R12 {outcome['verdict'].upper()}: {outcome['reason']}", flush=True)
        write_event(output, "handoff", outcome=outcome)
    if event["type"] == "result" and event["data"]["status"] == "confirmed" and not snapshot:
        print("Received confirmed result.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--expected-plays", type=int, default=2)
    parser.add_argument("--expected-difficulty", choices=("NOV", "ADV", "EXH", "MXM"))
    parser.add_argument("--stop-after-confirmed", action="store_true")
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or args.expected_plays < 1:
        parser.error("invalid port or expected play count")

    check = HandoffCheck()
    # Exclusive creation means even a mistaken reused path cannot overwrite
    # existing private events or results.
    with args.log.open("x", encoding="utf-8") as output, args.summary.open("x", encoding="utf-8") as summary:
        try:
            asyncio.run(record(args, output, check))
        except KeyboardInterrupt:
            pass
        finally:
            identity = check.identity_report(args.expected_plays)
            handoff_passed = check.passed(args.expected_plays)
            report = dict(passed=handoff_passed and identity["verdict"] == "pass",
                          handoff_passed=handoff_passed, play_identity=identity, expected_plays=args.expected_plays,
                          results=check.results, expected_difficulty=args.expected_difficulty,
                          chart_checks=check.chart_report(args.expected_difficulty))
            json.dump(report, summary, ensure_ascii=False, indent=2)
            summary.write("\n")
            print(f"R12 {'PASS' if handoff_passed else 'NOT VERIFIED'} / "
                  f"play ID {identity['verdict'].upper()}: {args.summary}", flush=True)
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
