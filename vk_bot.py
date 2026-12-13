"""Личные диалоги NewsAgent через VK Bots Long Poll."""

import hashlib
import json
import os
import sqlite3
import time
from collections import deque
from contextlib import closing
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

import database
from agents import CollectionAgent, CollectionError, CoordinatorAgent, DigestAgent
from text_processing import queries
from schedule import DailySchedule, DeliveryRejected, set_delivery_time


GET = "Получить дайджест"
EDIT = "Изменить темы"
TIME = "Рассылка"
OFF = "Отключить рассылку"
HELP = "Помощь"
TIME_PROMPT = "Напишите время по Москве в формате Ч:ММ или ЧЧ:ММ. Например, 9:00 или 09:00."
TOPICS_PROMPT = "Напишите интересующие темы через запятую. Например: космос, наука, технологии."
HELP_TEXT = (
    "NewsAgent · Как пользоваться\n\n"
    "Получить дайджест — свежие новости по вашим темам.\n"
    "Изменить темы — новый список интересов через запятую.\n"
    "Рассылка — ежедневный выпуск в выбранное время по Москве.\n\n"
    "Рассылка работает, пока бот запущен. Для отмены напишите «Отключить рассылку»."
)
PROMPT = (
    "👋 Привет! Я NewsAgent. Собираю новости по вашим интересам и присылаю короткую подборку со ссылками.\n\n"
    + TOPICS_PROMPT
)
KEYBOARD = json.dumps({"one_time": False, "buttons": [
    [{"action": {"type": "text", "label": label}, "color": color} for label, color in row]
    for row in [[(GET, "primary")], [(EDIT, "secondary"), (TIME, "secondary")], [(HELP, "secondary")]]
]}, ensure_ascii=False)


class VkError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(f"ВК вернул код ошибки {code}.")


def api(method, token, **params):
    body = urlencode(dict(params, access_token=token, v="5.199")).encode()
    with urlopen("https://api.vk.com/method/" + method, data=body, timeout=35) as response:
        data = json.load(response)
    if "error" in data:
        raise VkError(data["error"]["error_code"])
    return data["response"]


def parts(text, limit=3500):
    while len(text) > limit:
        block_end = text.rfind("\n\n", 0, limit)
        if block_end >= limit // 2:
            end = block_end + 2
        else:
            line_end = text.rfind("\n", 0, limit)
            end = line_end + 1 if line_end > 0 else limit
        yield text[:end]
        text = text[end:]
    if text:
        yield text


def send(token, peer, event_id, text):
    for index, part in enumerate(parts(text)):
        key = f"{peer}:{event_id}:{index}".encode()
        random_id = int.from_bytes(hashlib.sha256(key).digest()[:4], "big") & 0x7fffffff
        for attempt in range(3):
            try:
                api("messages.send", token, peer_id=peer, message=part,
                    random_id=random_id or 1, keyboard=KEYBOARD)
                break
            except VkError as error:
                if error.code != 6 or attempt == 2:
                    raise
            except (OSError, HTTPException):
                if attempt == 2:
                    raise
            time.sleep(attempt + 1)


class Conversation:
    def __init__(self, db, coordinator):
        self.db = db
        self.coordinator = coordinator
        self.waiting = set()
        self.waiting_time = set()

    def reply(self, peer, text):
        command = text.strip().casefold()
        row = self.db.execute("SELECT name FROM users WHERE channel='vk' AND recipient=? ORDER BY id LIMIT 1",
                              (str(peer),)).fetchone()
        user = database.get_user(self.db, row["name"]) if row else None
        if not command:
            return None
        if command in (HELP.casefold(), "/help"):
            return HELP_TEXT
        if command == OFF.casefold():
            self.waiting_time.discard(peer)
            if user:
                with self.db:
                    self.db.execute("DELETE FROM vk_subscriptions WHERE user_id = ?", (user["id"],))
            return "Автоматическая рассылка отключена."
        if command == TIME.casefold():
            if not user:
                self.waiting.add(peer)
                return PROMPT
            self.waiting.discard(peer)
            self.waiting_time.add(peer)
            active = self.db.execute(
                "SELECT 1 FROM vk_subscriptions WHERE user_id = ? AND peer = ?",
                (user["id"], str(peer)),
            ).fetchone()
            status = f"Ежедневно в {user['delivery_time']} по Москве." if active else "Рассылка выключена."
            return f"Рассылка · Настройки\n{status}\n\n{TIME_PROMPT}"
        if command in ("начать", "start", "/start", EDIT.casefold()):
            self.waiting_time.discard(peer)
            self.waiting.add(peer)
            if command == EDIT.casefold() and user:
                saved_topics = ", ".join(user["keywords"])
                return f"Ваши темы: {saved_topics}\n\n{TOPICS_PROMPT}"
            return PROMPT
        if command == GET.casefold():
            if not user:
                self.waiting.add(peer)
                return PROMPT
            try:
                result = self.coordinator.prepare(user["keywords"])
            except (OSError, CollectionError, ValueError):
                return "Сейчас не удалось собрать новости. Попробуйте позже."
            database.save_digest(self.db, user["id"], result.text, [item.article for item in result.items])
            return result.text
        if peer in self.waiting_time and user:
            try:
                delivery_time = set_delivery_time(self.db, user["id"], command)
            except ValueError:
                return TIME_PROMPT
            self.waiting_time.discard(peer)
            return (f"Ежедневная рассылка включена: ежедневно в {delivery_time} по Москве.\n"
                    "Чтобы отменить её, напишите «Отключить рассылку».")
        if peer in self.waiting:
            topics = [word.strip() for word in text.split(",") if word.strip()]
            if not topics or len(text) > 500 or not all(queries([word]) for word in topics):
                return "Введите слова или фразы через запятую, до 500 символов."
            if user:
                database.save_user(self.db, user["name"], topics, user["delivery_time"], "vk",
                                   str(peer), user_id=user["id"])
            else:
                name = f"ВК {peer}"
                while database.get_user(self.db, name):
                    name += " (бот)"
                database.save_user(self.db, name, topics, channel="vk", recipient=str(peer), create_only=True)
            self.waiting.discard(peer)
            return ("Темы сохранены\n" + ", ".join(topics)
                    + "\n\nНажмите «Получить дайджест», чтобы посмотреть подборку.")
        return "Напишите «Начать» или «Помощь», либо выберите команду на клавиатуре."


