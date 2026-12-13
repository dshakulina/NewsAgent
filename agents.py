import json
import re
import sys
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Callable, TextIO
from urllib.parse import urlsplit

from models import Article, DigestItem, DigestResult
from text_processing import comparison_url, matches, plain_text, queries, similar_title, stems, title_key


class CollectionError(Exception):
    """Источник целиком недоступен или имеет неверный формат."""


class CollectionAgent:
    def __init__(self, path: Path, *, online: bool = False, hours: int = 24):
        self.path = path
        self.online = online
        self.hours = hours

    def collect(self, keywords: list[str] | None = None) -> tuple[list[Article], list[str]]:
        if self.online:
            from sources import collect_online
            return collect_online(self.path, keywords or [], self.hours)
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise CollectionError(f"Не удалось прочитать {self.path.name}: {error}") from error
        if not isinstance(rows, list):
            raise CollectionError("В файле новостей ожидался список записей.")

        articles = []
        warnings = []
        fields = ("title", "text", "source", "url", "published")
        for number, row in enumerate(rows, start=1):
            try:
                if not isinstance(row, dict) or not all(
                    isinstance(row.get(key), str) and row[key].strip() for key in fields
                ):
                    raise ValueError("отсутствует обязательное текстовое поле")
                title, body, source, url, published = (row[key].strip() for key in fields)
                address = urlsplit(url)
                if address.scheme not in ("http", "https") or not address.hostname:
                    raise ValueError("неверная ссылка")
                stamp = datetime.combine(date.fromisoformat(published), time.min, timezone.utc)
                articles.append(Article(title, body, source, url, stamp))
            except ValueError as error:
                warnings.append(f"Запись {number} пропущена: {error}")
        return articles, warnings


class FilterAgent:
    def select(self, articles: list[Article], keywords: list[str]) -> list[Article]:
        selected, _ = self.rank_and_filter(articles, keywords)
        return selected

    def rank_and_filter(self, articles, keywords) -> tuple[list[Article], int]:
        terms = queries(keywords)
        if not terms:
            raise ValueError("Введите хотя бы одно ключевое слово.")
        ranked = []
        for article in articles:
            title = stems(plain_text(article.title))
            body = stems(plain_text(article.text))
            score = 3 * matches(title, terms) + matches(body, terms)
            if score:
                ranked.append((score, article))
        ranked.sort(key=lambda pair: (pair[0], pair[1].published), reverse=True)

        selected = []
        seen_urls = set()
        seen_titles = set()
        for _, article in ranked:
            url = comparison_url(article.url)
            title = title_key(plain_text(article.title))
            duplicate = url in seen_urls or (title and title in seen_titles)
            if not duplicate and not any(similar_title(title, other) for other in seen_titles):
                selected.append(article)
            # Сохраняем и адреса повторов: другой источник мог перепечатать новость.
            seen_urls.add(url)
            if title:
                seen_titles.add(title)
        return selected, len(ranked)


RESULT_WORDS = re.compile(
    r"\b(?:выяснил[аи]?|установил[аи]?|показал[аои]?|обнаружил[аи]?|"
    r"запустил[аи]?|представил[аи]?|выпустил[аи]?|сообщил[аи]?|"
    r"решил[аи]?|подтвердил[аи]?|разработал[аи]?|смогл[аи]|"
    r"оказал(?:ось|ись)|снизил(?:ся|ась|ось|ись)?|увеличил(?:ся|ась|ось|ись)?|"
    r"разложил[аи]?|выполнил[аи]?|результат[аеуыов]*|удалось)\b", re.I
)
TEASER = re.compile(
    r"^(?:в этой статье|в этом материале|давайте разбер[её]мся|под катом|читать далее|"
    r"привет\b|всем привет|меня зовут|для меня|в следующей част[ии]|"
    r"отдельно остановимся|перейти к разбору|на первый взгляд|нам показалось|"
    r"предыдущая стать[яи]|читайте также|многие из тех|в спорах|жд[её]м ваши|"
    r"вот я и хотел|дальше были|дальше будут|я покопался)",
    re.I,
)


