from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import time
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication,QTabWidget
from PySide6.QtCore import QLocale
from src.config import Config
from src.classes import detect_mode
from src.main_window import MainWindowUI
from src.config_dialog import ConfigDialog
from src.html_catalog import HtmlCatalog

app=QApplication([])
app.setStyle("Fusion")
if not QFontDatabase.families(QFontDatabase.Japanese):
    from urllib.request import urlretrieve
    urlretrieve("https://raw.githubusercontent.com/notofonts/noto-cjk/main/Sans/OTF/Japanese/NotoSansCJKjp-Regular.otf", "jp.otf")
    assert QFontDatabase.addApplicationFont("jp.otf") >= 0
    app.setFont(QFont("Noto Sans CJK JP",9))

Path('docs/assets/gui').mkdir(parents=True, exist_ok=True)
class Example(MainWindowUI):
    open_html_catalog=import_score_csv=set_game_overlay_enabled=lambda *args: None

def capture(w, name, minimum=False):
    w.show()
    app.processEvents()
    if minimum:
        w.resize(w.minimumSize())
        app.processEvents()
        assert w.size()==w.minimumSize()
    print(lang, name,w.size(),w.minimumSize())
    assert w.grab().save(f"docs/assets/gui/{lang}-{name}.png")

for lang in ['ja','en']:
    QLocale.setDefault(QLocale(lang))
    cfg=Config('docs/assets/gui/sample-not-saved.json')
    cfg.language=lang
    cfg.mobile_score_server_enabled=True
    cfg.game_overlay_enabled=True
    cfg.capture_method='spout'
    cfg.save_result_rivals=True
    w=Example(cfg)
    w.game_overlay=SimpleNamespace(user32=True)
    w.obs_manager=Mock()
    w.obs_manager.get_status.return_value=('Spout接続: Spout_OBS_Filter' if lang=='ja' else 'Spout: Spout_OBS_Filter',True)
    w.result_database=Mock()
    w.result_database.mobile_http_server.httpd.server_address=('192.168.1.20',8787)
    w.result_database.get_total_vf.return_value=19503
    w.play_count=4
    w.start_time=time.time()-138
    w.last_saved_song='---'
    w.current_mode=detect_mode.select
    w.init_ui()
    w.update_display()
    capture(w,'main',True)
    with patch('src.config_dialog.get_local_ipv4_interfaces',return_value=[]):
        settings=ConfigDialog(cfg)
    tabs=settings.findChild(QTabWidget)
    for i,name in enumerate(['mobile','results','capture','overlay','rival']):
        tabs.setCurrentIndex(i)
        capture(settings,name)
    settings.hide()
    catalog=HtmlCatalog(japanese=lang=='ja')
    capture(catalog,'catalog')
    catalog.hide()
    w.hide()
