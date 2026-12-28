"""SDVX向け設定クラス。config.json と相互変換する。"""
import hashlib
import json
from uuid import uuid4
import traceback
from copy import deepcopy
from pathlib import Path
from src.accounts import DEFAULT_ID, AccountError, AccountPaths, write_json_atomic
from src.logger import get_logger

logger = get_logger(__name__)

_CONFIG_FILE = 'config.json'
DEVELOPER_API_DEFAULT_PORT = 8770
DEVELOPER_API_CONFIG_KEYS = frozenset(('developer_api_enabled', 'developer_api_port'))
# All other public Config attributes remain app-wide. Private destinations
# must be explicitly initialized for a new account, never inherited.
ACCOUNT_CONFIG_KEYS = frozenset((
    'obs_control_enabled', 'obs_control_settings', 'obs_scene_collection',
    'monitor_source_name', 'obs_text_source_name',
    'csv_export_path', 'autoload_offset',
    'discord_webhook_url', 'discord_updated_results_only', 'discord_level_filter_enabled',
    'discord_levels', 'discord_lamp_filter_enabled', 'discord_lamps', 'discord_rules',
))
STORE_CONFIG_KEYS = frozenset(('portal_token', 'player_name', 'rivals'))
ACCOUNT_SETTINGS_KEY = '_account_settings'


