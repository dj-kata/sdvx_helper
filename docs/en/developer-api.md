# Local Developer API v1

Other processes on the same PC can subscribe to the screen state, selected chart, play state, and saved results from SDVX Helper. A match client can consume this data, but the display mode is not a scoring rule. Comparing charts, synchronizing players, calculating match outcomes, and forwarding data to a remote server are the external app's responsibilities. The values are observations of the game screen, not official game data.

**Live scores:** The regular distribution includes the evaluated standard calibration (R26). Once capture is configured, enable the Developer API, subscribe to the WebSocket `play` topic, and start playing. No JSON download, configuration, environment variable, or special launcher is required. Unreadable values are `null` with validity flags `false`. The standard-score field is hidden on the EX display, so `score=null` and `score_valid=false`; an EX score of zero is valid.

The bundled file is `play-score-calibration.json` next to the executable (source: `misc/calibration/s2b-r26.json`, SHA-256: `9936ec5f19980678a23a88e955e67536316a9f53080b6c992faf60e0116b2eb0`). This fixed profile was used for four independent replay recordings and Windows real-device validation. It is not a guarantee for every resolution or capture route.

Advanced users can set `SDVX_PLAY_SCORE_CALIBRATION` to the absolute path of a different evaluated JSON before launch. Unset or whitespace-only selects the bundled profile. An invalid explicit override disables only live scores without falling back to the bundled profile. A missing or corrupted bundled profile also disables live scores; result storage, confirmation events, and the other API data continue. Check `log/sdvx_helper.log` for the initialization message containing `[bundled]` or `[external]` and its success or warning. The standard filename is reserved for distribution updates; save personal calibration separately.

