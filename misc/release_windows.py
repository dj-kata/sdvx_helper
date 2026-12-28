"""Build/publish gates for the *same* tested Windows package.

Only the publish subcommand mutates GitHub; it runs in the separate write job.
Trusted main builds and formal ZIPs require the distributable Portal client resource.
"""
import argparse
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from hashlib import file_digest, sha256
import json
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unicodedata
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
from zipfile import ZipFile

ARCHIVE = "sdvx_helper.zip"
ROOT = "sdvx_helper"
FORMAL = re.compile(r"v\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")


class ReleaseError(RuntimeError):
    pass


def require(condition, reason):
    if not condition:
        raise ReleaseError(reason)


def version_text(data):
    # Permit exactly one optional LF/CRLF, not spaces, BOM or extra lines.
    result = data.decode("utf-8")
    if result.endswith("\r\n"):
        result = result[:-2]
    elif result.endswith("\n"):
        result = result[:-1]
    require(FORMAL.fullmatch(result), "version.txt must contain one formal v.X.Y.Z version")
    return result


def number(tag):
    return tuple(map(int, FORMAL.fullmatch(tag).groups()))


@dataclass(frozen=True)
class Plan:
    mode: str
    commit: str
    version: str
    event_after: str = ""
    normal_main: bool = False

    @property
    def publishing(self):
        return self.mode in {"manual", "tag"}

    @property
    def portal_required(self):
        """The uploaded ZIP must include the resource; independent of publishing."""
        return self.normal_main or self.publishing

    @property
    def portal_value_required(self):
        """Dry Run uses the value only inside a disposable, never-uploaded copy."""
        return self.portal_required or self.mode == "dry-run"


# Conservative UTF-8 byte limit, below the Release body API limit.
MAX_NOTES_BYTES = 64 * 1024


@dataclass(frozen=True)
class ReleaseNotes:
    commit: str
    version: str
    body: str
    digest: str


def notes_path(plan):
    require(SHA.fullmatch(plan.commit) and FORMAL.fullmatch(plan.version),
            "invalid release note commit/version")
    return f"release-notes/{plan.version}.md"


def validate_notes(plan, data):
    path = notes_path(plan)
    error = f"{plan.version}: {path}"
    require(0 < len(data) <= MAX_NOTES_BYTES,
            f"{error}: empty or exceeds {MAX_NOTES_BYTES} UTF-8 bytes")
    try:
        body = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ReleaseError(f"{error}: invalid UTF-8") from None
    require(not body.startswith("\ufeff"), f"{error}: UTF-8 BOM not allowed")
    require(body.strip(), f"{error}: blank Markdown")
    require(all(c in "\n\t" or unicodedata.category(c) != "Cc" for c in body),
            f"{error}: LF required; unsupported control character")
    return ReleaseNotes(plan.commit, plan.version, body, sha256(data).hexdigest())


def committed_notes(plan, root=Path(".")):
    """Read the exact regular Git blob, rejecting dirty or linked checkouts."""
    path = notes_path(plan)
    error = f"{plan.version}: {path}"

    def git(*args):
        try:
            return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.DEVNULL)
        except subprocess.CalledProcessError:
            raise ReleaseError(f"{error}: cannot read committed Git object") from None

    require(version_text(git("show", plan.commit + ":version.txt")) == plan.version,
            f"{error}: committed version mismatch")
    raw = git("ls-tree", "-z", plan.commit, "--", path)
    match = re.fullmatch(rb"100(?:644|755) blob ([0-9a-f]{40})\t" + re.escape(path.encode()) + rb"\x00", raw)
    require(match, f"{error}: missing or not a regular committed file")
    blob = match[1].decode("ascii")
    require(0 < int(git("cat-file", "-s", blob)) <= MAX_NOTES_BYTES,
            f"{error}: empty or exceeds {MAX_NOTES_BYTES} UTF-8 bytes")
    data = git("cat-file", "blob", blob)
    notes = validate_notes(plan, data)
    file = root / path
    try:
        for entry, expected_type in ((file.parent, stat.S_ISDIR), (file, stat.S_ISREG)):
            info = entry.lstat()
            require(expected_type(info.st_mode)
                    and not getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0),
                    f"{error}: linked or non-regular checkout path")
        # Bound the read even if a local file has been replaced since lstat.
        with file.open("rb") as fp:
            same = fp.read(MAX_NOTES_BYTES + 1) == data
        require(same, f"{error}: checkout differs from committed Markdown")
    except OSError:
        raise ReleaseError(f"{error}: cannot read working Markdown") from None
    return notes


