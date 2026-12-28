# Installation

1. Download the release ZIP from [GitHub Releases](https://github.com/dj-kata/sdvx_helper/releases).
2. Extract the entire ZIP to a folder where your Windows account can write files.
3. Run `sdvx_helper.exe`. Keep the `resources/` and `template/` folders alongside the executable.
4. If the menus are in Japanese, select **Language → English**, then restart SDVX Helper.
5. Open **File → Configure → Capture Settings** and [choose a capture method](capture.md).
6. Play a song and check that the result appears in **Tool → [Score Viewer](scores.md)**.

If a setting is missing, check the [release notes](releases.md) for your version.

## Back up or move your data

Common and existing default-account settings remain in `config.json`, and default play history remains in `sdvx_helper.db`. Additional accounts may have separate or shared score stores and individual settings. Close SDVX Helper before copying files, moving folders or upgrading, then follow [Accounts and shared score data](accounts.md) for the complete set of data locations and backup steps.
