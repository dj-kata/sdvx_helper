# Keep build artifacts separate from credentials

An older `setup.py` read the Portal signing key from the environment or a local
`.env` file, wrote it to `build/portal_secret.txt`, and bundled that file in the
cx_Freeze output. It also generated a webhook settings file at build time.
Even if the source contains no credentials, build output produced this way
should not be published without inspection. Reviewing the source alone does
not establish that any credentials were actually disclosed.

The current build neither reads `.env` nor generates credential or webhook
settings files. Optional local credential modules are explicitly excluded.
If the output directory already contains known credential or user data files,
the build stops without deleting them. Use a fresh output directory to
protect existing settings and databases.

Formal releases and ordinary CI builds on main add `portal-client.dat` next to the executable after freezing.
A format marker, CRC32 and Base64 keep the literal application value out of
plain sight. The value is recoverable. Treat a normal main Artifact as a distribution. PRs and ordinary builds outside main omit the resource, and disposable synthetic verification packages are not uploaded. CRC32 detects accidental damage only.
Users configure their personal tokens at runtime. A corrupt resource disables
signed requests. Frozen builds recheck the resource before signing each upload
or deletion. Once detected in a process, a missing or damaged resource cannot
fall back to legacy credentials. Restoring a valid resource permits requests
again. Compatibility with older and validation builds initially lacking the
resource remains. At startup the bundled Windows executable automatically removes a
matching `portal_secret.txt` next to the executable, including manually placed
copies. Missing or invalid bundled data leaves the old file untouched.
See the [release procedure](release-maintainer.md).

Portal uploads and deletions use request-specific CSV bytes. Local upload history
is written to a temporary file before replacement. A successful remote request
with a failed local history save is reported separately; check the Portal before
retrying. Concurrent updates by separate app processes to the same history file
are not supported. Deleting a Rev.-1 (missing revision) entry removes only the
local history, without contacting the Portal. Deletion is cancelled if the
selected entry cannot be uniquely identified.

- For builds without the resource, authorized users can provide the
  credentials **at runtime** through environment variables, a local `.env`
  file in the working directory, or `portal_secret.txt` next to the executable.
  A validation build without credentials cannot test authenticated Portal calls.
- Optional webhooks for unrecognized jackets are also configured locally at
  runtime. `make build-sync` does not generate or copy the settings file.
  Leave webhook credentials unset for ordinary validation.

`make` and `make build-sync` use a fresh temporary directory for each build.
They do not reuse an existing app directory or cached build output. The
distribution ZIP is replaced only after packaging and any requested sync have
succeeded. The normal runtime directory, settings, database and logs are not
deleted. The `dist` target also copies the clean packaged content to
`to_bin/` rather than the obsolete, untracked `html/` directory. `build-sync`
re-synchronizes the reserved standard profile if its bytes differ, even if
metadata matches. Do not upload credentials, private settings, databases, captures or
received logs to GitHub. If an older package is confirmed to contain credentials,
revoke and rotate them and review the distribution history.

## Windows validation artifacts

Pushes to `test/sdvx-integration` run the regression suite and a clean Windows
x64 build with Python 3.12. Only the validation ZIP is uploaded as an Actions
artifact; no Actions secrets are passed. Artifacts expire after seven days
and are not published as releases. The old test-specific `validation-profile.json`
is only for explicit evaluation. Regular distributions ship the evaluated public
standard profile, `play-score-calibration.json`, next to the executable. Enable
the API and subscribe to `play`; no environment variable is needed.
Packaging checks the exact SHA-256 at input and output. A missing or changed
profile fails the build before replacing the previous ZIP. Save custom profiles
at a separate path, using `SDVX_PLAY_SCORE_CALIBRATION` only if needed.
CI does not replace real Windows testing with OBS and Spout.