def check_notes(plan, notes, expected_digest):
    verified = validate_notes(plan, notes.body.encode("utf-8"))
    require(verified == notes and notes.digest == expected_digest,
            f"{plan.version}: {notes_path(plan)}: verified Markdown SHA-256 mismatch")


MANUAL_MODES = {"通常ビルド": "verify", "Dry Run": "dry-run", "正式リリース": "manual"}


def valid_build_ref(event_name, ref):
    """Recognize full GitHub refs, never a PR's base branch or user input.

    GitHub supplies the event/ref context. Reject invalid or unexpected
    ref kinds as a second gate rather than treating them as normal builds.
    """
    if not isinstance(ref, str):
        return False
    if event_name == "pull_request":
        return re.fullmatch(r"refs/pull/[1-9][0-9]*/merge", ref) is not None
    parts = ref.split("/")
    return (len(parts) >= 3 and parts[:2] in (["refs", "heads"], ["refs", "tags"])
            and all(part and not part.startswith(".") and not part.endswith(".lock") for part in parts)
            and not ref.endswith(".") and ".." not in ref and "@{" not in ref
            and not any(ord(c) <= 32 or ord(c) == 127 or c in "~^:?*[\\" for c in ref))


def plan_for(event_name, ref, event, commit, version):
    require(SHA.fullmatch(commit), "invalid checked-out commit")
    require(FORMAL.fullmatch(version), "not a formal version")
    require(isinstance(event, dict), "invalid workflow event")
    require(event_name in {"push", "pull_request", "workflow_dispatch"},
            "unexpected workflow event")
    require(valid_build_ref(event_name, ref), "invalid workflow ref")
    inputs = event.get("inputs", {})
    require(isinstance(inputs, dict), "invalid workflow inputs")
    if event_name == "workflow_dispatch":
        # Only absence receives the safe default. Empty/null/unknown values
        # and old boolean keys (even false) are rejected, never coerced.
        require(inputs.keys() <= {"mode"}, "unexpected or legacy manual inputs")
        selected = inputs.get("mode", "通常ビルド")
        require(isinstance(selected, str) and selected in MANUAL_MODES,
                "invalid manual mode")
        mode = MANUAL_MODES[selected]
        if mode == "dry-run":
            require(ref == "refs/heads/main", "Portal dry run requires manual dispatch on main")
        elif mode == "manual":
            require(ref == "refs/heads/main", "select main for manual publishing")
        return Plan(mode, commit, version, normal_main=(mode == "verify" and ref == "refs/heads/main"))
    require(not inputs, "manual inputs require workflow_dispatch")
    if event_name == "push" and ref.startswith("refs/tags/"):
        require(event.get("ref") == ref and event.get("created") is True
                and event.get("deleted") is False and event.get("forced") is False,
                "only a new tag push is eligible")
        require(ref == f"refs/tags/{version}", "tag/version mismatch")
        after = event.get("after", "")
        require(SHA.fullmatch(after) and after != "0" * 40, "invalid push SHA")
        return Plan("tag", commit, version, after)
    return Plan("verify", commit, version,
                normal_main=(event_name == "push" and ref == "refs/heads/main"))


