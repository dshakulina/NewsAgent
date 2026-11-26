import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

import database
from models import Article


APP = Path(__file__).resolve().parents[1] / "app.py"


class WebTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "web.sqlite3"
        open_database = database.open_database
        mock = patch("database.open_database", side_effect=lambda: open_database(self.path))
        mock.start()
        self.addCleanup(mock.stop)
        self.app = AppTest.from_file(str(APP)).run()

    def test_demo_no_history_and_navigation(self):
        app = self.app
        app.toggle[0].set_value(True)
        app.button[0].click().run()
        self.assertEqual(len(app.session_state["release"][3].items), 2)
        app.radio[0].set_value("О программе").run()
        app.radio[0].set_value("Дайджест").run()
        self.assertIn("Учебный выпуск", [s.value for s in app.subheader])
        with closing(database.open_database()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM digests").fetchone()[0], 0)

    def test_online_single_save_and_history(self):
        row = Article("Космос", "Описание.", "Издание", "https://example.org/a", datetime.now(timezone.utc))
        with patch("sources.collect_online", return_value=([row], [])) as collect:
            self.app.button[0].click().run()
            self.app.run()
            self.app.radio[0].set_value("История").run()
            collect.assert_called_once()
        self.assertFalse(self.app.exception)
        self.assertIn("Описание.", self.app.text[0].value)
        with closing(database.open_database()) as db:
            self.assertEqual(len(database.get_history(db, database.get_user(db, "Личный")["id"])), 1)

    def test_invalid_input_and_source_failure(self):
        self.app.text_input[0].set_value(" , ")
        self.app.button[0].click().run()
        self.assertIn("Введите темы", self.app.error[0].value)
        with patch("sources.collect_online", side_effect=ValueError("private-detail")):
            self.app.text_input[0].set_value("спорт")
            self.app.button[0].click().run()
        self.assertIn("Не удалось получить", self.app.error[0].value)
        self.assertNotIn("private-detail", self.app.error[0].value)

    def test_database_error(self):
        with patch("database.open_database", side_effect=sqlite3.OperationalError("private-detail")):
            self.app.run()
        self.assertIn("База данных недоступна", self.app.error[0].value)
        self.assertFalse(self.app.exception)

    def test_empty_release(self):
        self.app.toggle[0].set_value(True)
        self.app.text_input[0].set_value("вулканология")
        self.app.button[0].click().run()
        self.assertEqual(self.app.session_state["release"][3].items, [])
        self.assertIn("новостей нет", self.app.info[0].value)

    def test_create_and_rename_profile(self):
        app = self.app
        app.radio[0].set_value("Настройки").run()
        app.text_input[0].set_value("Анна")
        app.text_input[1].set_value("космос")
        app.button[0].click().run()
        self.assertFalse(app.exception)
        with closing(database.open_database()) as db:
            first = database.get_user(db, "Анна")
        app.text_input[0].set_value("Нина")
        app.text_input[1].set_value("спорт, технологии")
        app.button[0].click().run()
        with closing(database.open_database()) as db:
            updated = database.get_user(db, "Нина")
            self.assertEqual(updated["id"], first["id"])
            self.assertEqual(updated["keywords"], ["спорт", "технологии"])
            self.assertIsNone(database.get_user(db, "Анна"))