class SummaryAgent:
    def __init__(self, *, online: bool = False):
        self.online = online

    def summarize(self, article: Article, keywords=()) -> DigestItem:
        if self.online:
            from sources import read_article_text

            return DigestItem(article, self.main_point(article, keywords, read_article_text(article.url)))
        text = plain_text(article.text) or article.title
        sentences = re.split(r"(?<=[.!?…])\s+", text)
        terms = queries(keywords)
        title_words = {word for word in stems(article.title) if len(word) >= 4}

        def importance(index):
            tokens = stems(sentences[index])
            return matches(tokens, terms), len(title_words.intersection(tokens))

        count = 3 if len(sentences) >= 4 else 2
        best = sorted(range(len(sentences)), key=importance, reverse=True)[:count]
        excerpts = []
        for index in sorted(best):
            sentence = sentences[index]
            if len(sentence) > 240:
                prefix = sentence[:239]
                sentence = (prefix.rsplit(" ", 1)[0] or prefix) + "…"
            excerpts.append(sentence)
        return DigestItem(article, " ".join(excerpts))

    def main_point(self, article: Article, keywords, page_text: str) -> str:
        # Ищем самостоятельные факты в анонсе и абзацах страницы.
        web_paragraphs = page_text[:50_000].splitlines()
        paragraphs = [plain_text(article.text), *web_paragraphs]
        headline = title_key(plain_text(article.title))
        title_words = {word for word in stems(article.title) if len(word) >= 4}
        terms = queries(keywords)
        seen = {headline}
        candidates = []
        result_section = False
        for number, paragraph in enumerate(paragraphs):
            if paragraph.startswith("# "):
                result_section = bool(re.search(r"итог|вывод|заключение|результат", paragraph, re.I))
                continue
            for sentence in re.split(r"(?<=[.!?…])\s+", paragraph):
                key = title_key(sentence)
                if (not key or key in seen or sentence.rstrip("»\"").endswith("?")
                        or TEASER.match(sentence) or "перейти к разбору" in sentence.casefold()):
                    continue
                seen.add(key)
                tokens = stems(sentence)
                if not tokens:
                    continue
                overlap = len(title_words.intersection(tokens))
                score = (2 * min(overlap, 4) + 2 * min(matches(tokens, terms), 2)
                         + 4 * bool(RESULT_WORDS.search(sentence))
                         + 3 * bool(re.search(r"\d|\b(?:десять|двадцать|тридцать|сорок|пятьдесят|сто)\b",
                                             sentence, re.I))
                         + (3 if number < 5 else 0)
                         + (5 if result_section else 0)
                         + (3 if re.search(r"\bв итоге\b|\bполучилось\b|\bв ходе испытан", sentence, re.I) else 0)
                         + (2 if 8 <= len(tokens) <= 35 else 0))
                if len(tokens) < 4:
                    score -= 4
                if len(sentence) > 320:
                    score -= 3
                if re.search(r"отвечал на вопрос|ответил на вопрос|проблема лечится|"
                             r"дальше будет|стало очевидно|та самая|тот самый|то самое", sentence, re.I):
                    score -= 5
                if re.match(r"^(?:это|он|она|они|такой|этот|такие|поэтому|с него|с неё)\b", sentence, re.I):
                    score -= 3
                candidates.append((score, sentence, {word for word in tokens if len(word) >= 4}))

        if not candidates:
            return "Краткий текст новости недоступен."
        candidates.sort(key=lambda item: item[0], reverse=True)
        _, main, main_tokens = candidates[0]
        if len(main) > 400:
            return main[:399].rsplit(" ", 1)[0] + "…"

        summary = [main]
        used_tokens = [main_tokens]
        length = len(main)
        for score, detail, tokens in candidates[1:]:
            # Добавляем детали по теме, если они не повторяют уже выбранные факты.
            shared = tokens & main_tokens
            repeats = any(len(tokens & used) >= min(len(tokens), len(used)) * 0.65
                          for used in used_tokens)
            if (score >= 4 and length + 1 + len(detail) <= 600 and not repeats
                    and (len(shared) >= 2 or len(tokens & title_words) >= 2)):
                summary.append(detail)
                used_tokens.append(tokens)
                length += 1 + len(detail)
                if len(summary) == 3:
                    break
        return " ".join(summary)


