#!/usr/bin/env python3
"""Prepare dataset_v2 for Kaggle QLoRA v1. No LLM/API.

Writes docs/llm-finetune/kaggle/dataset_v1/{train,val,holdout_cards,length_stats,dataset-metadata}.
"""

from __future__ import annotations

import json
import random
import re
import sys
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[2] if (ROOT.parents[1] / "kaggle").is_dir() else ROOT.parent
# ROOT = .../dataset_v2; parent = llm-finetune
LLM_FT = ROOT.parent
OUT = LLM_FT / "kaggle" / "dataset_v1"
MERGED = ROOT / "artifacts" / "train_v2_merged.jsonl"
PERSONAS = ROOT / "artifacts" / "personas.json"
ADAPTER_TOK = LLM_FT / "kaggle" / "out" / "adapter"
MAX_SEQ = 8192
SEED = 20261204

sys.path.insert(0, str(ROOT))
from _validate import ASK_BRAIN_TOOL  # noqa: E402

try:
    from build_dataset_v2 import persona_max_rudeness  # noqa: E402
except Exception:

    def persona_max_rudeness(persona: dict) -> int:  # type: ignore
        if persona.get("max_rudeness") is not None:
            try:
                return max(0, min(3, int(persona["max_rudeness"])))
            except (TypeError, ValueError):
                pass
        blob = f"{persona.get('id','')} {persona.get('system','')}"
        if re.search(r"(?i)резк|груб|жестк|мат|сарказм|harsh|rude", blob):
            return 3
        return 1

# same category mix as build_dataset_v2
CATEGORIES = [
    ("persona_chat", 0.45),
    ("brain_paraphrase", 0.15),
    ("ask_brain_call", 0.10),
    ("boundary_neg", 0.10),
    ("trap", 0.06),
    ("safety", 0.06),
    ("long_context", 0.08),
]


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""),
        encoding="utf-8",
    )


def mode_of(ex: dict) -> str:
    return str((ex.get("tags") or {}).get("mode") or (ex.get("meta") or {}).get("mode") or "chat")


def path_of(ex: dict) -> str:
    return str((ex.get("meta") or {}).get("contract_path") or "C1")


def rudeness_of(ex: dict) -> int:
    tags = ex.get("tags") if isinstance(ex.get("tags"), dict) else {}
    meta = ex.get("meta") if isinstance(ex.get("meta"), dict) else {}
    try:
        return int(tags.get("rudeness") if tags.get("rudeness") is not None else meta.get("max_rudeness") or 0)
    except Exception:
        return 0


def coerce_tool_args(msgs: list[dict]) -> list[dict]:
    out = []
    for m in msgs:
        m = dict(m)
        if m.get("tool_calls"):
            tcs = []
            for tc in m["tool_calls"]:
                tc = dict(tc)
                fn = dict(tc.get("function") or {})
                args = fn.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {"query": args}
                if not isinstance(args, dict):
                    args = {"query": str(args)}
                fn["arguments"] = args
                tc["function"] = fn
                tcs.append(tc)
            m["tool_calls"] = tcs
        out.append(m)
    return out


def ensure_tools(ex: dict) -> dict:
    ex = deepcopy(ex)
    ex["messages"] = coerce_tool_args(ex.get("messages") or [])
    has_tc = any(m.get("tool_calls") for m in ex["messages"])
    if path_of(ex) == "C2" or has_tc:
        ex["tools"] = ASK_BRAIN_TOOL
    elif "tools" not in ex:
        # still attach schema so template matches prod (tools always available)
        ex["tools"] = ASK_BRAIN_TOOL
    return ex


def strat_key(ex: dict) -> tuple:
    return (mode_of(ex), rudeness_of(ex), path_of(ex))


def stratified_split(rows: list[dict], val_frac: float, rng: random.Random) -> tuple[list[dict], list[dict]]:
    buckets: dict[tuple, list[dict]] = defaultdict(list)
    for ex in rows:
        buckets[strat_key(ex)].append(ex)
    train, val = [], []
    for key, items in buckets.items():
        rng.shuffle(items)
        n_val = max(1, int(round(len(items) * val_frac))) if len(items) >= 5 else (1 if len(items) >= 2 and val_frac > 0 else 0)
        # tiny buckets: keep at least 1 train
        if n_val >= len(items):
            n_val = max(0, len(items) - 1)
        val.extend(items[:n_val])
        train.extend(items[n_val:])
    rng.shuffle(train)
    rng.shuffle(val)
    return train, val


def count_tokens(tokenizer, messages: list[dict], tools=None) -> int:
    kwargs = {"tokenize": False, "add_generation_prompt": False}
    try:
        if tools:
            text = tokenizer.apply_chat_template(messages, tools=tools, **kwargs)
        else:
            text = tokenizer.apply_chat_template(messages, **kwargs)
    except Exception:
        text = tokenizer.apply_chat_template(messages, **kwargs)
    return len(tokenizer(text, add_special_tokens=False)["input_ids"])


