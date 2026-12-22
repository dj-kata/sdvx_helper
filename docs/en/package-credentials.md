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

- If you need Portal integration and are authorized to use it, provide the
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
deleted. Do not upload credentials, private settings, databases, captures or
received logs to GitHub. If an older package is confirmed to contain credentials,
revoke and rotate them and review the distribution history.

## Windows validation artifacts

Pushes to `test/sdvx-integration` run the regression suite and a clean Windows
x64 build with Python 3.12. Only the validation ZIP is uploaded as an Actions
artifact; no Actions secrets are passed. Artifacts expire after seven days
and are not published as releases. To launch a downloaded executable with
calibration enabled, set `SDVX_PLAY_SCORE_CALIBRATION` to the absolute path of
the bundled calibration JSON. CI does not replace real Windows testing with
OBS and Spout.
