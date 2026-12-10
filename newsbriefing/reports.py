from __future__ import annotations

import html
import os
import platform
import re
import shutil
import subprocess
import tempfile
from datetime import date
from pathlib import Path

from newsbriefing.collector import NewsItem


CSS = """
@page { size: A4; margin: 16mm 15mm; }
body { font-family: "DejaVu Sans", "Segoe UI", Helvetica, Arial, sans-serif;
       font-size: 10pt; line-height: 1.45; color: #1d2330; max-width: 820px;
       margin: 24px auto; padding: 0 16px; }
h1 { font-size: 20pt; margin: 0 0 2px; }
.sub { color: #5b6477; margin: 0 0 18px; }
h2 { font-size: 13.5pt; margin: 26px 0 8px; padding-bottom: 4px;
     border-bottom: 2px solid #d9deea; break-after: avoid; }
.summary { background: #f3f6fc; border-left: 4px solid #4c6fd1;
           padding: 8px 14px; margin: 8px 0 14px; break-inside: avoid; }
.summary .label { font-size: 8.5pt; text-transform: uppercase;
                  letter-spacing: .04em; color: #4c6fd1; margin-bottom: 4px; }
.summary ul { margin: 4px 0 6px 18px; padding: 0; }
.summary li { margin: 3px 0; }
.summary p { margin: 6px 0 2px; }
.summary p.why { font-weight: 600; }
.ref { color: #7a869f; font-size: 8.5pt; }
ol.items { margin: 0; padding-left: 24px; }
ol.items li { margin: 0 0 8px; break-inside: avoid; }
ol.items a { color: #1a3fa6; text-decoration: none; font-weight: 600; }
.tag { font-size: 7.5pt; background: #fff1d6; color: #7a4b00; padding: 1px 6px;
       border-radius: 8px; margin-left: 6px; white-space: nowrap; }
.meta { color: #6a7388; font-size: 8.5pt; }
.snip { color: #3b4357; font-size: 9pt; margin-top: 1px; }
.muted { color: #6a7388; font-style: italic; }
.notes { margin-top: 28px; padding-top: 10px; border-top: 1px solid #d9deea;
         color: #6a7388; font-size: 8.5pt; }
.notes p { margin: 3px 0; }
"""


def _safe_link(url: str) -> str:
    return url if url.startswith(("https://", "http://")) else ""


def _markdown_inline(text: str) -> str:
    escaped = html.escape(text)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?![*\w])", r"<em>\1</em>", escaped)
    return re.sub(r"\[(\d+(?:,\s*\d+)*)\]", r'<span class="ref">[\1]</span>', escaped)


def _markdown_block(text: str) -> str:
    output: list[str] = []
    in_list = False
    for line in text.splitlines():
        stripped = line.strip()
        match = re.match(r"^[-*•]\s+(.*)", stripped)
        if match:
            if not in_list:
                output.append("<ul>")
                in_list = True
            output.append(f"<li>{_markdown_inline(match.group(1))}</li>")
            continue
        if in_list:
            output.append("</ul>")
            in_list = False
        if stripped:
            css_class = ' class="why"' if stripped.lower().startswith("why it matters") else ""
            output.append(f"<p{css_class}>{_markdown_inline(stripped)}</p>")
    if in_list:
        output.append("</ul>")
    return "\n".join(output)


def render_markdown(
    report_date: date,
    topics: dict[str, list[NewsItem]],
    summaries: dict[str, str],
    backend_name: str,
    notes: list[str],
    days: int,
) -> str:
    lines = [f"# Weekly news briefing - {report_date.isoformat()}", ""]
    lines.extend((f"_Last {days} days._", ""))
    for topic, items in topics.items():
        lines.extend((f"## {topic}", ""))
        if not items:
            lines.extend(("_Nothing new in this period._", ""))
            continue
        if topic in summaries:
            lines.extend(
                (
                    f"**Summary ({backend_name}, from headlines and snippets):**",
                    "",
                    summaries[topic],
                    "",
                    "**All items** (numbers match the summary):",
                    "",
                )
            )
        for index, item in enumerate(items, start=1):
            title = item.title.replace("[", "\\[").replace("]", "\\]")
            link = _safe_link(item.link)
            headline = f"[{title}]({link})" if link else title
            tag = f" `{item.kind}`" if item.kind else ""
            lines.append(
                f"{index}. **{headline}**{tag} - {item.source}, {item.date:%b %d}"
            )
            if item.summary:
                lines.append(f"   - {item.summary}")
        lines.append("")
    lines.extend(("---", ""))
    lines.extend(f"_{note}_" for note in notes)
    return "\n".join(lines) + "\n"


