import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, redirect_stdout
from dataclasses import replace
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import database
from main import main
from models import Article


ROOT = Path(__file__).resolve().parents[1]


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "data" / "test.sqlite3"
        self.db = database.open_database(self.path)
        self.addCleanup(self.db.close)
        self.article = Article("Новости космоса", "Описание.", "Журнал", "https://example.org/a",
                               datetime(2026, 5, 2, tzinfo=timezone.utc))

    def user(self, name="Анна"):
        database.save_user(self.db, name, ["космос", "русский язык"])
        return database.get_user(self.db, name)["id"]

    def test_schema_and_foreign_keys(self):
        self.assertTrue(self.path.exists())
        tables = self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        self.assertEqual({row[0] for row in tables}, {"users", "articles", "digests", "digest_articles",
                                                     "vk_subscriptions", "scheduled_deliveries"})
        with self.assertRaises(sqlite3.IntegrityError):
            database.save_digest(self.db, 999, "Выпуск", [])

    def test_edit_settings_and_reopen(self):
        user_id = self.user("Дарья О'Брайен")
        database.save_user(self.db, "Дарья О'Брайен", ["Наука", "базы данных"], "18:30", "vk", "123")
        with closing(database.open_database(self.path)) as reopened:
            self.assertEqual(database.get_user(reopened, "Дарья О'Брайен"),
                             dict(id=user_id, name="Дарья О'Брайен", keywords=["Наука", "базы данных"],
                                  delivery_time="18:30", channel="vk", recipient="123"))

    def test_validation_preserves_profile(self):
        self.user()
        for time, channel in [("24:01", "vk"), ("08:00", "mail")]:
            with self.assertRaises(ValueError):
                database.save_user(self.db, "Анна", ["Тест"], time, channel)
        self.assertEqual(database.get_user(self.db, "Анна")["channel"], "console")

    def test_article_fields_and_order(self):
        second = replace(self.article, url="https://example.org/b")
        digest_id = database.save_digest(self.db, self.user(), "Текст выпуска", [second, self.article])
        rows = self.db.execute("""
            SELECT a.* FROM articles a JOIN digest_articles da ON da.article_id = a.id
            WHERE da.digest_id = ? ORDER BY da.position
        """, (digest_id,)).fetchall()
        self.assertEqual([r["url"] for r in rows], [second.url, self.article.url])
        self.assertEqual((rows[1]["description"], rows[1]["source"], rows[1]["published_at"]),
                         ("Описание.", "Журнал", self.article.published.isoformat()))

    def test_shared_article_and_private_history(self):
        anna, ivan = self.user(), self.user("Иван")
        copy = replace(self.article, url=self.article.url + "?utm_source=rss#text")
        database.save_digest(self.db, anna, "Первый", [self.article, copy])
        database.save_digest(self.db, ivan, "Другой", [copy])
        database.save_digest(self.db, anna, "Пустой", [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM articles").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM digest_articles").fetchone()[0], 2)
        self.assertEqual([r["text"] for r in database.get_history(self.db, anna)], ["Пустой", "Первый"])
        self.assertEqual([r["text"] for r in database.get_history(self.db, ivan)], ["Другой"])

    def test_failed_article_rolls_back_whole_digest(self):
        user_id = self.user()
        with self.assertRaises(sqlite3.IntegrityError):
            database.save_digest(self.db, user_id, "Выпуск", [self.article, replace(
                self.article, title=None, url="https://example.org/b")])
        self.assertEqual(database.get_history(self.db, user_id), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM articles").fetchone()[0], 0)

    def run_cli(self, *args):
        # Отдельный процесс читает тот же временный файл после закрытия соединения.
        code = "from pathlib import Path; from main import main; import sys; sys.exit(main(Path(sys.argv.pop(1))))"
        return subprocess.run([sys.executable, "-c", code, str(self.path), *args], cwd=ROOT,
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"}, check=True,
                              capture_output=True, encoding="utf-8").stdout

    def test_cli_archive_survives_restart(self):
        self.user()
        extra = replace(self.article, title="Ещё о космосе", url="https://example.org/b")
        output = StringIO()
        with patch.object(sys, "argv", ["main.py", "--user", "Анна", "--limit", "1"]), redirect_stdout(output):
            with patch("sources.collect_online", return_value=([self.article, extra], [])):
                self.assertEqual(main(self.path), 0)
        digest = output.getvalue().split("\n", 1)[1].rstrip("\n")
        history = self.run_cli("--user", "Анна", "--history")
        self.assertIn(digest, history)
        self.assertIn("В дайджесте: 1", history)
        self.assertIn("русский язык", self.run_cli("--user", "Анна", "--profile", "show"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM articles").fetchone()[0], 1)

    def test_demo_isolation(self):
        user_id = self.user()
        database.save_digest(self.db, user_id, "До демонстрации", [self.article])
        self.assertIn("Кампус", self.run_cli("--user", "Анна", "--demo"))
        self.assertEqual([r["text"] for r in database.get_history(self.db, user_id)], ["До демонстрации"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM articles").fetchone()[0], 1)
        unused = self.path.with_name("unused.sqlite3")
        with patch.object(sys, "argv", ["main.py", "--demo", "спорт"]), redirect_stdout(StringIO()):
            self.assertEqual(main(unused), 0)
        self.assertFalse(unused.exists())