The older fixed [R9 profile](https://raw.githubusercontent.com/dj-kata/sdvx_helper/83e3bff86191ff52c661f40aa9467c3b15fcc5b5/misc/calibration/s2b-r9.json) (SHA-256: `80d562f9f95e2780debacfdbd43ca5dde967402d0d0b281f834be9d68ced6350`) remains available for comparison as an external override. For image comparison during development, run `python misc/verify_play_scores.py --images ./samples --expected ./samples/expected.csv --calibration ./samples/calibration.json`.

## Setup and connection

In settings, enable Developer API, choose a port (1–65535), and save. The API is off by default; its default port is 8770. Disabling the API or changing its port disconnects existing clients. If the port is in use, only the API fails to start; it does not switch to another port or the LAN.

~~~text
ws://127.0.0.1:8770/api/v1?topics=screen,select,play,result
~~~

- The listener is IPv4 loopback only and read-only. There is no authentication: other local processes can connect. Do not expose it externally through port forwarding.
- Clients must omit the Origin header. Browsers, the literal `null` Origin and website Origins are rejected.
- Only `/api/v1` is accepted. Omit `topics` to subscribe to all four. Empty, duplicate or unknown topics, repeated `topics` parameters and unknown query parameters are rejected before application data is sent.
- A snapshot for the subscribed topics is sent on connect. To request it again, send one JSON text message `{"type":"request_snapshot"}` of at most 256 characters, at least 0.5 seconds between requests. Binary messages, extra fields and write commands are not accepted. Invalid requests affect only the connection that sent them.
- This API is separate from the OBS connection (default 4444), OBS template WebSocket (8767, six topics), mobile HTTP (8787) and the INFINITAS counter's API (8769). If two apps use the same legacy template or mobile port, configure those services as before.

### Try the Python client

Start SDVX Helper with the API enabled, then run from the repository root in a separate terminal. Stop with Ctrl+C.

~~~powershell
uv run --isolated --locked --python 3.12 python misc/developer_api_client.py --port 8770 --topics play result
~~~

Omit `--topics` to receive all four. Pass `--request-snapshot` to request one extra snapshot on connection. You can see the initial state even when the game is not running.

## Common fields

Each message is one UTF-8 JSON text frame.

| Field | Type and meaning |
| --- | --- |
| `version` | Integer `1`. |
| `type` | `screen`, `select`, `play` or `result`. |
| `session_id` | Opaque string, changes on startup or API restart. |
| `play_id` | Identifier within this session. A recognized retry produces a new ID. `null` if unrelated or unknown. |
| `sequence` | Positive integer increasing per session and topic. |
| `timestamp_ms` | Publication time in Unix milliseconds. Snapshots preserve the original sequence and timestamp. |
| `data` | Topic-specific object, described below. |

The play sequence can have gaps. A fresh observation of an unchanged score is available to new subscribers and snapshot requests with a new sequence, without an extra broadcast. After the last subscriber disconnects, invalidating the previous observation uses a new number; re-sending the same state keeps its number.

### `screen` and `select`

~~~json
{"version":1,"type":"screen","session_id":"s-demo","play_id":null,"sequence":4,"timestamp_ms":1797800379000,"data":{"mode":"detect","capture_ready":true,"score_display":null}}
~~~

~~~json
{"version":1,"type":"select","session_id":"s-demo","play_id":null,"sequence":5,"timestamp_ms":1797800379500,"data":{"music":{"title":"Sample Song","difficulty":"EXH","level":16,"source":"detect"}}}
~~~

`mode` is `init` (unclassified), `select`, `detect` (chart information after selection), `play` or `result`. `capture_ready=false` indicates unavailable capture. Standard and EX result screens both report `result`; their `score_display` values are `score` or `ex_score`, with `null` for unknown or not applicable.

`music` contains the string `title` and `difficulty` (`NOV / ADV / EXH / MXM`). MXM identifies the fourth slot, not a guessed underlying chart type. `level` is an integer or `null`; `source` is `select / detect / result / fallback`. `music` is `null` if the title or difficulty could not be identified. Selection failures and leaving the screen clear the selection instead of keeping the previous chart. Match using title, difficulty and level; a key containing only title and difficulty does not distinguish all levels.

If the chart information badge does not match a known template (NOV, ADV, EXH, or a recognized MAXIMUM badge), the local API reports `music=null`. This includes unverified fourth-slot badges: the API does not guess MXM or substitute the previous selection. Legacy display and saved result recognition are separate.

Leaving the screen clears the public `select.music`. When capture remains continuous, the private handoff candidate is held for less than eight seconds after confirmed chart detection (`detect`) or less than two seconds after ordinary selection. A capture gap of at least two seconds or a change of capture input discards the previous chart candidate and play ID. Display-only settings changes preserve the current play.

### `play`

Live values come from image recognition and can be unavailable. After a single high misread, a new rising series can correct the previous live value downward. Use `result` to settle matches or save final scores.

~~~json
{"version":1,"type":"play","session_id":"s-demo","play_id":"s-demo-3","sequence":1,"timestamp_ms":1797800380000,"data":{"active":true,"music":{"title":"Sample Song","difficulty":"EXH","level":16,"source":"detect"},"score_display":null,"score":null,"ex_score":null,"score_valid":false,"ex_score_valid":false,"valid":false,"observed_at_ms":null}}
~~~

`active` identifies a play in progress. Start, end and state changes generate updates, and active plays produce a heartbeat about every two seconds. `music` is provisional; prefer the confirmed result when it is available.

When capture remains continuous and a play screen returns after at least two seconds of unclassified frames near the end, a new ID is deferred while the return is ambiguous. `screen.mode=play` can coexist with `play.active=false`. A result entered within ten seconds of the original departure retains the original ID. A new selection or decision screen, capture source change or capture loss of at least two seconds still establishes a separate episode. This deferral requires continuous capture. A visually indistinguishable retry may remain unassigned until the original deadline. With prior valid live-score observations, even a short return waits for increasing score evidence before resuming the original play; the final plateau is not republished. A fresh zero after a previous positive value followed by two consecutive increasing observations identifies a new play. Resuming requires actual accepted growth in a score channel with its own prior value; a plateau in the other channel cannot validate a rejected jump.

Decision-screen retries for the API do not change legacy result fallback, OBS display or notifications. With the API disabled, only the original first read runs. The ten-second deadline starts at the first departure and is not extended by a transient return. A result beyond that deadline may still be saved and confirmed, normally with play_id=null.

For a narrow observed sequence consistent with the track-completion animation, a successful result settlement within fifteen seconds of the first departure may link the original ID. Even in this case, `pending` beyond ten seconds has `play_id=null`. Neither the live feed nor the ten-second deadline is restarted.

This confirmed-only correlation requires a decided chart, continuous observations from the same capture source and subscription generation, valid scores observed less than two seconds before departure, exactly one play-screen return within two seconds with at least one second of continuously fresh but unclassified HUD observations before a second departure, and an independently recognized cleared result matching the title, difficulty, level and final score values exactly. Both scores must match in standard mode; only EX is compared in EX-only mode. A retry evidenced by zero followed by coherent growth gets a new ID; the preceding decision is retained privately for result verification only, without filling the new play's public `music`. Capture interruption, selection, an additional return, a subscription-generation change, numerical observations during the ambiguous return, a failed result or missing/conflicting evidence prevent late linking. This is a conservative sequence-based inference, not dedicated completion-animation image recognition; insufficient evidence leaves the ID unlinked.

A brief unrecognized result during a standard-mode retry may preserve a private chart check. The result must start less than two seconds after departure and disappear unread and unsettled in under half a second. A new play must start at least two seconds after disappearance and less than eight seconds after the original departure. Its public `music` stays null.

Partially recognized titles or scores count as read evidence; the default lamp alone does not. A capture timestamp may precede the play decision only for the same fresh frame that triggered it. The first valid pair of zeros must be captured less than one second after the start, and an unreadable frame is never treated as zero. Both scores must start at a fresh zero and increase twice consecutively below the interrupted values within ten seconds of the original departure. Both final values must exceed the interrupted values. Only the new ID can be linked at delayed confirmation under the fifteen-second completion rules, including continuous capture and subscription, an independently recognized matching chart and both final scores, and successful persistence. Neither the old ID nor its scores are restored.

A separate two-stage PUC sequence can recover an ID only after successful persistence, within both 20 seconds of the first departure and 10 seconds of the end of the second stage. A pending result after the original ten seconds still has `play_id=null`.

- The first return starts at least two but less than four seconds after departure and lasts less than two seconds. Fresh unclassified observations must bracket a single series of multiple observations of the identical final HUD and values spanning at most half a second. These scores are never republished.
- The second return starts less than one second later. Fresh unclassified observations must span at least one second. This stage must end within ten seconds of the original departure.
- Continuous capture with the same source and subscription generation, a matching decided title, difficulty and level, an independently recognized result, matching final values, a PUC lamp and a saved standard score of 10,000,000 are required. In EX mode only EX is compared with live scores. Selection, a new decision, retry, capture loss, another return or conflicting values retire the candidate.

These limits conservatively describe an observed sequence. Animation images are not classified directly. Other sequences or incomplete observations can leave even a PUC unlinked.

With capture diagnostics enabled, local `result_read` entries in `result-detect/frames.jsonl` include `correlation`. It reports elapsed time since departure, late candidate presence and discard reason at read time, and whether each field matches the last accepted value. Missing comparisons are null. Ordinary ten-second links do not require a late candidate. Reasons describe observed transitions or samples and cannot identify an animation or explain an OCR mismatch.

A held score jump is not accepted just because time passes while the reading stays flat or fluctuates slightly. This also applies during an ambiguous play-screen return: the original allowance is retained, and resuming on valid growth in one field does not release an outstanding jump in the other. A misread within the allowed range can still be published temporarily. Use saved results for final scores in both modes.

When live recognition is available, show the standard score only for `active && score_valid` and EX only for `active && ex_score_valid`. `valid` is true only when both are valid. `score_display` describes the large number on screen, never the meaning of `score` (standard) or `ex_score` (EX). Scores are integers; a detected zero is not `null`. `observed_at_ms` is the capture time of a valid observation in Unix milliseconds, not refreshed by replay or a heartbeat.

For an EX gameplay HUD without a standard-score field, explicitly set `modes.ex_score.score` to `null` in the calibration JSON. The reader skips that field and does not count it as a digit error. It does not substitute the MAX difference, maximum chain, a previous value, or an estimate. The main EX field is required. Use separate gameplay captures to check whether the standard HUD has a secondary score. Existing synthetic calibrations that define both fields still work.

Example excerpt from `data` when EX zero is recognized. Check `active && ex_score_valid` and observation freshness, not `valid`, for EX-only display. If EX cannot be read, `ex_score` and `observed_at_ms` are `null` and all validity flags are false. An unknown display mode also sets `score_display` to `null`. Confirmed results continue to use the values successfully saved by the app.

```json
{"active":true,"score_display":"ex_score","score":null,"score_valid":false,"ex_score":0,"ex_score_valid":true,"valid":false,"observed_at_ms":1797800380100}
```

### `result`

~~~json
{"version":1,"type":"result","session_id":"s-demo","play_id":"s-demo-3","sequence":8,"timestamp_ms":1797800400123,"data":{"status":"confirmed","music":{"title":"Sample Song","difficulty":"EXH","level":16,"source":"result"},"score":9876543,"ex_score":5432,"lamp":"clear","grade":"AAA+","score_display":"ex_score","previous":{"score":9800000,"ex_score":null,"lamp":"played"},"updated":true,"chart_changed":false,"confirmation_sequence":8}}
~~~

- `status` is `inactive` (off the result screen), `pending` (recognition or save still pending), `confirmed` (game result row committed to the DB), or `unavailable` (no saved result that can be matched). Other result fields are `null` until confirmed.
- `score` and `ex_score` are the saved standard and EX values, integers or `null`. They cannot be converted into one another. `lamp` is the SDVX lamp identifier; `grade` uses the app's existing calculation. `previous` is the personal best from before saving, if available; `updated` uses the app's existing update decision. `chart_changed` is a boolean only if both chart identities can be compared, otherwise `null`.
- Switching between standard and EX display does not create another result. Missing chart identification, save failure, rejected duplicates, selection registration, F6/F7, CSV and past image imports, or saving/caching an image alone do not confirm new results. Confirmation starts only after a row from the game's result screen is saved.
- `confirmation_sequence` is the original confirmation message's integer sequence and is unchanged when the same result is shown again. Snapshots represent the current screen, not a results history.

## Reconnection, expiry, and confirmed values

- Clear old display state and sequences when the session changes. Deduplicate by sequence per topic within a session; do not assume arrival order across topics. An unchanged snapshot can restore the display on reconnect.
- Deduplicate committed results by `(session_id, data.confirmation_sequence)`, not the outer sequence alone. Replace a provisional score only with a confirmation for the **same session and same non-null play ID**. A null ID or a late confirmation for another play does not belong to the current play.
- Hide live scores on invalid input, play end, capture loss, disconnect, or five seconds after the last valid observation. Repeated heartbeats with an unchanged observation do not extend this deadline. The example computes the remaining time from the observation on the same PC, then uses a monotonic clock for elapsed time. Clock synchronization across players is not required.
- Slow connections may have intermediate updates coalesced or may be disconnected. Reconnect to retrieve the latest state. This is not replay of events missed while disconnected and does not provide exactly-once delivery.
- Player names, internal DB row IDs, rivals, tokens, connection configuration, paths, images, jackets and webhook URLs are not sent. HTTP APIs, daily aggregates, write operations and remote match connections are out of scope.

The verifier reports raw OCR separately from the values accepted by the production play state when replayed using CSV `play_id` and `elapsed_ms`. To pass its minimum check, both reports must have no incorrect values or input errors, plus at least one exact match with a non-null main score (including zero) for each display mode. Missing frames remain in the accuracy denominator. A pass alone is not sufficient: evaluate the standard and EX displays independently on plays not used for calibration.
