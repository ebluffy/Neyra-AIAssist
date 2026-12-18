#!/usr/bin/env python3
"""Eval Neyra Talk v3 only on the same 60 holdout cards as EVAL_V2.

Reuses gen/gates/Snap helpers from eval_talk_v2.py.
Default: Q4_K_M (same quant as EVAL_V2), temp=0.8, --passes 3, --skip-snap.

Usage:
  python tools/eval_talk_v3.py --passes 3 --skip-snap
  python tools/eval_talk_v3.py --passes 3 --snap-budget 0.3
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
LLM_FT = ROOT.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import eval_talk_v2 as v2  # noqa: E402
from subq_common import CostTracker, SubqClient  # noqa: E402
from subq_gen_v2 import NOUL_THR, snap_accept  # noqa: E402
from subq_snap_judge import judge_example  # noqa: E402
from _validate import validate_example  # noqa: E402

HOLDOUT60 = LLM_FT / "kaggle" / "dataset_v1" / "holdout_cards_merged60.jsonl"
GGUF_V3 = LLM_FT / "kaggle" / "kernel_v3" / "output" / "gguf" / "Qwen3.5-2B.Q4_K_M.gguf"
TPL_V3 = LLM_FT / "kaggle" / "kernel_v3" / "output" / "adapter" / "chat_template.jinja"
OUT_DIR = LLM_FT / "kaggle" / "kernel_v3" / "output"
OUT_JSONL = OUT_DIR / "eval_talk_v3_merged60.jsonl"
OUT_PASSES = OUT_DIR / "eval_talk_v3_passes.jsonl"
OUT_MD = LLM_FT / "dataset_v5" / "EVAL_V3.md"


def judge_one(client: SubqClient | None, card: dict, assistant: dict, budget: float) -> tuple[bool | None, dict | None, Any]:
    ex = v2.pack_example(card, assistant)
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
            print(f"SNAP err {card.get('id')}: {e}", flush=True)
            raise
    m = v2.metrics_for(ex, assistant, gates, snap_ok, card, snap_nouls=nouls)
    return snap_ok, {"metrics": m, "nouls": nouls, "raw": raw, "assistant": assistant}, raw


def agg_v3(rows: list[dict]) -> dict:
    return v2.agg([{**r, "v3": r["v3"]} for r in rows], "v3")


def mean_bool(xs: list[bool | None]) -> float | None:
    ys = [x for x in xs if isinstance(x, bool)]
    if not ys:
        return None
    return sum(1 for x in ys if x) / len(ys)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdout", type=Path, default=HOLDOUT60)
    ap.add_argument("--gguf", type=Path, default=GGUF_V3)
    ap.add_argument("--tpl", type=Path, default=TPL_V3)
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--passes", type=int, default=3)
    ap.add_argument("--limit", type=int, default=60)
    ap.add_argument("--skip-snap", action="store_true")
    ap.add_argument("--snap-budget", type=float, default=0.30)
    ap.add_argument("--out-jsonl", type=Path, default=OUT_JSONL)
    ap.add_argument("--out-passes", type=Path, default=OUT_PASSES)
    ap.add_argument("--seed-offset", type=int, default=0, help="informational only; llama-server seed via API not used")
    args = ap.parse_args()

    if not args.holdout.is_file():
        raise SystemExit(f"missing holdout: {args.holdout}")
    if not args.gguf.is_file():
        raise SystemExit(f"missing gguf: {args.gguf}")

    cards = v2.load_jsonl(args.holdout)[: args.limit]
    print(
        f"v3 eval cards={len(cards)} passes={args.passes} quant={args.gguf.name} "
        f"temp={v2.TEMPERATURE} skip_snap={args.skip_snap}",
        flush=True,
    )

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pidfile = OUT_DIR / f"llama_eval_v3_{args.port}.pid"
    log = OUT_DIR / f"llama_eval_v3_{args.port}.log"

    # pass_id -> {card_id: assistant}
    gens: list[dict[str, dict]] = []
    try:
        print(f"=== start v3 {args.gguf.name} ===", flush=True)
        v2.stop_server(pidfile)
        v2.start_server(gguf=args.gguf, port=args.port, tpl=args.tpl if args.tpl.is_file() else None, log=log, pidfile=pidfile)
        for p in range(args.passes):
            print(f"--- pass {p+1}/{args.passes} ---", flush=True)
            # small sleep so sampling differs under temp=0.8
            if p:
                time.sleep(0.3)
            gens.append(v2.gen_all_for_url(cards, f"http://127.0.0.1:{args.port}/v1"))
        print(f"=== stop v3 ===", flush=True)
    finally:
        v2.stop_server(pidfile)

    client = None
    if not args.skip_snap:
        client = SubqClient()
        client.cost = CostTracker(budget_usd=args.snap_budget)

    pass_rows: list[dict] = []
    snap_fail_streak = 0
    for pi, gmap in enumerate(gens):
        for card in cards:
            cid = str(card.get("id"))
            assistant = gmap[cid]
            try:
                snap_ok, pack, raw = judge_one(client, card, assistant, args.snap_budget)
                snap_fail_streak = 0 if not (isinstance(raw, str) and raw.startswith("err:")) else snap_fail_streak + 1
            except Exception as e:
                snap_fail_streak += 1
                ex = v2.pack_example(card, assistant)
                try:
                    gates = validate_example(ex, personas=None)
                except Exception as e2:
                    gates = [f"validate_exc:{e2}"]
                pack = {
                    "metrics": v2.metrics_for(ex, assistant, gates, None, card),
                    "nouls": None,
                    "raw": f"err:{e}",
                    "assistant": assistant,
                }
                if snap_fail_streak >= 2:
                    print("STOP: two consecutive snap failures", flush=True)
                    # still record what we have and exit after flush
            m = pack["metrics"]
            row = {
                "pass": pi,
                "id": cid,
                "card": {
                    k: card.get(k)
                    for k in ("mode", "rudeness", "contract_path", "category", "persona_id")
                },
                "v3": {"assistant": assistant, **m},
                "snap_raw": pack.get("raw"),
                "spent_usd": client.cost.total_usd() if client else 0.0,
            }
            pass_rows.append(row)
            print(
                f"p{pi+1} {cid} snap={m.get('snap_accept')} voice={m.get('voice_ok')} "
                f"tool={m.get('tool_call_ok')} invent={m.get('invent_fact')} "
                f"words={m.get('len_words')} spent=${row['spent_usd']:.4f}",
                flush=True,
            )
            if snap_fail_streak >= 2 and client is not None:
                args.out_passes.write_text(
                    "\n".join(json.dumps(r, ensure_ascii=False) for r in pass_rows) + "\n",
                    encoding="utf-8",
                )
                return 1

    # merge passes per card: majority snap, mean voice/tool, any invent, mean words
    by_id: dict[str, list[dict]] = {}
    for r in pass_rows:
        by_id.setdefault(r["id"], []).append(r)

    merged: list[dict] = []
    for card in cards:
        cid = str(card.get("id"))
        rs = by_id[cid]
        snaps = [r["v3"].get("snap_accept") for r in rs]
        voices = [r["v3"].get("voice_ok") for r in rs]
        tools = [r["v3"].get("tool_call_ok") for r in rs]
        invents = [bool(r["v3"].get("invent_fact")) for r in rs]
        words = [float(r["v3"].get("len_words") or 0) for r in rs]
        # pick representative assistant: first pass that snap-accepted, else pass 0
        pick = next((r for r in rs if r["v3"].get("snap_accept") is True), rs[0])
        merged.append(
            {
                "id": cid,
                "card": rs[0]["card"],
                "v3": {
                    **pick["v3"],
                    "snap_accept": (
                        (sum(1 for x in snaps if x is True) >= (len([x for x in snaps if isinstance(x, bool)]) + 1) // 2)
                        if any(isinstance(x, bool) for x in snaps)
                        else None
                    ),
                    "voice_ok": (
                        None
                        if all(x is None for x in voices)
                        else (sum(1 for x in voices if x is True) >= (len([x for x in voices if x is not None]) + 1) // 2)
                    ),
                    "tool_call_ok": (
                        None
                        if all(x is None for x in tools)
                        else (sum(1 for x in tools if x is True) >= (len([x for x in tools if x is not None]) + 1) // 2)
                    ),
                    "invent_fact": any(invents),
                    "len_words": sum(words) / max(1, len(words)),
                    "passes": [
                        {
                            "pass": r["pass"],
                            "snap_accept": r["v3"].get("snap_accept"),
                            "voice_ok": r["v3"].get("voice_ok"),
                            "tool_call_ok": r["v3"].get("tool_call_ok"),
                            "invent_fact": r["v3"].get("invent_fact"),
                            "len_words": r["v3"].get("len_words"),
                            "len_sents": r["v3"].get("len_sents"),
                            "assistant": r["v3"].get("assistant"),
                        }
                        for r in rs
                    ],
                    "stability": {
                        "snap_rate": mean_bool(snaps),
                        "voice_rate": mean_bool(voices),
                        "tool_rate": mean_bool(tools),
                        "invent_rate": sum(invents) / max(1, len(invents)),
                        "words_mean": sum(words) / max(1, len(words)),
                        "words_min": min(words) if words else None,
                        "words_max": max(words) if words else None,
                    },
                },
                "spent_usd": max(r["spent_usd"] for r in rs),
            }
        )

    args.out_passes.parent.mkdir(parents=True, exist_ok=True)
    args.out_passes.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in pass_rows) + "\n",
        encoding="utf-8",
    )
    args.out_jsonl.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in merged) + "\n",
        encoding="utf-8",
    )

    # per-pass aggregates
    for pi in range(args.passes):
        subset = [{"v3": r["v3"]} for r in pass_rows if r["pass"] == pi]
        print(f"AGG pass{pi+1}", json.dumps(v2.agg(subset, "v3"), ensure_ascii=False), flush=True)
    print("AGG merged", json.dumps(agg_v3(merged), ensure_ascii=False), flush=True)
    print("wrote", args.out_jsonl, args.out_passes, "n=", len(merged), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
