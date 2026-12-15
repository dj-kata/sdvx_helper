"""
English UI Definition
All UI strings defined as class member variables
IDE autocomplete friendly format
"""


class UIText:
    """UI text definition class"""

    class menu:
        """Menu bar"""
        file = '&File'
        tool = '&Tool'
        language = '&Language'
        help = '&Help'

        # File menu
        base_config = 'Configure(&C)...'
        obs_config = 'OBS Settings(&O)...'
        discord_config = 'Discord Integration(&D)...'
        save_image = '&Save Image'
        exit = 'E&xit'
        check_update = 'Check for &Updates...'

        # Tool menu
        score_viewer = 'Score &Viewer'
        html_catalog = 'OBS template catalog…'
        import_score_csv = 'Import score CSV…'
        game_overlay = 'Show logs over the game'

        # Language menu
        japanese = '日本語'
        english = 'English'

        # Help menu
        about = '&About'

    class window:
        """Window titles"""
        main_title = 'SDVX Helper'
        settings_title = 'Settings'
        obs_title = 'OBS Control Settings'
        about_title = 'About'

    class dialog:
        """Dialogs"""
        ok = 'OK'
        cancel = 'Cancel'
        apply = 'Apply'
        close = 'Close'
        yes = 'Yes'
        no = 'No'
        browse = 'Browse...'
        select_image_path = 'Select path for saving images'

    class voice:
        enable = "Enable voice guidance"
        test = "Test"
        basic = "Basic Settings"
        items = "Announcements"
        volume = "Volume:"
        pan = "Balance (-100 left / +100 right):"
        pan_tip = "0: center, -100: left only, 100: right only."
        startup = "SDVX Helper startup"
        personal_best = "Personal best updates"
        result_saved = "Result saved"
        errors = "Error notifications"
        shutdown = "SDVX Helper shutdown"
        url = "VOICEVOX engine URL:"
        speaker = "Speaker style ID:"
        output_device = "Output device:"
        system_default = "System default"
        output_unavailable = "Saved device (disconnected)"
        help = "Start VOICEVOX before use. Announcements are played in Japanese. Use the test button to check the engine and output settings. Saved settings apply immediately, except the startup announcement, which applies from the next launch."
        test_running = "Playing the test announcement…"
        test_finished = "Test playback finished."
        test_failed = "Test playback failed. Check VOICEVOX, its engine URL and your audio output device."
        unavailable = "Voice guidance: Cannot connect to VOICEVOX. Check the engine URL in Settings → Voice Guidance."
        closing = "Finishing voice guidance…"

    class tab:
        """Settings dialog tabs"""
        voice_guidance = 'Voice Guidance'
        feature = 'Features'
        image_save = 'Image Saving'
        capture = 'Capture Settings'
        rival = 'Rival'
        import_data = 'Import Data'
        portal = 'Portal'

        overlay = 'Overlay'

    class overlay:
        enabled = 'Enable the game overlay'
        song_history = 'Song history'
        rivals = 'Rival ranking'
        today_results = "Today's results"

    class feature:
        """Feature settings tab"""
        other_group = 'Other'
        autoload_offset = 'Auto-load offset (hours):'
        websocket_port = 'Data display port:'
        mobile_score_server_enabled = 'Start mobile score viewer server'
        mobile_score_server_port = 'Mobile HTTP port:'
        mobile_score_server_interface = 'Network interface for mobile URL'
        mobile_score_server_interface_auto = 'Automatic'
        mobile_score_server_interface_missing = 'Not detected'
        result_image_cache_enabled = 'Keep all result images during this session'
        obs_text_source = 'OBS Text Source Name:'
        keep_on_top = 'Always on Top'
        include_prerelease_updates = 'Include pre-releases in update checks'
        csv_group = 'CSV Export'
        csv_export_path = 'CSV export path (empty=out/):'

    class image_save:
        """Image save settings tab"""
        path_group = 'Save Path'
        image_save_path = 'Image save path:'
        image_format = 'Image format:'
        image_format_png = 'PNG'
        image_format_jpg = 'JPG'
        autosave_image = 'Auto-save result screen'
        autosave_result_info_area_only = 'Save only the result information area'
        save_result_rivals = 'Draw rival ranking on result images'
        autosave_updated_score_only = 'Save only results with score updates'
        summary_updated_results_only = 'Receipt includes only updated results'
        summary_min_rows = 'Minimum receipt rows:'
        summary_bg_alpha = 'Receipt background alpha:'
        save_summary_on_exit = 'Save receipt image when app exits'
        summary_exit_filename = 'Receipt filename:'
        summary_exit_filename_datetime = 'Date + time'
        summary_exit_filename_date = 'Date only'

    class capture:
        """Capture settings tab"""
        method_group = 'Capture Method'
        method_label = 'Method:'
        method_obs_websocket = 'OBS WebSocket'
        spout_sender = 'Spout sender name'
        method_direct_window = 'Direct capture'
        direct_capture_all_monitors = 'Always capture all monitors without auto-detection'
        direct_capture_all_monitors_tip = 'When off, all monitors are used automatically only if the target window needs them.'
        orientation_group = 'Screen Orientation'
        orientation_auto = 'Auto-detect'
        orientation_top_up = 'Top up (top_up)'
        orientation_top_right = 'Top right (top_right)'
        orientation_top_left = 'Top left (top_left)'

    class rival:
        """Rival registration tab"""
        url_group = 'Rival Data (Google Drive)'
        url_label = 'Google Drive URL:'
        url_hint = 'e.g. https://drive.google.com/file/d/.../view'
        import_button = 'Import Data'
        import_success = 'Imported {count} rival records'
        import_failed = 'Failed to import rival data'

    class import_data:
        """Import data tab"""
        alllog_group = 'v1 Format Data (alllog.pkl)'
        alllog_label = 'alllog.pkl path:'
        alllog_button = 'Import'
        result_image_group = 'Result Image Folder'
        result_image_label = 'Folder path:'
        result_image_button = 'Import'
        settings_group = 'v1 Settings File (settings.json)'
        settings_label = 'settings.json path:'
        settings_rival_button = 'Import Rivals'
        import_success = 'Imported {count} records'
        import_failed = 'Failed to import data'

    class message:
        """Messages"""
        language_changed = 'Language changed. Restarting application...'
        config_saved = 'Settings saved'
        restart_required = 'Restart the application to apply settings'
        error_title = 'Error'
        warning_title = 'Warning'
        info_title = 'Info'
        confirm_title = 'Confirm'
        completed_title = 'Completed'
        success = 'Success'
        select_action = 'Select an action'
        select_timing = 'Select a timing'
        select_scene_and_source = 'Select a target scene and source'
        select_next_scene = 'Select the scene to switch to'
        failed_add_setting = 'Failed to add setting: {0}'
        select_setting_to_remove = 'Select a setting to remove'
        ask_remove_all_settings = 'Remove all OBS control settings?'
        removed_all_settings = 'Removed all OBS control settings'
        target_source_removed = 'Cleared the monitor source'

    class status:
        """Status bar"""
        ready = 'Ready'
        processing = 'Processing...'
        saved = 'Saved'
        loading = 'Loading...'
        canceling = 'Canceling...'

    class button:
        """Buttons"""
        ok = 'OK'
        cancel = 'Cancel'
        clear = 'Clear'
        reconnect = 'Reconnect'
        refresh = 'Refresh'
        add_setting = 'Add'
        delete_selected_setting = 'Delete Selected'
        delete_all_settings = 'Delete All'

    class obs:
        '''OBS related messages'''
        connection_state = 'OBS Connection'
        status_connected = 'Connected'
        status_connection_failed = 'Connection failed'
        status_disconnected = 'Disconnected'
        status_lost = 'Connection lost'
        status_reconnect_failed = 'Reconnect failed'
        status_reconnecting = 'Reconnecting...'
        status_reconnected = 'Reconnected'
        not_configured = "Not configured"
        not_connected  = "Not connected"
        no_source = "Monitor source not set"
        connected = 'Connected'

        # OBS control dialog
        websocket_group = 'OBS WebSocket Settings'
        obs_control_enabled = 'Use OBS control with direct capture'
        websocket_host = 'Host:'
        websocket_port = 'Port:'
        websocket_password = 'Password:'
        scene_collection_group = 'Scene Collection'
        scene_collection_label = 'Scene Collection:'
        scene_collection_not_set = '(not set)'
        target_source_group = 'Monitor Source'
        target_source_not_set = 'Not set'
        target_source_label = 'Current monitor source:'
        new_settings_group = 'Add New Control Setting'
        new_settings_action = 'Action:'
        new_settings_timing = 'Timing:'
        new_settings_target_scene = 'Target scene:'
        new_settings_source = 'Target source:'
        new_settings_next_scene = 'Switch to scene:'
        registered_group = 'Registered Control Settings'
        timing = 'Timing'
        action = 'Action'
        scene = 'Target Scene'
        source = 'Target Source'
        setting_complete = 'Setting complete'
        source_configured = "Monitor source set to '{target_source}'"
        duplicate_setting = 'The same OBS control setting is already registered'
        reconnected_to_obs = 'Reconnected to OBS'
        failed_reconnection_to_obs = 'Failed to reconnect to OBS'
        failed_reconnection_to_obs_with_error = 'Failed to reconnect to OBS:\n{error}'

    class obs_timing:
        '''OBS control timings'''
        app_start = "App start"
        app_end = "App end"
        select_start = "Song select start"
        select_end = "Song select end"
        detect_start = "Song info screen start"
        detect_end = "Song info screen end"
        play_start = "Play start"
        play_end = "Play end"
        result_start = "Result start"
        result_end = "Result end"

    class obs_action:
        '''OBS control actions'''
        show_source = "Show source"
        hide_source = "Hide source"
        switch_scene = "Switch scene"
        set_monitor_source = "Set monitor source"
        autosave_source = "Auto-save capture"

    class main:
        mobile_score_url = 'Mobile viewer URL'
        mobile_score_url_disabled = 'Disabled'
        mobile_score_url_stopped = 'HTTP server could not start'
        mobile_score_url_unavailable = 'No IPv4 address on the selected interface'
        '''Main window'''
        other_info = 'Other Info'
        current_mode = 'Current mode:'
        ontime = 'Uptime:'
        play_count = 'Play count:'
        total_vf = 'Total VF:'
        last_saved_song = 'Last saved song:'
        save_image = 'Save Image (F6)'
        status_ready = 'Ready'

    class portal:
        """Portal integration tab"""
        url_group = 'Portal'
        url_label = 'URL:'
        open_button = 'Open Portal'
        token_group = 'Access Token'
        token_label = 'Token:'
        token_placeholder = 'Enter your token'
        player_name_label = 'Player name:'
        upload_group = 'Upload'
        upload_all_button = 'Send all play log to Portal'
        upload_status_idle = ''
        upload_status_running = 'Sending...'
        upload_status_ok = 'Upload complete'
        upload_status_error = 'Failed: {detail}'
        upload_no_master = 'Music master not loaded. Check your token.'
        upload_no_token = 'Token is not set.'

    class mode:
        '''Detect mode names'''
        init = '-'
        select = 'Song Select'
        detect = 'Song Info'
        play = 'Play'
        result = 'Result'
