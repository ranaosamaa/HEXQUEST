"""
The LLM behind the agents' style coach (see hexquest/agents/styled.py): a small Groq client.

Groq serves open models through an OpenAI-compatible chat API. Only the standard library is used, so the
game server and the bundled exe need no extra package.

The API key is read, in this order, from:
    1. the environment variable GROQ_API_KEY
    2. a ".env" file holding a line  GROQ_API_KEY=gsk_...  in any of these folders:
         - the current working folder
         - backend/                        (running from the source tree:  backend/.env)
         - the folder of the bundled server, and the folder above it
                                           (the standalone game:  next to HexQuest.exe)
Other settings, from the same places:
    GROQ_MODEL     the model (default openai/gpt-oss-120b; openai/gpt-oss-20b and qwen/qwen3.8-27b also
                   work)
    HEXQUEST_LLM   "off" turns the LLM off everywhere; agents then use the rule-based coach

No key, no network, a refusal or a slow answer is never an error for a match: the caller falls back to the
rule-based coach for that decision. After a failure the client rests for a while (BACKOFF_S) instead of
making every turn wait for a service that is down.
"""
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, Optional

API_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "openai/gpt-oss-120b"
BACKOFF_S = 60.0
BACKEND = Path(__file__).resolve().parents[1]


class LLMError(Exception):
    pass


def env_files():
    """Folders searched for a .env file, most specific first."""
    dirs = [Path.cwd(), BACKEND]
    if getattr(sys, "frozen", False):                     # the PyInstaller-built server
        exe = Path(sys.executable).resolve().parent
        dirs += [exe, exe.parent]
    seen, out = set(), []
    for d in dirs:
        f = (d / ".env").resolve()
        if f not in seen:
            seen.add(f)
            out.append(f)
    return out


def read_env_file(path: Path) -> Dict[str, str]:
    out = {}
    try:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def reasoning_options(model: str) -> dict:
    """Reasoning models (gpt-oss) think before they answer; with little thinking they answer in well under a
    second and keep to JSON mode (with the default effort they sometimes break it). The thinking tokens count
    towards max_tokens, which is why the limit leaves room for them."""
    return {"reasoning_effort": "low"} if "gpt-oss" in model else {}


def setting(name: str, default: str = "") -> str:
    if os.environ.get(name):
        return os.environ[name]
    for f in env_files():
        v = read_env_file(f).get(name)
        if v:
            return v
    return default


class GroqClient:
    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None, url: str = API_URL):
        self.api_key = api_key if api_key is not None else setting("GROQ_API_KEY")
        self.model = model or setting("GROQ_MODEL", DEFAULT_MODEL)
        self.url = url
        self.enabled = setting("HEXQUEST_LLM", "on").lower() not in ("off", "0", "false", "no")
        self._rest_until = 0.0
        self._lock = threading.Lock()
        self.calls = self.failures = 0
        self.last_error = ""

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.api_key)

    @property
    def available(self) -> bool:
        return self.configured and time.monotonic() >= self._rest_until

    def status(self) -> dict:
        return {"configured": self.configured, "available": self.available, "model": self.model,
                "calls": self.calls, "failures": self.failures, "last_error": self.last_error}

    def chat_json(self, system: str, user: str, timeout: float = 3.0, max_tokens: int = 400) -> dict:
        """One chat completion in JSON mode; returns the parsed JSON object. Raises LLMError."""
        if not self.configured:
            raise LLMError("no GROQ_API_KEY" if self.enabled else "LLM turned off")
        if not self.available:
            raise LLMError("resting after an error")
        payload = {
            "model": self.model, "temperature": 0.2, "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        payload.update(reasoning_options(self.model))
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.url, data=body, method="POST", headers={
            "Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json",
            "User-Agent": "hexquest-server/1.1",        # Groq's edge refuses the default urllib agent
        })
        with self._lock:
            self.calls += 1
        try:
            with urllib.request.urlopen(req, timeout=max(0.2, timeout)) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            text = data["choices"][0]["message"]["content"]
            out = json.loads(text)
            if not isinstance(out, dict):
                raise ValueError("not a JSON object")
            return out
        except urllib.error.HTTPError as e:
            self._failed(f"HTTP {e.code}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            self._failed(type(e).__name__ if not getattr(e, "reason", None) else str(e.reason)[:60])
        except (KeyError, IndexError, ValueError) as e:
            self._failed(f"bad answer: {type(e).__name__}", rest=False)
        raise AssertionError("unreachable")

    def _failed(self, why: str, rest: bool = True):
        with self._lock:
            self.failures += 1
            self.last_error = why
            if rest:
                self._rest_until = time.monotonic() + BACKOFF_S
        raise LLMError(why)


_client: Optional[GroqClient] = None
_client_lock = threading.Lock()


def client() -> GroqClient:
    """The process-wide client (the key and model are read once)."""
    global _client
    with _client_lock:
        if _client is None:
            _client = GroqClient()
        return _client


def status() -> dict:
    return client().status()