class Config:
    """全設定を保持するクラス。"""

    def __init__(self, config_file: str = _CONFIG_FILE, *, account_paths: AccountPaths | None = None):
        self._config_file = config_file
        self._account_paths = account_paths

        # ─── OBS WebSocket ────────────────────────────────────────────────
        self.websocket_host:     str  = 'localhost'
        self.websocket_port:     int  = 4444
        self.websocket_password: str  = ''
        self.monitor_source_name: str = ''
        """スクリーンショットを取得する OBS ソース名"""
        self.capture_method: str = 'direct_window'
        self.spout_sender_name: str = 'Spout_OBS_Filter'
        self.game_overlay_enabled: bool = False
        self.game_overlay_song_history: bool = True
        self.game_overlay_rivals: bool = True
        self.game_overlay_today_results: bool = True
        """'obs_websocket' = OBS WebSocket / 'direct_window' = ゲームウィンドウを直接取得"""
        self.direct_capture_exe: str = 'sv6c.exe'
        """直接取得対象のプロセス名"""
        self.direct_capture_title: str = 'SOUND VOLTEX EXCEED GEAR'
        """直接取得対象のウィンドウタイトル"""
        self.direct_capture_all_monitors: bool = False
        """直接取得時に常に全モニターを対象にするか。Falseの場合は対象ウィンドウ位置から自動判定する。"""
        self.obs_scene_collection: str = ''
        """起動時に切り替えるシーンコレクション（空=切り替えなし）"""
        self.obs_control_enabled: bool = False
        """直接取得モードでも OBS WebSocket 制御を有効にするか"""
        self.obs_control_settings: list = []
        """OBS 制御トリガー設定リスト"""

        # ─── 表示 ─────────────────────────────────────────────────────────
        self.keep_on_top: bool = False
        self.include_prerelease_updates: bool = False
        self.language:    str  = 'ja'
        self.main_window_geometry: str | None = None

        # ─── ログ読み込み範囲 ──────────────────────────────────────────────
        self.autoload_offset: int = 4
        """起動時刻からさかのぼる時間数。この範囲を「今日」として扱う。"""

        # ─── 画像保存 ─────────────────────────────────────────────────────
        self.image_save_path: str  = 'results'
        self.image_save_format: str = 'png'
        """保存するリザルト画像の形式。'png' または 'jpg'"""
        self.autosave_image:  bool = True
        """リザルト画面を自動保存するか"""
        self.autosave_result_info_area_only: bool = False
        self.save_result_rivals: bool = False
        """True の場合、リザルト画像は情報部のみ切り出して保存する"""
        self.autosave_updated_score_only: bool = False
        """True の場合、自己ベスト更新があったリザルト画像のみ保存する"""
        self.summary_updated_results_only: bool = False
        """True の場合、summary_*.png には自己ベスト更新があったリザルトのみ含める"""
        self.summary_min_rows: int = 15
        """summary_*.png の最低表示曲数。0～1000"""
        self.summary_bg_alpha: int = 200
        """summary_*.png の背景透明度。0=完全透明、255=不透明"""
        self.save_summary_on_exit: bool = False
        """True の場合、アプリ終了時に summary_full.png を画像保存先へ保存する"""
        self.summary_exit_filename: str = 'datetime'
        """終了時レシート画像ファイル名。'datetime' または 'date'"""

        # ─── Discord連携 ──────────────────────────────────────────────────
        self.discord_webhook_url: str = ''
        """リザルト送信用 Discord Webhook URL"""
        self.discord_updated_results_only: bool = False
        """True の場合、自己ベスト更新があったリザルトのみ Discord へ送信する"""
        self.discord_level_filter_enabled: bool = False
        self.discord_levels: list[int] = list(range(1, 21))
        self.discord_lamp_filter_enabled: bool = False
        self.discord_lamps: list[str] = ['PUC', 'MAXXIVE', 'EXC-COMP', 'COMP', 'PLAYED']
        self.discord_rules: list[dict] = []
        """Discord通知ルール: URLと送信条件の組み合わせリスト"""

        # ─── CSV 出力 ─────────────────────────────────────────────────────
        self.csv_export_path: str = ''
        """空文字なら out/ に書き出す"""

        # ─── WebSocket データ配信 ─────────────────────────────────────────
        self.websocket_data_port: int = 8767

        # ─── スマホ向けスコア閲覧HTTPサーバ ─────────────────────────────
        self.mobile_score_server_enabled: bool = False
        self.mobile_score_server_host: str = '0.0.0.0'
        self.mobile_score_server_port: int = 8787
        self.mobile_score_server_interface: str = ""
        self.developer_api_enabled: bool = False
        self.developer_api_port: int = DEVELOPER_API_DEFAULT_PORT
        self.result_image_cache_enabled: bool = True

        # ─── OBS テキストソース ───────────────────────────────────────────
        self.obs_text_source_name: str = ''
        """楽曲情報を書き込む OBS テキストソース名（空=書き込まない）"""

        # ─── 画面向き ─────────────────────────────────────────────────────
        self.screen_orientation_override: str | None = None
        """'top_up' / 'top_right' / 'top_left' / None(自動検出)"""

        # ─── スクリーンショットサイズ ─────────────────────────────────────
        self.screenshot_width:  int = 0
        """0 = OBS ソースのネイティブサイズを使用"""
        self.screenshot_height: int = 0

        # ─── Portal連携 ──────────────────────────────────────────────────────
        self.portal_token: str = ''
        """SDVX Helper Portal のアクセストークン"""
        self.player_name: str = ''
        """Portal に送信するプレイヤー名"""

        # ─── ライバル ─────────────────────────────────────────────────────
        self.rivals: list = []
        """ライバルリスト: [{"name": "名前", "url": "URL", "enabled": True}, ...]"""

        # ─── スコアビューワ ───────────────────────────────────────────────────
        self.score_viewer_geometry:    str | None = None
        self.score_viewer_diff_checks: list = []
        """チェック済み難易度の文字列リスト。空=全選択。"""
        self.score_viewer_lv_checks:   list = []
        """チェック済みレベルの整数リスト。空=全選択。"""
        self.score_viewer_show_unlisted_charts: bool = False
        """マスタ未収録/PC版対象外譜面をスコアビューワに表示するか。"""
        self.score_viewer_sort_column: int = 9
        """スコアテーブルのソート列インデックス（9 = VF）"""
        self.score_viewer_sort_order:  int = 1
        """スコアテーブルのソート方向（0 = 昇順, 1 = 降順）"""

        self._defaults = deepcopy({k: v for k, v in self.__dict__.items()
                                   if not k.startswith('_')})
        self._common_image_save_path = self.image_save_path
        self.load_config()

    @property
    def account_paths(self):
        return self._account_paths

    @property
    def account_id(self):
        return self._account_paths.account.id if self._account_paths else DEFAULT_ID

    @property
    def store_id(self):
        return self._account_paths.account.store_id if self._account_paths else DEFAULT_ID

    def _store_snapshot(self, store):
        return {key: deepcopy(store.get(key, self._defaults[key])) for key in STORE_CONFIG_KEYS}

    def _scopes(self, data):
        # Reuse each original owner's existing settings in place. A borrower’s
        # previous private values stay untouched even if the owner moves away.
        def profile(identity):
            if identity == DEFAULT_ID:
                return data
            return data.setdefault(ACCOUNT_SETTINGS_KEY, {}).setdefault(identity, {})

        return ((ACCOUNT_CONFIG_KEYS, profile(self.account_id)),
                (STORE_CONFIG_KEYS, profile(self.store_id)))

    @property
    def portal_rival_epoch(self):
        return self._portal_rival_epoch

    @property
    def portal_history(self):
        return self._portal_history

    def _history_path(self, store, *, saving=False):
        if not self._account_paths:
            return None
        # Keep the original filename for the original credential. Changes get
        # separate opaque directories, including when a token is cleared.
        token = store.get("portal_token", "")
        histories = store.get("_portal_histories", {})
        if not isinstance(histories, dict):
            raise AccountError("Invalid Portal history index")
        if saving and not histories and not token and not self._account_paths.portal_history.exists():
            return self._account_paths.portal_history

        def identity(value):
            return hashlib.sha256(value.encode()).hexdigest()

        if saving and token != self.portal_token:
            if not histories:
                histories[identity(token)] = ""
            histories.setdefault(identity(self.portal_token), uuid4().hex)
            store["_portal_histories"] = histories
            token = self.portal_token
        if histories and identity(token) not in histories:
            raise AccountError("Unknown Portal history owner")
        folder = histories[identity(token)] if histories else ""
        return self._account_paths.history_for(folder)

    @property
    def image_path_overridden(self):
        return bool(self._account_paths and self._account_paths.account.image_path)

    def _read_config(self):
        try:
            with open(self._config_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict):
            raise AccountError("Invalid config.json")
        profiles = data.get(ACCOUNT_SETTINGS_KEY, {})
        if not isinstance(profiles, dict) or any(not isinstance(x, dict) for x in profiles.values()):
            raise AccountError("Invalid account settings")
        return data

    # ─── 永続化 ───────────────────────────────────────────────────────────

    def load_config(self):
        """config.json から設定をロードする。"""
        try:
            data = self._read_config()
            # Bound Config objects never follow a newly selected account.
            # Reload all settings from the original account while shutting down.
            effective = deepcopy(self._defaults)
            effective.update({k: v for k, v in data.items() if k in effective})
            self._common_image_save_path = effective['image_save_path']
            scopes = self._scopes(data)
            for keys, profile in scopes:
                for key in keys:
                    value = profile.get(key, self._defaults[key])
                    if profile is not data and type(value) is not type(self._defaults[key]):
                        raise AccountError("Invalid private account setting")
                    effective[key] = deepcopy(value)
            self._portal_history = self._history_path(scopes[1][1])
            # Pre-upgrade settings have no epoch. Untagged SQLite rows are
            # never trusted. The first subsequent change retires "initial".
            self._portal_rival_epoch = scopes[1][1].get("_portal_rival_epoch", "initial")
            if not isinstance(self._portal_rival_epoch, str) or not self._portal_rival_epoch:
                raise AccountError("Invalid Portal rival cache generation")
            if self.image_path_overridden:
                effective['image_save_path'] = self._account_paths.account.image_path
            for key, val in effective.items():
                setattr(self, key, val)
            self.developer_api_enabled = data.get('developer_api_enabled') is True
            api_port = data.get('developer_api_port')
            self.developer_api_port = (
                api_port if type(api_port) is int and 1 <= api_port <= 65535
                else DEVELOPER_API_DEFAULT_PORT
            )
            if self.image_save_format not in ('png', 'jpg'):
                self.image_save_format = 'png'
            try:
                self.summary_min_rows = max(0, min(1000, int(self.summary_min_rows)))
            except Exception:
                self.summary_min_rows = 15
            try:
                self.summary_bg_alpha = max(0, min(255, int(self.summary_bg_alpha)))
            except Exception:
                self.summary_bg_alpha = 200
            if self.summary_exit_filename not in ('datetime', 'date'):
                self.summary_exit_filename = 'datetime'
            self._normalize_discord_rules()
            self._normalize_rival_config()
            self._loaded_store = self._store_snapshot(scopes[1][1])
            logger.info(f"config.json ロード完了")
        except Exception:
            logger.error("config.json ロード失敗")
            if self._account_paths is not None:
                raise

    def save_config(self):
        """Atomically update common settings and the bound account and store.

        Keep existing unknown/default/other profile keys. A failed write never
        truncates the previous file; return False and restore disk values.
        """
        try:
            data = self._read_config()
            values = {k: v for k, v in self.__dict__.items() if not k.startswith('_')}
            if self.image_path_overridden:
                values['image_save_path'] = self._common_image_save_path
            scopes = self._scopes(data)
            store = scopes[1][1]
            if self._store_snapshot(store) != self._loaded_store:
                raise AccountError("Store settings changed; reload before saving")
            history = self._history_path(store, saving=True)
            # Commit cache invalidation together with the credential, before
            # any best-effort SQLite cleanup. Even X -> Y -> X starts fresh.
            if store.get("portal_token", "") != self.portal_token:
                store["_portal_rival_epoch"] = uuid4().hex
            for keys, profile in scopes:
                for key in keys:
                    profile[key] = values.pop(key)
            data.update(values)
            write_json_atomic(Path(self._config_file), data)
            self._loaded_store = self._store_snapshot(scopes[1][1])
            self._portal_history = history
            self._portal_rival_epoch = store.get("_portal_rival_epoch", "initial")
            return True
        except Exception:
            logger.error("config.json 保存失敗")
            try:
                self.load_config()
            except Exception:
                pass
            return False

    def _normalize_rival_config(self):
        """旧形式のライバル設定に enabled を補完する。"""
        normalized = []
        for rival in self.rivals if isinstance(self.rivals, list) else []:
            if not isinstance(rival, dict):
                continue
            name = str(rival.get('name', '')).strip()
            url = str(rival.get('url', '')).strip()
            if not name or not url:
                continue
            normalized.append({
                'name': name,
                'url': url,
                'enabled': rival.get('enabled', True) is not False,
            })
        self.rivals = normalized

    def _normalize_discord_rules(self):
        """Discord通知ルールを正規化し、旧単一URL設定をルールへ移行する。"""
        normalized = []
        raw_rules = self.discord_rules if isinstance(self.discord_rules, list) else []
        for idx, rule in enumerate(raw_rules):
            if not isinstance(rule, dict):
                continue
            name = str(rule.get('name', '')).strip() or f'通知ルール{idx + 1}'
            url = str(rule.get('webhook_url', '')).strip()
            if not url:
                continue
            normalized.append({
                'id': str(rule.get('id', '')).strip() or f'discord-rule-{idx + 1}',
                'name': name,
                'webhook_url': url,
                'enabled': rule.get('enabled', True) is not False,
                'updated_results_only': bool(rule.get('updated_results_only', False)),
                'level_filter_enabled': bool(rule.get('level_filter_enabled', False)),
                'levels': self._normalize_discord_levels(rule.get('levels', [])),
                'lamp_filter_enabled': bool(rule.get('lamp_filter_enabled', False)),
                'lamps': self._normalize_discord_lamps(rule.get('lamps', [])),
                'min_score': self._normalize_discord_min_score(rule.get('min_score')),
                'include_unrecognized_title': bool(
                    rule.get('include_unrecognized_title', False)
                ),
            })

        if not normalized and str(self.discord_webhook_url).strip():
            normalized.append({
                'id': 'legacy-discord-rule',
                'name': '既定の送信先',
                'webhook_url': str(self.discord_webhook_url).strip(),
                'enabled': True,
                'updated_results_only': bool(self.discord_updated_results_only),
                'level_filter_enabled': bool(self.discord_level_filter_enabled),
                'levels': self._normalize_discord_levels(self.discord_levels),
                'lamp_filter_enabled': bool(self.discord_lamp_filter_enabled),
                'lamps': self._normalize_discord_lamps(self.discord_lamps),
                'min_score': 0,
                'include_unrecognized_title': False,
            })

        self.discord_rules = normalized

    @staticmethod
    def _normalize_discord_levels(levels) -> list[int]:
        values = []
        for value in levels if isinstance(levels, list) else []:
            try:
                lv = int(value)
            except Exception:
                continue
            if 1 <= lv <= 20 and lv not in values:
                values.append(lv)
        return values or list(range(1, 21))

    @staticmethod
    def _normalize_discord_lamps(lamps) -> list[str]:
        valid = {'PUC', 'MAXXIVE', 'EXC-COMP', 'UC', 'COMP', 'PLAYED'}
        values = []
        for value in lamps if isinstance(lamps, list) else []:
            lamp = str(value)
            if lamp in valid and lamp not in values:
                values.append(lamp)
        return values or ['PUC', 'MAXXIVE', 'EXC-COMP', 'COMP', 'PLAYED']

    @staticmethod
    def _normalize_discord_min_score(value) -> int:
        try:
            return max(0, min(10_000_000, int(value or 0)))
        except Exception:
            return 0
