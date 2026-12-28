"""Offline workflow truth table and trusted normal-package Portal checks."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from misc import release_windows as release, test_release_windows as fixtures
from misc import verify_bundled_distribution as verifier
from misc.stage_portal_distribution import stage_value
from src.portal_distribution import CLIENT_FILE, encode_client, read_client

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/bundled-calibration.yml"
KEY = "SDVX_PORTAL_DISTRIBUTABLE_VALUE"
VALUE = "synthetic-trusted-main-client-only"
MEMBER = f"{release.ROOT}/{CLIENT_FILE}"


def condition(text, marker, indent):
    # Exercise the actual workflow expression, rather than a second copy
    # of its truth table. A changed/unknown expression fails the test.
    block = text.split(marker, 1)[1]
    match = re.search(r"(?m)^" + " " * indent + r"if: (.*)\n", block)
    assert match
    if match[1] != ">-":
        return match[1]
    lines = block[match.end():].splitlines()
    value = []
    for line in lines:
        if not line.startswith(" " * (indent + 2)):
            break
        value.append(line.strip())
    return " ".join(value)


def evaluate(expression, context):
    """Tiny strict parser for this workflow's boolean expression subset."""
    pattern = re.compile(r"\s*(success\(\)|==|!=|&&|\|\||[()]|'[^']*'|[A-Za-z_.-]+)")
    tokens = []
    while expression.strip():
        token = pattern.match(expression)
        if not token:
            raise AssertionError("unsupported workflow expression")
        tokens.append(token[1])
        expression = expression[token.end():]
    at = 0

    def accept(value):
        nonlocal at
        if at < len(tokens) and tokens[at] == value:
            at += 1
            return True
        return False

    def primary():
        nonlocal at
        if accept("("):
            result = disjunction()
            assert accept(")")
            return result
        token = tokens[at]
        at += 1
        if token.startswith("'"):
            return token[1:-1]
        return context[token]

    def equals(left, right):
        # GitHub Actions ignores case when comparing strings. The trusted
        # Python plan must retain the exact-case main/ref check.
        if isinstance(left, str) and isinstance(right, str):
            return left.casefold() == right.casefold()
        return left == right

    def compare():
        left = primary()
        if accept("=="):
            return equals(left, primary())
        if accept("!="):
            return not equals(left, primary())
        return left

    def conjunction():
        result = compare()
        while accept("&&"):
            right = compare()  # consume every token, even when false
            result = bool(result and right)
        return result

    def disjunction():
        result = conjunction()
        while accept("||"):
            right = conjunction()
            result = bool(result or right)
        return result

    result = disjunction()
    assert at == len(tokens)
    return bool(result)


class PortalWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = WORKFLOW.read_text(encoding="utf-8")
        cls.stage = condition(text, "id: portal\n", 8)
        cls.guard = condition(text, "- name: Require completed Portal package staging\n", 8)
        cls.prep = condition(text, "- name: Prepare isolated dry-run dependencies without Portal value\n", 8)
        cls.package = condition(text, "- name: Package and verify the Windows distribution\n", 8)
        cls.upload = condition(text, "id: artifact\n", 8)
        cls.publish = condition(text, "publish-windows:\n", 4)

    def context(self, event, ref, inputs, plan, *, success=True, package="success", portal="success"):
        return {
            "success()": success,
            "github.event_name": event,
            "github.ref": ref,
            "github.ref_type": "tag" if ref.startswith("refs/tags/") else "branch",
            "inputs.mode": inputs.get("mode", ""),
            "steps.plan.outputs.mode": plan.mode,
            "steps.plan.outputs.portal_required": str(plan.portal_required).lower(),
            "steps.plan.outputs.portal_value_required": str(plan.portal_value_required).lower(),
            "needs.windows-regular-package.outputs.mode": plan.mode,
            "steps.package.outcome": package,
            "steps.portal.outcome": portal,
        }

    def test_actual_workflow_truth_table(self):
        # event, ref, payload, receives value, bundled, Artifact, Release
        main = "refs/heads/main"
        normal = {"inputs": {"mode": "通常ビルド"}}
        pr = {"pull_request": {"base": {"ref": "main"}, "head": {"repo": {"fork": False}}}}
        fork = {"pull_request": {"base": {"ref": "main"}, "head": {"repo": {"fork": True}}}}
        for event, ref, payload, secret, bundled, artifact, publishing in (
            ("push", main, {}, True, True, True, False),
            ("workflow_dispatch", main, normal, True, True, True, False),
            ("workflow_dispatch", main, {}, True, True, True, False),
            ("workflow_dispatch", "refs/heads/feature", normal, False, False, True, False),
            ("workflow_dispatch", "refs/heads/Main", normal, False, False, True, False),
            ("push", "refs/heads/MAIN", {}, False, False, True, False),
            ("workflow_dispatch", "refs/tags/" + fixtures.VERSION, normal, False, False, True, False),
            ("push", "refs/heads/feature", {}, False, False, True, False),
            ("pull_request", "refs/pull/3/merge", pr, False, False, True, False),
            ("pull_request", "refs/pull/4/merge", fork, False, False, True, False),
            ("workflow_dispatch", main, {"inputs": {"mode": "Dry Run"}}, True, False, False, False),
            ("workflow_dispatch", main, {"inputs": {"mode": "正式リリース"}}, True, True, True, True),
            ("push", "refs/tags/" + fixtures.VERSION, fixtures.tag_event(), True, True, True, True),
        ):
            with self.subTest(event=event, ref=ref, inputs=payload.get("inputs")):
                plan = release.plan_for(event, ref, payload, fixtures.COMMIT, fixtures.VERSION)
                ctx = self.context(event, ref, payload.get("inputs", {}), plan)
                self.assertEqual(plan.portal_required, bundled)
                self.assertEqual(plan.portal_value_required, secret)
                self.assertEqual(plan.publishing, publishing)
                self.assertEqual(evaluate(self.stage, ctx), secret)
                self.assertEqual(evaluate(self.prep, ctx), plan.mode == "dry-run")
                self.assertEqual(evaluate(self.package, ctx), artifact)
                self.assertEqual(evaluate(self.upload, ctx), artifact)
                self.assertEqual(evaluate(self.publish, ctx), publishing)
                self.assertFalse(evaluate(self.guard, ctx))
                ctx["steps.portal.outcome"] = "skipped"
                self.assertEqual(evaluate(self.guard, ctx), bundled)
                ctx["steps.package.outcome"] = "failure"
                self.assertFalse(evaluate(self.upload, ctx))
                ctx["success()"] = False
                for expression in (self.stage, self.package, self.upload, self.publish):
                    self.assertFalse(evaluate(expression, ctx))

    def test_invalid_context_cannot_plan_or_expose_secret(self):
        for event, ref, payload in (
            ("pull_request", "refs/heads/main", {}),
            ("pull_request_target", "refs/heads/main", {}),
            ("pull_request", "refs/pull/0/merge", {}),
            ("push", "main", {}), ("push", "refs/heads/", {}),
            ("push", "refs/heads/main/../other", {}),
            ("workflow_dispatch", "refs/remotes/origin/main", {}),
            ("workflow_dispatch", "refs/heads/.hidden", {}),
            ("workflow_dispatch", "refs/heads/main\n", {}),
            ("workflow_dispatch", "refs/heads/main", {"inputs": {"mode": "unknown"}}),
            ("workflow_dispatch", "refs/heads/other", {"inputs": {"mode": "Dry Run"}}),
            ("workflow_dispatch", "refs/heads/Main", {"inputs": {"mode": "Dry Run"}}),
            ("workflow_dispatch", "refs/heads/Main", {"inputs": {"mode": "正式リリース"}}),
            ("workflow_dispatch", "refs/heads/other", {"inputs": {"mode": "正式リリース"}}),
            ("push", "refs/tags/" + fixtures.VERSION, fixtures.tag_event(deleted=True)),
        ):
            with self.subTest(event=event, ref=ref, payload=payload), self.assertRaises(release.ReleaseError):
                release.plan_for(event, ref, payload, fixtures.COMMIT, fixtures.VERSION)
        forged = release.Plan("verify", fixtures.COMMIT, fixtures.VERSION, normal_main=True)
        for event, ref in (("pull_request", "refs/pull/1/merge"),
                           ("pull_request", "refs/heads/main"),
                           ("pull_request_target", "refs/heads/main"),
                           ("workflow_dispatch", "refs/heads/main-other"),
                           ("push", "refs/heads/feature")):
            with self.subTest(event=event, ref=ref):
                ctx = self.context(event, ref, {}, forged)
                self.assertFalse(evaluate(self.stage, ctx))
                self.assertFalse(evaluate(self.publish, ctx))

    def test_only_one_secret_reference_and_separate_release_permission(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        build, publish = text.split("  publish-windows:", 1)
        self.assertEqual(text.count("secrets." + KEY), 1)
        stage = build.split("id: portal", 1)[1].split("- name: Require a completed dry run", 1)[0]
        self.assertIn("secrets." + KEY, stage)
        self.assertIn("PLAN_PORTAL_REQUIRED: ${{ steps.plan.outputs.portal_required }}", stage)
        self.assertIn("misc.stage_portal_distribution", stage)
        self.assertNotIn("contents: write", build)
        self.assertIn("contents: read", build)
        self.assertIn("contents: write", publish)
        self.assertNotIn("secrets." + KEY, publish)
        self.assertIn("name: sdvx-helper-regular-${{ github.sha }}", build)
        self.assertIn("retention-days: 7", build)
        summary = build.split("- name: Build result summary", 1)[1]
        for label in ("Mode", "Ref", "Commit", "Portal client", "Portal verification",
                      "ZIP verification", "Artifact", "Release"):
            self.assertIn(f"- {label}:", summary)
        self.assertNotIn(KEY, summary)


class TrustedPackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / release.ARCHIVE

    make_zip = fixtures.PublicationTests.make_zip

    def test_main_bundle_and_nonbundled_smoke_share_formal_verifier(self):
        for included in (True, False):
            with self.subTest(included=included):
                self.make_zip(missing=MEMBER)
                if included:
                    with ZipFile(self.path) as archive:
                        archive.extractall(self.root / "stage")
                    app = self.root / "stage" / release.ROOT
                    stage_value(app, VALUE)
                    self.assertEqual(read_client(app), VALUE)
                    with ZipFile(self.path, "a") as archive:
                        archive.write(app / CLIENT_FILE, MEMBER)
                original = self.path.read_bytes()
                version = fixtures.VERSION
                with (patch.object(verifier, "smoke") as smoke,
                      patch.object(verifier, "check_update_copy") as copy,
                      patch.object(release, "verify_formal_copy") as synthetic,
                      patch.object(release, "check_updater") as updater,
                      redirect_stdout(StringIO()) as output):
                    digest = release.verify_package(self.path, version, smoke=True,
                                                    portal_required=included)
                self.assertEqual(digest, release.sha256(original).hexdigest())
                self.assertEqual(self.path.read_bytes(), original)
                self.assertNotIn(VALUE, output.getvalue())
                self.assertEqual(smoke.call_count, 2 if included else 4)
                copy.assert_called_once_with(self.path)
                updater.assert_called_once()
                if included:
                    synthetic.assert_not_called()
                else:
                    synthetic.assert_called_once_with(self.path, version, "")
                with self.assertRaises(ValueError):
                    release.verify_package(self.path, version, portal_required=not included)

    def test_stage_cli_invalid_missing_stale_never_logs_value_or_overwrites(self):
        app = self.root / "regular-package" / release.ROOT
        app.mkdir(parents=True)
        (app / "sdvx_helper.exe").touch()
        env = dict(os.environ, RUNNER_TEMP=str(self.root), PYTHONUTF8="1")
        env.pop(KEY, None)
        args = [sys.executable, "-B", "-m", "misc.stage_portal_distribution"]
        resource = app / CLIENT_FILE
        for value in (None, "", VALUE + " ", VALUE + "\n"):
            with self.subTest(input_valid=False):
                if value is None:
                    env.pop(KEY, None)
                else:
                    env[KEY] = value
                result = subprocess.run(args, cwd=ROOT, env=env, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(VALUE.encode(), result.stdout + result.stderr)
                self.assertFalse(resource.exists())
        stale = encode_client("synthetic-stale-client")
        resource.write_bytes(stale)
        env[KEY] = VALUE
        result = subprocess.run(args, cwd=ROOT, env=env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(VALUE.encode(), result.stdout + result.stderr)
        self.assertEqual(resource.read_bytes(), stale)
        resource.unlink()
        result = subprocess.run(args, cwd=ROOT, env=env, capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout + result.stderr, b"")
        self.assertEqual(read_client(app), VALUE)


if __name__ == "__main__":
    unittest.main()
