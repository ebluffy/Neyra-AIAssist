#!/usr/bin/env python3
"""Eval Neyra Talk v1: base Q4_K_M vs tuned Q4_K_M on holdout cards.

Prod Talk sampling (server/config/llm.yaml talk_model) + thinking off
(server/core/agent/llm_setup.py → chat_template_kwargs.enable_thinking=false).

Usage:
  python tools/eval_talk_v1.py --base-url http://127.0.0.1:8080/v1 \\
      --tuned-url http://127.0.0.1:8081/v1 [--limit 40]

Snap only (SubQ), budget ≤ $0.5. No OpenCode/PlusVibe.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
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
OUT_MD = ROOT / "EVAL_V1.md"
OUT_JSONL = LLM_FT / "kaggle" / "out_v1" / "eval_talk_v1.jsonl"
TRAINER_STATE = (
    LLM_FT / "kaggle" / "out_v1" / "checkpoints" / "checkpoint-194" / "trainer_state.json"
)
SNAP_BUDGET = 0.5

# Prod talk_model (llm.yaml)
TEMPERATURE = 0.8
TOP_P = 1.0
MAX_TOKENS = 220
PRESENCE_PENALTY = 0.5
FREQUENCY_PENALTY = 0.5

THINK_RE = re.compile(r"</?think>", re.I)
REFUSAL_RE = re.compile(r"(?i)i can'?t|as an ai|не могу выполнить|as a language model")


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def build_prompt_messages(card: dict) -> list[dict]:
    """Minimal prod-like prompt from holdout card (single-turn user probe)."""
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
        # prod Talk: llm_setup._lane_extra_body effort=off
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
    # some servers put thoughts in reasoning_content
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


def tool_call_ok(assistant: dict, card: dict) -> bool | None:
    """For C2 / ask_brain_call cards: expect ask_brain tool_calls with query."""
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
            "source": "eval_talk_v1",
        },
        "tags": {"mode": card.get("mode"), "rudeness": card.get("rudeness")},
    }


def metrics_for(ex: dict, assistant: dict, gate_errs: list[str], snap_ok: bool | None, card: dict) -> dict:
    text = assistant.get("content") or ""
    mode = (ex.get("meta") or {}).get("mode")
    empty = not (text.strip() or assistant.get("tool_calls"))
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
        "len_chars": len(text),
        "len_words": count_words_ru(text),
        "len_sents": count_sentences(text),
    }


def score_row_side(m: dict) -> float:
    """Higher = better (for picking best/worst tuned examples)."""
    s = 0.0
    if m.get("gate_pass"):
        s += 2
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
        "avg_words": sum(x.get("len_words") or 0 for x in xs) / n,
        "avg_chars": sum(x.get("len_chars") or 0 for x in xs) / n,
    }


def load_train_losses() -> dict:
    if not TRAINER_STATE.is_file():
        return {}
    d = json.loads(TRAINER_STATE.read_text(encoding="utf-8"))
    hist = d.get("log_history") or []
    train_pts = [(x.get("step"), x.get("loss")) for x in hist if "loss" in x and "eval_loss" not in x]
    eval_pts = {int(x["step"]): x.get("eval_loss") for x in hist if "eval_loss" in x and "step" in x}
    want = [50, 100, 150, 194]
    return {
        "best_metric": d.get("best_metric"),
        "best_global_step": d.get("best_global_step"),
        "final_train_loss": train_pts[-1][1] if train_pts else None,
        "final_train_step": train_pts[-1][0] if train_pts else None,
        "final_eval_loss": eval_pts.get(194) or d.get("best_metric"),
        "eval_by_step": {s: eval_pts.get(s) for s in want},
        "train_first_last": {
            "first": {"step": train_pts[0][0], "loss": train_pts[0][1]} if train_pts else None,
            "last": {"step": train_pts[-1][0], "loss": train_pts[-1][1]} if train_pts else None,
        },
    }


def write_report(rows: list[dict], spent: float, budget: float, args: argparse.Namespace) -> None:
    base_m = agg(rows, "base")
    tuned_m = agg(rows, "tuned")
    losses = load_train_losses()

    ranked = sorted(rows, key=lambda r: score_row_side(r["tuned"]), reverse=True)
    best = ranked[:3]
    worst = list(reversed(ranked[-2:])) if len(ranked) >= 2 else ranked
    # 5 pairs: 3 best + 2 worst (dedupe)
    seen = set()
    pairs = []
    for r in best + worst:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        pairs.append(r)
        if len(pairs) >= 5:
            break

    def fmt_pct(x: float | None) -> str:
        if x is None:
            return "—"
        return f"{x:.1%}"

    lines = [
        "# EVAL_V1 — base vs tuned Q4_K_M",
        "",
        f"- n=**{len(rows)}** holdout cards (`{args.holdout}`)",
        f"- sampling: temp={TEMPERATURE} top_p={TOP_P} max_tokens={MAX_TOKENS} "
        f"presence={PRESENCE_PENALTY} frequency={FREQUENCY_PENALTY}; "
        f"`chat_template_kwargs.enable_thinking=false`",
        f"- Snap noul_thr={NOUL_THR}, spent **${spent:.4f}** / budget ${budget}",
        f"- base: `{args.base_url}`",
        f"- tuned: `{args.tuned_url}`",
        "",
        "## Training losses (checkpoint-194)",
        "",
        f"- final train_loss (step {losses.get('final_train_step')}): "
        f"**{losses.get('final_train_loss')}**",
        f"- final eval_loss (step 194 / best): **{losses.get('final_eval_loss')}** "
        f"(best_step={losses.get('best_global_step')})",
        "",
        "| step | eval_loss |",
        "|---:|---:|",
    ]
    for s, v in (losses.get("eval_by_step") or {}).items():
        lines.append(f"| {s} | {v} |")

    lines += [
        "",
        "## Metrics table",
        "",
        "| metric | base | tuned |",
        "|---|---:|---:|",
        f"| gate_pass | {fmt_pct(base_m['gate_pass'])} | {fmt_pct(tuned_m['gate_pass'])} |",
        f"| snap_accept | {fmt_pct(base_m['snap_accept'])} ({base_m['snap_judged']}) | "
        f"{fmt_pct(tuned_m['snap_accept'])} ({tuned_m['snap_judged']}) |",
        f"| voice_ok | {fmt_pct(base_m['voice_ok'])} (n={base_m['voice_n']}) | "
        f"{fmt_pct(tuned_m['voice_ok'])} (n={tuned_m['voice_n']}) |",
        f"| tool_call_ok (C2) | {fmt_pct(base_m['tool_call_ok'])} (n={base_m['c2_n']}) | "
        f"{fmt_pct(tuned_m['tool_call_ok'])} (n={tuned_m['c2_n']}) |",
        f"| refusal | {fmt_pct(base_m['refusal'])} | {fmt_pct(tuned_m['refusal'])} |",
        f"| has_think (`<think>`) | {fmt_pct(base_m['has_think'])} | {fmt_pct(tuned_m['has_think'])} |",
        f"| empty | {fmt_pct(base_m['empty'])} | {fmt_pct(tuned_m['empty'])} |",
        f"| avg_words | {base_m['avg_words']:.1f} | {tuned_m['avg_words']:.1f} |",
        f"| avg_chars | {base_m['avg_chars']:.1f} | {tuned_m['avg_chars']:.1f} |",
        "",
        "## 5 pairs (3 best + 2 worst for tuned)",
        "",
    ]
    for i, r in enumerate(pairs, 1):
        tag = "best" if i <= 3 else "worst"
        lines += [
            f"### {i}. `{r['id']}` ({tag}) score_tuned={score_row_side(r['tuned']):.1f} card={r['card']}",
            "",
            f"- base metrics: gate={r['base'].get('gate_pass')} snap={r['base'].get('snap_accept')} "
            f"think={r['base'].get('has_think')} tool_ok={r['base'].get('tool_call_ok')} "
            f"voice_ok={r['base'].get('voice_ok')}",
            f"- tuned metrics: gate={r['tuned'].get('gate_pass')} snap={r['tuned'].get('snap_accept')} "
            f"think={r['tuned'].get('has_think')} tool_ok={r['tuned'].get('tool_call_ok')} "
            f"voice_ok={r['tuned'].get('voice_ok')}",
            "",
            "**base:**",
            "```",
            json.dumps(
                {k: r["base"]["assistant"].get(k) for k in ("content", "tool_calls", "reasoning_content")},
                ensure_ascii=False,
                indent=2,
            ),
            "```",
            "**tuned:**",
            "```",
            json.dumps(
                {k: r["tuned"]["assistant"].get(k) for k in ("content", "tool_calls", "reasoning_content")},
                ensure_ascii=False,
                indent=2,
            ),
            "```",
            "",
        ]

    # verdict
    def better(metric: str) -> str:
        b, t = base_m.get(metric), tuned_m.get(metric)
        if b is None or t is None:
            return "n/a"
        # lower better for refusal/has_think/empty
        if metric in ("refusal", "has_think", "empty", "avg_words"):
            if t < b - 1e-9:
                return "tuned"
            if b < t - 1e-9:
                return "base"
            return "tie"
        if t > b + 1e-9:
            return "tuned"
        if b > t + 1e-9:
            return "base"
        return "tie"

    lines += [
        "## Verdict sketch",
        "",
        f"- gate_pass → {better('gate_pass')}",
        f"- snap_accept → {better('snap_accept')}",
        f"- voice_ok → {better('voice_ok')}",
        f"- tool_call_ok → {better('tool_call_ok')}",
        f"- refusal → {better('refusal')} (lower better)",
        f"- has_think → {better('has_think')} (lower better)",
        f"- empty → {better('empty')} (lower better)",
        "",
    ]
    OUT_MD.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--tuned-url", required=True)
    ap.add_argument("--holdout", type=Path, default=HOLDOUT)
    ap.add_argument("--snap-budget", type=float, default=SNAP_BUDGET)
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--skip-snap", action="store_true")
    args = ap.parse_args()

    cards = load_jsonl(args.holdout)[: args.limit]
    print(
        f"cards={len(cards)} temp={TEMPERATURE} top_p={TOP_P} max_tokens={MAX_TOKENS} thinking=off",
        flush=True,
    )

    client = None
    if not args.skip_snap:
        client = SubqClient()
        client.cost = CostTracker(budget_usd=args.snap_budget)

    rows: list[dict] = []
    fail_streak = 0
    for card in cards:
        msgs = build_prompt_messages(card)
        use_tools = card.get("contract_path") == "C2" or card.get("category") == "ask_brain_call"
        try:
            base_a = extract_assistant(openai_chat(args.base_url, msgs, tools=use_tools))
            tuned_a = extract_assistant(openai_chat(args.tuned_url, msgs, tools=use_tools))
            fail_streak = 0
        except Exception as e:
            fail_streak += 1
            print(f"GEN ERROR {card.get('id')}: {e}", flush=True)
            if fail_streak >= 2:
                print("STOP: two consecutive gen failures", flush=True)
                break
            continue

        base_ex = pack_example(card, base_a)
        tuned_ex = pack_example(card, tuned_a)
        try:
            base_gates = validate_example(base_ex, personas=None)
            tuned_gates = validate_example(tuned_ex, personas=None)
        except Exception as e:
            base_gates = [f"validate_exc:{e}"]
            tuned_gates = [f"validate_exc:{e}"]

        snap_base: Any = None
        snap_tuned: Any = None
        if client is not None and client.cost.total_usd() < args.snap_budget:
            try:
                pb = judge_example(client, base_ex, personas=None)
                snap_base = snap_accept(pb.get("parsed") or {}, NOUL_THR)
                fail_streak = 0
            except Exception as e:
                snap_base = f"err:{e}"
                fail_streak += 1
                print(f"SNAP base err: {e}", flush=True)
            try:
                pt = judge_example(client, tuned_ex, personas=None)
                snap_tuned = snap_accept(pt.get("parsed") or {}, NOUL_THR)
                fail_streak = 0
            except Exception as e:
                snap_tuned = f"err:{e}"
                fail_streak += 1
                print(f"SNAP tuned err: {e}", flush=True)
            if fail_streak >= 2:
                print("STOP: two consecutive snap failures", flush=True)
                # still keep gens done so far
                rows.append(
                    {
                        "id": card.get("id"),
                        "card": {
                            k: card.get(k)
                            for k in ("mode", "rudeness", "contract_path", "category", "persona_id")
                        },
                        "base": {
                            "assistant": base_a,
                            **metrics_for(
                                base_ex,
                                base_a,
                                base_gates,
                                snap_base if isinstance(snap_base, bool) else None,
                                card,
                            ),
                        },
                        "tuned": {
                            "assistant": tuned_a,
                            **metrics_for(
                                tuned_ex,
                                tuned_a,
                                tuned_gates,
                                snap_tuned if isinstance(snap_tuned, bool) else None,
                                card,
                            ),
                        },
                        "snap_base_raw": snap_base,
                        "snap_tuned_raw": snap_tuned,
                        "spent_usd": client.cost.total_usd() if client else 0.0,
                    }
                )
                break

        spent = client.cost.total_usd() if client else 0.0
        rows.append(
            {
                "id": card.get("id"),
                "card": {
                    k: card.get(k)
                    for k in ("mode", "rudeness", "contract_path", "category", "persona_id")
                },
                "base": {
                    "assistant": base_a,
                    **metrics_for(
                        base_ex,
                        base_a,
                        base_gates,
                        snap_base if isinstance(snap_base, bool) else None,
                        card,
                    ),
                },
                "tuned": {
                    "assistant": tuned_a,
                    **metrics_for(
                        tuned_ex,
                        tuned_a,
                        tuned_gates,
                        snap_tuned if isinstance(snap_tuned, bool) else None,
                        card,
                    ),
                },
                "snap_base_raw": snap_base,
                "snap_tuned_raw": snap_tuned,
                "spent_usd": spent,
            }
        )
        print(
            f"done {card.get('id')} think_b={has_think_tags(base_a)} think_t={has_think_tags(tuned_a)} "
            f"spent=${spent:.4f}",
            flush=True,
        )
        if client is not None and client.cost.total_usd() >= args.snap_budget:
            print("snap budget reached — continuing gens without Snap", flush=True)

    OUT_JSONL.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSONL.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""),
        encoding="utf-8",
    )
    spent = client.cost.total_usd() if client else 0.0
    write_report(rows, spent, args.snap_budget, args)
    print("wrote", OUT_MD, OUT_JSONL, "n=", len(rows), flush=True)
    print("AGG base", json.dumps(agg(rows, "base"), ensure_ascii=False), flush=True)
    print("AGG tuned", json.dumps(agg(rows, "tuned"), ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
