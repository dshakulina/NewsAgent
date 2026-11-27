import json
import unittest
from argparse import Namespace
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from database import get_history, get_user, open_database
from vk_bot import Conversation, EDIT, GET, PROMPT, listen, parts, send


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.db = open_database(Path(":memory:"))
        self.addCleanup(self.db.close)
        self.coordinator = Mock()
        self.coordinator.prepare.return_value = Namespace(text="Текст выпуска", items=[])
        self.chat = Conversation(self.db, self.coordinator)

    def test_full_conversation_and_restart(self):
        self.assertEqual(self.chat.reply(101, "Начать"), PROMPT)
        self.chat.reply(101, "космос, наука")
        self.chat = Conversation(self.db, self.coordinator)
        self.assertEqual(self.chat.reply(101, GET), "Текст выпуска")
        user = get_user(self.db, "ВК 101")
        self.assertEqual(user["keywords"], ["космос", "наука"])
        self.assertEqual(get_history(self.db, user["id"])[0]["text"], "Текст выпуска")
        self.chat.reply(101, EDIT)
        self.chat.reply(101, "спорт")
        self.assertEqual(get_user(self.db, "ВК 101")["keywords"], ["спорт"])

    def test_two_readers_and_invalid_topics(self):
        self.chat.reply(101, "Начать")
        self.chat.reply(101, ",")
        self.assertIsNone(get_user(self.db, "ВК 101"))
        self.chat.reply(102, "технологии")
        self.assertIsNone(get_user(self.db, "ВК 102"))
        self.assertEqual(self.chat.reply(102, GET), PROMPT)

    def test_feed_failure(self):
        self.chat.reply(101, "Начать")
        self.chat.reply(101, "космос")
        self.coordinator.prepare.side_effect = ValueError("ошибка")
        self.assertIn("позже", self.chat.reply(101, GET))
        self.assertFalse(get_history(self.db, get_user(self.db, "ВК 101")["id"]))

    def test_chunks_and_retry(self):
        text = "Новости\n" * 1200
        chunks = list(parts(text))
        self.assertEqual("".join(chunks), text)
        self.assertLessEqual(max(map(len, chunks)), 3500)
        with patch("vk_bot.api", side_effect=[OSError()] + [1]*len(chunks)) as api, patch("vk_bot.time.sleep"):
            send("test", 101, 7, text)
            self.assertEqual(api.call_args_list[0], api.call_args_list[1])
            self.assertEqual(api.call_args.kwargs["peer_id"], 101)

    def test_poll_filters_and_repeated_event(self):
        msg = dict(peer_id=101, from_id=101, conversation_message_id=8, text="Начать")
        def event(message):
            return {"type": "message_new", "object": {"message": message}}
        batch = {"ts": "2", "updates": [event(msg), event(msg), event(dict(msg, peer_id=2000000001))]}
        server = {"key":"test","server":"https://example.org","ts":"1"}
        with patch("vk_bot.api", return_value=server), patch("vk_bot.send") as send_reply, patch(
                "vk_bot.urlopen", side_effect=[BytesIO(json.dumps(batch).encode()), KeyboardInterrupt()]):
            with self.assertRaises(KeyboardInterrupt):
                listen("1", "test", self.chat)
        send_reply.assert_called_once_with("test", 101, 8, PROMPT)