class GitHub:
    """Minimal REST client; never retries a write with an uncertain outcome."""
    def __init__(self, repo, token):
        require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo), "invalid repository")
        require(bool(token), "missing GitHub token")
        self.repo = repo
        self.token = token

    def request(self, method, path, *, payload=None, missing_ok=False, archive=None):
        base = "https://api.github.com/repos/" + self.repo
        headers = {"Authorization": "Bearer " + self.token,
                   "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "sdvx-helper-release"}
        data = None
        if archive is not None:
            base = "https://uploads.github.com/repos/" + self.repo
            headers.update({"Content-Type": "application/zip",
                            "Content-Length": str(archive.stat().st_size)})
        elif payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        try:
            if archive is not None:
                with archive.open("rb") as data:
                    with urlopen(Request(base + path, data=data, headers=headers,
                                         method=method), timeout=180) as reply:
                        return json.load(reply)
            with urlopen(Request(base + path, data=data, headers=headers,
                                 method=method), timeout=60) as reply:
                return json.load(reply)
        except HTTPError as exc:
            if missing_ok and exc.code == 404:
                return None
            raise ReleaseError(f"GitHub {method} {path}: HTTP {exc.code}") from None

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def tag(self, tag):
        ref = self.get("/git/ref/tags/" + quote(tag, safe=""), missing_ok=True)
        if ref is None:
            return None
        obj = ref["object"]
        original = obj["sha"]
        seen = set()
        while obj["type"] == "tag":
            require(obj["sha"] not in seen and len(seen) < 16, "invalid annotated tag chain")
            seen.add(obj["sha"])
            obj = self.get("/git/tags/" + obj["sha"])["object"]
        require(obj["type"] == "commit" and SHA.fullmatch(obj["sha"]),
                "tag does not resolve to a commit")
        return original, obj["sha"]

    def releases(self):
        # Includes drafts when authenticated with write access. Pagination
        # matters for this repository's long release history.
        page = 1
        while True:
            rows = self.get(f"/releases?per_page=100&page={page}")
            require(isinstance(rows, list), "unexpected release list")
            yield from rows
            if len(rows) < 100:
                break
            page += 1


def check_remote(plan, api, *, expected_tag=None, own_draft=None):
    """Read-only preflight and final gate, shared by build and publish."""
    require(plan.publishing, "verification cannot publish")
    main = api.get("/git/ref/heads/main")["object"]["sha"]
    require(SHA.fullmatch(main), "invalid main SHA")
    comparison = api.get(f"/compare/{plan.commit}...{main}")
    require(comparison["status"] in {"ahead", "identical"},
            "release commit is not an ancestor of main")
    ref = api.tag(plan.version)
    if plan.mode == "manual" and expected_tag is None:
        require(ref is None, "manual release requires a new tag")
    else:
        require(ref is not None and ref[1] == plan.commit, "remote tag/commit mismatch")
        if expected_tag is not None:
            require(ref[0] == expected_tag, "remote tag object changed")
        if plan.mode == "tag":
            require(plan.event_after in ref, "push SHA differs from remote tag")
    for release in api.releases():
        if release.get("id") == own_draft and own_draft is not None:
            require(release["draft"] and release["tag_name"] == plan.version,
                    "our release is no longer the expected draft")
            continue
        tag = release["tag_name"]
        require(tag != plan.version, "a release with this tag already exists (including drafts)")
        if release["draft"] or release["prerelease"]:
            continue
        # All existing formal tags use v.X.Y.Z; accept historical numeric
        # aliases too. v.1.0.7b is a legacy beta, not a formal release.
        match = re.fullmatch(r"(?:v\.?)?([0-9]+)\.([0-9]+)\.([0-9]+)", tag)
        if not match:
            require(re.fullmatch(r"(?:v\.?)?[0-9]+\.[0-9]+\.[0-9]+(?:a|b|rc|pre)[0-9]*", tag, re.I),
                    "unrecognized historical stable release tag; review manually")
            continue
        require(number(plan.version) > tuple(map(int, match.groups())),
                "release version is not newer than every published formal version")
    return ref[0] if ref else ""


def package_digest(path, version):
    require(path.name == ARCHIVE and path.is_file(), "expected the inner sdvx_helper.zip")
    with ZipFile(path) as archive:
        names = archive.namelist()
        require(all(n.startswith(ROOT + "/") for n in names), "unexpected ZIP root / double archive")
        require(not any(n.replace("\\", "/").rsplit("/", 1)[-1].casefold() == ARCHIVE
                        for n in names), "nested distribution ZIP")
        for name in ("sdvx_helper.exe", "version.txt", "play-score-calibration.json"):
            require(names.count(f"{ROOT}/{name}") == 1, f"missing or repeated {name}")
        require(any(n.startswith(f"{ROOT}/lib/") and not n.endswith("/") for n in names),
                "missing lib contents")
        require(version_text(archive.read(f"{ROOT}/version.txt")) == version,
                "ZIP version differs from source version")
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def check_updater(path, version, digest, body=""):
    """Feed the actual normal package through the unchanged updater's gates."""
    from unittest.mock import patch
    from src.update import GitHubUpdater

    asset_url = f"https://github.com/dj-kata/sdvx_helper/releases/download/{version}/{ARCHIVE}"
    release = {"tag_name": version, "draft": False, "prerelease": False, "body": body,
               "assets": [{"name": ARCHIVE, "state": "uploaded", "digest": "sha256:" + digest,
                           "browser_download_url": asset_url, "size": path.stat().st_size}]}
    with tempfile.TemporaryDirectory(prefix="sdvx-updater-verify-") as tmp:
        updater = GitHubUpdater("dj-kata", "sdvx_helper", ROOT, "0.0.0")
        updater.temp_dir = Path(tmp)
        with patch("src.update.requests.get") as request:
            request.return_value.json.return_value = release
            require(updater.check_for_updates() == (True, version, asset_url),
                    "current updater did not select the package")
            require(updater._verified_asset.digest == "sha256:" + digest,
                    "current updater did not recognize the asset digest")
            require(updater.last_release_notes == body,
                    "current updater did not preserve Release body")
        shutil.unpack_archive(path, tmp)
        updater.validate_staged_version(version)
    print("Current updater: asset selection and extracted version matched (mock Release).")


def verify_package(path, version, *, smoke=False, portal_required=False, body=""):
    from misc import verify_bundled_distribution as verifier

    digest = package_digest(path, version)
    verifier.inspect(path, portal_required=portal_required)
    if smoke:
        verifier.check_update_copy(path)
        verifier.smoke(path)
        verifier.smoke(path, unrelated=True)
        if not portal_required:
            verifier.smoke(path, unrelated=True, cleanup_case="different")
            verifier.smoke(path, unrelated=True, cleanup_case="invalid")
    check_updater(path, version, digest, body)
    if smoke and not portal_required:
        verify_formal_copy(path, version, body)
    require(package_digest(path, version) == digest, "package changed during verification")
    return digest


def verify_formal_copy(path, version, body):
    """Exercise actual Windows package contents with synthetic input only.

    The normal verified archive is read-only. Neither this temporary archive
    nor the generated resource is handed to upload-artifact or the API.
    """
    with tempfile.TemporaryDirectory(prefix="sdvx-formal-copy-") as directory:
        root = Path(directory)
        with ZipFile(path) as archive:
            archive.extractall(root)
        verify_disposable_package(root, version, body, "synthetic-formal-copy-test-client-value")
    print("Synthetic formal Windows package verified in temporary copy; not uploaded.")


def verify_disposable_package(root, version, body, value):
    from misc.stage_portal_distribution import stage_value
    from src.portal_distribution import CLIENT_FILE, MAX_SIZE, decode_client

    app, formal = root / ROOT, root / ARCHIVE
    stage_value(app, value)
    env = dict(os.environ, SDVX_TEST_APP=str(app), SDVX_TEST_ZIP=str(formal))
    env.pop("SDVX_PORTAL_DISTRIBUTABLE_VALUE", None)
    subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'; Compress-Archive -LiteralPath "
                    "$env:SDVX_TEST_APP -DestinationPath $env:SDVX_TEST_ZIP"],
                   check=True, env=env, timeout=180,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    original_digest = package_digest(formal, version)
    with ZipFile(formal) as archive:
        resource_path = f"{ROOT}/{CLIENT_FILE}"
        entries = [entry for entry in archive.infolist() if entry.filename == resource_path]
        require(len(entries) == 1 and entries[0].file_size <= MAX_SIZE,
                "Invalid Portal resource in temporary ZIP")
        resource = archive.read(entries[0])
        require(decode_client(resource) == value, "Portal resource mismatch in temporary ZIP")
    require(verify_package(formal, version, portal_required=True, body=body, smoke=True) == original_digest,
            "Temporary ZIP changed after matching Portal resource")


