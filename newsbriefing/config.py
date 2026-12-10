from __future__ import annotations

import os
import shutil
import stat
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


def _user_directories(
    system: str | None = None,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[Path, Path]:
    system = system or sys.platform
    home = home or Path.home()
    if environ is None:
        environ = os.environ
    if system == "win32":
        config_home = Path(environ.get("APPDATA", home / "AppData" / "Roaming"))
        data_home = Path(environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
    elif system == "darwin":
        support = home / "Library" / "Application Support"
        config_home = support
        data_home = support
    else:
        config_home = Path(environ.get("XDG_CONFIG_HOME", home / ".config"))
        data_home = Path(environ.get("XDG_DATA_HOME", home / ".local" / "share"))
    return (
        config_home / "personal-news-system",
        data_home / "personal-news-system" / "reports",
    )


CONFIG_HOME, DEFAULT_REPORTS_DIR = _user_directories()
DEFAULT_CONFIG = CONFIG_HOME / "config.toml"
EXAMPLE_CONFIG = Path(__file__).resolve().parent / "example.toml"
KEY_FILE = Path.home() / ".weekly_briefing.env"
KEYRING_SERVICE = "personal-news-system"


class ConfigurationError(ValueError):
    """Raised when the user configuration is missing or invalid."""


@dataclass(frozen=True)
class Feed:
    name: str
    url: str
    max_items: int | None = None


@dataclass(frozen=True)
class Topic:
    name: str
    feeds: tuple[Feed, ...]


@dataclass(frozen=True)
class Settings:
    days: int = 7
    max_per_source: int = 8
    max_per_topic: int = 30
    max_for_ai: int = 40
    fetch_timeout: int = 15
    max_workers: int = 12
    request_interval: float = 1.0
    output_dir: Path = DEFAULT_REPORTS_DIR
    backend: str = "auto"
    gemini_model: str = ""
    gemini_base: str = "https://generativelanguage.googleapis.com"
    ollama_model: str = "llama3.2"
    ollama_host: str = "http://localhost:11434"
    audience: str = "a reader interested in the configured topics"
    summary_prompt: str = (
        "Summarize the following recent items for {audience} in 4-8 concise "
        "bullets. Distinguish reported events from predictions, avoid adding "
        "unsupported claims, and cite item numbers in brackets. End with a "
        "'Why it matters:' sentence. Topic: {topic}.\n\nItems:\n{items}"
    )
    prediction_hints: tuple[str, ...] = ()
    excluded_title_phrases: tuple[str, ...] = ()


@dataclass(frozen=True)
class AppConfig:
    path: Path
    settings: Settings
    topics: tuple[Topic, ...]


def _positive_int(table: dict[str, Any], key: str, default: int) -> int:
    value = table.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ConfigurationError(f"settings.{key} must be a positive integer")
    return value


def _string_tuple(value: Any, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigurationError(f"settings.{key} must be an array of strings")
    return tuple(value)


def _parse_config(data: dict[str, Any], path: Path) -> AppConfig:
    raw_settings = data.get("settings", {})
    if not isinstance(raw_settings, dict):
        raise ConfigurationError("[settings] must be a TOML table")

    backend = str(raw_settings.get("backend", "auto")).lower()
    if backend not in {"auto", "gemini", "ollama", "none"}:
        raise ConfigurationError("settings.backend must be auto, gemini, ollama, or none")

    output_value = raw_settings.get("output_dir")
    if output_value is None:
        output_dir = Settings.output_dir
    else:
        if not isinstance(output_value, str) or not output_value.strip():
            raise ConfigurationError("settings.output_dir must be a non-empty path")
        output_dir = Path(output_value).expanduser()
        if not output_dir.is_absolute():
            output_dir = path.parent / output_dir

    interval = raw_settings.get("request_interval", 1.0)
    if not isinstance(interval, (int, float)) or isinstance(interval, bool) or interval < 0:
        raise ConfigurationError("settings.request_interval must be a non-negative number")

    summary_prompt = raw_settings.get("summary_prompt", Settings.summary_prompt)
    if not isinstance(summary_prompt, str) or not summary_prompt.strip():
        raise ConfigurationError("settings.summary_prompt must be a non-empty string")
    audience = raw_settings.get("audience", Settings.audience)
    if not isinstance(audience, str):
        raise ConfigurationError("settings.audience must be a string")

    settings = Settings(
        days=_positive_int(raw_settings, "days", 7),
        max_per_source=_positive_int(raw_settings, "max_per_source", 8),
        max_per_topic=_positive_int(raw_settings, "max_per_topic", 30),
        max_for_ai=_positive_int(raw_settings, "max_for_ai", 40),
        fetch_timeout=_positive_int(raw_settings, "fetch_timeout", 15),
        max_workers=_positive_int(raw_settings, "max_workers", 12),
        request_interval=float(interval),
        output_dir=output_dir,
        backend=backend,
        gemini_model=str(raw_settings.get("gemini_model", "")),
        gemini_base=str(raw_settings.get("gemini_base", Settings.gemini_base)),
        ollama_model=str(raw_settings.get("ollama_model", Settings.ollama_model)),
        ollama_host=str(raw_settings.get("ollama_host", Settings.ollama_host)),
        audience=audience,
        summary_prompt=summary_prompt,
        prediction_hints=_string_tuple(
            raw_settings.get("prediction_hints", []), "prediction_hints"
        ),
        excluded_title_phrases=_string_tuple(
            raw_settings.get("excluded_title_phrases", []), "excluded_title_phrases"
        ),
    )

    raw_topics = data.get("topics")
    if not isinstance(raw_topics, list) or not raw_topics:
        raise ConfigurationError("Add at least one [[topics]] section to the config")

    topics: list[Topic] = []
    seen_names: set[str] = set()
    for index, raw_topic in enumerate(raw_topics, start=1):
        if not isinstance(raw_topic, dict):
            raise ConfigurationError(f"topics entry {index} must be a table")
        name = raw_topic.get("name")
        raw_feeds = raw_topic.get("feeds", [])
        if not isinstance(name, str) or not name.strip():
            raise ConfigurationError(f"topics entry {index} needs a non-empty name")
        if name in seen_names:
            raise ConfigurationError(f"topic name is repeated: {name}")
        if not isinstance(raw_feeds, list) or not raw_feeds:
            raise ConfigurationError(f"topic '{name}' needs at least one [[topics.feeds]]")
        seen_names.add(name)
        feeds: list[Feed] = []
        for feed_index, raw_feed in enumerate(raw_feeds, start=1):
            if not isinstance(raw_feed, dict):
                raise ConfigurationError(f"feed {feed_index} in '{name}' must be a table")
            feed_name = raw_feed.get("name")
            url = raw_feed.get("url")
            limit = raw_feed.get("max_items")
            if not isinstance(feed_name, str) or not feed_name.strip():
                raise ConfigurationError(f"feed {feed_index} in '{name}' needs a name")
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                raise ConfigurationError(
                    f"feed '{feed_name}' in '{name}' needs an http(s) URL"
                )
            if limit is not None and (
                not isinstance(limit, int) or isinstance(limit, bool) or limit < 1
            ):
                raise ConfigurationError(f"feed '{feed_name}' max_items must be positive")
            feeds.append(Feed(feed_name, url, limit))
        topics.append(Topic(name.strip(), tuple(feeds)))
    return AppConfig(path=path, settings=settings, topics=tuple(topics))


def load_config(path: Path | str | None = None) -> AppConfig:
    config_path = Path(path or os.environ.get("NEWS_BRIEFING_CONFIG", DEFAULT_CONFIG))
    config_path = config_path.expanduser().resolve()
    try:
        with config_path.open("rb") as stream:
            data = tomllib.load(stream)
    except FileNotFoundError as exc:
        raise ConfigurationError(
            f"Configuration not found: {config_path}. Run "
            "'python weekly_briefing.py --init-config' to create a starter."
        ) from exc
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigurationError(f"Cannot read {config_path}: {exc}") from exc
    return _parse_config(data, config_path)


def initialize_config(path: Path | str | None = None) -> Path:
    config_path = Path(path or DEFAULT_CONFIG).expanduser().resolve()
    if config_path.exists():
        raise ConfigurationError(f"Refusing to overwrite existing config: {config_path}")
    config_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(EXAMPLE_CONFIG, config_path)
    try:
        config_path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass
    return config_path


def load_key_file() -> None:
    if not KEY_FILE.is_file():
        return
    try:
        if KEY_FILE.stat().st_mode & 0o077:
            print(f"Warning: restrict permissions on {KEY_FILE} (for example chmod 600).")
        with KEY_FILE.open(encoding="utf-8") as stream:
            for line in stream:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                name, _, value = line.partition("=")
                os.environ.setdefault(name.strip(), value.strip().strip("\"'"))
    except OSError as exc:
        raise ConfigurationError(f"Cannot read API key file {KEY_FILE}: {exc}") from exc


def get_secret(name: str) -> str | None:
    try:
        import keyring
        from keyring.errors import NoKeyringError
    except ImportError:
        return None
    try:
        return keyring.get_password(KEYRING_SERVICE, name)
    except NoKeyringError:
        return None


def store_secret(name: str, value: str) -> None:
    try:
        import keyring
        from keyring.errors import NoKeyringError
    except ImportError as exc:
        raise ConfigurationError(
            "Secure credential storage is unavailable. Reinstall the app dependencies."
        ) from exc
    try:
        keyring.set_password(KEYRING_SERVICE, name, value)
    except NoKeyringError as exc:
        raise ConfigurationError(
            "No OS credential store is available. Keep the key in an environment "
            "variable instead, or enable a system keychain/credential manager."
        ) from exc
