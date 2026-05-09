from __future__ import annotations
import base64
import json
import re
from dataclasses import dataclass
from typing import Literal
import requests

OLLAMA_DEFAULT_URL = "http://localhost:11434"
OLLAMA_DEFAULT_MODEL = "gemma4:e2b"

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


@dataclass
class AIResponse:
    status: Literal["pass", "fail", "warning", "error"]
    confidence: float
    message: str
    raw: str


class OllamaAgent:
    def __init__(
        self,
        base_url: str = OLLAMA_DEFAULT_URL,
        model: str = OLLAMA_DEFAULT_MODEL,
        timeout: int = 120,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self._available: bool | None = None

    def is_available(self) -> bool:
        if self._available is not None:
            return self._available
        try:
            resp = requests.get(f"{self.base_url}/api/tags", timeout=5)
            if resp.status_code != 200:
                self._available = False
                return False
            tags = resp.json()
            model_base = self.model.split(":")[0]
            names = [m.get("name", "") for m in tags.get("models", [])]
            self._available = any(model_base in n for n in names)
        except Exception:
            self._available = False
        return self._available

    def ask_text(self, prompt: str) -> AIResponse:
        if not self.is_available():
            return AIResponse("warning", 0.0, "Ollama not available or model not pulled.", "")
        try:
            payload = {
                "model": self.model,
                "prompt": prompt,
                "stream": False,
                "format": "json",
            }
            resp = requests.post(
                f"{self.base_url}/api/generate",
                json=payload,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            raw = resp.json().get("response", "")
            return self._parse_response(raw)
        except requests.exceptions.Timeout:
            return AIResponse("warning", 0.0, "AI check timed out.", "")
        except Exception as e:
            return AIResponse("error", 0.0, f"Ollama error: {e}", "")

    def ask_vision(self, prompt: str, image_bytes: bytes) -> AIResponse:
        if not self.is_available():
            return AIResponse("warning", 0.0, "Ollama not available or model not pulled.", "")
        try:
            b64 = base64.b64encode(image_bytes).decode("ascii")
            payload = {
                "model": self.model,
                "prompt": prompt,
                "images": [b64],
                "stream": False,
                "format": "json",
            }
            resp = requests.post(
                f"{self.base_url}/api/generate",
                json=payload,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            raw = resp.json().get("response", "")
            return self._parse_response(raw)
        except requests.exceptions.Timeout:
            return AIResponse("warning", 0.0, "AI vision check timed out.", "")
        except Exception as e:
            return AIResponse("error", 0.0, f"Ollama vision error: {e}", "")

    def ask_plain_text(self, prompt: str) -> str:
        """Call Ollama without JSON mode — returns raw text response."""
        if not self.is_available():
            return ""
        try:
            payload = {"model": self.model, "prompt": prompt, "stream": False}
            resp = requests.post(
                f"{self.base_url}/api/generate",
                json=payload,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            return resp.json().get("response", "")
        except Exception as e:
            return f"(synthesis error: {e})"

    def _parse_response(self, raw: str) -> AIResponse:
        text = raw.strip()
        m = _JSON_FENCE_RE.search(text)
        if m:
            text = m.group(1)
        try:
            data = json.loads(text)
            status = data.get("status", "warning")
            if status not in ("pass", "fail", "warning", "error"):
                status = "warning"
            return AIResponse(
                status=status,
                confidence=float(data.get("confidence", 0.5)),
                message=str(data.get("message", ""))[:2000],
                raw=raw,
            )
        except (json.JSONDecodeError, ValueError):
            return AIResponse(
                status="warning",
                confidence=0.0,
                message=f"AI response could not be parsed: {raw[:200]}",
                raw=raw,
            )