def dry_run(plan, notes, value):
    require(plan.mode == "dry-run" and not plan.publishing, "expected a non-publishing dry run")
    require(value, "Portal dry run: missing SDVX_PORTAL_DISTRIBUTABLE_VALUE")
    from src.portal_distribution import encode_client
    try:
        encode_client(value)
    except (ValueError, UnicodeError):
        raise ReleaseError("Portal dry run: invalid distributable value") from None
    root = Path(os.environ["RUNNER_TEMP"])
    stage = "staging"
    # Keep the original freeze and every upload path entirely free of real data.
    try:
        with tempfile.TemporaryDirectory(dir=root, prefix="sdvx-dry-") as tmp:
            copy = Path(tmp)
            shutil.copytree(root / "regular-package" / ROOT, copy / ROOT)
            # Suppress routine archive diagnostics (including the temporary ZIP hash).
            with (open(os.devnull, "w", encoding="utf-8") as sink,
                  redirect_stdout(sink), redirect_stderr(sink)):
                # The verification helpers use TemporaryDirectory themselves.
                # Keep their copies (including exe logs) inside this private tree.
                previous_temp = tempfile.tempdir
                previous_logging = logging.root.manager.disable
                tempfile.tempdir = str(copy)
                logging.disable(logging.CRITICAL)
                try:
                    stage = "ZIP checks or frozen exe smoke"
                    verify_disposable_package(copy, plan.version, notes.body, value)
                finally:
                    tempfile.tempdir = previous_temp
                    logging.disable(previous_logging)
                stage = "cleanup"
    except Exception:
        raise ReleaseError(f"Portal dry run failed during {stage}") from None
    check_notes(plan, committed_notes(plan), notes.digest)
    print("Portal dry run PASS: ZIP value matched, package checks passed, frozen client loaded. "
          "No Portal request, artifact upload, tag or release.")


