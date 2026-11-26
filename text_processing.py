"""Общие правила работы с текстом для фильтра и суммаризатора."""

import re
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


class TextReader(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = True
        if tag in ("p", "br", "div", "li"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False
        if tag in ("p", "div", "li"):
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain_text(value) -> str:
    if not isinstance(value, str):
        return ""
    reader = TextReader()
    reader.feed(value)
    reader.close()
    text = "".join(reader.parts).replace("\u200b", "").replace("\ufeff", "")
    text = " ".join(text.split())
    text = re.sub(r"\s*\[\+\d+ chars\]\s*$", "", text, flags=re.I)
    return re.sub(r"(?:^|\s)(?:читать далее|читать дальше|подробнее на сайте)[.!…»→\s]*$",
                  "", text, flags=re.I).strip()


def words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\W_]+(?:\+\+|#)?", text.casefold().replace("ё", "е")))


# Сначала проверяем длинные окончания, чтобы снять только одно окончание.
ENDINGS = ("иями", "ями", "ами", "ого", "его", "ому", "ему", "ыми", "ими",
           "иях", "ией", "иям", "ия", "ии", "ию", "ие", "ый", "ой", "ая", "яя",
           "ое", "ее", "ые", "ую", "ым", "им", "ых", "их", "ах", "ях",
           "ам", "ям", "ом", "ем", "а", "я", "ы", "и", "е", "у", "ю", "ь")


def stems(text: str) -> tuple[str, ...]:
    result = []
    for word in words(text):
        if re.fullmatch("[а-я]+", word):
            for ending in ENDINGS:
                if word.endswith(ending) and len(word) - len(ending) >= 3:
                    word = word[:-len(ending)]
                    break
        result.append(word)
    return tuple(result)


def queries(keywords):
    terms = set()
    for keyword in keywords:
        term = stems(keyword)
        if term:
            terms.add(term)
    return terms


def matches(tokens, terms) -> int:
    return sum(any(tokens[i:i + len(term)] == term for i in range(len(tokens)))
               for term in terms)


def comparison_url(url: str) -> str:
    parts = urlsplit(url)
    params = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
              if not key.lower().startswith("utm_") and
              key.lower() not in {"gclid", "fbclid", "yclid", "msclkid", "_openstat"}]
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path, urlencode(params), ""))


def title_key(title: str) -> tuple[str, ...]:
    title = re.sub(r"\s*\[(?:фото|видео|фоторепортаж)\]\s*$", "", title, flags=re.I)
    # Числа, знаки и десятичные разделители помогают различать цены и версии.
    return tuple(re.findall(r"\d+(?:[.,]\d+)+|[^\W_]+(?:\+\+|#)?|[+%−]|-(?=\d)",
                            title.casefold().replace("ё", "е")))


def similar_title(left, right) -> bool:
    # Допускаем только перестановку двух соседних букв в одном длинном слове.
    if len(left) < 4 or len(left) != len(right):
        return False
    changes = [(a, b) for a, b in zip(left, right) if a != b]
    if len(changes) != 1:
        return False
    a, b = changes[0]
    if len(a) < 6 or len(a) != len(b) or not a.isalpha():
        return False
    for i in range(1, len(a) - 1):
        if a[:i] + a[i + 1] + a[i] + a[i + 2:] == b:
            return True
    return False
