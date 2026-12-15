# OBS templates and game overlay

## Add a template to OBS

1. Open **Tool → OBS template catalog** in SDVX Helper.
2. Drag a template row into an OBS scene. Alternatively, copy its path, add a **Browser** source in OBS, enable **Local file** and enter the path.
3. Set the source width and height to the recommended values in the catalog.
4. Keep SDVX Helper running. Select a song and play it to check that the source updates.

Select a template to see a static preview with sample data on the right. OBS does not need to be connected.

| Template | What it shows |
| --- | --- |
| `history_cursong.html` | Personal bests and play history for the selected song |
| `rival.html` | Rival score comparisons |
| `today_result.html` | Today’s plays |
| `nowplaying_v2.html` | Current song information |
| `total_vf_v2.html` | VOLFORCE |
| `sdvx_stats.html` | Statistics |
| `whole_layout_1.html`, `whole_layout_2.html` | Combined stream layouts |

Templates receive data from the SDVX Helper WebSocket server on port `8767` by default. OBS has its own WebSocket server with a separate port configured under **File → OBS Settings**.

## Show information over the game

Go to **File → Configure → Overlay** and select **Enable the game overlay**. The overlay is off by default. You can also toggle it from **Tool → Show logs over the game**.

Each panel is enabled by default and can be switched off individually.

| Panel | Song selection | Result screen |
| --- | --- | --- |
| Rival ranking | Below the jacket | Above the score on the right |
| Song history | Lower left | Lower right |
| Today’s results | Lower left, below song history | Hidden |

The panels rotate and move with the game screen. The game must be in the foreground, and Windows must support excluding the overlay from screen capture.

If the overlay is missing, bring the game to the foreground and check that SDVX Helper recognizes the song selection or result screen. See `log/game_overlay.log` for the reason the overlay was hidden.

![Overlay settings with all three panels enabled](assets/gui/en-overlay.png)

## Automate OBS

Connect to OBS under **File → OBS Settings** and enable OBS control. Choose which scenes to switch to or which sources to show or hide during song selection, gameplay and results.