def checked_release(release, draft_id, plan, notes, *, draft):
    phase = "Draft Release" if draft else "Published Release"
    require(isinstance(release, dict), f"{phase}: invalid response")
    require(type(release.get("id")) is int and release["id"] == draft_id,
            f"{phase}: release ID mismatch")
    require(release.get("draft") is draft, f"{phase}: draft state mismatch")
    require(release.get("prerelease") is False, f"{phase}: prerelease state mismatch")
    require(release.get("tag_name") == plan.version, f"{phase}: tag name mismatch")
    require(release.get("name") == plan.version, f"{phase}: release name mismatch")
    require(release.get("body") == notes.body,
            f"{plan.version}: {notes_path(plan)}: Release body differs from committed Markdown")


def response_id(response, kind):
    require(isinstance(response, dict) and type(response.get("id")) is int
            and response["id"] > 0, f"{kind}: invalid or missing ID")
    return response["id"]


def checked_asset(api, release, draft_id, asset_id, plan, path, digest, notes, *, draft):
    checked_release(release, draft_id, plan, notes, draft=draft)
    phase = "Draft asset" if draft else "Published asset"
    assets = release.get("assets")
    require(isinstance(assets, list) and len(assets) == 1,
            f"{phase}: asset count mismatch (expected exactly one)")
    asset = assets[0]
    require(isinstance(asset, dict), f"{phase}: invalid asset response")
    require(type(asset.get("id")) is int and asset["id"] == asset_id,
            f"{phase}: asset ID mismatch")
    require(asset.get("name") == ARCHIVE, f"{phase}: asset filename mismatch")
    require(asset.get("state") == "uploaded", f"{phase}: asset upload state mismatch")
    require(type(asset.get("size")) is int and asset["size"] == path.stat().st_size,
            f"{phase}: asset size mismatch")
    require(asset.get("digest") == "sha256:" + digest, f"{phase}: asset SHA-256 mismatch")
    # Drafts may use a GitHub-generated untagged-* URL. It is not used for
    # downloading or identity; the release/asset IDs and digest bind the ZIP.
    # Only the published URL is stable and must match the updater's contract.
    if not draft:
        require(asset.get("browser_download_url") ==
                f"https://github.com/{api.repo}/releases/download/{plan.version}/{ARCHIVE}",
                f"{phase}: asset browser_download_url mismatch")
    require(package_digest(path, plan.version) == digest, "local ZIP SHA-256 changed")