class DigestAgent:
    def __init__(self, *, for_vk: bool = False):
        self.for_vk = for_vk

    def build(self, items: list[DigestItem], keywords: list[str], *,
              collected: int | None = None, matched: int = 0, duplicates: int = 0) -> str:
        if self.for_vk:
            return self.build_for_vk(items, keywords, matched)
        lines = ["NewsAgent — персональный дайджест", "Темы: " + ", ".join(keywords)]
        if collected is not None:
            lines.append(f"Собрано: {collected} | По теме: {matched} | Вне темы: {collected - matched}"
                         f" | Удалено повторов: {duplicates} | В дайджесте: {len(items)}")
        if not items:
            lines.append("По выбранным темам новостей нет.")
        for number, item in enumerate(items, start=1):
            article = item.article
            lines.extend(["", f"{number}. {article.title}", item.summary,
                          f"{article.source} | {article.published:%d.%m.%Y}", article.url])
        return "\n".join(lines)

    def build_for_vk(self, items: list[DigestItem], keywords: list[str], matched: int) -> str:
        header = "📰 Ваш дайджест\nТемы: " + ", ".join(keywords)
        if not items:
            return (header + "\n\nПо вашим темам свежих новостей пока нет. "
                    "Добавьте похожие темы через кнопку «Изменить темы».")

        blocks = [header + f"\nВ выпуске: {len(items)} · Совпадений по темам: {matched}"]
        for number, item in enumerate(items, start=1):
            article = item.article
            blocks.append(f"{number}. {article.title}\nГлавное: {item.summary}\n"
                          f"{article.source} · {article.published:%d.%m.%Y}\n{article.url}")
        return "\n\n".join(blocks)


class DeliveryAgent:
    def __init__(self, output: TextIO):
        self.output = output

    def deliver(self, digest: str) -> None:
        print(digest, file=self.output, flush=True)


class CoordinatorAgent:
    def __init__(self, collector: CollectionAgent, delivery: DeliveryAgent | None = None,
                 *, builder: DigestAgent | None = None):
        self.collector = collector
        self.delivery = delivery or DeliveryAgent(sys.stdout)
        self.filter = FilterAgent()
        self.summarizer = SummaryAgent(online=getattr(collector, "online", False) is True)
        self.builder = builder or DigestAgent()

    def prepare(self, keywords: list[str], limit: int = 10) -> DigestResult:
        if limit <= 0:
            raise ValueError("Лимит должен быть положительным.")
        if not queries(keywords):
            raise ValueError("Введите хотя бы одно ключевое слово.")
        articles, warnings = self.collector.collect(keywords)
        selected, matched = self.filter.rank_and_filter(articles, keywords)
        items = [self.summarizer.summarize(article, keywords) for article in selected[:limit]]
        digest = self.builder.build(items, keywords, collected=len(articles), matched=matched,
                                    duplicates=matched - len(selected))
        return DigestResult(digest, items, len(articles), matched, matched - len(selected), warnings)

    def run(self, keywords: list[str], limit: int = 10,
            on_delivered: Callable[[str, list[Article]], None] | None = None) -> list[str]:
        result = self.prepare(keywords, limit)
        self.delivery.deliver(result.text)
        if on_delivered is not None:
            on_delivered(result.text, [item.article for item in result.items])
        return result.warnings
