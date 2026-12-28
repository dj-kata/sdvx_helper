# Maintainers: Windows stable releases

The **Bundled calibration** Actions workflow publishes the same normal Windows
package used by the existing GitHub Releases updater. Introducing this workflow
does not bump a version, create a tag, or publish a release.

## Interim Portal support

For ordinary main pushes, manual normal builds on main, tag pushes, manual releases and manual dry runs, the post-freeze staging step alone receives
the Actions secret `SDVX_PORTAL_DISTRIBUTABLE_VALUE`. Supply the Portal-compatible
client value on one line without leading or trailing spaces. **It is recoverable
from every distribution.** Never supply user tokens or keys requiring confidentiality.
Configure it in repository **Settings → Secrets and variables → Actions → New repository secret**
before the first build requiring the configured value. Actions secrets keep the input out of source
control and ordinary logs. This change
does not revoke previously distributed values.

- Missing or invalid input or failed staging stops the build before Artifact upload or publication, without falling back to synthetic or resource-free output. Checks cover format, corruption and
  accidental UTF-8 and UTF-16 plaintext copies. They cannot verify Portal acceptance.
- Both the formal Artifact and Release contain the same `sdvx_helper/portal-client.dat`.
  Ordinary main pushes and manual normal builds on main also include it in their Artifact. PRs (including forks), manual normal builds outside main and normal local builds omit it.
  The ordinary verification smoke test uses synthetic data in a disposable extracted copy;
  CI for resource-free builds also repackages a temporary formal copy and checks it without uploading it.
- On startup, the bundled Windows executable automatically removes `portal_secret.txt` beside
  the executable if its contents match the valid bundled value, allowing one trailing
  LF or CRLF. This includes manually placed copies with the same content. Different
  values, links and files in other working directories are left alone. Startup continues
  if deletion fails. This does not change old archives or revoke distributed values.

## Prepare a release

1. Update `version.txt` and the corresponding `release-notes/v.X.Y.Z.md`
   in a version-bump PR. Use a single formal `v.X.Y.Z`
   line (for example, `v.2.3.0`, illustrative only). No extra lines, spaces,
   or prerelease suffixes. The version must be newer than every published stable version.
   The matching Markdown must be a regular file in UTF-8 without BOM, use LF endings,
   and be no larger than 64 KiB in bytes. Blank files, links and control characters
   other than LF/tab are rejected. For example:

   ```markdown
   # Updates
   - Explain a new feature.
   - Explain a bug fix.
   ```

   Name it exactly for the version (for example, `release-notes/v.2.3.0.md`).
   There is no fallback or automatic note generation, and no workflow source change is needed.
2. Check the PR's Bundled calibration run (locked regressions, normal build,
   ZIP checks and startup). Download its Artifact and test in an isolated directory.
   Missing, invalid or dirty Markdown also fails PR, ordinary push and verify-only runs.
3. Merge the reviewed preparation PR into main. Choose **one** of the two methods
   below; existing tags and releases (including drafts) are not reused.

## Check the Portal resource without publishing

