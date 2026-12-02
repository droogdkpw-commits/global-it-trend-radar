"""Global IT Trend Radar — слой базы данных (SQLite).

Хранит собранные посты и результаты ИИ-анализа трендов
(заголовок, резюме и рекомендация для бизнеса).
Реализовано на stdlib `sqlite3` — без внешних зависимостей.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "trends.db"


def get_connection() -> sqlite3.Connection:
    """Открыть соединение с БД (создаст файл при необходимости)."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    row = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(r["name"] == column for r in row)


def init_db() -> None:
    """Создать таблицы (и мигрировать старую схему при необходимости)."""
    conn = get_connection()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS posts (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                source      TEXT    NOT NULL,
                title       TEXT    NOT NULL,
                url         TEXT,
                timestamp   REAL    NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_posts_timestamp ON posts (timestamp);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_posts_url ON posts (url);

            CREATE TABLE IF NOT EXISTS trends (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                rank        INTEGER NOT NULL,
                title       TEXT    NOT NULL,
                summary     TEXT,
                recommendation TEXT,
                created_at  REAL    NOT NULL
            );
            """
        )
        # Миграция: если trends создана по старой схеме — добавить recommendation.
        if not _column_exists(conn, "trends", "recommendation"):
            conn.execute("ALTER TABLE trends ADD COLUMN recommendation TEXT")
        conn.commit()
    finally:
        conn.close()


def insert_post(source: str, title: str, url: str, timestamp: float) -> int:
    """Сохранить пост. Возвращает id вставленной строки."""
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO posts (source, title, url, timestamp) VALUES (?, ?, ?, ?)",
            (source, title, url, timestamp),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def insert_posts(posts: list[dict]) -> int:
    """Массовая вставка постов. Возвращает количество добавленных."""
    if not posts:
        return 0
    conn = get_connection()
    try:
        before = conn.execute("SELECT COUNT(*) AS c FROM posts").fetchone()["c"]
        conn.executemany(
            "INSERT OR IGNORE INTO posts (source, title, url, timestamp) "
            "VALUES (:source, :title, :url, :timestamp)",
            posts,
        )
        conn.commit()
        after = conn.execute("SELECT COUNT(*) AS c FROM posts").fetchone()["c"]
        return int(after - before)
    finally:
        conn.close()


def get_posts(limit: int = 100) -> list[dict]:
    """Последние посты (свежие сверху)."""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT id, source, title, url, timestamp FROM posts ORDER BY timestamp DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_recent_titles_with_source(limit: int = 150) -> list[str]:
    """Заголовки с префиксом источника: «[github] title» — для контекста ИИ."""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT source, title FROM posts ORDER BY timestamp DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [f"[{r['source']}] {r['title']}" for r in rows]
    finally:
        conn.close()


def save_trends(trends: list[dict]) -> int:
    """Перезаписать тренды (удалить старые, вставить новые с рекомендациями)."""
    conn = get_connection()
    try:
        conn.execute("DELETE FROM trends")
        now = datetime.now(timezone.utc).timestamp()
        for rank, t in enumerate(trends, start=1):
            conn.execute(
                "INSERT INTO trends (rank, title, summary, recommendation, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (rank, t.get("title", ""), t.get("summary", ""), t.get("recommendation", ""), now),
            )
        conn.commit()
        return len(trends)
    finally:
        conn.close()


def get_trends() -> list[dict]:
    """Получить сохранённые тренды (по рангу)."""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT rank, title, summary, recommendation, created_at "
            "FROM trends ORDER BY rank ASC"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def count_posts() -> int:
    conn = get_connection()
    try:
        return int(conn.execute("SELECT COUNT(*) AS c FROM posts").fetchone()["c"])
    finally:
        conn.close()
