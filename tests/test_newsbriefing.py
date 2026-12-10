from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from newsbriefing.collector import CollectionResult, FeedCollector, NewsItem
from newsbriefing.config import (
    AppConfig,
    ConfigurationError,
    Feed,
    Settings,
    Topic,
    _parse_config,
    _user_directories,
    DEFAULT_CONFIG,
    initialize_config,
    load_config,
    store_secret,
)
from newsbriefing.gui import run_gui
from newsbriefing import reports
from newsbriefing.reports import build_html, render_markdown
from newsbriefing.service import generate_briefing
from newsbriefing.summarizers import Summarizer


class ConfigTests(unittest.TestCase):
    def test_user_config_parses_and_keeps_topics_out_of_python(self) -> None:
        config = load_config(Path(__file__).parents[1] / "newsbriefing" / "example.toml")
        self.assertEqual(len(config.topics), 1)
        self.assertEqual(config.topics[0].name, "Example topic")
        self.assertEqual(config.topics[0].feeds[0].name, "Example RSS feed")

    def test_rejects_non_http_feed_urls(self) -> None:
        data = {
            "topics": [{"name": "Topic", "feeds": [{"name": "Feed", "url": "file:///etc/passwd"}]}]
        }
        with self.assertRaisesRegex(ConfigurationError, "http\\(s\\) URL"):
            _parse_config(data, Path("user.toml"))

    def test_rejects_zero_limits(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "positive integer"):
            _parse_config(
                {"settings": {"days": 0}, "topics": [{"name": "x", "feeds": [
                    {"name": "f", "url": "https://example.com/feed.xml"}
                ]}]},
                Path("user.toml"),
            )

    def test_initializes_config_without_overwriting_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = initialize_config(Path(directory) / "config.toml")
            self.assertTrue(path.is_file())
            self.assertEqual(load_config(path).topics[0].name, "Example topic")
            with self.assertRaisesRegex(ConfigurationError, "Refusing to overwrite"):
                initialize_config(path)

    def test_default_config_and_report_paths_follow_os_conventions(self) -> None:
        home = Path("/home/tester")
        windows_config, windows_reports = _user_directories(
            "win32",
            home,
            {"APPDATA": "/profile/Roaming", "LOCALAPPDATA": "/profile/Local"},
        )
        self.assertEqual(windows_config, Path("/profile/Roaming/personal-news-system"))
        self.assertEqual(
            windows_reports, Path("/profile/Local/personal-news-system/reports")
        )

        mac_config, mac_reports = _user_directories("darwin", home, {})
        self.assertEqual(
            mac_config, home / "Library" / "Application Support" / "personal-news-system"
        )
        self.assertEqual(
            mac_reports,
            home / "Library" / "Application Support" / "personal-news-system" / "reports",
        )

        linux_config, linux_reports = _user_directories(
            "linux",
            home,
            {"XDG_CONFIG_HOME": "/tmp/test-config", "XDG_DATA_HOME": "/tmp/test-data"},
        )
        self.assertEqual(linux_config, Path("/tmp/test-config/personal-news-system"))
        self.assertEqual(
            linux_reports, Path("/tmp/test-data/personal-news-system/reports")
        )

    def test_default_private_files_are_outside_the_project(self) -> None:
        project_root = Path(__file__).parents[1].resolve()
        config_path = DEFAULT_CONFIG.resolve()
        reports_path = Settings.output_dir.resolve()
        self.assertFalse(config_path.is_relative_to(project_root))
        self.assertFalse(reports_path.is_relative_to(project_root))


class CollectorTests(unittest.TestCase):
    def test_collects_only_recent_non_duplicate_non_excluded_items(self) -> None:
        now = datetime(2026, 12, 10, tzinfo=timezone.utc)
        published = time_tuple(now)
        recent_entry = {
            "title": "Useful news",
            "link": "https://example.com/1",
            "published_parsed": published,
            "summary": "<p>Snippet</p>",
        }
        feeds = [
            Feed("Source A", "https://example.com/a"),
            Feed("Source B", "https://example.com/b"),
        ]
        config = AppConfig(
            Path("config.toml"),
            Settings(
                excluded_title_phrases=("deals",),
                prediction_hints=("will ",),
            ),
            (Topic("Topic", tuple(feeds)),),
        )
        parsed = SimpleNamespace(
            entries=[recent_entry, {
                **recent_entry,
                "title": "Old story",
                "link": "https://example.com/old",
                "published_parsed": time_tuple(datetime(2026, 11, 1, tzinfo=timezone.utc)),
            }],
            feed={},
        )
        result = FeedCollector(
            config,
            fetcher=lambda _url, _timeout: parsed,
            clock=lambda: now,
            progress=lambda _message: None,
        ).collect()
        self.assertEqual([item.title for item in result.topics["Topic"]], ["Useful news"])
        self.assertEqual(result.failed_feeds, ())
        self.assertEqual(result.topics["Topic"][0].summary, "Snippet")

    def test_noise_is_counted_and_duplicate_feed_url_is_fetched_once(self) -> None:
        now = datetime(2026, 12, 10, tzinfo=timezone.utc)
        parsed = SimpleNamespace(
            entries=[{
                "title": "Best deals today",
                "link": "https://example.com/deal",
                "published_parsed": time_tuple(now),
            }],
            feed={},
        )
        feed = Feed("Source", "https://example.com/feed")
        config = AppConfig(
            Path("config.toml"),
            Settings(excluded_title_phrases=("deals",)),
            (Topic("First", (feed,)), Topic("Second", (feed,))),
        )
        calls: list[str] = []
        result = FeedCollector(
            config,
            fetcher=lambda url, _timeout: (calls.append(url), parsed)[1],
            clock=lambda: now,
            progress=lambda _message: None,
        ).collect()
        self.assertEqual(calls, [feed.url])
        self.assertEqual(result.excluded_count, 1)


