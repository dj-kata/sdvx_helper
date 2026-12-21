"""Identity of a configured SDVX capture input, independent of the API."""


def capture_input_key(config):
    """Settings that select the pixels, not display or OBS control options."""
    if isinstance(config, dict):
        read = config.get
    else:
        def read(name, default=None):
            return getattr(config, name, default)

    def setting(name, default=""):
        return str(read(name, default) or default).strip()

    mode = read("capture_method", "direct_window")
    if mode == "direct_window":
        return mode, setting("direct_capture_exe").casefold(), setting("direct_capture_title").casefold()
    if mode == "spout":
        return mode, setting("spout_sender_name", "Spout_OBS_Filter") or "Spout_OBS_Filter"
    return (mode, setting("websocket_host", "localhost").casefold(),
            read("websocket_port", 4444), read("obs_scene_collection", ""),
            read("monitor_source_name", ""))
