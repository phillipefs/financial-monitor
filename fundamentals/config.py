"""Paths, environment, versioned JSON specs and a polite HTTP client."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional

import requests
from . import __version__

PKG_DIR = Path(__file__).resolve().parent
REPO_DIR = PKG_DIR.parent
CACHE_DIR = REPO_DIR / ".cache" / "fundamentals"
RAW_DIR = CACHE_DIR / "raw"
WORK_DIR = CACHE_DIR / "work"
OUT_DIR = CACHE_DIR / "out"

for _d in (RAW_DIR, WORK_DIR, OUT_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def load_dotenv_value(name: str) -> Optional[str]:
    """Return ``name`` from the environment, else from the repo ``.env``.

    Minimal KEY=VALUE parser (no new dependency). Values are never printed.
    """
    value = os.environ.get(name)
    if value:
        return value
    env_path = REPO_DIR / ".env"
    if not env_path.exists():
        return None
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        if key.strip() == name:
            return val.strip().strip('"').strip("'")
    return None


def sec_user_agent() -> str:
    """SEC fair-access policy: declare application name and a contact e-mail."""
    ua = load_dotenv_value("FM_SEC_USER_AGENT")
    if not ua or "@" not in ua:
        raise RuntimeError(
            "FM_SEC_USER_AGENT is not set (expected '<app name> <contact e-mail>'). "
            "SEC requests are refused instead of sending a generic User-Agent."
        )
    return ua


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@lru_cache(maxsize=None)
def load_spec(name: str) -> Dict[str, Any]:
    return json.loads((PKG_DIR / name).read_text(encoding="utf-8"))


RUNTIME = PKG_DIR / "freeze" / "runtime_candidate.json"


def methodology_integrity() -> dict:
    """Check the complete manifest-covered production runtime without relying on Git."""
    rt = json.loads(RUNTIME.read_text(encoding="utf-8"))
    actual = {name: hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
              for name in rt["files"] if (path := PKG_DIR / name).is_file()}
    changed = sorted(n for n, h in rt["files"].items() if actual.get(n) != h)
    code = hashlib.sha256()
    for name, digest in sorted(actual.items()):
        code.update(name.encode())
        code.update(digest.encode())
    spec_ok = rt["version"] == "v" + __version__ and actual.get(rt["spec_file"]) == rt["spec_sha256"]
    return {"version": __version__, "tag": rt.get("tag"), "spec_file": rt["spec_file"], "spec_sha256": rt["spec_sha256"],
            "frozen_code_sha256": rt["frozen_code_sha256"], "spec_ok": spec_ok, "code_files_changed": changed,
            "files_checked": len(rt["files"]), "ok": spec_ok and not changed and code.hexdigest() == rt["frozen_code_sha256"]}


class RateLimitedSession:
    """requests session with a minimum interval between calls and retries."""

    def __init__(self, user_agent: str, min_interval: float = 0.2, timeout: int = 60):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"})
        self.min_interval = min_interval
        self.timeout = timeout
        self._lock = threading.Lock()
        self._last = 0.0

    def get(self, url: str, retries: int = 4, **kw) -> requests.Response:
        last_exc: Optional[Exception] = None
        for attempt in range(retries):
            with self._lock:
                wait = self.min_interval - (time.time() - self._last)
                if wait > 0:
                    time.sleep(wait)
                self._last = time.time()
            try:
                resp = self.session.get(url, timeout=self.timeout, **kw)
                if resp.status_code in (429, 503):
                    time.sleep(5 * (attempt + 1))
                    continue
                return resp
            except requests.RequestException as exc:  # network hiccup
                last_exc = exc
                time.sleep(3 * (attempt + 1))
        if last_exc:
            raise last_exc
        raise RuntimeError(f"GET failed after {retries} attempts: {url}")