class SummaryTests(unittest.TestCase):
    def test_uses_configured_audience_and_none_backend(self) -> None:
        item = NewsItem("Headline", "https://example.com", "Source", datetime.now(timezone.utc))
        settings = Settings(
            backend="none",
            summary_prompt="For {audience}: {topic} {items}",
            audience="test reader",
        )
        summarizer = Summarizer(settings, environment={})
        self.assertIsNone(summarizer.get_provider())
        self.assertEqual(summarizer.summarize("topic", [item]), (None, None))

    def test_reads_gemini_key_from_injected_credential_store(self) -> None:
        summarizer = Summarizer(
            Settings(backend="auto"),
            environment={},
            secret_lookup=lambda name: "stored-key" if name == "GEMINI_API_KEY" else None,
        )
        self.assertEqual(summarizer._provider()[0], "Gemini")

    def test_stores_gemini_key_via_keyring_without_echoing_it(self) -> None:
        import keyring

        with patch.object(keyring, "set_password") as set_password:
            store_secret("GEMINI_API_KEY", "dummy-test-key")
        set_password.assert_called_once_with(
            "personal-news-system", "GEMINI_API_KEY", "dummy-test-key"
        )

    def test_retries_a_rate_limit_once(self) -> None:
        attempts = 0

        def fake_request(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("HTTP 429: limited")
            return "summary"

        item = NewsItem("Headline", "", "Source", datetime.now(timezone.utc))
        summarizer = Summarizer(
            Settings(backend="gemini"),
            environment={"SUMMARY_BACKEND": "gemini", "GEMINI_API_KEY": "test-key"},
            pause=lambda _seconds: None,
        )
        with patch.object(summarizer, "_gemini", side_effect=fake_request):
            provider = ("Gemini", summarizer._gemini)
            self.assertEqual(summarizer.summarize("topic", [item], provider), ("summary", None))
        self.assertEqual(attempts, 2)


class ReportTests(unittest.TestCase):
    def test_escapes_untrusted_html_and_rejects_non_http_links(self) -> None:
        item = NewsItem(
            '<img src=x onerror="bad">',
            "javascript:alert(1)",
            "Source",
            datetime(2026, 12, 10, tzinfo=timezone.utc),
        )
        page = build_html(date(2026, 12, 10), {"Topic": [item]}, {}, "", [], 7)
        self.assertNotIn("<img", page)
        self.assertNotIn("javascript:", page)
        self.assertIn("&lt;img", page)

    def test_markdown_retains_safe_article_link(self) -> None:
        item = NewsItem("Headline", "https://example.com/story", "Source", datetime.now(timezone.utc))
        rendered = render_markdown(date.today(), {"Topic": [item]}, {}, "", [], 7)
        self.assertIn("[Headline](https://example.com/story)", rendered)

    def test_opens_files_with_each_native_platform_handler(self) -> None:
        path = Path("briefing.html")
        with (
            patch("newsbriefing.reports.platform.system", return_value="Darwin"),
            patch("newsbriefing.reports.shutil.which", return_value=None),
            patch("newsbriefing.reports.subprocess.Popen") as popen,
        ):
            reports.open_file(path)
            popen.assert_called_once_with(["open", str(path)])

        with (
            patch("newsbriefing.reports.platform.system", return_value="Windows"),
            patch("newsbriefing.reports.shutil.which", return_value=None),
            patch("newsbriefing.reports.os.startfile", create=True) as startfile,
        ):
            reports.open_file(path)
            startfile.assert_called_once_with(str(path))

        with (
            patch("newsbriefing.reports.platform.system", return_value="Linux"),
            patch("newsbriefing.reports.shutil.which", side_effect=lambda app: "/usr/bin/xdg-open" if app == "xdg-open" else None),
            patch("newsbriefing.reports.subprocess.Popen") as popen,
        ):
            reports.open_file(path)
            popen.assert_called_once_with(["xdg-open", str(path)])


class ServiceTests(unittest.TestCase):
    def test_writes_markdown_and_html_when_pdf_is_unavailable(self) -> None:
        now = date(2026, 12, 10)
        with tempfile.TemporaryDirectory() as output:
            config = AppConfig(
                Path("config.toml"),
                Settings(backend="none", output_dir=Path(output)),
                (Topic("Topic", (Feed("Feed", "https://example.com/feed"),)),),
            )
            collector = SimpleNamespace(
                collect=lambda: CollectionResult({"Topic": []}, (), 0)
            )
            summarizer = SimpleNamespace(get_provider=lambda: None)
            with patch("newsbriefing.service.write_pdf", return_value="not installed"):
                result = generate_briefing(
                    config,
                    collector=collector,
                    summarizer=summarizer,
                    clock=lambda: now,
                    progress=lambda _message: None,
                )
            self.assertTrue(result.markdown_path.is_file())
            self.assertTrue(result.html_path.is_file())
            self.assertIsNone(result.pdf_path)
            self.assertTrue(any("PDF not created" in warning for warning in result.warnings))


class GuiTests(unittest.TestCase):
    def test_reports_unavailable_display_cleanly(self) -> None:
        import tkinter

        with patch("newsbriefing.gui.tk.Tk", side_effect=tkinter.TclError("no display")):
            with self.assertRaisesRegex(OSError, "display are available"):
                run_gui(Path("config.toml"))


def time_tuple(value: datetime) -> tuple[int, int, int, int, int, int, int, int, int]:
    return value.utctimetuple()


if __name__ == "__main__":
    unittest.main()
