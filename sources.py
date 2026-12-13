"""Чтение интернет-источников для агента сбора."""

import json
import os
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

import feedparser

from models import Article
from text_processing import plain_text


def download(url: str, headers: dict | None = None) -> bytes:
    request = Request(url, headers={"User-Agent": "NewsAgent/2.0", **(headers or {})})
    with urlopen(request, timeout=12) as response:
        return response.read()


ARTICLE_CONTAINERS = {
    "habr.com": "article-formatted-body",
    "nplus1.ru": "n1_material",
    "lenta.ru": "topic-body__content",
    "sport-express.ru": "se-material-page__content",
    "kubnews.ru": "material__content_detail_text",
}


def article_host(url: str) -> str:
    address = urlsplit(url)
    host = (address.hostname or "").removeprefix("www.")
    if (address.scheme == "https" and host in ARTICLE_CONTAINERS and
            address.port in (None, 443) and address.username is None):
        return host
    return ""


class PublisherRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not article_host(newurl) or article_host(newurl) != article_host(req.full_url):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class ArticleParagraphs(HTMLParser):
    def __init__(self, container_class):
        super().__init__()
        self.container_class = container_class
        self.container = None
        self.depth = 0
        self.closed = False
        self.current = None
        self.block_tag = None
        self.paragraphs = []

    def handle_starttag(self, tag, attrs):
        if self.closed:
            return
        if not self.depth:
            classes = (dict(attrs).get("class") or "").split()
            if tag in ("article", "div", "section") and self.container_class in classes:
                self.container = tag
                self.depth = 1
            return
        if tag == self.container:
            self.depth += 1
        if tag in ("p", "h2", "h3"):
            self.finish_paragraph()
            self.current = []
            self.block_tag = tag
        if tag == "br" and self.current is not None:
            self.current.append(" ")

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)

    def handle_endtag(self, tag):
        if self.depth and tag == self.container:
            self.depth -= 1
            if not self.depth:
                self.finish_paragraph()
                self.closed = True
        if tag == self.block_tag:
            self.finish_paragraph()

    def finish_paragraph(self):
        if self.current is not None:
            text = " ".join("".join(self.current).split())
            if text:
                prefix = "# " if self.block_tag in ("h2", "h3") else ""
                self.paragraphs.append(prefix + text)
            self.current = None
            self.block_tag = None


def read_article_text(url: str) -> str:
    """Читает абзацы открытой статьи на поддерживаемом сайте."""
    try:
        host = article_host(url)
        if not host:
            return ""
        request = Request(url, headers={"User-Agent": "NewsAgent/2.0"})
        with build_opener(PublisherRedirect()).open(request, timeout=4) as response:
            if response.headers.get_content_type() != "text/html":
                return ""
            encoding = response.headers.get_content_charset() or "utf-8"
            html = response.read(2_000_000).decode(encoding, errors="replace")
        parser = ArticleParagraphs(ARTICLE_CONTAINERS[host])
        parser.feed(html)
        parser.close()
        parser.finish_paragraph()
        return "\n".join(parser.paragraphs)
    except (OSError, HTTPException, ValueError, LookupError):
        return ""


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