def listen(group, token, conversation, schedule=None):
    server = None
    recent = deque(maxlen=512)
    while True:
        try:
            if server is None:
                server = api("groups.getLongPollServer", token, group_id=group)
            query = urlencode(dict(act="a_check", key=server["key"], ts=server["ts"], wait=25))
            with urlopen(server["server"] + "?" + query, timeout=35) as response:
                batch = json.load(response)
            if batch.get("failed") in (2, 3):
                server = None
                continue
            if batch.get("failed") == 1:
                server["ts"] = batch["ts"]
                continue
            for event in batch.get("updates", []):
                if event.get("type") != "message_new":
                    continue
                msg = event.get("object", {}).get("message", {})
                peer = msg.get("peer_id")
                event_id = msg.get("conversation_message_id")
                if (not isinstance(peer, int) or peer <= 0 or peer != msg.get("from_id")
                        or msg.get("out") or not isinstance(event_id, int)):
                    continue
                text = msg.get("text") or ""
                if not isinstance(text, str) or not text.strip():
                    continue
                key = (peer, event_id)
                if key in recent:
                    continue
                try:
                    reply = conversation.reply(peer, text)
                except sqlite3.Error:
                    reply = "База профилей временно недоступна. Попробуйте позже."
                recent.append(key)
                try:
                    send(token, peer, key[1], reply)
                except (VkError, OSError, HTTPException, ValueError):
                    print("Сообщение не удалось подтвердить. Проверьте доступ сообщества к диалогу.", flush=True)
            server["ts"] = batch["ts"]
            if schedule:
                try:
                    schedule.check()
                except sqlite3.Error:
                    print("Рассылка: база временно недоступна.", flush=True)
        except VkError as error:
            if error.code not in (6, 9, 10):
                raise
            print("ВК временно не принимает запросы. Повтор через пять секунд.", flush=True)
            time.sleep(5)
        except (OSError, HTTPException, ValueError):
            print("Связь с ВК прервана. Повтор через пять секунд.", flush=True)
            time.sleep(5)


def send_scheduled(token, peer, key, text):
    try:
        send(token, peer, key, text)
    except VkError as error:
        if error.code in (6, 9, 10):
            raise OSError("Временная ошибка VK API.") from error
        raise DeliveryRejected() from error


def main():
    group = os.getenv("VK_GROUP_ID", "").strip()
    token = os.getenv("VK_GROUP_TOKEN", "").strip()
    if not group.isdecimal() or int(group) <= 0 or not token:
        print("Для запуска задайте VK_GROUP_ID и VK_GROUP_TOKEN в локальном окружении.")
        return 1
    try:
        with closing(database.open_database()) as db:
            collector = CollectionAgent(Path(__file__).with_name("sources.json"), online=True)
            coordinator = CoordinatorAgent(collector, builder=DigestAgent(for_vk=True))
            schedule = DailySchedule(db, coordinator,
                                     lambda peer, key, text: send_scheduled(token, peer, key, text))
            print("NewsAgent запущен. Бот ждёт сообщения и проверяет расписание.", flush=True)
            listen(group, token, Conversation(db, coordinator), schedule)
    except VkError as error:
        print(error, "Проверьте ключ и настройки Bots Long Poll.")
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