def build_html(
    report_date: date,
    topics: dict[str, list[NewsItem]],
    summaries: dict[str, str],
    backend_name: str,
    notes: list[str],
    days: int,
) -> str:
    escape = html.escape
    parts = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>Weekly news briefing - {escape(report_date.isoformat())}</title>",
        f"<style>{CSS}</style></head><body>",
        "<h1>Weekly news briefing</h1>",
        f'<p class="sub">{escape(report_date.isoformat())} &middot; last {days} days</p>',
    ]
    for topic, items in topics.items():
        parts.append(f"<h2>{escape(topic)}</h2>")
        if not items:
            parts.append('<p class="muted">Nothing new in this period.</p>')
            continue
        if topic in summaries:
            parts.append(
                '<div class="summary">'
                f'<div class="label">Summary ({escape(backend_name)}, based on headlines '
                "and snippets)</div>"
                f"{_markdown_block(summaries[topic])}</div>"
            )
        parts.append('<ol class="items">')
        for item in items:
            link = _safe_link(item.link)
            title = escape(item.title)
            if link:
                title = f'<a href="{escape(link, quote=True)}">{title}</a>'
            tag = f'<span class="tag">{escape(item.kind)}</span>' if item.kind else ""
            snippet = f'<div class="snip">{escape(item.summary)}</div>' if item.summary else ""
            parts.append(
                f"<li>{title}{tag}<div class=\"meta\">{escape(item.source)} &middot; "
                f"{item.date:%b %d}</div>{snippet}</li>"
            )
        parts.append("</ol>")
    parts.append(
        '<div class="notes">'
        + "".join(f"<p>{escape(note)}</p>" for note in notes)
        + "</div></body></html>"
    )
    return "\n".join(parts)


def write_pdf(page: str, path: Path) -> str | None:
    try:
        from weasyprint import HTML
    except Exception as exc:
        return (
            f"{type(exc).__name__}. Install the optional PDF dependencies or "
            "open the HTML report and use Print to PDF."
        )
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f"{path.stem}.",
            suffix=".tmp.pdf",
            dir=path.parent,
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
        HTML(string=page).write_pdf(temporary_path)
        temporary_path.replace(path)
    except Exception as exc:
        return f"{type(exc).__name__}: {str(exc)[:150]}"
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return None


def best_report(base: Path) -> Path | None:
    for suffix in (".pdf", ".html"):
        candidate = base.with_suffix(suffix)
        if candidate.is_file():
            return candidate
    return None


def newest_report(directory: Path) -> Path | None:
    try:
        bases = sorted(
            (path.with_suffix("") for path in directory.iterdir()
             if re.fullmatch(r"briefing-\d{4}-\d{2}-\d{2}\.(pdf|html)", path.name)),
            reverse=True,
        )
    except OSError:
        return None
    for base in bases:
        candidate = best_report(base)
        if candidate:
            return candidate
    return None


def open_file(path: Path) -> None:
    if shutil.which("wslpath") and shutil.which("explorer.exe"):
        windows_path = subprocess.check_output(
            ["wslpath", "-w", str(path)], text=True
        ).strip()
        subprocess.Popen(["explorer.exe", windows_path])
    elif platform.system() == "Darwin":
        subprocess.Popen(["open", str(path)])
    elif platform.system() == "Windows":
        os_startfile = getattr(os, "startfile", None)
        if os_startfile is None:
            raise OSError("Windows file opener is unavailable")
        os_startfile(str(path))
    elif shutil.which("xdg-open"):
        subprocess.Popen(["xdg-open", str(path)])
    else:
        raise OSError(f"No supported file opener found; open this file manually: {path}")
