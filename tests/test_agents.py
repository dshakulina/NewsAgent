import json
import unittest
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from agents import (CollectionAgent, CollectionError, CoordinatorAgent, DeliveryAgent,
                    FilterAgent, SummaryAgent)
from models import Article


DATA = Path(__file__).resolve().parents[1] / "data" / "news.json"


def sample(text):
    return Article("Полёт", text, "Газета", "https://example.org/test", datetime(2026, 5, 1, tzinfo=timezone.utc))


class AgentTests(unittest.TestCase):
    def test_selection_and_duplicates(self):
        articles, warnings = CollectionAgent(DATA).collect()
        self.assertEqual(warnings, [])
        selected = FilterAgent().select(articles, ["КОСМОС", "робототехник"])
        self.assertEqual([item.url for item in selected],
                         ["https://example.org/robots", "https://example.org/space"])

    def test_title_match_and_normalization(self):
        item = sample("Короткий текст.")
        self.assertEqual(FilterAgent().select([item], ["  полет "]), [item])

    def test_empty_keywords(self):
        with self.assertRaises(ValueError):
            FilterAgent().select([], [" "])

    def test_two_sentence_summary(self):
        item = SummaryAgent().summarize(sample("Раз! Два? Три."))
        self.assertEqual(item.summary, "Раз! Два?")

    def test_long_summary(self):
        summary = SummaryAgent().summarize(sample("Материал " * 60)).summary
        self.assertLessEqual(len(summary), 240)
        self.assertTrue(summary.endswith("…"))

    def test_coordinator_delivery(self):
        output = StringIO()
        warnings = CoordinatorAgent(CollectionAgent(DATA), DeliveryAgent(output)).run(["спорт"])
        self.assertEqual(warnings, [])
        for value in ("Темы: спорт", "1. В парке", "16.05.2026", "https://example.org/sport"):
            self.assertIn(value, output.getvalue())
        self.assertNotIn("2. ", output.getvalue())

    def test_no_matches(self):
        output = StringIO()
        CoordinatorAgent(CollectionAgent(DATA), DeliveryAgent(output)).run(["вулкан"])
        self.assertIn("По выбранным темам новостей нет.", output.getvalue())

    def test_invalid_record_is_skipped(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "news.json"
            valid = json.loads(DATA.read_text(encoding="utf-8"))[0]
            path.write_text(json.dumps([{}, valid]), encoding="utf-8")
            articles, warnings = CollectionAgent(path).collect()
            self.assertEqual(len(articles), 1)
            self.assertIn("Запись 1 пропущена", warnings[0])

    def test_broken_source(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "missing.json"
            with self.assertRaises(CollectionError):
                CollectionAgent(path).collect()
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(CollectionError):
                CollectionAgent(path).collect()


if __name__ == "__main__":
    unittest.main()
