"""Ежедневные выпуски ВК для пользователей, включивших рассылку в диалоге."""

import json
import re
from datetime import datetime, timedelta, timezone
from http.client import HTTPException

from agents import CollectionError
from database import insert_digest


MOSCOW = timezone(timedelta(hours=3), "МСК")
RETRY = timedelta(minutes=5)


class DeliveryRejected(Exception):
    """ВК окончательно отклонил отправку, например получатель запретил сообщения."""


def set_delivery_time(db, user_id, value):
    if not re.fullmatch(r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]", value):
        raise ValueError("Введите время в формате Ч:ММ или ЧЧ:ММ.")
    value = value.zfill(5)
    with db:
        db.execute("UPDATE users SET delivery_time = ? WHERE id = ?", (value, user_id))
        db.execute("""
            INSERT INTO vk_subscriptions(user_id, peer)
            SELECT id, recipient FROM users WHERE id = ? AND channel = 'vk'
            ON CONFLICT(user_id) DO UPDATE SET peer = excluded.peer
        """, (user_id,))
    return value


class DailySchedule:
    def __init__(self, db, coordinator, send):
        self.db = db
        self.coordinator = coordinator
        self.send = send
        self.last_minute = None
        self.source_retry = {}

    def check(self, now=None):
        now = (now or datetime.now(MOSCOW)).astimezone(MOSCOW)
        minute = now.replace(second=0, microsecond=0)
        if self.last_minute == minute:
            return
        self.last_minute = minute
        day = now.date().isoformat()
        readers = self.db.execute("""
            SELECT u.* FROM users AS u JOIN vk_subscriptions AS s ON s.user_id = u.id
            WHERE u.channel = 'vk' AND u.recipient = s.peer AND u.delivery_time <= ?
        """, (now.strftime("%H:%M"),)).fetchall()
        for user in readers:
            peer = user["recipient"]
            if peer.isdecimal() and 0 < int(peer) < 2_000_000_000:
                self.deliver(user, int(peer), day, now)

    def deliver(self, user, peer, day, now):
        user_id = user["id"]
        row = self.db.execute("""
            SELECT s.status, d.text FROM scheduled_deliveries AS s
            JOIN digests AS d ON d.id = s.digest_id WHERE s.user_id = ? AND s.day = ?
        """, (user_id, day)).fetchone()
        if row is not None and row["status"] != "pending":
            return
        clock = now.isoformat()
        next_attempt = (now + RETRY).isoformat()
        if row is None:
            if self.source_retry.get(user_id, now) > now:
                return
            try:
                result = self.coordinator.prepare(json.loads(user["keywords"]))
            except (CollectionError, OSError, ValueError):
                self.source_retry[user_id] = now + RETRY
                print("Рассылка: источники временно недоступны.", flush=True)
                return
            self.source_retry.pop(user_id, None)
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                exists = self.db.execute("""
                    SELECT 1 FROM scheduled_deliveries WHERE user_id = ? AND day = ?
                """, (user_id, day)).fetchone()
                if exists:
                    return
                digest_id = insert_digest(self.db, user_id, result.text,
                                          [item.article for item in result.items])
                self.db.execute("""
                    INSERT INTO scheduled_deliveries
                    VALUES (?, ?, ?, ?, 'pending', ?)
                """, (user_id, day, peer, digest_id, clock))
            text = result.text
        else:
            text = row["text"]
        with self.db:
            claim = self.db.execute("""
                UPDATE scheduled_deliveries SET next_attempt = ?
                WHERE user_id = ? AND day = ? AND peer = ? AND status = 'pending'
                  AND next_attempt <= ?
                  AND EXISTS (
                      SELECT 1 FROM vk_subscriptions WHERE user_id = ? AND peer = ?
                  )
            """, (next_attempt, user_id, day, peer, clock, user_id, str(peer)))
        if not claim.rowcount:
            return
        try:
            self.send(peer, f"daily:{user_id}:{day}", text)
        except (OSError, HTTPException, ValueError):
            print("Рассылка: повтор отправки не раньше чем через пять минут.", flush=True)
            return
        except DeliveryRejected:
            status = "failed"
            print("Рассылка: ВК отклонил отправку.", flush=True)
        else:
            status = "sent"
        with self.db:
            self.db.execute("""
                UPDATE scheduled_deliveries SET status = ? WHERE user_id = ? AND day = ?
            """, (status, user_id, day))
