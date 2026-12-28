# Accounts and shared score data

If multiple players or use cases share SDVX Helper, you can switch display settings, external integrations and score storage between accounts. Your existing scores and settings belong to the initial account, `default`. No new registration is necessary if you only need one account.

## Add or edit an account

1. Open **Account → Manage accounts…** in the menu bar.
2. Choose **Add**, then enter a display name (Japanese names are supported), a display color and an optional image folder.
3. Under **Score storage**, choose either **Own score data** or **Shared: account name**. Own score data is the default for new accounts.
4. Click **OK** in the editor, then **OK** in the Manage accounts window to apply changes. To change these fields later, select an existing account and choose **Edit**.

Changing a display name does not change the internal ID or move existing data. Leave the image folder blank to use the common setting under **File → Configure → Image Saving**. Edit the account in Manage accounts to change or clear an override. Use **Delete** to remove an account registration. You cannot delete `default`, the active account, or an account whose own score store is used by another account. The data files are not automatically deleted. The score store for default is fixed to the existing database.

## Switch accounts

Select an account from the **Account** menu, check the account name and choose **Yes**. The app saves your settings and restarts automatically. You can also choose **Switch to this account → OK** in Manage accounts. The check mark in the menu and the display name/color in the main window identify the active account. The last selected account is restored on the next startup.

Changes to the active account, including its score store or display name, also restart the app after confirmation. Cancelling, editing other accounts and quitting normally do not restart it. Wait for the new window to open while the old process finishes.

!!! warning "If the app does not reopen"
    - If the switch could not be saved, the previous account remains selected.
    - If the switch was saved but startup failed, the saved selection is retained. Check for an existing window. Once the old app has fully exited, start the app once from the same working directory. Leave the lock file intact.
    - For repeated failures, check `log/startup.log` in the working directory for startup stages and elapsed seconds. Keep configuration files private because they may contain credentials.

Switching or changing score storage is unavailable during play, result processing, CSV imports, unsaved play data or other background activity that could interfere with data integrity. Wait until the app is idle (for example, at song selection) before making a change. If an error is shown, check your data location and try again. If the correct database cannot be loaded, the app will not silently substitute another account's database.

After switching, check the active account and scores in the main window and [Score Viewer](scores.md) before playing. Reconnect OBS, the mobile score viewer and any local API clients after the app starts.

## Share score data

Choose **Add** or **Edit** under **Manage accounts…**, choose **Shared: account name** under **Score storage**. For example:

| Account | Score data |
| --- | --- |
| default | Existing scores |
| A | Shared with default |
| B | Separate, own score data |
| C | Shared with B |

Plays made under default or A are recorded in the same database. Both accounts see the same personal bests, play history, clear lamps, VF, statistics and imported scores. B and C are independent of default and A. You may share with an existing account other than default. This feature uses the same score store, not duplicate databases or periodic copying.

!!! warning "Score edits, deletions and CSV imports also affect shared data"
    All accounts using the same score database see changes from score edits, deletions and CSV imports. Choose own score data if another player's records should remain separate.

Changing sharing settings does not automatically copy, merge, move or delete existing scores.

| Change | What happens |
| --- | --- |
| Own data → shared | Use the selected shared store; keep the original private DB |
| Shared → own data | Return to the existing private DB, or use a new one if it does not exist |
| Change sharing target | Use the new store |
| Rename account | Keep the same storage location |
| Delete account | Remove only the account registration; keep the data |

For example, if B temporarily switches to default's shared store, B sees default's scores but B's original database remains intact. C continues to use B's original store. If B switches back to own score data, it can access its original scores again. Read the confirmation dialog before changing storage when previously visible data will no longer be displayed.

## How settings are separated

| Scope | Settings and data |
| --- | --- |
| Common to all accounts | OBS WebSocket connection, game capture, Spout, common image settings (format, automatic saving, etc.), recognition, song, jacket and calibration data, overlay configuration, language and window preferences, local API and mobile HTTP server connection settings |
| Per account | Display name and color, OBS control (initially off), scene collection, monitor and text sources, optional image folder override, today's play-history time range, Discord destinations and notification rules, CSV export destination |
| Per score store | Play history, scores, personal bests, clear lamps, VF, summaries and statistics, imported scores, rivals (URLs, enabled state and cache), player name, Portal credentials and upload history |