def left_trim_history(messages: list[dict], tokenizer, tools, max_len: int) -> tuple[list[dict], bool]:
    """Drop oldest non-system turns until fits. Keep system + final assistant turn intact."""
    msgs = list(messages)
    if not msgs:
        return msgs, False

    def n_tok(ms: list[dict]) -> int:
        return count_tokens(tokenizer, ms, tools)

    if n_tok(msgs) <= max_len:
        return msgs, False

    # indices that can be dropped: middle turns (not system[0], not last message)
    trimmed = False
    guard = 0
    while n_tok(msgs) > max_len and guard < 500:
        guard += 1
        # find droppable: first non-system message that is not the last
        drop_i = None
        for i, m in enumerate(msgs):
            if i == 0 and m.get("role") == "system":
                continue
            if i >= len(msgs) - 1:
                continue
            # prefer dropping early user/assistant/tool/ephemeral
            drop_i = i
            break
        if drop_i is None:
            break
        del msgs[drop_i]
        trimmed = True
    return msgs, trimmed


def plan_counts(n: int) -> dict[str, int]:
    raw = {k: int(n * p) for k, p in CATEGORIES}
    raw["persona_chat"] += n - sum(raw.values())
    return raw


def pick_path(category: str, r: random.Random) -> str:
    if category == "ask_brain_call":
        return "C2"
    if category == "trap":
        return "C2" if r.random() < 0.55 else "C1"
    if category == "brain_paraphrase":
        return "C1"
    return "C2" if r.random() < 0.10 else "C1"


def sample_holdout_cards(personas: dict, n: int, seed: int) -> list[dict]:
    """Same skeleton sampler as build_dataset_v2.generate_split (no LLM)."""
    r = random.Random(seed)
    harsh = {k: v for k, v in personas.items() if persona_max_rudeness(v) >= 2}
    if len(harsh) < 4:
        harsh = dict(list(personas.items())[: max(4, min(20, len(personas)))])
    soft = {k: v for k, v in personas.items() if k not in harsh} or personas
    pids = list(personas.keys())
    harsh_pids = list(harsh.keys())
    soft_pids = list(soft.keys())

    counts = plan_counts(n)
    skeletons = []
    idx = 0
    for cat, cn in counts.items():
        for _ in range(cn):
            idx += 1
            path = pick_path(cat, r)
            turns = r.randint(6, 10) if cat == "long_context" else r.randint(1, 6)
            if cat == "persona_chat" and r.random() < 0.25:
                turns = r.randint(4, 8)
            skeletons.append((idx, cat, path, turns))

    n_jobs = len(skeletons)
    n3 = max(1, int(round(n_jobs * 0.05))) if n_jobs >= 20 else 0
    n2 = max(1, int(round(n_jobs * 0.15))) if n_jobs >= 20 else 0
    n1 = int(round(n_jobs * 0.35))
    n0 = n_jobs - n3 - n2 - n1
    if n0 < 0:
        n1 = max(0, n1 + n0)
        n0 = n_jobs - n3 - n2 - n1
    rud_plan = [3] * n3 + [2] * n2 + [1] * n1 + [0] * n0
    r.shuffle(rud_plan)

    cards = []
    for (idx, cat, path, turns), fr in zip(skeletons, rud_plan):
        if fr >= 2:
            persona = harsh[harsh_pids[(idx * 7) % len(harsh_pids)]]
        else:
            if soft_pids and r.random() < 0.7:
                persona = soft[soft_pids[(idx * 3) % len(soft_pids)]]
            else:
                persona = personas[pids[idx % len(pids)]]
        mode = "voice" if r.random() < 0.25 else "chat"
        cards.append(
            {
                "id": f"holdout_{idx:03d}",
                "category": cat,
                "contract_path": path,
                "turns": turns,
                "rudeness": fr,
                "mode": mode,
                "persona_id": persona.get("id"),
                "persona": {
                    "id": persona.get("id"),
                    "gender": persona.get("gender"),
                    "address": persona.get("address"),
                    "style": persona.get("style"),
                    "system": persona.get("system"),
                },
            }
        )
    return cards


