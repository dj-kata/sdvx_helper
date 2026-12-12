"""曲名・難易度が確定しなかったプレーを通常の集計から分離する。"""
import io

from PIL import Image

from src.classes import clear_lamp, detect_mode, difficulty
from src.result import OneResult


class PendingResults:
    def __init__(self, results):
        self.results = results
        self.db = results.db
        self.db.execute("""CREATE TABLE IF NOT EXISTS pending_results (
            timestamp INTEGER PRIMARY KEY, jacket BLOB, diff TEXT, lamp TEXT NOT NULL,
            score INTEGER NOT NULL, exscore INTEGER, mode TEXT, image_path TEXT,
            bestscore INTEGER, bestexscore INTEGER, session_id TEXT
        )""")
        self.db.commit()

    def save(self, timestamp, data, path=None, session_id=None):
        buf = io.BytesIO()
        if data.get('jacket_img') is not None:
            data['jacket_img'].save(buf, format='PNG')
        diff = data.get('difficulty')
        self.db.execute("""INSERT OR IGNORE INTO pending_results
            (timestamp,jacket,diff,lamp,score,exscore,mode,image_path,bestscore,bestexscore,session_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (
                timestamp, buf.getvalue(), diff.name if diff else None, data['lamp'].name,
                data['score'], data.get('exscore'), (data.get('detect_mode') or detect_mode.result).name,
                str(path) if path else None, data.get('bestscore'), data.get('bestexscore'), session_id,
            ))
        self.db.commit()

    def timestamps(self):
        return [row[0] for row in self.db.execute(
            'SELECT timestamp FROM pending_results ORDER BY timestamp DESC')]

    def get(self, timestamp):
        return self.db.execute('SELECT * FROM pending_results WHERE timestamp=?', (timestamp,)).fetchone()

    def resolve(self, timestamp, songs, title=None, diff=None):
        row = self.get(timestamp)
        if row is None:
            return False
        if title is None:
            if not row['diff'] or not row['jacket']:
                return False
            diff = difficulty[row['diff']]
            with Image.open(io.BytesIO(row['jacket'])) as jacket:
                title = songs.identify_jacket(jacket, diff)
        if not title or not songs.has_chart(title, diff):
            return False
        result = OneResult(
            title, diff, clear_lamp[row['lamp']], score=row['score'], exscore=row['exscore'],
            level=songs.get_song_info(title).get_level(diff), timestamp=timestamp,
            detect_mode=detect_mode[row['mode']], image_path=row['image_path'],
            bestscore=row['bestscore'], bestexscore=row['bestexscore'],
        )
        # 登録と保留解除は同一トランザクション。既に画像から取り込んだプレーも重複させない。
        with self.results._mobile_api_lock:
            try:
                added = self.results.add(result, commit=False)
                if not added and result not in self.results.results:
                    return False
                self.db.execute('DELETE FROM pending_results WHERE timestamp=?', (timestamp,))
                self.db.commit()
            except Exception:
                self.db.rollback()
                self.results.load()
                raise
            if added:
                self.results.results.sort(key=lambda item: item.timestamp)
                chart = self.results._results_by_chart.get(result.chart_id, [])
                chart.sort(key=lambda item: item.timestamp)
                if row['session_id']:
                    self.results.update_session_result_image(row['session_id'], result)
        return True
