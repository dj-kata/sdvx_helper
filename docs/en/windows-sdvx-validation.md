# Windows integration validation

The validation build is not a release. If the test app offers an update,
decline it so that you continue testing the intended revision.

## Build and record on Windows

Close your regular copy of SDVX Helper. In a separate Windows PowerShell
worktree, run:

```powershell
git fetch origin test/sdvx-integration
git worktree add --track -b test/sdvx-integration ..\sdvx_helper-integration origin/test/sdvx-integration
Set-Location ..\sdvx_helper-integration
.\misc\Invoke-SdvxValidation.ps1
```

On later runs, update that worktree with `git pull --ff-only`. The script uses
Windows uv from PATH, the `-Uv` option, or the `WUV` entry in the checkout's
local `.env`. It builds the committed revision in a fresh directory and
does not copy your regular app's settings or database. Use `-BuildOnly` to
build without starting the app.

The defaults are Spout sender `Spout_OBS_Filter` and local API port 18770.
Override them with `-SpoutSender` and `-Port` if necessary. Once the recorder
prints `Connected`, play one standard-score chart and one EX-score chart
through confirmation, then stop the recorder with Ctrl+C and close the test
app. The report checks chart handoff and play-identity continuity separately,
including when chart metadata is null. Check score values and database saving separately.

For a single EXH chart with the standard-score display, run:

```powershell
.\misc\Invoke-SdvxValidation.ps1 -DiagnoseNormalExh
```

Wait for `Connected` before selecting the chart and leave the result on
screen until confirmation. This mode records diagnostic crops, OCR decisions
and API events in a local ZIP. Nothing is sent automatically. Logs and crops
can contain private data; do not upload them, your configuration or your
database to GitHub.

## Diagnose any capture source

```powershell
.\misc\Invoke-SdvxValidation.ps1 -DiagnoseCapture -CaptureMethod obs_websocket -DiagnosticDifficulty MXM
.\misc\Invoke-SdvxValidation.ps1 -DiagnoseCapture -CaptureMethod direct_window -DiagnosticDifficulty EXH
.\misc\Invoke-SdvxValidation.ps1 -DiagnoseCapture -CaptureMethod spout
```

Configure the source and rotation in the validation app before selecting a chart.
Either score display is supported; by default one play is recorded. If no result
confirms, leave it visible briefly and then use Ctrl+C. The local
`capture-diagnostics.zip` contains the revision, API events, separate handoff
and identity checks, bounded chart/result anchor crops, normalization metadata,
bounded terminal transition anchor/lane crops for 15 seconds after the
original departure (the API correlation deadline remains ten seconds), and bounded live
score diagnostics. No credentials, app configuration, database
or full screenshots are included. Nothing is uploaded automatically.

## Use a CI artifact

Use the [Windows validation runs](https://github.com/dj-kata/sdvx_helper/actions/workflows/windows-validation.yml)
to select a successful build, then extract the artifact into a fresh
directory. Check that `validation-revision.txt` matches the tested commit.
The artifact contains the pinned `validation-profile.json`; set
`SDVX_PLAY_SCORE_CALIBRATION` to its absolute path before launching the
executable, then enable the developer API only in the test app's settings.
CI verifies the build and bundle; real OBS and Spout behavior still needs a
Windows test.

See [Build and credentials](package-credentials.md) for what must not be
included in the test bundle.
