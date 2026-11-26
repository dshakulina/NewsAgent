from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Article:
    title: str
    text: str
    source: str
    url: str
    published: datetime


@dataclass(frozen=True)
class DigestItem:
    article: Article
    summary: str


@dataclass
class DigestResult:
    text: str
    items: list[DigestItem]
    collected: int
    matched: int
    duplicates: int
    warnings: list[str]
