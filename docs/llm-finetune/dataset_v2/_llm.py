"""LLM client for dataset_v2: local OpenCode gen + agy judge. No PlusVibe/OpenAI HTTP."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from _neyra_creds import ResolvedProvider, dataset_model_plan, load_vault_and_llm

OC_CONFIG_BODY = '{"$schema":"https://opencode.ai/config.json","tools":false}\n'
# agy free-tier Individual quota: sleep until stated reset, retry same model (no paid fallback).
# Weekly / multi-day exhaustion → fail fast (do not sleep for days).
_AGY_QUOTA_RE = re.compile(
    r"(?i)(?:resets?\s+in|reset\s+in)\s+(\d+)\s*m(?:in(?:ute)?s?)?(?:\s*(\d+)\s*s(?:ec(?:ond)?s?)?)?"
)
_AGY_QUOTA_DAYS_RE = re.compile(
    r"(?i)(?:resets?\s+in|reset\s+in)\s+(\d+)\s*d(?:ay)?s?(?:\s+(\d+)\s*h(?:our)?s?)?"
)
_AGY_QUOTA_MARKERS = ("resource_exhausted", "individual quota", "quota reached", "0% left")


@dataclass
class UsageTotals:
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    by_model: dict[str, dict[str, int]] = field(default_factory=dict)

    def add(self, model: str, usage: dict[str, Any] | None) -> None:
        self.requests += 1
        u = usage or {}
        pt = int(u.get("prompt_tokens") or u.get("input_tokens") or 0)
        ct = int(u.get("completion_tokens") or u.get("output_tokens") or 0)
        self.prompt_tokens += pt
        self.completion_tokens += ct
        slot = self.by_model.setdefault(
            model, {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0}
        )
        slot["requests"] += 1
        slot["prompt_tokens"] += pt
        slot["completion_tokens"] += ct

    def as_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.prompt_tokens + self.completion_tokens,
            "by_model": self.by_model,
        }


USAGE = UsageTotals()


class LLMBundle:
    def __init__(self) -> None:
        self.providers, self.llm_cfg = load_vault_and_llm()
        self.roles = dataset_model_plan(self.providers)

    def provider(self, name: str) -> ResolvedProvider:
        return self.providers[name]

    def role(self, role: str) -> tuple[str, str]:
        return self.roles[role]


def chat_completion(
    bundle: LLMBundle,
    role: str,
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.8,
    max_tokens: int = 4096,
    retries: int = 3,
) -> str:
    del max_tokens  # CLI lanes do not expose a reliable max_tokens flag
    prov_name, model = bundle.role(role)
    return _chat(bundle.provider(prov_name), model, messages, temperature, retries)


def _chat(
    prov: ResolvedProvider,
    model: str,
    messages: list[dict[str, Any]],
    temperature: float,
    retries: int,
) -> str:
    if prov.kind == "cli":
        return _chat_opencode(prov, model, messages, retries)
    if prov.kind == "agy":
        return _chat_agy(prov, model, messages, temperature, retries)
    raise RuntimeError(
        f"dataset_v2: provider kind {prov.kind!r} forbidden (no OpenAI/PlusVibe HTTP)"
    )


def _flatten_user_prompt(messages: list[dict[str, Any]]) -> str:
    """CLI run takes one message; pack chat turns into a single prompt."""
    parts: list[str] = []
    for m in messages:
        role = m.get("role", "user")
        content = m.get("content") or ""
        if isinstance(content, list):
            content = "".join(
                p.get("text", "") if isinstance(p, dict) else str(p) for p in content
            )
        parts.append(f"[{role}]\n{content}")
    return "\n\n".join(parts)


def _chat_opencode(
    prov: ResolvedProvider,
    model: str,
    messages: list[dict[str, Any]],
    retries: int,
) -> str:
    prompt = _flatten_user_prompt(messages)
    # Qwen3.8: disable thinking for judge/JSON (target low out-tokens / latency)
    if "qwen" in model.lower() and not prompt.lstrip().startswith("/no_think"):
        prompt = "/no_think\n" + prompt
    last: Exception | None = None
    for attempt in range(retries):
        try:
            text, usage = _opencode_run(prov, model, prompt)
            USAGE.add(model, usage)
            if not text.strip():
                raise RuntimeError(f"empty content oc/{model}")
            return text.strip()
        except Exception as e:
            last = e
            time.sleep(1 + attempt)
    raise RuntimeError(f"opencode failed: {last}")

def _parse_json_events(stdout: str) -> str:
    chunks: list[str] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") != "text":
            continue
        part = event.get("part") if isinstance(event.get("part"), dict) else {}
        text = part.get("text")
        if isinstance(text, str) and text:
            chunks.append(text)
    return "".join(chunks).strip()


def _token_count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _parse_json_usage(stdout: str) -> dict[str, Any] | None:
    try:
        input_tokens = output_tokens = reasoning_tokens = 0
        found = False
        for line in stdout.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict) or event.get("type") != "step_finish":
                continue
            part = event.get("part") if isinstance(event.get("part"), dict) else {}
            tokens = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
            found = True
            input_tokens += _token_count(tokens.get("input"))
            output_tokens += _token_count(tokens.get("output"))
            reasoning_tokens += _token_count(tokens.get("reasoning"))
    except (TypeError, ValueError, AttributeError):
        return None
    if not found or not (input_tokens or output_tokens or reasoning_tokens):
        return None
    return {
        "prompt_tokens": max(input_tokens, 0),
        "completion_tokens": max(output_tokens + reasoning_tokens, 0),
        "input_tokens": max(input_tokens, 0),
        "output_tokens": max(output_tokens + reasoning_tokens, 0),
    }


def _opencode_run(
    prov: ResolvedProvider, model: str, prompt: str
) -> tuple[str, dict[str, Any] | None]:
    """Local OpenCode: temp OPENCODE_CONFIG with tools:false; prefer --standalone."""
    cli = prov.cli_path or "opencode"
    with tempfile.TemporaryDirectory(prefix="dsv2-oc-") as td:
        cfg_path = Path(td) / "opencode.json"
        cfg_path.write_text(OC_CONFIG_BODY, encoding="utf-8")
        env = os.environ.copy()
        env["OPENCODE_CONFIG"] = str(cfg_path)
        # Prefer home XDG defaults; do not inject secrets into logs/chat.

        attempts: list[list[str]] = [
            [cli, "--standalone", "run", "-m", model, "--format", "json", prompt],
            [cli, "run", "--standalone", "-m", model, "--format", "json", prompt],
            [cli, "run", "-m", model, "--format", "json", prompt],
        ]
        last_err = ""
        for argv in attempts:
            proc = subprocess.run(
                argv,
                input="",
                text=True,
                capture_output=True,
                timeout=240,
                env=env,
            )
            raw = proc.stdout or ""
            err = (proc.stderr or "").strip()
            if proc.returncode != 0 and not raw.strip():
                last_err = err or raw
                # Unknown flag → try next argv shape
                if "Unknown" in err or "unexpected" in err.lower() or "help" in err.lower():
                    continue
                # Config/tools schema issues on ancient CLI — still try next
                if "Configuration is invalid" in err:
                    continue
                continue
            text = _parse_json_events(raw)
            if not text and proc.returncode == 0:
                # Some builds print plain text without json events
                text = raw.strip()
            if text:
                usage = _parse_json_usage(raw)
                return text, usage
            last_err = err or raw[-400:]
        raise RuntimeError(f"opencode empty/fail: {last_err[-500:]}")


# Soft warn for large prompts; never silently truncate. ARG_MAX on Linux is usually ~2MB.
AGY_PROMPT_SOFT_LIMIT = 32_000
AGY_ARGV_SAFE = 100_000


def _agy_quota_sleep_s(err_text: str) -> int | None:
    """Return seconds to sleep on short Individual quota, else None.

    Raises RuntimeError on weekly/multi-day exhaustion (no multi-day sleep).
    """
    low = err_text.lower()
    if not any(m in low for m in _AGY_QUOTA_MARKERS):
        return None
    d = _AGY_QUOTA_DAYS_RE.search(err_text)
    if d and int(d.group(1) or 0) >= 1:
        raise RuntimeError(
            f"agy weekly/multi-day quota exhausted (reset in {d.group(0)}); "
            "not waiting — stop batch and resume later"
        )
    m = _AGY_QUOTA_RE.search(err_text)
    if m:
        mins = int(m.group(1) or 0)
        secs = int(m.group(2) or 0)
        # Cap: if parsed sleep > 2h, treat as exhausted (weekly often misparsed)
        sleep_s = max(60, mins * 60 + secs + 30)
        if sleep_s > 2 * 3600:
            raise RuntimeError(
                f"agy quota sleep too long ({sleep_s}s); treating as weekly exhausted"
            )
        return sleep_s
    return 45 * 60


def _chat_agy(
    prov: ResolvedProvider,
    model: str,
    messages: list[dict[str, Any]],
    temperature: float,
    retries: int,
) -> str:
    """agy -p --model MODEL with flattened prompt; JSON-only hint in system."""
    # Force JSON-only for judge; temperature via prompt (agy may ignore flag).
    sys_extra = (
        "Respond with JSON only. No markdown fences. No prose outside JSON. "
        f"temperature {temperature} / deterministic."
    )
    packed: list[dict[str, Any]] = []
    saw_system = False
    for m in messages:
        if m.get("role") == "system":
            saw_system = True
            content = str(m.get("content") or "")
            packed.append({"role": "system", "content": content + "\n" + sys_extra})
        else:
            packed.append(m)
    if not saw_system:
        packed.insert(0, {"role": "system", "content": sys_extra})

    prompt = _flatten_user_prompt(packed)
    if len(prompt) > AGY_PROMPT_SOFT_LIMIT:
        print(
            f"WARNING: agy prompt oversized len={len(prompt)} (soft_limit={AGY_PROMPT_SOFT_LIMIT})",
            flush=True,
        )
    cli = prov.cli_path or "agy"
    last: Exception | None = None
    quota_waits = 0
    attempt = 0
    # retries for transient errors; quota waits are extra (same free model, no paid fallback)
    while attempt < retries or quota_waits < 4:
        try:
            # Prefer full prompt in argv; if huge, write tempfile and pass via bash $(cat)
            # only when still under ARG_MAX — else fail loudly (never silent truncate).
            if len(prompt) <= AGY_ARGV_SAFE:
                proc = subprocess.run(
                    [cli, "--model", model, f"-p={prompt}"],
                    text=True,
                    capture_output=True,
                    timeout=240,
                )
            else:
                with tempfile.NamedTemporaryFile(
                    "w", encoding="utf-8", prefix="dsv2-agy-", suffix=".txt", delete=False
                ) as tf:
                    tf.write(prompt)
                    tf_path = tf.name
                try:
                    # bash expands $(cat) into argv — still needs ARG_MAX headroom; warn loudly.
                    print(
                        f"WARNING: agy prompt via tempfile {tf_path} len={len(prompt)}",
                        flush=True,
                    )
                    proc = subprocess.run(
                        ["bash", "-lc", f'{cli!r} --model {model!r} -p="$(cat -- {tf_path!r})"'],
                        text=True,
                        capture_output=True,
                        timeout=240,
                    )
                finally:
                    try:
                        Path(tf_path).unlink(missing_ok=True)
                    except OSError:
                        pass
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            if proc.returncode != 0:
                blob = err or out
                sleep_s = _agy_quota_sleep_s(blob)
                if sleep_s is not None and quota_waits < 4:
                    quota_waits += 1
                    print(
                        f"agy Individual quota — sleep {sleep_s}s then retry "
                        f"(wait {quota_waits}/4, model={model})",
                        flush=True,
                    )
                    time.sleep(sleep_s)
                    continue
                raise RuntimeError(f"agy rc={proc.returncode}: {blob[-500:]}")
            if not out:
                raise RuntimeError(f"agy empty stdout: {err[-300:]}")
            USAGE.add(model, {"prompt_tokens": 0, "completion_tokens": 0})
            return out
        except Exception as e:
            last = e
            blob = str(e)
            sleep_s = _agy_quota_sleep_s(blob)
            if sleep_s is not None and quota_waits < 4:
                quota_waits += 1
                print(
                    f"agy Individual quota — sleep {sleep_s}s then retry "
                    f"(wait {quota_waits}/4, model={model})",
                    flush=True,
                )
                time.sleep(sleep_s)
                continue
            attempt += 1
            if attempt >= retries:
                break
            time.sleep(1 + attempt)
    raise RuntimeError(f"agy failed: {last}")


def _strip_code_fences(text: str) -> str:
    t = text.strip()
    if not t.startswith("```"):
        return t
    # drop opening fence line
    lines = t.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    # drop closing fence
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    t = "\n".join(lines).strip()
    if t.lower().startswith("json"):
        t = t[4:].lstrip()
    return t.strip()


def chat_json(bundle: LLMBundle, role: str, messages: list[dict[str, Any]], **kw: Any) -> Any:
    text = _strip_code_fences(chat_completion(bundle, role, messages, **kw))
    start_obj, start_arr = text.find("{"), text.find("[")
    if start_obj == -1 and start_arr == -1:
        raise RuntimeError(f"no JSON: {text[:180]}")
    if start_arr != -1 and (start_obj == -1 or start_arr < start_obj):
        start, end = start_arr, text.rfind("]") + 1
    else:
        start, end = start_obj, text.rfind("}") + 1
    if end <= start:
        raise RuntimeError(f"truncated JSON: {text[:180]}")
    blob = text[start:end]
    try:
        return json.loads(blob)
    except json.JSONDecodeError as e:
        # trailing junk / double braces: try progressive rfind
        for closer in ("}", "]"):
            pos = blob.rfind(closer)
            while pos > 0:
                try:
                    return json.loads(blob[: pos + 1])
                except json.JSONDecodeError:
                    pos = blob.rfind(closer, 0, pos)
        raise RuntimeError(f"JSON parse: {e}: {blob[:180]}") from e
