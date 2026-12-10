"""Профили и история NewsAgent. Все изменения выпуска сохраняются одной транзакцией."""

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from models import Article
from text_processing import comparison_url, queries


DB_PATH = Path(__file__).resolve().parent / "data" / "newsagent.sqlite3"
DEFAULT_USER = "Личный"


def open_database(path: Path = DB_PATH) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                keywords TEXT NOT NULL DEFAULT '[]',
                delivery_time TEXT NOT NULL DEFAULT '09:00',
                channel TEXT NOT NULL DEFAULT 'console' CHECK(channel IN ('console','vk')),
                recipient TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS articles (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                url TEXT NOT NULL,
                normalized_url TEXT NOT NULL UNIQUE,
                source TEXT NOT NULL,
                published_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS digests (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id),
                created_at TEXT NOT NULL,
                text TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS digests_by_user ON digests(user_id, created_at, id);
            CREATE TABLE IF NOT EXISTS vk_subscriptions (
                user_id INTEGER PRIMARY KEY REFERENCES users(id),
                peer TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scheduled_deliveries (
                user_id INTEGER NOT NULL REFERENCES users(id),
                day TEXT NOT NULL,
                peer INTEGER NOT NULL,
                digest_id INTEGER NOT NULL REFERENCES digests(id),
                status TEXT NOT NULL CHECK(status IN ('pending','sent','failed')),
                next_attempt TEXT NOT NULL,
                PRIMARY KEY(user_id, day)
            );
            CREATE TABLE IF NOT EXISTS digest_articles (
                digest_id INTEGER NOT NULL REFERENCES digests(id),
                article_id INTEGER NOT NULL REFERENCES articles(id),
                position INTEGER NOT NULL CHECK(position > 0),
                PRIMARY KEY(digest_id, article_id),
                UNIQUE(digest_id, position)
            );
        """)
    except sqlite3.Error:
        db.close()
        raise
    return db


def list_users(db) -> list[str]:
    return [row["name"] for row in db.execute("SELECT name FROM users ORDER BY name")]


def get_user(db, name: str) -> dict | None:
    row = db.execute("SELECT * FROM users WHERE name = ?", (name.strip(),)).fetchone()
    if row is None:
        return None
    user = dict(row)
    user["keywords"] = json.loads(user["keywords"])
    if user["channel"] not in ("console", "vk"):
        user["channel"] = "console"
    return user


def save_user(db, name: str, keywords: list[str], delivery_time: str = "09:00",
              channel: str = "console", recipient: str = "", *, user_id: int | None = None,
              create_only: bool = False) -> None:
    name = name.strip()
    topics = [word.strip() for word in keywords if word.strip()]
    if not name or not topics or not all(queries([topic]) for topic in topics):
        raise ValueError("Укажите имя и темы, содержащие слова.")
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", delivery_time):
        raise ValueError("Укажите время в формате ЧЧ:ММ от 00:00 до 23:59.")
    if channel not in ("console", "vk"):
        raise ValueError("Каналы доставки: console, vk.")
    with db:
        values = (name, json.dumps(topics, ensure_ascii=False), delivery_time, channel, recipient.strip())
        if user_id is not None:
            updated = db.execute("""UPDATE users SET name=?, keywords=?, delivery_time=?,
                                    channel=?, recipient=? WHERE id=?""", (*values, user_id))
            if not updated.rowcount:
                raise ValueError("Профиль больше недоступен.")
            return
        sql = "INSERT INTO users(name, keywords, delivery_time, channel, recipient) VALUES (?, ?, ?, ?, ?)"
        if not create_only:
            sql += """
            ON CONFLICT(name) DO UPDATE SET keywords = excluded.keywords,
                delivery_time = excluded.delivery_time, channel = excluded.channel,
                recipient = excluded.recipient
            """
        db.execute(sql, values)


def default_user(db, keywords: list[str]) -> dict:
    # Первый обычный запуск создаёт личный профиль. Разовые запросы его не меняют.
    with db:
        db.execute("INSERT INTO users(name, keywords) VALUES (?, ?) ON CONFLICT(name) DO NOTHING",
                   (DEFAULT_USER, json.dumps(keywords, ensure_ascii=False)))
    return get_user(db, DEFAULT_USER)


def save_digest(db, user_id: int, text: str, articles: list[Article]) -> int:
    with db:
        return insert_digest(db, user_id, text, articles)


def insert_digest(db, user_id: int, text: str, articles: list[Article]) -> int:
    """Записывает выпуск внутри транзакции вызывающего кода."""
    cursor = db.execute("INSERT INTO digests(user_id, created_at, text) VALUES (?, ?, ?)",
                        (user_id, datetime.now(timezone.utc).isoformat(), text))
    digest_id = cursor.lastrowid
    for position, article in enumerate(articles, 1):
        url_key = comparison_url(article.url)
        db.execute("""
            INSERT INTO articles(title, description, url, normalized_url, source, published_at)
            VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(normalized_url) DO NOTHING
        """, (article.title, article.text, article.url, url_key, article.source,
              article.published.astimezone(timezone.utc).isoformat()))
        db.execute("""
            INSERT INTO digest_articles(digest_id, article_id, position)
            SELECT ?, id, ? FROM articles WHERE normalized_url = ?
            ON CONFLICT(digest_id, article_id) DO NOTHING
        """, (digest_id, position, url_key))
    return digest_id


def get_history(db, user_id: int) -> list[dict]:
    rows = db.execute("""
        SELECT id, created_at, text FROM digests WHERE user_id = ?
        ORDER BY created_at DESC, id DESC
    """, (user_id,))
    return [dict(row) for row in rows]
