import io
import unittest
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from agents import CollectionAgent, CoordinatorAgent, DigestAgent, SummaryAgent
from models import Article
from sources import read_article_text


def article(title, text=""):
    return Article(title, text, "Хабр", "https://habr.com/ru/articles/1/",
                   datetime(2026, 12, 10, tzinfo=timezone.utc))


class MainPointTests(unittest.TestCase):
    def test_extract_result_from_article_after_teaser(self):
        row = article("Новый эксперимент с роботами", "В этой статье мы расскажем об эксперименте с роботами.")
        fact = "Инженеры установили, что роботы сортируют заготовки на 12 процентов быстрее."
        with patch("sources.read_article_text", return_value=fact):
            result = SummaryAgent(online=True).summarize(row, ["роботы"])
            self.assertEqual(result.summary, fact)

        details = ["В новом эксперименте роботы взвешивают заготовки перед сортировкой.",
                   "Заготовки поступают к роботам с двух независимых конвейеров."]
        page = "\n".join([fact, *details, "Дожди в регионе могут начаться во вторник."])
        with patch("sources.read_article_text", return_value=page):
            summary = SummaryAgent(online=True).summarize(row, ["роботы"]).summary
        for sentence in [fact, *details]:
            self.assertEqual(summary.count(sentence), 1)
        self.assertNotIn("Дожди", summary)

    def test_use_rss_if_open_page_unavailable(self):
        description = "Команда запустила спутник для наблюдений за пожарами."
        row = article("Запуск спутника", description)
        with patch("sources.read_article_text", return_value=""):
            self.assertEqual(SummaryAgent(online=True).summarize(row).summary, description)

    def test_explain_missing_description(self):
        row = article("Выпуск новой версии", "Выпуск новой версии.")
        with patch("sources.read_article_text", return_value=""):
            self.assertEqual(SummaryAgent(online=True).summarize(row).summary,
                             "Краткий текст новости недоступен.")

    def test_only_final_articles_are_loaded(self):
        row = article("Новый спутник", "На орбиту вышел спутник.")
        other = article("Курсы Python")
        coordinator = CoordinatorAgent(CollectionAgent(Path("sources.json"), online=True),
                                       builder=DigestAgent(for_vk=True))
        fact = "Новый спутник вышел на орбиту для измерения температуры океана."
        with patch.object(coordinator.collector, "collect", return_value=([row, other], [])), \
                patch("sources.read_article_text", return_value=fact) as download:
            result = coordinator.prepare(["спутник"], limit=1)
        download.assert_called_once_with(row.url)
        self.assertIn(f"Главное: {fact}", result.text)

    def test_parse_publication_container(self):
        html = (b'<p>menu</p><div class="article-formatted-body"><div><p>First line.</p></div>'
                b'<p><b>Second</b> line.</p></div><p>footer</p>')
        response = io.BytesIO(html)
        response.headers = Message()
        response.headers["Content-Type"] = "text/html; charset=utf-8"
        with patch("sources.build_opener") as opener:
            opener.return_value.open.return_value = response
            self.assertEqual(read_article_text("https://habr.com/ru/articles/1/"),
                             "First line.\nSecond line.")
            self.assertEqual(read_article_text("https://habr.com.example.org/test"), "")
            self.assertEqual(read_article_text("https://habr.com:444/ru/articles/1/"), "")
        opener.return_value.open.assert_called_once()
