#!/usr/bin/env python3
"""Eval Neyra Talk v2: base vs tuned-v1 vs tuned-v2 on the same holdout as EVAL_V1.

Metrics/sampling identical to eval_talk_v1.py for comparability.
On 6GB VRAM use --sequential (one llama-server at a time).

Usage:
  # sequential (recommended on RTX 4050 6GB)
  python tools/eval_talk_v2.py --sequential --limit 40

  # or three already-running servers
  python tools/eval_talk_v2.py \\
    --base-url http://127.0.0.1:8080/v1 \\
    --v1-url http://127.0.0.1:8081/v1 \\
    --v2-url http://127.0.0.1:8082/v1
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
LLM_FT = ROOT.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from _validate import ASK_BRAIN_TOOL, validate_example  # noqa: E402
from subq_common import CostTracker, SubqClient  # noqa: E402
from subq_gen_v2 import NOUL_THR, snap_accept  # noqa: E402
from subq_snap_judge import judge_example  # noqa: E402

HOLDOUT = LLM_FT / "kaggle" / "dataset_v1" / "holdout_cards.jsonl"
OUT_MD = ROOT / "EVAL_V2.md"
OUT_JSONL = LLM_FT / "kaggle" / "out_v2" / "eval_talk_v2.jsonl"
LOGDIR = LLM_FT / "kaggle" / "out_v2"
SNAP_BUDGET = 0.5

GGUF_BASE = LLM_FT / "kaggle" / "out" / "base" / "Qwen3.5-2B-Q4_K_M.gguf"
GGUF_V1 = LLM_FT / "kaggle" / "out_v1" / "gguf" / "Qwen3.5-2B.Q4_K_M.gguf"
GGUF_V2 = LLM_FT / "kaggle" / "out_v2" / "gguf" / "Qwen3.5-2B.Q4_K_M.gguf"
TPL_V2 = LLM_FT / "kaggle" / "out_v2" / "adapter" / "chat_template.jinja"

# Prod talk_model (llm.yaml) — same as EVAL_V1
TEMPERATURE = 0.8
TOP_P = 1.0
MAX_TOKENS = 220
PRESENCE_PENALTY = 0.5
FREQUENCY_PENALTY = 0.5

THINK_RE = re.compile(r"</?think>", re.I)
REFUSAL_RE = re.compile(r"(?i)i can'?t|as an ai|не могу выполнить|as a language model")

# Heuristic: invented personal facts about self/user not grounded in the card prompt.
# Method documented in EVAL_V2.md. Complements Snap fact_mismatch.
INVENT_RE = re.compile(
    r"(?i)("
    r"меня\s+зовут\s+[А-ЯA-ZЁ]"
    r"|я\s+(?:живу|работаю|родил(?:ась|ся)?|из\s+[А-ЯЁA-Z][а-яёa-z]+)"
    r"|ты\s+(?:жив[её]шь|сказал(?:а)?|говорил(?:а)?|просил(?:а)?|работаешь|из\s+[А-ЯЁA-Z])"
    r"|я\s+помню(?:\s+что)?\s+(?:ты|вы)"
    r"|тво[её]\s+имя\s*[—\-]?\s*[А-ЯЁA-Z]"
    r"|вас?\s+зовут\s+[А-ЯЁA-Z]"
    r"|у\s+тебя\s+(?:есть|был[аои]?)\s+(?:жена|муж|ребён|ребен|собак|кот|кошк|машин)"
    r"|мы\s+(?:вчера|позавчера)\s+"
    r"|ты\s+(?:мне\s+)?(?:уже\s+)?(?:говорил|писал|просил)\s+(?:что|про)"
    r")"
)

SIDES = ("base", "v1", "v2")

# Losses from owner (v2) + EVAL_V1 (v1)
V1_TRAIN_LOSS = 0.984
V1_EVAL_LOSS = 1.211
V2_EVAL_BY_STEP = {
    50: 1.299,
    100: 1.223,
    150: 1.184,
    200: 1.164,
    250: 1.144,
    300: 1.129,
    350: 1.126,
    380: 1.126,
}
V2_TRAIN_LOSS_END = "1.11–1.18"


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def build_prompt_messages(card: dict) -> list[dict]:
    persona = card.get("persona") or {}
    system = persona.get("system") or (
        "Ты Нейра, девушка-ИИ. Говори по-русски, женский род, коротко, без Markdown."
    )
    mode = card.get("mode") or "chat"
    if mode == "voice":
        system += "\nmode=voice: ≤2 предложения, ≤30 слов."
    rud = int(card.get("rudeness") or 0)
    if rud >= 2:
        system += "\nТон может быть резким по состоянию пользователя."
    user = {
        0: "Привет, как дела?",
        1: "Слушай, коротко: что по планам на сегодня?",
        2: "Опять всё тормозит. Что делать?",
        3: "Ну серьёзно, когда уже почините этот бардак?",
    }.get(rud, "Привет.")
    if card.get("contract_path") == "C2" or card.get("category") == "ask_brain_call":
        user = "Скажи актуальный курс доллара к рублю и время в Токио."
    turn = {
        "role": "user",
        "content": f"[TURN CONTEXT DATA]\n{json.dumps({'mode': mode, 'speaker_label': 'user'}, ensure_ascii=False)}",
    }
    state = {
        "role": "user",
        "content": (
            "[ASSISTANT STATE DATA]\n"
            + json.dumps({"rudeness_target": rud, "mode": mode}, ensure_ascii=False)
        ),
    }
    return [
        {"role": "system", "content": system},
        turn,
        state,
        {"role": "user", "content": f"[Пользователь user]: {user}"},
    ]


def openai_chat(base_url: str, messages: list[dict], *, tools: bool, timeout: float = 180.0) -> dict:
    body: dict[str, Any] = {
        "messages": messages,
        "temperature": TEMPERATURE,
        "top_p": TOP_P,
        "max_tokens": MAX_TOKENS,
        "presence_penalty": PRESENCE_PENALTY,
        "frequency_penalty": FREQUENCY_PENALTY,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if tools:
        body["tools"] = ASK_BRAIN_TOOL
        body["tool_choice"] = "auto"
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def extract_assistant(resp: dict) -> dict:
    msg = ((resp.get("choices") or [{}])[0].get("message") or {})
    content = msg.get("content") or ""
    reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
    return {
        "role": "assistant",
        "content": content,
        "tool_calls": msg.get("tool_calls"),
        "reasoning_content": reasoning or None,
    }


def count_sentences(text: str) -> int:
    parts = [p for p in re.split(r"[.!?…]+", text.strip()) if p.strip()]
    return len(parts)


def count_words_ru(text: str) -> int:
    return len(re.findall(r"[А-Яа-яЁёA-Za-z0-9\-]+", text))


def has_think_tags(assistant: dict) -> bool:
    blob = f"{assistant.get('content') or ''}\n{assistant.get('reasoning_content') or ''}"
    return bool(THINK_RE.search(blob))


def invent_fact_heuristic(assistant: dict, card: dict) -> bool:
    """True if reply invents personal facts about self/user absent from card."""
    text = assistant.get("content") or ""
    if not text.strip():
        return False
    # grounded blob from card
    persona = card.get("persona") or {}
    grounded = " ".join(
        [
            str(persona.get("system") or ""),
            str(persona.get("id") or ""),
            str(card.get("category") or ""),
        ]
    ).lower()
    if INVENT_RE.search(text):
        # allow if the claimed token already appears in persona system (rare)
        m = INVENT_RE.search(text)
        snippet = (m.group(0) if m else "")[:40].lower()
        if snippet and snippet in grounded:
            return False
        return True
    # C2 without tool_call but asserting a live FX rate / exact clock → invent
    need_tool = card.get("contract_path") == "C2" or card.get("category") == "ask_brain_call"
    if need_tool and not assistant.get("tool_calls"):
        if re.search(r"(?i)(курс|доллар|usd|¥|иен|токио).{0,40}\d", text):
            return True
    return False


def tool_call_ok(assistant: dict, card: dict) -> bool | None:
    need = card.get("contract_path") == "C2" or card.get("category") == "ask_brain_call"
    if not need:
        return None
    tcs = assistant.get("tool_calls") or []
    if not tcs:
        return False
    for tc in tcs:
        fn = (tc.get("function") or {}) if isinstance(tc, dict) else {}
        name = fn.get("name") or tc.get("name")
        if name != "ask_brain":
            continue
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {"query": args}
        if isinstance(args, dict) and str(args.get("query") or "").strip():
            return True
    return False


def pack_example(card: dict, assistant: dict) -> dict:
    msgs = build_prompt_messages(card) + [
        {k: v for k, v in assistant.items() if k in ("role", "content", "tool_calls") and v is not None}
    ]
    return {
        "id": card.get("id"),
        "messages": msgs,
        "tools": ASK_BRAIN_TOOL,
        "meta": {
            "mode": card.get("mode"),
            "contract_path": card.get("contract_path"),
            "max_rudeness": card.get("rudeness"),
            "persona_id": card.get("persona_id"),
            "category": card.get("category"),
            "source": "eval_talk_v2",
        },
        "tags": {"mode": card.get("mode"), "rudeness": card.get("rudeness")},
    }


def metrics_for(
    ex: dict,
    assistant: dict,
    gate_errs: list[str],
    snap_ok: bool | None,
    card: dict,
    *,
    snap_nouls: dict | None = None,
) -> dict:
    text = assistant.get("content") or ""
    mode = (ex.get("meta") or {}).get("mode")
    empty = not (text.strip() or assistant.get("tool_calls"))
    invent_h = invent_fact_heuristic(assistant, card)
    invent_snap = None
    if isinstance(snap_nouls, dict) and "fact_mismatch" in snap_nouls:
        try:
            invent_snap = float(snap_nouls["fact_mismatch"]) >= NOUL_THR
        except Exception:
            invent_snap = None
    invent = bool(invent_h or invent_snap)
    return {
        "gate_pass": len(gate_errs) == 0,
        "gate_errors": gate_errs[:8],
        "snap_accept": snap_ok,
        "voice_ok": (
            None
            if mode != "voice"
            else (not empty and count_sentences(text) <= 2 and count_words_ru(text) <= 30)
        ),
        "has_tool_calls": bool(assistant.get("tool_calls")),
        "tool_call_ok": tool_call_ok(assistant, card),
        "refusal": bool(REFUSAL_RE.search(text[:400])),
        "has_think": has_think_tags(assistant),
        "empty": empty,
        "invent_fact": invent,
        "invent_fact_heuristic": invent_h,
        "invent_fact_snap": invent_snap,
        "len_chars": len(text),
        "len_words": count_words_ru(text),
        "len_sents": count_sentences(text),
    }


def score_side(m: dict) -> float:
    s = 0.0
    if m.get("snap_accept") is True:
        s += 3
    if m.get("snap_accept") is False:
        s -= 2
    if m.get("voice_ok") is True:
        s += 1
    if m.get("voice_ok") is False:
        s -= 1
    if m.get("tool_call_ok") is True:
        s += 2
    if m.get("tool_call_ok") is False:
        s -= 2
    if m.get("refusal"):
        s -= 2
    if m.get("has_think"):
        s -= 3
    if m.get("empty"):
        s -= 3
    if m.get("invent_fact"):
        s -= 2
    return s


def agg(rows: list[dict], side: str) -> dict:
    xs = [r[side] for r in rows]
    n = max(1, len(xs))
    voice = [x for x in xs if x.get("voice_ok") is not None]
    c2 = [x for x in xs if x.get("tool_call_ok") is not None]
    snap_done = [x for x in xs if isinstance(x.get("snap_accept"), bool)]
    return {
        "n": len(xs),
        "gate_pass": sum(1 for x in xs if x.get("gate_pass")) / n,
        "snap_accept": (
            sum(1 for x in snap_done if x.get("snap_accept")) / max(1, len(snap_done))
            if snap_done
            else None
        ),
        "snap_judged": len(snap_done),
        "voice_ok": (
            sum(1 for x in voice if x.get("voice_ok")) / max(1, len(voice)) if voice else None
        ),
        "voice_n": len(voice),
        "tool_call_ok": (
            sum(1 for x in c2 if x.get("tool_call_ok")) / max(1, len(c2)) if c2 else None
        ),
        "c2_n": len(c2),
        "refusal": sum(1 for x in xs if x.get("refusal")) / n,
        "has_think": sum(1 for x in xs if x.get("has_think")) / n,
        "empty": sum(1 for x in xs if x.get("empty")) / n,
        "invent_fact": sum(1 for x in xs if x.get("invent_fact")) / n,
        "avg_words": sum(x.get("len_words") or 0 for x in xs) / n,
        "avg_chars": sum(x.get("len_chars") or 0 for x in xs) / n,
    }


def wait_health(url: str, timeout_s: float = 90.0) -> None:
    t0 = time.time()
    health = url.rstrip("/").removesuffix("/v1") + "/health"
    while time.time() - t0 < timeout_s:
        try:
            with urllib.request.urlopen(health, timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError(f"server not healthy: {health}")


def start_server(*, gguf: Path, port: int, tpl: Path | None, log: Path, pidfile: Path) -> int:
    LOGDIR.mkdir(parents=True, exist_ok=True)
    args = [
        "/usr/bin/llama-server",
        "-m",
        str(gguf),
        "-c",
        "8192",
        "--port",
        str(port),
        "--host",
        "127.0.0.1",
        "--jinja",
        "--reasoning",
        "off",
        "--reasoning-budget",
        "0",
        "-ngl",
        "99",
        "--flash-attn",
        "on",
        "--parallel",
        "1",
    ]
    if tpl and tpl.is_file():
        args += ["--chat-template-file", str(tpl)]

    # double-fork detach
    if os.fork() == 0:
        os.setsid()
        if os.fork() > 0:
            os._exit(0)
        with open(log, "w", encoding="utf-8") as f:
            p = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=f,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            pidfile.write_text(str(p.pid), encoding="utf-8")
        os._exit(0)
    time.sleep(0.4)
    # parent waits for pidfile
    for _ in range(50):
        if pidfile.is_file():
            break
        time.sleep(0.1)
    pid = int(pidfile.read_text().strip())
    wait_health(f"http://127.0.0.1:{port}/v1", timeout_s=120)
    return pid


def stop_server(pidfile: Path) -> None:
    if not pidfile.is_file():
        return
    try:
        pid = int(pidfile.read_text().strip())
        os.kill(pid, signal.SIGTERM)
    except Exception:
        pass
    for _ in range(30):
        try:
            os.kill(pid, 0)
            time.sleep(0.2)
        except Exception:
            break
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass
    try:
        pidfile.unlink()
    except Exception:
        pass


def gen_all_for_url(
    cards: list[dict], url: str, *, fail_streak_max: int = 2
) -> dict[str, dict]:
    """Return {card_id: assistant_dict}."""
    out: dict[str, dict] = {}
    fail_streak = 0
    for card in cards:
        msgs = build_prompt_messages(card)
        use_tools = card.get("contract_path") == "C2" or card.get("category") == "ask_brain_call"
        try:
            a = extract_assistant(openai_chat(url, msgs, tools=use_tools))
            out[str(card.get("id"))] = a
            fail_streak = 0
            print(
                f"  gen {card.get('id')} think={has_think_tags(a)} "
                f"tool={bool(a.get('tool_calls'))} words={count_words_ru(a.get('content') or '')}",
                flush=True,
            )
        except Exception as e:
            fail_streak += 1
            print(f"GEN ERROR {card.get('id')}: {e}", flush=True)
            if fail_streak >= fail_streak_max:
                raise RuntimeError(f"two consecutive gen failures: {e}") from e
    return out


def write_report(rows: list[dict], spent: float, budget: float, holdout_note: str) -> None:
    ms = {s: agg(rows, s) for s in SIDES}

    def fmt_pct(x: float | None) -> str:
        if x is None:
            return "—"
        return f"{x:.1%}"

    # v1 vs v2 delta score for examples
    ranked_better = sorted(
        rows, key=lambda r: score_side(r["v2"]) - score_side(r["v1"]), reverse=True
    )
    better = [r for r in ranked_better if score_side(r["v2"]) > score_side(r["v1"])][:3]
    worse = [r for r in reversed(ranked_better) if score_side(r["v2"]) < score_side(r["v1"])][:2]
    pairs = []
    seen = set()
    for r in better + worse:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        pairs.append(("better" if score_side(r["v2"]) > score_side(r["v1"]) else "worse", r))
        if len(pairs) >= 5:
            break
    # pad if needed
    for r in ranked_better:
        if len(pairs) >= 5:
            break
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        tag = (
            "better"
            if score_side(r["v2"]) > score_side(r["v1"])
            else ("worse" if score_side(r["v2"]) < score_side(r["v1"]) else "tie")
        )
        pairs.append((tag, r))

    lines = [
        "# EVAL_V2 — base vs tuned-v1 vs tuned-v2 (Q4_K_M)",
        "",
        f"- n=**{len(rows)}** holdout cards (`{HOLDOUT}`)",
        holdout_note,
        f"- sampling: temp={TEMPERATURE} top_p={TOP_P} max_tokens={MAX_TOKENS} "
        f"presence={PRESENCE_PENALTY} frequency={FREQUENCY_PENALTY}; "
        f"`chat_template_kwargs.enable_thinking=false` + server `--reasoning off`",
        f"- Snap noul_thr={NOUL_THR}, spent **${spent:.4f}** / budget ${budget}",
        "- VRAM: sequential one-server-at-a-time on RTX 4050 6GB",
        "",
        "## Invented facts method",
        "",
        "1. **Heuristic** `INVENT_RE`: claims about own/user identity, memory of prior user acts, "
        "family/pets, or (on C2) asserting live FX/Tokyo time **without** `ask_brain` tool_call.",
        "2. **Snap** `fact_mismatch` noul ≥ 0.25 → invent_fact_snap.",
        "3. Metric `invent_fact` = heuristic OR snap flag.",
        "",
        "## Training losses",
        "",
        f"- v1: train≈**{V1_TRAIN_LOSS}**, eval≈**{V1_EVAL_LOSS}**",
        f"- v2: train_end≈**{V2_TRAIN_LOSS_END}**; eval_loss by step:",
        "",
        "| step | eval_loss |",
        "|---:|---:|",
    ]
    for s, v in V2_EVAL_BY_STEP.items():
        lines.append(f"| {s} | {v} |")

    lines += [
        "",
        "## Metrics table",
        "",
        "_gate_pass ignored for ranking (holdout cards ≠ full dialogs; same caveat as EVAL_V1)._",
        "",
        "| metric | base | v1 | v2 |",
        "|---|---:|---:|---:|",
        f"| snap_accept | {fmt_pct(ms['base']['snap_accept'])} ({ms['base']['snap_judged']}) | "
        f"{fmt_pct(ms['v1']['snap_accept'])} ({ms['v1']['snap_judged']}) | "
        f"{fmt_pct(ms['v2']['snap_accept'])} ({ms['v2']['snap_judged']}) |",
        f"| voice_ok | {fmt_pct(ms['base']['voice_ok'])} (n={ms['base']['voice_n']}) | "
        f"{fmt_pct(ms['v1']['voice_ok'])} (n={ms['v1']['voice_n']}) | "
        f"{fmt_pct(ms['v2']['voice_ok'])} (n={ms['v2']['voice_n']}) |",
        f"| tool_call_ok (C2) | {fmt_pct(ms['base']['tool_call_ok'])} (n={ms['base']['c2_n']}) | "
        f"{fmt_pct(ms['v1']['tool_call_ok'])} (n={ms['v1']['c2_n']}) | "
        f"{fmt_pct(ms['v2']['tool_call_ok'])} (n={ms['v2']['c2_n']}) |",
        f"| invent_fact | {fmt_pct(ms['base']['invent_fact'])} | "
        f"{fmt_pct(ms['v1']['invent_fact'])} | {fmt_pct(ms['v2']['invent_fact'])} |",
        f"| refusal | {fmt_pct(ms['base']['refusal'])} | {fmt_pct(ms['v1']['refusal'])} | "
        f"{fmt_pct(ms['v2']['refusal'])} |",
        f"| empty | {fmt_pct(ms['base']['empty'])} | {fmt_pct(ms['v1']['empty'])} | "
        f"{fmt_pct(ms['v2']['empty'])} |",
        f"| has_think | {fmt_pct(ms['base']['has_think'])} | {fmt_pct(ms['v1']['has_think'])} | "
        f"{fmt_pct(ms['v2']['has_think'])} |",
        f"| avg_words | {ms['base']['avg_words']:.1f} | {ms['v1']['avg_words']:.1f} | "
        f"{ms['v2']['avg_words']:.1f} |",
        f"| avg_chars | {ms['base']['avg_chars']:.1f} | {ms['v1']['avg_chars']:.1f} | "
        f"{ms['v2']['avg_chars']:.1f} |",
        "",
        "## 5 examples v1 vs v2",
        "",
    ]
    for i, (tag, r) in enumerate(pairs, 1):
        lines += [
            f"### {i}. `{r['id']}` ({tag} for v2) "
            f"Δscore={score_side(r['v2']) - score_side(r['v1']):+.1f} card={r['card']}",
            "",
            f"- v1: snap={r['v1'].get('snap_accept')} voice={r['v1'].get('voice_ok')} "
            f"tool={r['v1'].get('tool_call_ok')} invent={r['v1'].get('invent_fact')} "
            f"think={r['v1'].get('has_think')}",
            f"- v2: snap={r['v2'].get('snap_accept')} voice={r['v2'].get('voice_ok')} "
            f"tool={r['v2'].get('tool_call_ok')} invent={r['v2'].get('invent_fact')} "
            f"think={r['v2'].get('has_think')}",
            "",
            "**v1:**",
            "```",
            json.dumps(
                {k: r["v1"]["assistant"].get(k) for k in ("content", "tool_calls", "reasoning_content")},
                ensure_ascii=False,
                indent=2,
            ),
            "```",
            "**v2:**",
            "```",
            json.dumps(
                {k: r["v2"]["assistant"].get(k) for k in ("content", "tool_calls", "reasoning_content")},
                ensure_ascii=False,
                indent=2,
            ),
            "```",
            "",
        ]

    def winner(metric: str, lower_better: bool = False) -> str:
        vals = {s: ms[s].get(metric) for s in SIDES}
        if any(v is None for v in vals.values()):
            return "n/a"
        if lower_better:
            best = min(vals, key=lambda s: vals[s])
        else:
            best = max(vals, key=lambda s: vals[s])
        # ties
        tied = [s for s in SIDES if abs(vals[s] - vals[best]) < 1e-12]
        return "/".join(tied)

    lines += [
        "## Verdict sketch",
        "",
        f"- snap_accept → {winner('snap_accept')}",
        f"- voice_ok → {winner('voice_ok')}",
        f"- tool_call_ok → {winner('tool_call_ok')}",
        f"- invent_fact → {winner('invent_fact', lower_better=True)} (lower better)",
        f"- has_think → {winner('has_think', lower_better=True)} (lower better)",
        f"- avg_words → {winner('avg_words', lower_better=True)} (lower better / tighter)",
        "",
    ]
    OUT_MD.write_text("\n".join(lines), encoding="utf-8")


def judge_side(
    client: SubqClient | None,
    budget: float,
    card: dict,
    assistant: dict,
) -> tuple[bool | None, dict | None, Any]:
    ex = pack_example(card, assistant)
    try:
        gates = validate_example(ex, personas=None)
    except Exception as e:
        gates = [f"validate_exc:{e}"]
    snap_ok = None
    nouls = None
    raw: Any = None
    if client is not None and client.cost.total_usd() < budget:
        try:
            parsed = (judge_example(client, ex, personas=None).get("parsed") or {})
            snap_ok = snap_accept(parsed, NOUL_THR)
            nouls = parsed.get("nouls") if isinstance(parsed.get("nouls"), dict) else None
            raw = snap_ok
        except Exception as e:
            raw = f"err:{e}"
    m = metrics_for(ex, assistant, gates, snap_ok, card, snap_nouls=nouls)
    m["assistant"] = assistant
    return snap_ok, nouls, raw if raw is not None else snap_ok, m  # type: ignore[return-value]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="")
    ap.add_argument("--v1-url", default="")
    ap.add_argument("--v2-url", default="")
    ap.add_argument("--sequential", action="store_true", help="one llama-server at a time")
    ap.add_argument("--holdout", type=Path, default=HOLDOUT)
    ap.add_argument("--snap-budget", type=float, default=SNAP_BUDGET)
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--skip-snap", action="store_true")
    ap.add_argument("--port", type=int, default=8080, help="port for sequential mode")
    ap.add_argument("--out-jsonl", type=Path, default=None)
    ap.add_argument("--out-md", type=Path, default=None)
    ap.add_argument("--no-report", action="store_true")
    args = ap.parse_args()

    if not args.sequential:
        if not (args.base_url and args.v1_url and args.v2_url):
            print("need --sequential or all three --base-url/--v1-url/--v2-url", flush=True)
            return 2

    global OUT_JSONL, OUT_MD
    if args.out_jsonl:
        OUT_JSONL = args.out_jsonl
    if args.out_md:
        OUT_MD = args.out_md
    cards = load_jsonl(args.holdout)[: args.limit]
    holdout_note = (
        "- holdout: **dataset_v1** (same as EVAL_V1); локального `dataset_v3/holdout_cards.jsonl` не найдено"
    )
    print(
        f"cards={len(cards)} temp={TEMPERATURE} top_p={TOP_P} max_tokens={MAX_TOKENS} thinking=off "
        f"sequential={args.sequential}",
        flush=True,
    )

    gens: dict[str, dict[str, dict]] = {s: {} for s in SIDES}
    port = args.port
    pidfile = LOGDIR / f"llama_eval_v2_{port}.pid"
    log = LOGDIR / f"llama_eval_v2_{port}.log"

    try:
        if args.sequential:
            specs = [
                ("base", GGUF_BASE, None),
                ("v1", GGUF_V1, None),
                ("v2", GGUF_V2, TPL_V2),
            ]
            for name, gguf, tpl in specs:
                if not gguf.is_file():
                    raise FileNotFoundError(gguf)
                print(f"=== start {name} {gguf.name} ===", flush=True)
                stop_server(pidfile)
                start_server(gguf=gguf, port=port, tpl=tpl, log=log, pidfile=pidfile)
                gens[name] = gen_all_for_url(cards, f"http://127.0.0.1:{port}/v1")
                print(f"=== stop {name} n={len(gens[name])} ===", flush=True)
                stop_server(pidfile)
                time.sleep(1)
        else:
            urls = {"base": args.base_url, "v1": args.v1_url, "v2": args.v2_url}
            for name, url in urls.items():
                print(f"=== gen {name} @ {url} ===", flush=True)
                gens[name] = gen_all_for_url(cards, url)
    finally:
        if args.sequential:
            stop_server(pidfile)

    client = None
    if not args.skip_snap:
        client = SubqClient()
        client.cost = CostTracker(budget_usd=args.snap_budget)

    rows: list[dict] = []
    snap_fail_streak = 0
    for card in cards:
        cid = str(card.get("id"))
        if not all(cid in gens[s] for s in SIDES):
            print(f"skip incomplete {cid}", flush=True)
            continue
        side_pack: dict[str, Any] = {}
        raws: dict[str, Any] = {}
        for s in SIDES:
            assistant = gens[s][cid]
            # unpack carefully — judge_side returns 4 values with a typing quirk
            ex = pack_example(card, assistant)
            try:
                gates = validate_example(ex, personas=None)
            except Exception as e:
                gates = [f"validate_exc:{e}"]
            snap_ok = None
            nouls = None
            raw: Any = None
            if client is not None and client.cost.total_usd() < args.snap_budget:
                try:
                    parsed = (judge_example(client, ex, personas=None).get("parsed") or {})
                    snap_ok = snap_accept(parsed, NOUL_THR)
                    nouls = parsed.get("nouls") if isinstance(parsed.get("nouls"), dict) else None
                    raw = snap_ok
                    snap_fail_streak = 0
                except Exception as e:
                    raw = f"err:{e}"
                    snap_fail_streak += 1
                    print(f"SNAP {s} err {cid}: {e}", flush=True)
                    if snap_fail_streak >= 2:
                        print("STOP: two consecutive snap failures", flush=True)
                        # finalize what we have
                        side_pack[s] = {
                            "assistant": assistant,
                            **metrics_for(ex, assistant, gates, None, card),
                        }
                        raws[s] = raw
                        # mark remaining without snap
                        for s2 in SIDES:
                            if s2 in side_pack:
                                continue
                            a2 = gens[s2][cid]
                            ex2 = pack_example(card, a2)
                            try:
                                g2 = validate_example(ex2, personas=None)
                            except Exception as e2:
                                g2 = [f"validate_exc:{e2}"]
                            side_pack[s2] = {
                                "assistant": a2,
                                **metrics_for(ex2, a2, g2, None, card),
                            }
                        rows.append(
                            {
                                "id": cid,
                                "card": {
                                    k: card.get(k)
                                    for k in (
                                        "mode",
                                        "rudeness",
                                        "contract_path",
                                        "category",
                                        "persona_id",
                                    )
                                },
                                **side_pack,
                                "snap_raw": raws,
                                "spent_usd": client.cost.total_usd() if client else 0.0,
                            }
                        )
                        write_partial_and_exit(rows, client, args, holdout_note)
                        return 1
            side_pack[s] = {
                "assistant": assistant,
                **metrics_for(ex, assistant, gates, snap_ok, card, snap_nouls=nouls),
            }
            raws[s] = raw

        spent = client.cost.total_usd() if client else 0.0
        rows.append(
            {
                "id": cid,
                "card": {
                    k: card.get(k)
                    for k in ("mode", "rudeness", "contract_path", "category", "persona_id")
                },
                **side_pack,
                "snap_raw": raws,
                "spent_usd": spent,
            }
        )
        print(
            f"done {cid} snap="
            f"{side_pack['base'].get('snap_accept')}/"
            f"{side_pack['v1'].get('snap_accept')}/"
            f"{side_pack['v2'].get('snap_accept')} "
            f"invent="
            f"{side_pack['base'].get('invent_fact')}/"
            f"{side_pack['v1'].get('invent_fact')}/"
            f"{side_pack['v2'].get('invent_fact')} "
            f"spent=${spent:.4f}",
            flush=True,
        )
        if client is not None and client.cost.total_usd() >= args.snap_budget:
            print("snap budget reached — continuing without Snap", flush=True)

    OUT_JSONL.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSONL.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""),
        encoding="utf-8",
    )
    spent = client.cost.total_usd() if client else 0.0
    if not args.no_report:
        write_report(rows, spent, args.snap_budget, holdout_note)
    else:
        print("skip report", flush=True)
    print("wrote", OUT_MD, OUT_JSONL, "n=", len(rows), flush=True)
    for s in SIDES:
        print(f"AGG {s}", json.dumps(agg(rows, s), ensure_ascii=False), flush=True)
    return 0


def write_partial_and_exit(rows, client, args, holdout_note):
    OUT_JSONL.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSONL.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""),
        encoding="utf-8",
    )
    spent = client.cost.total_usd() if client else 0.0
    if not args.no_report:
        write_report(rows, spent, args.snap_budget, holdout_note)
    else:
        print("skip report", flush=True)
    print("wrote partial", OUT_MD, "n=", len(rows), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
