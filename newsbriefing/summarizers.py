from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Callable

from newsbriefing.collector import NewsItem
from newsbriefing.config import Settings, get_secret


class SummaryError(RuntimeError):
    pass


def _json_request(
    url: str,
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 60,
) -> dict:
    request_headers = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=request_headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def _http_error(error: urllib.error.HTTPError) -> SummaryError:
    try:
        data = json.loads(error.read())
        message = data.get("error", {}).get("message", "")
    except (OSError, ValueError, AttributeError):
        message = ""
    return SummaryError(f"HTTP {error.code}: {message[:160]}".strip())


class Summarizer:
    def __init__(
        self,
        settings: Settings,
        environment: dict[str, str] | None = None,
        request: Callable[..., dict] = _json_request,
        pause: Callable[[float], None] = time.sleep,
        secret_lookup: Callable[[str], str | None] = get_secret,
    ) -> None:
        self.settings = settings
        self.environment = environment if environment is not None else os.environ
        self.request = request
        self.pause = pause
        self.secret_lookup = secret_lookup
        self._models: list[str] | None = None

    def _gemini_key(self) -> str | None:
        return self.environment.get("GEMINI_API_KEY") or self.secret_lookup("GEMINI_API_KEY")

    def _provider(self) -> tuple[str, Callable[[str], str]] | None:
        configured = self.environment.get("SUMMARY_BACKEND", self.settings.backend).lower()
        if configured == "none":
            return None
        if configured not in {"auto", "gemini", "ollama"}:
            raise SummaryError("SUMMARY_BACKEND must be auto, gemini, ollama, or none")
        api_key = self._gemini_key()
        if configured == "gemini" or (configured == "auto" and api_key):
            if not api_key:
                raise SummaryError("Gemini selected but GEMINI_API_KEY is not set")
            return "Gemini", self._gemini
        if configured == "ollama":
            return "Ollama", self._ollama
        if configured == "auto" and self._ollama_available():
            return "Ollama", self._ollama
        return None

    def summarize(
        self,
        topic: str,
        items: list[NewsItem],
        provider: tuple[str, Callable[[str], str]] | None = None,
    ) -> tuple[str | None, str | None]:
        backend = provider if provider is not None else self._provider()
        if not backend or not items:
            return None, None
        name, call = backend
        lines = [
            f"[{index}] ({item.source}) {item.title} - {item.summary}"
            for index, item in enumerate(items[: self.settings.max_for_ai], start=1)
        ]
        prompt = self.settings.summary_prompt.format(
            audience=self.settings.audience,
            topic=topic,
            items="\n".join(lines),
        )
        for attempt in range(2):
            try:
                return call(prompt), None
            except Exception as exc:
                message = str(exc)[:200] or type(exc).__name__
                if attempt == 0 and "429" in message:
                    self.pause(30)
                    continue
                return None, f"{name} failed for '{topic}' ({message})"
        return None, f"{name} failed for '{topic}' (retry limit reached)"

    def _gemini_models(self) -> list[str]:
        if self._models is not None:
            return self._models
        forced_model = self.environment.get("GEMINI_MODEL", self.settings.gemini_model)
        if forced_model:
            self._models = [forced_model]
            return self._models
        base = self.environment.get("GEMINI_BASE", self.settings.gemini_base)
        key = self._gemini_key()
        if not key:
            raise SummaryError("Gemini selected but GEMINI_API_KEY is not set")
        try:
            data = self.request(
                f"{base}/v1beta/models?pageSize=200",
                headers={"x-goog-api-key": key},
                timeout=20,
            )
        except urllib.error.HTTPError as exc:
            raise _http_error(exc) from exc
        candidates: list[tuple[bool, float, str]] = []
        for model in data.get("models", []):
            name = model.get("name", "").split("/", 1)[-1]
            match = re.match(r"^gemini-([\d.]+)-flash(-lite)?$", name)
            if match and "generateContent" in model.get("supportedGenerationMethods", []):
                candidates.append((bool(match.group(2)), float(match.group(1)), name))
        candidates.sort(reverse=True)
        self._models = [name for _, _, name in candidates[:4]]
        if not self._models:
            raise SummaryError("No compatible Gemini Flash model is available for this key")
        return self._models

    def _gemini(self, prompt: str) -> str:
        base = self.environment.get("GEMINI_BASE", self.settings.gemini_base)
        key = self._gemini_key()
        if not key:
            raise SummaryError("Gemini selected but GEMINI_API_KEY is not set")
        last_error: Exception = SummaryError("No Gemini model was attempted")
        for model in self._gemini_models():
            for thinking_off in (True, False):
                generation = {"temperature": 0.2}
                if thinking_off:
                    generation["thinkingConfig"] = {"thinkingBudget": 0}
                payload = {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": generation,
                }
                try:
                    result = self.request(
                        f"{base}/v1beta/models/{model}:generateContent",
                        payload,
                        headers={"x-goog-api-key": key},
                        timeout=60,
                    )
                    return result["candidates"][0]["content"]["parts"][0]["text"].strip()
                except urllib.error.HTTPError as exc:
                    last_error = _http_error(exc)
                    if exc.code == 400 and thinking_off:
                        continue
                    if exc.code in (404, 429):
                        break
                    raise last_error from exc
                except Exception as exc:
                    last_error = exc
                    break
        raise SummaryError(str(last_error)) from last_error

    def _ollama(self, prompt: str) -> str:
        host = self.environment.get("OLLAMA_HOST", self.settings.ollama_host).rstrip("/")
        model = self.environment.get("OLLAMA_MODEL", self.settings.ollama_model)
        result = self.request(
            f"{host}/api/chat",
            {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "options": {"temperature": 0.2, "num_ctx": 8192},
            },
            timeout=900,
        )
        return result["message"]["content"].strip()

    def _ollama_available(self) -> bool:
        host = self.environment.get("OLLAMA_HOST", self.settings.ollama_host).rstrip("/")
        try:
            self.request(f"{host}/api/tags", timeout=2)
            return True
        except (OSError, urllib.error.URLError, TimeoutError):
            return False

    def get_provider(self) -> tuple[str, Callable[[str], str]] | None:
        return self._provider()
