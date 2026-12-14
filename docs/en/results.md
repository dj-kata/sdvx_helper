# Result images and play history

Once capture is working, SDVX Helper reads the song, chart and scores from each result screen. Open **Tool → Score Viewer** to review your plays.

## Save images automatically

Go to **File → Configure → Image Saving**. Enable **Auto-save result screen**, choose a folder and select PNG or JPG. You can also crop the image to the result information area or save only plays that improve a personal best.

Enable **Draw rival ranking on result images** to add a ranking in the lower right. Each row shows rank, name, clear lamp, score and EX score. Your row uses the score from the current play. If the ranking is too long, the last line shows how many players are omitted.

A brief interruption in recognition will not trigger another automatic save for the same play. The next gameplay screen resets automatic saving.

## Save or share a screenshot

Press **F6** or choose **File → Save Image** to capture the current screen. Use the [mobile score viewer](mobile.md) to combine result images linked to your play history.

## Optional Discord reports for developers

These reports help investigate unrecognized jackets. Leave the webhook URLs blank to disable them.

- For an unrecognized result, set the difficulty-specific `SDVX_HELPER_UNKNOWN_JACKET_RESULT_*_WEBHOOK_URL` keys in `.env`. See `.env.sample` for the exact names.
- When you register a jacket in Score Viewer edit mode, SDVX Helper reports unrecognized jackets and mismatches with the stored song hash to `SDVX_HELPER_MISSING_JACKET_HASH_EDIT_WEBHOOK_URL`.

For a packaged release, put `.env` next to the executable. For development, `make build-sync` copies only the webhook settings from the build environment into `jacket_webhooks.env` beside the synced executable. A local `.env` entry takes precedence, even when blank. The public ZIP excludes the webhook settings file.