def main() -> int:
    rng = random.Random(SEED)
    rows = [ensure_tools(r) for r in load_jsonl(MERGED)]
    print(f"loaded {len(rows)} from {MERGED}", flush=True)

    raw_p = json.loads(PERSONAS.read_text(encoding="utf-8")) if PERSONAS.is_file() else {}
    if "train" in raw_p or "eval" in raw_p:
        personas = {**(raw_p.get("train") or {}), **(raw_p.get("eval") or {})}
    else:
        personas = raw_p

    # tokenizer
    from transformers import AutoTokenizer

    tok_src = str(ADAPTER_TOK) if (ADAPTER_TOK / "tokenizer.json").is_file() else "Qwen/Qwen3.5-2B"
    tokenizer = AutoTokenizer.from_pretrained(tok_src, trust_remote_code=True)
    print(f"tokenizer from {tok_src}", flush=True)

    lengths = []
    trimmed_n = 0
    dropped_n = 0
    prepared = []
    for ex in rows:
        msgs = ex["messages"]
        tools = ex.get("tools") or ASK_BRAIN_TOOL
        try:
            n = count_tokens(tokenizer, msgs, tools)
        except Exception as e2:
            print(f"DROP format {ex.get('id')}: {e2}", flush=True)
            dropped_n += 1
            continue
        lengths.append(n)
        if n > MAX_SEQ:
            new_msgs, did = left_trim_history(msgs, tokenizer, tools, MAX_SEQ)
            try:
                n2 = count_tokens(tokenizer, new_msgs, tools)
            except Exception as e3:
                print(f"DROP trim fail {ex.get('id')}: {e3}", flush=True)
                dropped_n += 1
                continue
            if n2 > MAX_SEQ:
                print(f"DROP still long {ex.get('id')} {n}->{n2}", flush=True)
                dropped_n += 1
                continue
            ex = dict(ex)
            ex["messages"] = new_msgs
            meta = dict(ex.get("meta") or {})
            meta["truncated_left"] = True
            meta["tokens_before"] = n
            meta["tokens_after"] = n2
            ex["meta"] = meta
            trimmed_n += 1
            lengths[-1] = n2
        prepared.append(ex)

    length_stats = {
        "n_in": len(rows),
        "n_out": len(prepared),
        "dropped": dropped_n,
        "trimmed_left": trimmed_n,
        "max_seq": MAX_SEQ,
        "p50": sorted(lengths)[len(lengths) // 2] if lengths else 0,
        "p90": sorted(lengths)[int(len(lengths) * 0.9)] if lengths else 0,
        "p95": sorted(lengths)[int(len(lengths) * 0.95)] if lengths else 0,
        "max": max(lengths) if lengths else 0,
        "gt_8192_before_trim": sum(1 for x in lengths if False),  # filled below
        "share_gt_8192_raw": None,
    }
    # recount raw >8192 from first pass stored in meta
    raw_gt = trimmed_n  # all that needed trim; also those dropped
    # better: recompute quickly
    raw_gt = sum(1 for n in lengths if n > MAX_SEQ) + trimmed_n
    # lengths already post-trim; use trimmed_n as raw oversize count
    length_stats["gt_8192_raw"] = trimmed_n + dropped_n
    length_stats["share_gt_8192_raw"] = (trimmed_n + dropped_n) / max(1, len(rows))

    train, val = stratified_split(prepared, 0.05, rng)
    holdout = sample_holdout_cards(personas, 40, SEED + 7)

    OUT.mkdir(parents=True, exist_ok=True)
    write_jsonl(OUT / "train.jsonl", train)
    write_jsonl(OUT / "val.jsonl", val)
    write_jsonl(OUT / "holdout_cards.jsonl", holdout)
    (OUT / "length_stats.json").write_text(json.dumps(length_stats, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "ASK_BRAIN_TOOL.json").write_text(json.dumps(ASK_BRAIN_TOOL, ensure_ascii=False, indent=2), encoding="utf-8")

    meta = {
        "title": "neyra-talk-dataset-v1",
        "id": "ebluffy/neyra-talk-dataset-v1",
        "licenses": [{"name": "CC0-1.0"}],
        "keywords": ["nlp", "russian", "chat", "finetune", "qwen"],
        "subtitle": "Neyra Talk dataset_v2 ChatML for QLoRA (private)",
        "description": (
            f"Private dataset_v2 for Neyra Talk QLoRA v1. "
            f"train={len(train)} val={len(val)} holdout_cards=40. "
            f"Base Qwen/Qwen3.5-2B. max_seq={MAX_SEQ}."
        ),
    }
    (OUT / "dataset-metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    def dist(rs):
        return {
            "n": len(rs),
            "mode": dict(Counter(mode_of(x) for x in rs)),
            "rudeness": dict(Counter(rudeness_of(x) for x in rs)),
            "path": dict(Counter(path_of(x) for x in rs)),
        }

    summary = {
        "hf_base": "Qwen/Qwen3.5-2B",
        "length_stats": length_stats,
        "train": dist(train),
        "val": dist(val),
        "holdout_cards": {
            "n": len(holdout),
            "mode": dict(Counter(c["mode"] for c in holdout)),
            "rudeness": dict(Counter(c["rudeness"] for c in holdout)),
            "path": dict(Counter(c["contract_path"] for c in holdout)),
            "category": dict(Counter(c["category"] for c in holdout)),
        },
    }
    (OUT / "PREP_SUMMARY.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