def publish(plan, api, path, digest, tag_object, notes, expected_notes_digest):
    require(plan.publishing and DIGEST.fullmatch(digest), "invalid publication plan/digest")
    require((plan.mode == "manual" and not tag_object) or
            (plan.mode == "tag" and SHA.fullmatch(tag_object)), "invalid planned tag object")
    check_notes(plan, notes, expected_notes_digest)
    require(package_digest(path, plan.version) == digest, "verified artifact SHA-256 mismatch")
    from misc import verify_bundled_distribution as verifier
    verifier.inspect(path, portal_required=True)
    require(check_remote(plan, api, expected_tag=tag_object or None) == tag_object,
            "tag changed since verification")
    if plan.mode == "manual":
        api.request("POST", "/git/refs",
                    payload={"ref": f"refs/tags/{plan.version}", "sha": plan.commit})
        tag_object = plan.commit
        print("Created new tag at", plan.commit, flush=True)
    check_remote(plan, api, expected_tag=tag_object)
    draft = api.request("POST", "/releases", payload={
        "tag_name": plan.version, "target_commitish": plan.commit,
        "name": plan.version, "draft": True, "prerelease": False,
        "body": notes.body, "generate_release_notes": False, "make_latest": "false",
    })
    draft_id = response_id(draft, "Draft Release")
    checked_release(draft, draft_id, plan, notes, draft=True)
    print("Created draft release ID", draft_id, flush=True)
    initial = api.get(f"/releases/{draft_id}")
    checked_release(initial, draft_id, plan, notes, draft=True)
    require(initial.get("assets") == [], "Draft Release: asset count mismatch (expected zero before upload)")
    uploaded = api.request("POST", f"/releases/{draft_id}/assets?name={ARCHIVE}", archive=path)
    asset_id = response_id(uploaded, "Uploaded asset")
    # Global workflow concurrency serializes both paths and all versions.
    # Re-read remote state and the actual uploaded asset immediately before
    # switching the draft to public. Never overwrite or delete on failure.
    check_remote(plan, api, expected_tag=tag_object, own_draft=draft_id)
    checked_asset(api, api.get(f"/releases/{draft_id}"), draft_id, asset_id,
                  plan, path, digest, notes, draft=True)
    published = api.request("PATCH", f"/releases/{draft_id}",
                            payload={"draft": False, "make_latest": "true"})
    checked_release(published, draft_id, plan, notes, draft=False)
    # Re-fetch the now-public release and Latest. Confirm the exact same asset,
    # digest and canonical URL in both; PATCH response alone is insufficient.
    checked_asset(api, api.get(f"/releases/{draft_id}"), draft_id, asset_id,
                  plan, path, digest, notes, draft=False)
    checked_asset(api, api.get("/releases/latest"), draft_id, asset_id,
                  plan, path, digest, notes, draft=False)
    print("Published", plan.version, "SHA-256", digest, flush=True)


