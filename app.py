"""Локальный веб-интерфейс NewsAgent."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, time
from pathlib import Path

import streamlit as st

import database
from agents import CollectionAgent, CollectionError, CoordinatorAgent
from text_processing import queries


ROOT = Path(__file__).resolve().parent
CHANNELS = {"console": "Консоль", "vk": "ВК Мессенджер", "telegram": "Telegram"}


def download(text, filename):
    st.download_button("Скачать TXT", text.encode("utf-8"), file_name=filename,
                       mime="text/plain; charset=utf-8", on_click="ignore", icon=":material/download:")


def digest_page(db, user):
    user_id = user["id"] if user else None
    topics = ", ".join(user["keywords"]) if user else "робототехника, космос"
    with st.form(f"digest_{user_id}"):
        entered = st.text_input("Темы через запятую", topics, key=f"topics_{user_id}_{topics}")
        left, right = st.columns(2)
        hours = left.number_input("Период сбора, часы", 1, 8760, 24)
        limit = right.number_input("Публикаций в выпуске", 1, 100, 10)
        demo = st.toggle("Демонстрационный режим", help="Учебные новости из файла. Выпуск не сохраняется.")
        submitted = st.form_submit_button("Сформировать дайджест", type="primary")

    if submitted:
        keywords = [word.strip() for word in entered.split(",") if word.strip()]
        if not keywords or not all(queries([word]) for word in keywords):
            st.error("Введите темы через запятую. Каждая тема должна содержать слово.")
        else:
            collector = CollectionAgent(ROOT / ("data/news.json" if demo else "sources.json"),
                                        online=not demo, hours=hours)
            try:
                with st.spinner("Собираем новости и готовим выпуск…"):
                    result = CoordinatorAgent(collector).prepare(keywords, limit)
            except (OSError, ValueError, CollectionError):
                st.error("Не удалось получить новости. Проверьте источники или попробуйте демонстрационный режим.")
            else:
                if not demo:
                    first_profile = user is None
                    user = user or database.default_user(db, keywords)
                    user_id = user["id"]
                    database.save_digest(db, user_id, result.text, [item.article for item in result.items])
                st.session_state["release"] = (user_id, demo, entered, result)
                if not demo and first_profile:
                    st.session_state["select_next"] = user["name"]
                    st.rerun()

    release = st.session_state.get("release")
    if not release or release[0] != user_id:
        return
    _, is_demo, themes, result = release
    st.divider()
    st.subheader("Учебный выпуск" if is_demo else "Новостной выпуск")
    st.caption(themes)
    for column, label, value in zip(st.columns(4), ("Собрано", "По теме", "Повторов", "В выпуске"),
                                    (result.collected, result.matched, result.duplicates, len(result.items))):
        column.metric(label, value)
    if result.warnings:
        st.warning("Часть данных источников недоступна или пропущена при проверке.")
    if not result.items:
        st.info("За выбранный период по этим темам новостей нет.")
    for item in result.items:
        with st.container(border=True):
            st.caption(f"{item.article.source}  ·  {item.article.published:%d.%m.%Y}")
            st.subheader(item.article.title)
            st.text(item.summary)
            st.link_button("Открыть публикацию", item.article.url)
    download(result.text, "uchebny-digest.txt" if is_demo else "digest.txt")


def settings_page(db, user):
    edit = user and st.radio("Действие", ["Изменить профиль", "Создать профиль"],
                             horizontal=True) == "Изменить профиль"
    current = user if edit else {}
    with st.form(f"settings_{current.get('id', 'new')}"):
        name = st.text_input("Имя профиля", current.get("name", ""))
        topics = st.text_input("Интересующие темы через запятую", ", ".join(current.get("keywords", [])))
        left, right = st.columns(2)
        at = left.time_input("Время ежедневной рассылки", time.fromisoformat(current.get("delivery_time", "09:00")))
        channel = right.selectbox("Канал доставки", list(CHANNELS), format_func=CHANNELS.get,
                                  index=list(CHANNELS).index(current.get("channel", "console")))
        recipient = st.text_input("Идентификатор получателя", current.get("recipient", ""))
        st.caption("Время и получатель сохраняются для будущей рассылки. Подключение мессенджеров запланировано.")
        saved = st.form_submit_button("Сохранить профиль", type="primary")
    if saved:
        try:
            database.save_user(db, name, topics.split(","), at.strftime("%H:%M"), channel, recipient,
                               user_id=current.get("id"), create_only=not edit)
        except ValueError:
            st.error("Проверьте имя профиля и список тем.")
        except sqlite3.IntegrityError:
            st.error("Это имя уже занято. Выберите другое имя профиля.")
        else:
            st.session_state["select_next"] = name.strip()
            st.session_state["notice"] = "Настройки профиля сохранены."
            st.rerun()


def history_page(db, user):
    entries = database.get_history(db, user["id"]) if user else []
    if not entries:
        st.info("История пока пуста. Здесь появятся выпуски из интернет-источников.")
        return

    def label(entry):
        stamp = datetime.fromisoformat(entry["created_at"]).astimezone()
        return f"Выпуск №{entry['id']} · {stamp:%d.%m.%Y в %H:%M}"

    entry = st.selectbox("Выпуск", entries, format_func=label)
    st.text(entry["text"])
    download(entry["text"], f"digest-{entry['id']}.txt")


def about_page():
    st.write("NewsAgent собирает новости по выбранным темам и сохраняет персональные дайджесты.")
    st.subheader("Как формируется выпуск")
    st.markdown("1. **Координатор** передаёт результаты между агентами.\n"
                "2. **Агент сбора** читает интернет-источники или учебный файл.\n"
                "3. **Агент фильтрации** оценивает релевантность и удаляет повторы.\n"
                "4. **Агент суммаризации** выбирает предложения из описания новости.\n"
                "5. **Агент формирования** готовит текст и статистику выпуска.\n"
                "6. **Агент доставки** выводит выпуск в консоль. Веб-интерфейс показывает тот же результат карточками.")
    sources = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    st.subheader("Источники и технологии")
    st.write("RSS: " + ", ".join(sources) + ". NewsAPI доступен при наличии ключа.")
    st.write("Python, Streamlit, feedparser и SQLite.")


def main():
    st.set_page_config(page_title="NewsAgent", page_icon="📰", layout="centered")
    st.sidebar.title("NewsAgent")
    page = st.sidebar.radio("Раздел", ["Дайджест", "Настройки", "История", "О программе"])
    st.title(page)
    with closing(database.open_database()) as db:
        names = database.list_users(db)
        if "select_next" in st.session_state:
            st.session_state["profile"] = st.session_state.pop("select_next")
        selected = st.sidebar.selectbox("Профиль", names, key="profile", placeholder="Пока нет профилей",
                                        disabled=not names)
        user = database.get_user(db, selected) if selected else None
        if not names:
            st.sidebar.caption("Создайте профиль в настройках или сформируйте реальный выпуск для личного профиля.")
        if "notice" in st.session_state:
            st.success(st.session_state.pop("notice"))
        if page == "О программе":
            about_page()
        elif page == "Настройки":
            settings_page(db, user)
        elif page == "История":
            history_page(db, user)
        else:
            digest_page(db, user)


try:
    main()
except sqlite3.Error:
    st.error("База данных недоступна. Проверьте доступ к папке data и повторите попытку.")
except (ValueError, OSError):
    st.error("Не удалось прочитать данные приложения. Проверьте файлы и настройки.")
