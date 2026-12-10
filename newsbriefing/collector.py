from __future__ import annotations

import re
import socket
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

import feedparser

from newsbriefing.config import AppConfig, Feed


_original_getaddrinfo = socket.getaddrinfo


def _ipv4_first(
    host: str | None,
    port: str | int | None,
    family: int = 0,
    type: int = 0,
    proto: int = 0,
    flags: int = 0,
) -> list[tuple]:
    addresses = _original_getaddrinfo(host, port, family, type, proto, flags)
    return sorted(addresses, key=lambda address: address[0] != socket.AF_INET)


socket.getaddrinfo = _ipv4_first


@dataclass(frozen=True)
class NewsItem:
    title: str
    link: str
    source: str
    date: datetime
    kind: str = ""
    summary: str = ""


@dataclass(frozen=True)
class CollectionResult:
    topics: dict[str, list[NewsItem]]
    failed_feeds: tuple[str, ...]
    excluded_count: int


def clean_text(text: str, limit: int = 220) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = re.sub(r"&nbsp;|&#160;", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def clean_summary(title: str, raw: str) -> str:
    text = clean_text(raw, 400)
    match = re.search(r"Points:\s*(\d+)\s*#\s*Comments:\s*(\d+)", text)
    if text.startswith("Article URL:") and match:
        return f"{match.group(1)} points, {match.group(2)} comments on Hacker News"
    if text.strip().lower() in {"comments", ""}:
        return ""
    if text.lower().startswith(title.lower()[:40]):
        return ""
    return clean_text(text)


def _datetime(value: object) -> datetime | None:
    if not value:
        return None
    return datetime(*value[:6], tzinfo=timezone.utc)  # type: ignore[index]


def _entry_date(entry: object, feed_date: datetime | None) -> datetime | None:
    for key in ("published_parsed", "updated_parsed"):
        date = _datetime(entry.get(key))  # type: ignore[attr-defined]
        if date:
            return date
    return feed_date


def _fetch_feed(url: str, timeout: int) -> object:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (personal news briefing)"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return feedparser.parse(response.read())


class FeedCollector:
    def __init__(
        self,
        config: AppConfig,
        fetcher: Callable[[str, int], object] = _fetch_feed,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        progress: Callable[[str], None] = print,
    ) -> None:
        self.config = config
        self.fetcher = fetcher
        self.clock = clock
        self.progress = progress

    def collect(self) -> CollectionResult:
        cutoff = self.clock() - timedelta(days=self.config.settings.days)
        feeds_by_url: dict[str, Feed] = {}
        for topic in self.config.topics:
            for feed in topic.feeds:
                feeds_by_url.setdefault(feed.url, feed)

        urls = list(feeds_by_url)
        self.progress(f"Fetching {len(urls)} feeds...")
        if not urls:
            return CollectionResult({}, (), 0)

        results: dict[str, object | Exception] = {}

        def fetch(url: str) -> tuple[str, object | Exception]:
            try:
                return url, self.fetcher(url, self.config.settings.fetch_timeout)
            except Exception as exc:
                return url, exc

        workers = min(self.config.settings.max_workers, len(urls))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(fetch, url) for url in urls]
            for index, future in enumerate(as_completed(futures), start=1):
                url, result = future.result()
                results[url] = result
                self.progress(f"Fetched {index}/{len(urls)} feeds")

        seen_titles: set[str] = set()
        seen_links: set[str] = set()
        failures: list[str] = []
        excluded_count = 0
        topic_items: dict[str, list[NewsItem]] = {}
        settings = self.config.settings

        for topic in self.config.topics:
            items: list[NewsItem] = []
            for feed in topic.feeds:
                parsed = results[feed.url]
                if isinstance(parsed, Exception):
                    failures.append(f"{feed.name} ({type(parsed).__name__})")
                    continue
                entries = getattr(parsed, "entries", [])
                if not entries:
                    failures.append(f"{feed.name} (no entries)")
                    continue
                feed_meta = getattr(parsed, "feed", {})
                feed_date = _datetime(
                    feed_meta.get("updated_parsed") or feed_meta.get("published_parsed")
                )
                max_items = feed.max_items or settings.max_per_source
                accepted = 0
                for entry in entries:
                    if accepted >= max_items:
                        break
                    date = _entry_date(entry, feed_date)
                    if date is None or date < cutoff:
                        continue
                    title = clean_text(entry.get("title", ""), 160)
                    raw_link = entry.get("link", "")
                    link = raw_link if isinstance(raw_link, str) else ""
                    title_key = re.sub(r"\W+", "", title.casefold())
                    if not title or title_key in seen_titles or (link and link in seen_links):
                        continue
                    seen_titles.add(title_key)
                    if link:
                        seen_links.add(link)
                    lowered = title.casefold()
                    if any(phrase.casefold() in lowered for phrase in settings.excluded_title_phrases):
                        excluded_count += 1
                        continue
                    kind = (
                        "possible opinion/prediction"
                        if any(hint.casefold() in lowered for hint in settings.prediction_hints)
                        else ""
                    )
                    summary = clean_summary(
                        title, entry.get("summary", "") or entry.get("description", "")
                    )
                    items.append(
                        NewsItem(
                            title=title,
                            link=link if isinstance(link, str) else "",
                            source=feed.name,
                            date=date,
                            kind=kind,
                            summary=summary,
                        )
                    )
                    accepted += 1
            items.sort(key=lambda item: item.date, reverse=True)
            topic_items[topic.name] = items[: settings.max_per_topic]

        return CollectionResult(topic_items, tuple(failures), excluded_count)
