# VOICEVOX voice guidance

SDVX Helper can announce personal bests and saved result images in Japanese through VOICEVOX. Voice guidance is off by default and works with direct capture without OBS.

1. Start VOICEVOX. The default engine URL is `http://127.0.0.1:50021`.
2. Open **File → Configure → Voice Guidance**.
3. Choose a speaker style ID (default `1`), output device, volume, and stereo balance. Balance goes from -100 (left only) to +100 (right only), with 0 in the center. Use **Test** to try the current controls without saving them.
4. Enable voice guidance, check which events to announce, and save. The startup announcement applies on the next launch.

## Announcements

- **Startup and shutdown:** When SDVX Helper opens or closes.
- **Personal best:** A new clear lamp, score, or EX score. An initial score does not count as an update.
- **Result image saved:** When a result image is saved to a file. This excludes temporary images and receipt images.
- **Errors:** When a configured OBS WebSocket connection or Spout input is unavailable. A continuing error is not announced repeatedly.

If you do not hear anything, check that VOICEVOX is running and verify the engine URL, speaker style ID, and selected output device. Reopen settings to refresh the device list.
