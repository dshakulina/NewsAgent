"""Чтение интернет-источников для агента сбора."""

import json
import os
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import feedparser

from models import Article
from text_processing import plain_text


def download(url: str, headers: dict | None = None) -> bytes:
    request = Request(url, headers={"User-Agent": "NewsAgent/2.0", **(headers or {})})
    with urlopen(request, timeout=12) as response:
        return response.read()


def make_article(title, description, source, link, published) -> Article:
    title = plain_text(title)
    address = urlsplit(link) if isinstance(link, str) else None
    if not title or not address or address.scheme not in ("http", "https") or not address.hostname:
        raise ValueError("нет заголовка или ссылки")
    return Article(title, plain_text(description) or title, source, link.strip(), published)


def read_rss(name: str, url: str) -> tuple[list[Article], list[str]]:
    feed = feedparser.parse(BytesIO(download(url)))
    warnings = []
    if feed.bozo:
        if not feed.entries:
            raise ValueError("не удалось разобрать RSS")
        warnings.append(f"{name}: ошибка формата RSS.")
    if not feed.entries:
        return [], warnings + [f"{name}: в ленте нет записей."]

    articles = []
    skipped = 0
    for entry in feed.entries:
        stamp = entry.get("published_parsed")
        if not stamp:
            skipped += 1
            continue
        try:
            published = datetime(*stamp[:6], tzinfo=timezone.utc)
            articles.append(make_article(entry.get("title"), entry.get("summary"),
                                         name, entry.get("link"), published))
        except ValueError:
            skipped += 1
    if skipped:
        warnings.append(f"{name}: пропущено неполных записей — {skipped}.")
    return articles, warnings


def read_newsapi(key: str, keywords: list[str], since: datetime) -> tuple[list[Article], list[str]]:
    query = urlencode({"q": " OR ".join(keywords), "language": "ru", "sortBy": "publishedAt",
                       "from": since.isoformat(), "pageSize": 100})
    data = json.loads(download("https://newsapi.org/v2/everything?" + query, {"X-Api-Key": key}))
    if not isinstance(data, dict) or data.get("status") != "ok" or not isinstance(data.get("articles"), list):
        raise ValueError("неожиданный ответ сервиса")
    articles = []
    skipped = 0
    for row in data["articles"]:
        try:
            if not isinstance(row, dict):
                raise ValueError()
            stamp = row.get("publishedAt")
            if not isinstance(stamp, str):
                raise ValueError()
            published = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if published.tzinfo is None:
                raise ValueError()
            source = row.get("source")
            name = plain_text(source.get("name")) if isinstance(source, dict) else ""
            articles.append(make_article(row.get("title"), row.get("description"),
                                         name or "NewsAPI", row.get("url"), published.astimezone(timezone.utc)))
        except (ValueError, OverflowError):
            skipped += 1
    warnings = [f"NewsAPI: пропущено неполных записей — {skipped}."] if skipped else []
    return articles, warnings


def collect_online(path: Path, keywords: list[str], hours: int,
                   now: datetime | None = None) -> tuple[list[Article], list[str]]:
    now = now or datetime.now(timezone.utc)
    try:
        since = now - timedelta(hours=hours)
    except OverflowError as error:
        raise ValueError("Слишком большой период отбора.") from error
    sources = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(sources, dict):
        raise ValueError("В sources.json ожидался словарь названий и адресов RSS.")
    articles = []
    warnings = []
    successful_sources = 0
    for name, url in sources.items():
        try:
            if not isinstance(url, str) or urlsplit(url).scheme not in ("https", "http"):
                raise ValueError("неверный адрес ленты")
            items, issues = read_rss(name, url)
            successful_sources += 1
            articles.extend(items)
            warnings.extend(issues)
        except (OSError, HTTPException, ValueError) as error:
            warnings.append(f"{name}: не удалось прочитать ленту ({error}).")

    key = os.getenv("NEWSAPI_KEY", "").strip()
    if key and keywords:
        try:
            items, issues = read_newsapi(key, keywords, since)
            successful_sources += 1
            articles.extend(items)
            warnings.extend(issues)
        except (OSError, HTTPException, ValueError) as error:
            warnings.append(f"NewsAPI: не удалось получить новости ({type(error).__name__}).")
    if not successful_sources:
        raise ValueError("\n".join(["Нет доступных источников.", *warnings]))
    fresh = [article for article in articles if since <= article.published <= now]
    return fresh, warnings
