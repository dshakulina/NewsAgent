import argparse
import sqlite3
import sys
from contextlib import closing
from functools import partial
from pathlib import Path

from agents import CollectionAgent, CollectionError, CoordinatorAgent, DeliveryAgent
import database
from text_processing import queries


def profile_command(db, name, action):
    user = database.get_user(db, name)
    if action == "edit":
        settings = user or {"keywords": [], "channel": "console", "delivery_time": "09:00", "recipient": ""}
        print(f"Профиль «{name}». Enter сохраняет предложенное значение.")
        topics = input(f"Темы через запятую [{', '.join(settings['keywords'])}]: ").strip()
        time = input(f"Время ЧЧ:ММ [{settings['delivery_time']}]: ").strip()
        channel = input(f"Канал console/vk/telegram [{settings['channel']}]: ").strip().lower()
        recipient = input(f"Получатель [{settings['recipient']}], минус для очистки: ").strip()
        database.save_user(db, name, topics.split(",") if topics else settings["keywords"],
                           time or settings["delivery_time"], channel or settings["channel"],
                           "" if recipient == "-" else recipient or settings["recipient"])
        user = database.get_user(db, name)
    if user is None:
        raise ValueError("Профиль не найден. Для создания используйте --profile edit.")
    print(f"Профиль: {user['name']}\nТемы: {', '.join(user['keywords'])}\n"
          f"Время: {user['delivery_time']}\nКанал: {user['channel']}\nПолучатель: {user['recipient'] or '—'}")


def main(db_path: Path = database.DB_PATH) -> int:
    parser = argparse.ArgumentParser(description="Сформировать персональный новостной дайджест.")
    parser.add_argument("keywords", nargs="*", help="Ключевые слова или фразы в кавычках")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--demo", action="store_true", help="Использовать учебные новости из файла")
    modes.add_argument("--profile", choices=("edit", "show"), help="Создать, изменить или показать профиль")
    modes.add_argument("--history", action="store_true", help="Показать сохранённые выпуски")
    parser.add_argument("--user", help="Имя профиля (по умолчанию Личный)")
    parser.add_argument("--limit", type=int, default=10, help="Максимум публикаций в дайджесте (по умолчанию 10)")
    parser.add_argument("--hours", type=int, default=24, help="Период для интернет-новостей в часах (по умолчанию 24)")
    args = parser.parse_args()
    if args.limit <= 0:
        parser.error("--limit должен быть положительным числом")
    if args.hours <= 0:
        parser.error("--hours должен быть положительным числом")
    try:
        name = (args.user if args.user is not None else database.DEFAULT_USER).strip()
        if not name:
            raise ValueError("Укажите имя профиля.")
        path = Path(":memory:") if args.demo and not args.user else db_path
        with closing(database.open_database(path)) as db:
            if args.profile:
                profile_command(db, name, args.profile)
                return 0
            user = database.get_user(db, name)
            if user is None and (args.user or args.history):
                raise ValueError("Профиль не найден. Для создания используйте --profile edit.")
            if args.history:
                history = database.get_history(db, user["id"])
                if not history:
                    print("История дайджестов пуста.")
                for entry in history:
                    print(f"\nВыпуск №{entry['id']} от {entry['created_at']}\n{entry['text']}")
                return 0
            keywords = args.keywords or (user["keywords"] if user else [])
            if not keywords:
                keywords = input("Введите темы через запятую: ").split(",")
            keywords = [word.strip() for word in keywords if word.strip()]
            if not queries(keywords):
                raise ValueError("Введите хотя бы одно ключевое слово.")
            folder = Path(__file__).resolve().parent
            save = None
            if args.demo:
                print("Демонстрационный режим — учебные новости.")
                collector = CollectionAgent(folder / "data" / "news.json")
            else:
                if user is None:
                    user = database.default_user(db, keywords)
                print(f"Интернет-источники — публикации за последние {args.hours} ч.")
                collector = CollectionAgent(folder / "sources.json", online=True, hours=args.hours)

                save = partial(database.save_digest, db, user["id"])

            coordinator = CoordinatorAgent(collector, DeliveryAgent(sys.stdout))
            for warning in coordinator.run(keywords, args.limit, save):
                print(warning, file=sys.stderr)
    except EOFError:
        print("Ввод завершён. Передайте темы аргументами командной строки.", file=sys.stderr)
        return 1
    except (CollectionError, ValueError, OSError, sqlite3.Error) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
