#!/usr/bin/env python3
"""Re-run Snap N times on frozen assistants from eval jsonl (no regen). Measure judge variance."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from subq_common import CostTracker, SubqClient  # noqa: E402
from subq_gen_v2 import NOUL_THR, snap_accept  # noqa: E402
from subq_snap_judge import judge_example  # noqa: E402

# reuse pack from eval_talk_v2
from eval_talk_v2 import HOLDOUT, build_prompt_messages, pack_example  # noqa: E402


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path, required=True, help="eval_talk_v2.jsonl or v1")
    ap.add_argument("--sides", default="base,v1", help="comma sides present in rows")
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--budget", type=float, default=0.4)
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    rows = load_jsonl(args.src)[: args.limit]
    sides = [s.strip() for s in args.sides.split(",") if s.strip()]
    # map v1 file "tuned" -> if needed
    client = SubqClient()
    client.cost = CostTracker(budget_usd=args.budget)

    # cards by id for pack
    cards = {c["id"]: c for c in load_jsonl(HOLDOUT)}

    results = []
    for r in rows:
        cid = r["id"]
        card = cards.get(cid) or {"id": cid, **(r.get("card") or {})}
        # ensure persona for prompt if missing
        if "persona" not in card and r.get("card"):
            card = dict(card)
        entry = {"id": cid, "sides": {}}
        for side in sides:
            src_side = side
            if side not in r and side == "v1" and "tuned" in r:
                src_side = "tuned"
            block = r.get(src_side) or {}
            assistant = block.get("assistant") or {}
            ex = pack_example(card, assistant)
            rounds = []
            for i in range(args.rounds):
                if client.cost.total_usd() >= args.budget:
                    rounds.append({"round": i, "error": "budget"})
                    break
                try:
                    parsed = (judge_example(client, ex, personas=None).get("parsed") or {})
                    ok = snap_accept(parsed, NOUL_THR)
                    rounds.append(
                        {
                            "round": i,
                            "accept": ok,
                            "scores": {k: parsed.get("scores", {}).get(k) for k in ("natural_ru", "persona_tone", "fact_honesty", "tone_state")},
                            "nouls": parsed.get("nouls"),
                        }
                    )
                except Exception as e:
                    rounds.append({"round": i, "error": str(e)[:200]})
            accepts = [x.get("accept") for x in rounds if "accept" in x]
            entry["sides"][side] = {
                "orig_snap_accept": block.get("snap_accept"),
                "rounds": rounds,
                "agree_rounds": len(set(accepts)) <= 1 if accepts else None,
                "accept_rate": (sum(1 for a in accepts if a) / len(accepts)) if accepts else None,
            }
            print(
                f"{cid} {side} orig={block.get('snap_accept')} rounds={accepts} spent=${client.cost.total_usd():.4f}",
                flush=True,
            )
        results.append(entry)

    # summary
    flip_vs_orig = Counter()
    unstable = Counter()
    n_pairs = Counter()
    for e in results:
        for side, b in e["sides"].items():
            accepts = [x.get("accept") for x in b["rounds"] if "accept" in x]
            if len(accepts) >= 2 and len(set(accepts)) > 1:
                unstable[side] += 1
            if accepts and b.get("orig_snap_accept") is not None:
                n_pairs[side] += 1
                # majority vs orig
                maj = sum(1 for a in accepts if a) >= (len(accepts) / 2)
                if bool(b["orig_snap_accept"]) != maj:
                    flip_vs_orig[side] += 1

    summary = {
        "n_rows": len(results),
        "rounds": args.rounds,
        "spent_usd": client.cost.total_usd(),
        "model": "subq-snap-1.2",
        "noul_thr": NOUL_THR,
        "unstable_across_rounds": dict(unstable),
        "flip_vs_orig_majority": dict(flip_vs_orig),
        "n_with_orig": dict(n_pairs),
        "note": (
            "Same frozen assistants rejudged; measures Snap stochasticity only. "
            "EVAL_V1 vs EVAL_V2 metric gaps are mostly different generations (temp=0.8)."
        ),
    }
    out = {"summary": summary, "rows": results}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
