import unittest
from datetime import datetime, timezone
from io import StringIO
from unittest.mock import Mock

from agents import CoordinatorAgent, DeliveryAgent, FilterAgent, SummaryAgent
from models import Article
from text_processing import comparison_url, plain_text


def news(title, text="", day=1, url=None):
    return Article(title, text, "Издание", url or f"https://example.org/{day}",
                   datetime(2026, 5, day, tzinfo=timezone.utc))


class ProcessingTests(unittest.TestCase):
    def test_phrase_with_endings(self):
        a = news("ОБ ИСКУССТВЕННОМ ИНТЕЛЛЕКТЕ")
        b = news("Об интеллекте", "Искусственный спутник", 2)
        self.assertEqual(FilterAgent().select([b, a], ["искусственный интеллект"]), [a])

    def test_word_boundaries_and_programming_languages(self):
        rows = [news("Транспорт", "Спортивный клуб"), news("Курс C++", day=2)]
        self.assertEqual(FilterAgent().select(rows, ["спорт", "C"]), [])
        self.assertEqual(FilterAgent().select(rows, ["c++"]), [rows[1]])

    def test_different_topics_count_once_per_field(self):
        a = news("Полет в космос", "Космос", 1)
        b = news("Исследования", "Космос космос космос космос", 3)
        c = news("Космос и физика", day=2)
        self.assertEqual(FilterAgent().select([a, b, c], ["космос", "космоса", "физика"]),
                         [c, a, b])

    def test_freshness_breaks_ties(self):
        a = news("Космос вчера")
        b = news("Космос сегодня", day=2)
        self.assertEqual(FilterAgent().select([a, b], ["космос"]), [b, a])

    def test_tracking_parameters_and_original_url(self):
        url = "https://example.org/news?id=2&UTM_Source=one&yclid=123#story"
        a = news("Открытие", "Космос", url="https://example.org/news?id=2")
        b = news("Космос", day=2, url=url)
        c = news("Новый спутник", "Космос", url="https://example.org/news?id=3")
        self.assertEqual(FilterAgent().select([a, b, c], ["космос"]), [b, c])
        self.assertEqual(b.url, url)
        self.assertEqual(comparison_url(url), a.url)

    def test_title_typo_punctuation_and_tag(self):
        a = news("Учёные показали новый телескоп", "Наука")
        b = news("Ученые показали новый телескоп! [фото]", "Наука", 2)
        c = news("Учёные показали новый телесокп", "Наука", 3)
        self.assertEqual(FilterAgent().select([a, b, c], ["наука"]), [c])

    def test_different_facts_on_same_topic(self):
        titles = ["Команда запустила спутник 21", "Команда запустила спутник 22",
                  "Команда не запустила спутник 21", "Команда потеряла спутник 21"]
        rows = [news(title, day=i) for i, title in enumerate(titles, 1)]
        self.assertEqual(len(FilterAgent().select(rows, ["спутник"])), 4)

    def test_clean_description(self):
        text = ("<p>Про<b>грамма</b>&nbsp;готова.</p><!--мусор-->"
                "<script>секрет</script><style>цвет</style><p>Вышел релиз.</p> Читать далее →")
        self.assertEqual(plain_text(text), "Программа готова. Вышел релиз.")
        self.assertEqual(plain_text("Релиз. [+212 chars]"), "Релиз.")

    def test_summary_uses_keywords_and_restores_order(self):
        row = news("Испытание спутника",
                   "Началось заседание. Спутник собран. Отчёт опубликован. Космос стал доступнее.")
        self.assertEqual(SummaryAgent().summarize(row, ["космос"]).summary,
                         "Началось заседание. Спутник собран. Космос стал доступнее.")

    def test_short_description(self):
        self.assertEqual(SummaryAgent().summarize(news("Отчёт", "Всего 3 прибора.")).summary,
                         "Всего 3 прибора.")

    def test_default_limit_and_statistics(self):
        rows = [news(f"Космос в выпуске {day}", day=day) for day in range(1, 13)]
        collector = Mock()
        collector.collect.return_value = (rows + [rows[0], news("Погода")], [])
        output = StringIO()
        CoordinatorAgent(collector, DeliveryAgent(output)).run(["космос"])
        self.assertIn("Собрано: 14 | По теме: 13 | Вне темы: 1 | Удалено повторов: 1 | В дайджесте: 10",
                      output.getvalue())
        self.assertIn("10. Космос в выпуске 3", output.getvalue())
        self.assertNotIn("11. Космос", output.getvalue())
