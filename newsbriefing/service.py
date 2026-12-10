from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

from newsbriefing.collector import FeedCollector
from newsbriefing.config import AppConfig
from newsbriefing.reports import (
    best_report,
    build_html,
    newest_report,
    render_markdown,
    write_pdf,
)
from newsbriefing.summarizers import Summarizer, SummaryError


@dataclass(frozen=True)
class BriefingResult:
    report_date: date
    markdown_path: Path
    html_path: Path
    pdf_path: Path | None
    warnings: tuple[str, ...]
    reused: bool = False


def generate_briefing(
    config: AppConfig,
    progress: Callable[[str], None] = print,
    open_existing: bool = False,
    fresh: bool = False,
    collector: FeedCollector | None = None,
    summarizer: Summarizer | None = None,
    clock: Callable[[], date] = date.today,
    pause: Callable[[float], None] = time.sleep,
) -> BriefingResult:
    report_date = clock()
    output_dir = config.settings.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    base = output_dir / f"briefing-{report_date.isoformat()}"
    if open_existing and not fresh and best_report(base):
        return BriefingResult(
            report_date, base.with_suffix(".md"), base.with_suffix(".html"),
            base.with_suffix(".pdf") if base.with_suffix(".pdf").exists() else None,
            (), reused=True,
        )

    collected = (collector or FeedCollector(config, progress=progress)).collect()
    summary_client = summarizer or Summarizer(config.settings)
    summaries: dict[str, str] = {}
    warnings = [f"Could not read: {feed}" for feed in collected.failed_feeds]
    try:
        provider = summary_client.get_provider()
    except SummaryError as exc:
        provider = None
        warnings.append(f"Could not initialize AI summarizer: {exc}")
    if provider is None:
        if not any(warning.startswith("Could not initialize AI summarizer:") for warning in warnings):
            warnings.append("No AI summary this run; configure Gemini or run an Ollama server.")
    else:
        completed = 0
        for topic, items in collected.topics.items():
            if not items:
                continue
            if completed and config.settings.request_interval:
                pause(config.settings.request_interval)
            progress(f"Summarizing '{topic}' with {provider[0]}...")
            summary, error = summary_client.summarize(topic, items, provider)
            if error:
                warnings.append(error)
            elif summary:
                summaries[topic] = summary
            completed += 1

    notes = [
        "AI summaries are based on headlines and short snippets. Follow the source links "
        "before relying on details."
    ]
    if collected.excluded_count:
        notes.append(f"{collected.excluded_count} items matching configured exclusions were omitted.")
    notes.extend(warnings)

    markdown_path = base.with_suffix(".md")
    html_path = base.with_suffix(".html")
    pdf_path = base.with_suffix(".pdf")
    markdown_path.write_text(
        render_markdown(
            report_date, collected.topics, summaries,
            provider[0] if provider else "", notes, config.settings.days,
        ),
        encoding="utf-8",
    )
    page = build_html(
        report_date, collected.topics, summaries,
        provider[0] if provider else "", notes, config.settings.days,
    )
    html_path.write_text(page, encoding="utf-8")
    pdf_problem = write_pdf(page, pdf_path)
    if pdf_problem:
        warnings.append(f"PDF not created: {pdf_problem}")
        if not pdf_path.exists():
            pdf_path = None

    progress(f"Wrote {markdown_path}")
    progress(f"Wrote {html_path}")
    if pdf_path:
        progress(f"Wrote {pdf_path}")
    else:
        progress(f"PDF not created: {pdf_problem}")
    return BriefingResult(
        report_date, markdown_path, html_path, pdf_path, tuple(warnings)
    )


def latest_report(config: AppConfig) -> Path | None:
    return newest_report(config.settings.output_dir)
