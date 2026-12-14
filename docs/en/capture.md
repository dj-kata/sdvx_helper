# Game capture

Open **File → Configure → Capture Settings**. Start with **Auto-detect** under **Screen Orientation**. If the image appears rotated, select the direction that the top of the game screen faces.

## Direct capture

1. Start SOUND VOLTEX.
2. Select **Direct capture** in SDVX Helper.
3. Keep the game window open and check the capture status in the main window. Capture may stop if you minimize the game.

If the game is on a second display and capture fails, enable **Always capture all monitors without auto-detection**.

## Spout2

1. In OBS or another sender, set up a Spout2 filter for the game source and note the sender name.
2. In SDVX Helper, select **Spout2**. Enter the same name under **Spout sender name**. The default is `Spout_OBS_Filter`.
3. Check that the status in the main window changes from waiting for a sender to connected.

The 64-bit Windows release includes everything SDVX Helper needs to receive Spout2 video. If it keeps waiting for a sender, check that the sender filter is active and the names match exactly.

![Capture Settings with Spout2 selected](assets/gui/en-capture.png)

## OBS WebSocket

1. In OBS, open **Tools → WebSocket Server Settings** and enable the server.
2. In SDVX Helper, select **OBS WebSocket** as the capture method.
3. Open **File → OBS Settings**. Enter the host, port and password for your OBS server.
4. Use **Set monitor source** to select the source showing the game.

If plays are missing from your history, make sure the source shows the entire game screen and check the orientation.
