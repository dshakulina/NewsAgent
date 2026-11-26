import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sources import collect_online


NOW = datetime(2026, 5, 20, 12, tzinfo=timezone.utc)


def item(date="Wed, 20 May 2026 15:00:00 +0300", title="Космос", link="https://example.org/a"):
    return (f"<item><title>{title}</title><link>{link}</link><pubDate>{date}</pubDate>"
            "<description>&lt;p&gt;Текст &amp;amp; детали&lt;/p&gt;</description></item>")


def feed(*items):
    return ("<rss version='2.0'><channel><title>Лента</title>" +
            "".join(items) + "</channel></rss>").encode()


class SourceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "sources.json"
        self.path.write_text('{"Издание":"https://example.org/rss"}', encoding="utf-8")
        env = patch.dict(os.environ, {"NEWSAPI_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        network = patch("sources.download")
        self.download = network.start()
        self.addCleanup(network.stop)

    def collect(self, hours=24):
        return collect_online(self.path, ["космос"], hours, NOW)

    def test_rss_fields_and_no_key(self):
        self.download.return_value = feed(item())
        articles, warnings = self.collect()
        self.download.assert_called_once_with("https://example.org/rss")
        self.assertEqual(warnings, [])
        article, = articles
        self.assertEqual((article.title, article.text, article.published, article.source, article.url),
                         ("Космос", "Текст & детали", NOW, "Издание", "https://example.org/a"))

    def test_period_and_timezone(self):
        self.download.return_value = feed(item(), item("Tue, 19 May 2026 12:00:00 GMT"),
                                         item("Tue, 19 May 2026 11:59:59 GMT"),
                                         item("Wed, 20 May 2026 12:00:01 GMT"))
        self.assertEqual(len(self.collect()[0]), 2)
        self.assertEqual(len(self.collect(48)[0]), 3)

    def test_missing_fields(self):
        self.download.return_value = feed(item(date=""), item(title=""), item(link="broken"),
                                         "<item><title>Анонс</title><link>https://example.org/b</link>"
                                         "<pubDate>Wed, 20 May 2026 12:00:00 GMT</pubDate></item>")
        articles, warnings = self.collect()
        self.assertEqual([article.text for article in articles], ["Анонс"])
        self.assertIn("3", warnings[0])

    def test_empty_feed(self):
        self.download.return_value = feed()
        articles, warnings = self.collect()
        self.assertEqual(articles, [])
        self.assertIn("нет записей", warnings[0])

    def test_sources_fail_independently(self):
        config = {name: "https://example.org/" + str(i)
                  for i, name in enumerate(["Тайм-аут", "Повреждённая", "Доступная"])}
        self.path.write_text(json.dumps(config), encoding="utf-8")
        self.download.side_effect = [TimeoutError(), b"!broken", feed(item())]
        articles, warnings = self.collect()
        self.assertEqual([a.source for a in articles], ["Доступная"])
        self.assertEqual(len(warnings), 2)

    def test_all_sources_unavailable(self):
        self.download.side_effect = TimeoutError()
        with self.assertRaisesRegex(ValueError, "Нет доступных источников"):
            self.collect()

    def test_newsapi_with_key(self):
        os.environ["NEWSAPI_KEY"] = "test"
        row = {"title": "Космос", "description": "Описание", "url": "https://example.org/api",
               "source": {"name": "Пресса"}, "publishedAt": "2026-05-20T15:00:00+03:00"}
        old = dict(row, publishedAt="2026-05-01T12:00:00Z")
        response = {"status": "ok", "articles": [row, old, {}]}
        self.download.side_effect = [feed(item()), json.dumps(response).encode()]
        articles, warnings = self.collect()
        self.assertEqual([a.source for a in articles], ["Издание", "Пресса"])
        self.assertEqual(articles[1].published, NOW)
        self.assertIn("NewsAPI", warnings[0])
        url, headers = self.download.call_args.args
        self.assertNotIn("test", url)
        self.assertEqual(headers["X-Api-Key"], "test")

    def test_newsapi_error_keeps_rss(self):
        os.environ["NEWSAPI_KEY"] = "test"
        self.download.side_effect = [feed(item()), b'{"status":"error"}']
        articles, warnings = self.collect()
        self.assertEqual(len(articles), 1)
        self.assertIn("NewsAPI", warnings[0])