New independent stores start without credentials or rivals. Sharing uses the selected store’s settings. Edits affect everyone using it. Any separate settings and histories from earlier test builds remain in place and become available again when you switch back to your own store. Configure Discord and CSV destinations per account.

Changing or clearing the Portal token excludes earlier pending scores from automatic uploads, even if you restore the original token. Local scores are kept.

Changing the token clears Portal rivals from the display and invalidates their cache. Refresh rivals or restart to fetch them again. Older Portal caches without a verified owner also require a fresh download. Google Drive registrations and cached scores are retained.

Save a changed Portal token before uploading. Each token uses separate history. Restoring the original token restores access to its history. Exit uploads skip identical records already sent. Manual full uploads still include all best scores.

!!! warning "Check before enabling external integrations"
    When scores are shared, the entire shared score store is used for statistics and external score output. Verify the Portal and Discord destinations, and choose a separate location for custom CSV export folders so another account's files are not overwritten. Shared OBS, local API and mobile viewer settings do not provide separate connections for each account.

## Where data is stored

These paths are relative to the application folder. `<account_id>` and `<store_id>` are generated internal IDs, not display names.

| File or folder | Contents |
| --- | --- |
| `accounts.json` | Account registration, shared score stores and last selected account |
| `config.json` | Common settings, existing default-account settings and additional account and store settings (`_account_settings`) |
| `sdvx_helper.db` | Existing default score DB and default rival cache |
| `accounts/<store_id>/sdvx_helper.db` | Additional own score store. Accounts sharing the store use the same file |
| `accounts/<store_id>/rivals.db` | Rival cache for the store |
| `out/` | Existing default output folder (including Portal upload history `uploaded_score.pkl`) |
| `accounts/<account_id>/out/` | Default CSV export |
| `accounts/<store_id>/out/` | Portal upload history, including separate subfolders after token changes |

If you set a custom CSV export destination or image folder, some files are stored outside these locations. Image storage is independent of score DB sharing.

When importing a result-image folder, only images linked exclusively to the current score store by database references are selected by default. An internal ID in a filename identifies the capturing account, not its score store after sharing changes. Legacy or external images, images linked to another store and unlinked images are initially unchecked in the review dialog. Select only the images you intend to import, and confirm the displayed account and score store. Importing unverified images may add scores from another store.

The common `out/` presentation files (OBS receipt and selection images) are regenerated for the active score store. With account management enabled, only DB-linked result images contribute to receipts, including linked images in different folders. New account image filenames include their internal ID to avoid collisions in a common folder.

Cancelling an import of a v1 `alllog.pkl` or result images still commits the rows successfully processed before cancellation. If the final database save fails, the app rolls back the import and restores history, personal bests and VF from committed data. Check the import result after an error and retry if necessary. If the app reports that recovery itself failed, writes and account switching are disabled. Fully close the app and restart using the same account.

## Backup, restore and upgrade

- **Fully close SDVX Helper before copying files.** Keep `accounts.json` (if present), `config.json`, `sdvx_helper.db`, `accounts/` and `out/` together. Include any companion database files.
- Save common and account-specific image folders and custom CSV export folders as necessary. Settings can contain credentials and external destinations; do not share or publish backups.
- To restore, close the app, back up the current data separately, and restore a complete set of files from the same backup to their original locations. Do not mix a registry and databases from different backups or overwrite an open database.
- When upgrading from an older version, keep the existing `config.json` and `sdvx_helper.db`. Existing users are treated as default; there is no need to manually move files or configure settings again.

If settings or a database cannot be read, stop the app and preserve the original files before checking a known-good backup. Do not delete the existing data to start over.

If shutdown or saving the switch fails, the prior selection remains. If a new failure (such as external database corruption) occurs after a successful switch and before the next launch, startup stops rather than silently writing to default. Fully close the application, preserve the current registry and databases, and restore the matching known-good registry/database backup from before the switch. An abandoned or unreadable result no longer blocks switching after returning to a positively identified selection screen, unless an actual database write remains unresolved. Failed or uncertain exit-time Portal uploads show a warning and retain local scores in the original account. They are never retried automatically; check Portal before manual retry. If the upload is still in flight after a timeout, the current switch is deferred until the old process has fully exited. Reconnect or reload external clients such as the mobile viewer to verify the current account data.
