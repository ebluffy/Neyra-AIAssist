"""Shared SubQ HTTP client: key from ~/.config/subq/api_key, cost cap, retries."""

from __future__ import annotations

import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BASE_URL = "https://api.subq.ai/v1"
KEY_PATH = Path.home() / ".config" / "subq" / "api_key"

# USD per 1M tokens (docs.subq.ai/using-the-api/models)
SNAP_IN = 0.04
SAVANT_IN = 0.10
SAVANT_CACHED_IN = 0.01
SAVANT_OUT = 0.50

DEFAULT_BUDGET_USD = 4.0


def load_api_key() -> str:
    env = (os.environ.get("SUBQ_API_KEY") or "").strip()
    if env:
        return env
    if not KEY_PATH.is_file():
        raise SystemExit(f"missing SubQ key file: {KEY_PATH}")
    key = KEY_PATH.read_text(encoding="utf-8").strip()
    if not key:
        raise SystemExit(f"empty SubQ key file: {KEY_PATH}")
    return key


def mask_secrets(text: str, key: str) -> str:
    if not text:
        return text
    out = text
    if key and key in out:
        out = out.replace(key, "***")
    if key and len(key) > 8:
        out = out.replace(key[:8], "***")
    return out


@dataclass
class CostTracker:
    budget_usd: float = DEFAULT_BUDGET_USD
    snap_input_tokens: int = 0
    savant_prompt_tokens: int = 0
    savant_cached_tokens: int = 0
    savant_completion_tokens: int = 0
    savant_reasoning_tokens: int = 0
    calls_snap: int = 0
    calls_savant: int = 0
    stopped: bool = False
    stop_reason: str = ""
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def snap_cost(self) -> float:
        return self.snap_input_tokens * SNAP_IN / 1_000_000

    def savant_cost(self) -> float:
        cached = self.savant_cached_tokens
        prompt = max(0, self.savant_prompt_tokens - cached)
        return (
            prompt * SAVANT_IN / 1_000_000
            + cached * SAVANT_CACHED_IN / 1_000_000
            + self.savant_completion_tokens * SAVANT_OUT / 1_000_000
        )

    def total_usd(self) -> float:
        with self._lock:
            return self.snap_cost() + self.savant_cost()

    def remaining(self) -> float:
        return self.budget_usd - self.total_usd()

    def check_budget(self, reserve: float = 0.02) -> None:
        if self.total_usd() + reserve >= self.budget_usd:
            self.stopped = True
            self.stop_reason = (
                f"budget exceeded: ${self.total_usd():.4f} / ${self.budget_usd:.2f}"
            )
            raise RuntimeError(self.stop_reason)

    def add_snap(self, usage: dict[str, Any] | None) -> None:
        u = usage or {}
        with self._lock:
            self.snap_input_tokens += int(u.get("input_tokens") or 0)
            self.calls_snap += 1
        self.check_budget()

    def add_savant(self, usage: dict[str, Any] | None) -> None:
        u = usage or {}
        with self._lock:
            self.savant_prompt_tokens += int(u.get("prompt_tokens") or 0)
            details = u.get("prompt_tokens_details") or {}
            self.savant_cached_tokens += int(details.get("cached_tokens") or 0)
            self.savant_completion_tokens += int(u.get("completion_tokens") or 0)
            cdet = u.get("completion_tokens_details") or {}
            self.savant_reasoning_tokens += int(cdet.get("reasoning_tokens") or 0)
            self.calls_savant += 1
        self.check_budget()

    def as_dict(self) -> dict[str, Any]:
        return {
            "budget_usd": self.budget_usd,
            "spent_usd": round(self.total_usd(), 6),
            "snap_usd": round(self.snap_cost(), 6),
            "savant_usd": round(self.savant_cost(), 6),
            "snap_input_tokens": self.snap_input_tokens,
            "savant_prompt_tokens": self.savant_prompt_tokens,
            "savant_cached_tokens": self.savant_cached_tokens,
            "savant_completion_tokens": self.savant_completion_tokens,
            "savant_reasoning_tokens": self.savant_reasoning_tokens,
            "calls_snap": self.calls_snap,
            "calls_savant": self.calls_savant,
            "stopped": self.stopped,
            "stop_reason": self.stop_reason,
        }


@dataclass
class SubqClient:
    key: str = field(default_factory=load_api_key)
    cost: CostTracker = field(default_factory=CostTracker)
    max_parallel_note: int = 4
    consecutive_fails: int = 0

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any],
        *,
        timeout: float = 180.0,
    ) -> dict[str, Any]:
        url = f"{BASE_URL}{path}"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        }
        delay = 1.0
        last_err = ""
        for attempt in range(1, 7):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                    body = json.loads(raw) if raw else {}
                    self.consecutive_fails = 0
                    return body
            except urllib.error.HTTPError as e:
                err_body = e.read().decode("utf-8", errors="replace")
                safe = mask_secrets(err_body, self.key)
                last_err = f"HTTP {e.code}: {safe[:400]}"
                if e.code in (429, 500, 502, 503, 504, 529) and attempt < 6:
                    jitter = random.uniform(0, delay * 0.4)
                    time.sleep(delay + jitter)
                    delay = min(delay * 2, 60)
                    continue
                self.consecutive_fails += 1
                raise RuntimeError(last_err) from e
            except Exception as e:
                last_err = mask_secrets(str(e), self.key)
                if attempt < 6:
                    jitter = random.uniform(0, delay * 0.4)
                    time.sleep(delay + jitter)
                    delay = min(delay * 2, 60)
                    continue
                self.consecutive_fails += 1
                raise RuntimeError(last_err) from e
        self.consecutive_fails += 1
        raise RuntimeError(last_err or "request failed")

    def systemone(self, state: Any, questions: dict[str, Any], *, model: str = "subq-snap-1.2") -> dict[str, Any]:
        self.cost.check_budget()
        body = self._request(
            "POST",
            "/systemone",
            {"model": model, "state": state, "questions": questions},
            timeout=120,
        )
        self.cost.add_snap(body.get("usage"))
        return body

    def chat_completions(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str = "subq-savant-1.4",
        reasoning_effort: str = "low",
        max_tokens: int = 16000,
    ) -> dict[str, Any]:
        self.cost.check_budget()
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "reasoning_effort": reasoning_effort,
            "max_tokens": max_tokens,
        }
        # temperature must be omitted (Savant fixed at 1)
        body = self._request("POST", "/chat/completions", payload, timeout=300)
        self.cost.add_savant(body.get("usage"))
        return body