def environment_plan():
    require(not ({"PUBLISH_REQUESTED", "DRY_RUN_REQUESTED"} & os.environ.keys()),
            "legacy boolean environment inputs are not supported")
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    event_sha = os.environ["GITHUB_SHA"]
    require(SHA.fullmatch(event_sha), "invalid GitHub SHA")
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    require(isinstance(event, dict), "invalid workflow event")
    # Annotated tag events may describe the tag object rather than its
    # commit. The remote peel is also required by check_remote.
    require(sha == event_sha or (os.environ["GITHUB_EVENT_NAME"] == "push"
            and os.environ["GITHUB_REF"].startswith("refs/tags/")
            and event_sha == event.get("after")), "checkout differs from triggering commit")
    version = version_text(subprocess.check_output(["git", "show", sha + ":version.txt"]))
    require(version_text(Path("version.txt").read_bytes()) == version,
            "working version.txt differs from the triggering commit")
    return plan_for(os.environ["GITHUB_EVENT_NAME"], os.environ["GITHUB_REF"], event,
                    sha, version)


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as file:
        for key, value in values.items():
            file.write(f"{key}={value}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "verify", "publish", "dry-run"))
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    require(__debug__, "Python optimization disables existing verification")
    # Remove the value before launching Git, PowerShell, robocopy or the frozen app.
    value = os.environ.pop("SDVX_PORTAL_DISTRIBUTABLE_VALUE", "")
    require(not value or args.command == "dry-run", "Unexpected Portal value outside dry run")
    plan = environment_plan()
    notes = committed_notes(plan)
    if args.command == "plan":
        ref = check_remote(plan, GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"])) if plan.publishing else ""
        output(mode=plan.mode, commit=plan.commit, version=plan.version, tag_object=ref,
               notes_digest=notes.digest,
               portal_required=str(plan.portal_required).lower(),
               portal_value_required=str(plan.portal_value_required).lower())
    elif args.command == "dry-run":
        check_notes(plan, notes, os.environ.get("EXPECTED_NOTES_DIGEST", ""))
        dry_run(plan, notes, value)
    elif args.command == "verify":
        require(plan.mode != "dry-run", "use the dedicated dry-run command")
        check_notes(plan, notes, os.environ.get("EXPECTED_NOTES_DIGEST", ""))
        digest = verify_package(args.archive, plan.version, smoke=args.smoke,
                                portal_required=plan.portal_required, body=notes.body)
        # Check again after the build/verification stage; pass only the hash.
        check_notes(plan, committed_notes(plan), notes.digest)
        output(digest=digest, notes_digest=notes.digest)
        print("Verified committed release notes SHA-256:", notes.digest)
        print("Verified inner ZIP SHA-256:", digest)
    else:
        require(plan.publishing and plan.commit == os.environ["EXPECTED_COMMIT"]
                and plan.version == os.environ["EXPECTED_VERSION"]
                and plan.mode == os.environ["EXPECTED_MODE"], "publication plan changed")
        publish(plan, GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"]),
                args.archive, os.environ["EXPECTED_DIGEST"], os.environ["EXPECTED_TAG_OBJECT"],
                notes, os.environ.get("EXPECTED_NOTES_DIGEST", ""))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(f"Release gate failed: {exc}\n"
                         "No automatic rollback. Inspect remote tag/draft/assets before retrying.") from None