Open [Bundled calibration](https://github.com/dj-kata/sdvx_helper/actions/workflows/bundled-calibration.yml)
and choose **Run workflow** on a reviewed **main** commit. The single mode dropdown defaults to **通常ビルド** (normal build).

| Mode (`mode`) | Result |
| --- | --- |
| 通常ビルド (normal build, default) | On main, upload the resource in the Artifact. Outside main, verify synthetic data temporarily and upload an Artifact without the resource |
| Dry Run | Verify the configured value in a temporary copy. No Artifact, tag or release |
| 正式リリース (formal release) | Automatically use the configured Secret, create the tag and publish the verified ZIP |

Dry Run and formal release are allowed only on main. Normal build inclusion likewise requires exactly lowercase main: the Python plan performs a case-sensitive check because Actions string comparisons ignore case. An unknown or empty value
or legacy inputs are rejected; an omitted mode defaults to normal build.
For a private check choose **Dry Run**. There is no downloadable ZIP. Look for
`Portal dry run PASS` in **Stage the distributable Portal client value for trusted builds or dry run**.
The publish job is skipped. This checks the configured value against the ZIP resource,
scans for plaintext, starts the extracted executable, checks resource loading and
subscribes to the local API. Normal failures also remove the temporary copy.
Forced cancellation or runner failure relies on GitHub-hosted runner disposal.
A missing or invalid value fails the run without a synthetic fallback.
Dry-run dependencies are prepared before the secret is supplied, and the value
is not inherited by verification subprocesses.

This does not test Portal acceptance or publishing permissions. A real release
builds again. Repeat the dry run if the commit or configured value changes.

Run names show the mode and branch, tag or PR number. The build summary reports
the ref, commit, Portal inclusion and verification, ZIP validation, upload and whether release was requested. Check the separate publish job
summary for the actual publication result. If it fails or is cancelled, inspect
the tag and draft/release state before retrying.

### Test an ordinary main build on Windows

After merging, use the main push run or select **通常ビルド** on main.
No version bump or release-note update is required for ordinary builds
(existing committed version/note format checks still apply).
No tag or Release is created.

1. Check the run summary: `Portal client: Included`, `ZIP verification: PASS`,
   `Artifact: Uploaded` and `Release: Not requested`; confirm the main commit SHA.
2. Download the Artifact and extract its inner `sdvx_helper.zip` into a fresh
   isolated folder. Confirm `sdvx_helper/portal-client.dat` next to the executable;
   do not display or share the file contents.
3. Start the isolated executable and confirm Portal integration is available.
   Do not overwrite existing personal settings or databases. Actual Portal network
   acceptance is a separate user test.
4. Check that no new tag or Release was created.

PR Windows CI uses only synthetic values; verification of the configured value
remains a separate post-merge check. Since a normal main Artifact contains a
recoverable distributable value, use **Dry Run** for a check without distributing it.

## Method A: push a tag in PowerShell

Ensure there are no unintended local changes and update main first.

```powershell
git switch main
git pull --ff-only origin main
if ($LASTEXITCODE -ne 0) { throw 'main update failed' }
$sha = (git rev-parse HEAD).Trim()
$raw = Get-Content -LiteralPath version.txt -Raw
if ($raw -cnotmatch '^v\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:\r?\n)?\z') {
    throw 'Invalid formal version'
}
$tag = $raw -replace '\r?\n\z', ''
git log -1 --oneline
$tag
# Run only after reviewing the commit and version
git tag -a $tag $sha -m "Release $tag"
if ($LASTEXITCODE -ne 0) { throw 'Tag creation failed' }
git push origin "refs/tags/$tag"
```

Lightweight and annotated tags are supported. Deleted/force-updated tags,
non-main commits, version mismatches, test tags and prerelease tags cannot publish.

## Method B: run Actions manually

Open [Bundled calibration](https://github.com/dj-kata/sdvx_helper/actions/workflows/bundled-calibration.yml),
choose **Run workflow**, select **main**, and choose **正式リリース** (formal release).
The configured distributable Secret is used automatically.
The version is read from the commit at startup; no version entry is needed.
The corresponding committed `release-notes/v.X.Y.Z.md` supplies the Release body.
After verification the run creates a new tag at that commit and publishes in the
same run. The default normal build only builds, verifies and uploads an Artifact; on main it includes the Portal resource.
**Choose 通常ビルド for the first run after merging this workflow.**

## Package and recovery

The downloaded outer `sdvx-helper-regular-<SHA>.zip` is the Actions Artifact
container. Its inner `sdvx_helper.zip` extracts to exactly one `sdvx_helper/`
directory with the exe, version.txt, play-score-calibration.json, lib/ and other
normal package files. Only the inner ZIP is attached to the Release (GitHub's
automatic source archives are separate). The verification log records its SHA-256.
The publish job downloads that exact ZIP, rechecks the hash, version, tag and main
ancestry without rebuilding or repacking it, then verifies the uploaded asset's
size and GitHub digest before making the draft the public Latest stable release.
Both verification and publish jobs read the Markdown blob from the same commit
and compare its SHA-256. The exact Markdown becomes the Release body with
automatic generation disabled. The body is checked immediately after draft
creation, before publishing, and after publishing.
After publication, check the Release title, tag, body against the matching Markdown,
and the single `sdvx_helper.zip` asset against the recorded ZIP hash.

Both routes and all versions share one publication concurrency group. Avoid
queuing multiple releases at once (Actions can cancel pending jobs), or manually
changing tags/releases while publication is running. Pull requests, ordinary
pushes, normal builds and dry runs do not receive write permission.

- Invalid Markdown: read the version, expected file and reason in the error.
  Correct the matching file in a PR and pass CI. Manual publishing fails before
  creating a tag. If a tag already exists, do not force-move it; decide recovery
  explicitly or prepare a new version. A changed draft body also stops publication.
- Build/test failure: the publish job does not run. A tag pushed manually remains.
  If there is no draft, the original tag-push run may be rerun at the same tag/commit.
- Manual run failure after tag creation: another manual run refuses the existing
  tag. Inspect the run error and exact tag target. Do not move the tag automatically;
  decide recovery explicitly or prepare a new version.
- Leftover draft: it is not public. Inspect the failed asset, tag and hash.
  Reruns refuse to overwrite an existing draft. A maintainer must explicitly
  resolve the state or prepare a new version. Never force-update/delete tags or
  replace published assets as part of this workflow.
- Lost response to publication: inspect the Release page first; do not double-run
  or change an already published version.

Publication needs the repository's standard `GITHUB_TOKEN` to be permitted
`contents: write`, and tag protection must allow creating the new tag. No new PAT
or personal Portal token is required. If permissions or rules deny the
operation, the existing public release is preserved.
