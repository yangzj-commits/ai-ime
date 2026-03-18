"""
Persistent storage layer — v3.7

新增：
  - delete_sentence(row_id): 删除单条训练句子
  - get_history_page(offset, limit, lang_filter, search): 分页查询历史记录
"""

import os
import sqlite3
from typing import List, Optional, Tuple


class TextStorage:
    """Persistent storage for typing history and N-gram statistics."""

    def __init__(self, db_path: str = "ime_demo.db"):
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._init_db()
        self._migrate()

    # ── Schema ────────────────────────────────────────────────────

    def _init_db(self):
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS text_history (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                text       TEXT    NOT NULL,
                language   TEXT    NOT NULL DEFAULT 'en',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                trained_at DATETIME DEFAULT NULL
            );

            CREATE TABLE IF NOT EXISTS ngram_stats (
                ngram      TEXT    NOT NULL,
                next_token TEXT    NOT NULL,
                language   TEXT    NOT NULL DEFAULT 'en',
                count      INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (ngram, next_token, language)
            );

            CREATE INDEX IF NOT EXISTS idx_ngram_lang
                ON ngram_stats (ngram, language);

            CREATE TABLE IF NOT EXISTS app_settings (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
        """)
        self.conn.commit()

    def _migrate(self):
        cursor = self.conn.execute("PRAGMA table_info(text_history)")
        columns = {row[1] for row in cursor.fetchall()}
        if "trained_at" not in columns:
            self.conn.execute(
                "ALTER TABLE text_history ADD COLUMN trained_at DATETIME DEFAULT NULL"
            )
            self.conn.commit()

    # ── Writing ───────────────────────────────────────────────────

    def save_text(self, text: str, language: str = "en") -> Optional[int]:
        text = text.strip()
        if len(text) < 2:
            return None
        cursor = self.conn.execute(
            "INSERT INTO text_history (text, language) VALUES (?, ?)",
            (text, language),
        )
        self.conn.commit()
        return cursor.lastrowid

    def mark_trained(self, row_id: int) -> None:
        if row_id is None:
            return
        self.conn.execute(
            "UPDATE text_history SET trained_at = CURRENT_TIMESTAMP WHERE id = ?",
            (row_id,),
        )
        self.conn.commit()

    def upsert_ngram(self, ngram: str, next_token: str, language: str = "en") -> None:
        self.conn.execute(
            """
            INSERT INTO ngram_stats (ngram, next_token, language, count)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(ngram, next_token, language)
            DO UPDATE SET count = count + 1
            """,
            (ngram, next_token, language),
        )

    def commit(self):
        self.conn.commit()

    # ── Reading ───────────────────────────────────────────────────

    def get_ngram_predictions(
        self, ngram: str, language: str = "en", limit: int = 5
    ) -> List[Tuple[str, int]]:
        cursor = self.conn.execute(
            """
            SELECT next_token, count
            FROM   ngram_stats
            WHERE  ngram = ? AND language = ?
            ORDER  BY count DESC
            LIMIT  ?
            """,
            (ngram, language, limit),
        )
        return cursor.fetchall()

    def get_all_ngrams(self) -> List[Tuple[str, str, str, int]]:
        cursor = self.conn.execute(
            "SELECT ngram, next_token, language, count FROM ngram_stats"
        )
        return cursor.fetchall()

    def get_history_page(
        self,
        offset:      int = 0,
        limit:       int = 50,
        lang_filter: str = "all",   # "all" | "en" | "zh"
        search:      str = "",
    ) -> Tuple[List[Tuple], int]:
        """
        Return a page of text_history rows and the total matching count.

        Returns:
            (rows, total_count)
            rows: list of (id, language, text, created_at, trained_at)
        """
        where_parts = []
        params      = []

        if lang_filter in ("en", "zh"):
            where_parts.append("language = ?")
            params.append(lang_filter)

        if search.strip():
            where_parts.append("text LIKE ?")
            params.append(f"%{search.strip()}%")

        where_clause = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""

        total = self.conn.execute(
            f"SELECT COUNT(*) FROM text_history {where_clause}",
            params,
        ).fetchone()[0]

        rows = self.conn.execute(
            f"""
            SELECT id, language, text, created_at, trained_at
            FROM   text_history
            {where_clause}
            ORDER  BY id DESC
            LIMIT  ? OFFSET ?
            """,
            params + [limit, offset],
        ).fetchall()

        return rows, total

    def delete_sentence(self, row_id: int) -> None:
        """Delete a single sentence from text_history by id."""
        self.conn.execute(
            "DELETE FROM text_history WHERE id = ?", (row_id,)
        )
        self.conn.commit()

    def delete_sentences_bulk(self, row_ids: List[int]) -> int:
        """Delete multiple sentences at once. Returns number deleted."""
        if not row_ids:
            return 0
        placeholders = ",".join("?" * len(row_ids))
        cursor = self.conn.execute(
            f"DELETE FROM text_history WHERE id IN ({placeholders})",
            row_ids,
        )
        self.conn.commit()
        return cursor.rowcount

    def get_stats(self) -> dict:
        total  = self.conn.execute("SELECT COUNT(*) FROM text_history").fetchone()[0]
        en     = self.conn.execute(
            "SELECT COUNT(*) FROM text_history WHERE language='en'"
        ).fetchone()[0]
        zh     = self.conn.execute(
            "SELECT COUNT(*) FROM text_history WHERE language='zh'"
        ).fetchone()[0]
        ngrams = self.conn.execute("SELECT COUNT(*) FROM ngram_stats").fetchone()[0]
        try:
            size_kb = int(os.path.getsize(self.db_path) / 1024)
        except OSError:
            size_kb = 0
        return {
            "total":   total,
            "en":      en,
            "zh":      zh,
            "ngrams":  ngrams,
            "size_kb": size_kb,
        }

    # ── app_settings ──────────────────────────────────────────────

    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self.conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (key,)
        ).fetchone()
        return row[0] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO app_settings (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.conn.commit()

    # ── Maintenance ───────────────────────────────────────────────

    def cleanup_old_history(self, days: int = 30) -> int:
        cursor = self.conn.execute(
            """
            DELETE FROM text_history
            WHERE trained_at IS NOT NULL
              AND created_at < datetime('now', ? || ' days')
            """,
            (f"-{days}",),
        )
        self.conn.commit()
        return cursor.rowcount

    def apply_ngram_decay(
        self, factor: float = 0.85, min_count: int = 1
    ) -> Tuple[int, int]:
        cursor_upd = self.conn.execute(
            "UPDATE ngram_stats SET count = CAST(ROUND(count * ?) AS INTEGER)",
            (factor,),
        )
        cursor_del = self.conn.execute(
            "DELETE FROM ngram_stats WHERE count < ?",
            (min_count,),
        )
        self.conn.commit()
        return cursor_upd.rowcount, cursor_del.rowcount

    def vacuum(self) -> None:
        self.conn.execute("VACUUM")

    def clear(self):
        self.conn.executescript(
            "DELETE FROM text_history; DELETE FROM ngram_stats;"
        )
        self.conn.commit()

    def close(self):
        self.conn.close()
