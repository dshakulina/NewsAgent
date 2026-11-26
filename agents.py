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


class SummaryAgent:
    def summarize(self, article: Article, keywords=()) -> DigestItem:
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


class DigestAgent:
    def build(self, items: list[DigestItem], keywords: list[str], *,
              collected: int | None = None, matched: int = 0, duplicates: int = 0) -> str:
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


class DeliveryAgent:
    def __init__(self, output: TextIO):
        self.output = output

    def deliver(self, digest: str) -> None:
        print(digest, file=self.output, flush=True)


class CoordinatorAgent:
    def __init__(self, collector: CollectionAgent, delivery: DeliveryAgent | None = None):
        self.collector = collector
        self.delivery = delivery or DeliveryAgent(sys.stdout)
        self.filter = FilterAgent()
        self.summarizer = SummaryAgent()
        self.builder = DigestAgent()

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
