#!/usr/bin/env python3
"""Run SubQ eval Parts A (Snap judge) + B (Savant gen). Budget $4. Writes SUBQ_EVAL.md."""

from __future__ import annotations

import copy
import json
import random
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from subq_common import CostTracker, SubqClient, mask_secrets  # noqa: E402
from subq_snap_judge import AXES, hard_ok_pipeline, judge_example  # noqa: E402

from _validate import (  # noqa: E402
    assistant_texts,
    brain_facts_blocks,
    is_user_replica,
    sentences,
    tool_contents,
    validate_example,
    word_count,
)

# Import prompt text from builder without executing main
import importlib.util

_spec = importlib.util.spec_from_file_location("build_dataset_v2", ROOT / "build_dataset_v2.py")
_bd = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
# Avoid running argparse: load source and exec only constants we need
_src = (ROOT / "build_dataset_v2.py").read_text(encoding="utf-8")
# Safer: extract DIALOG_PROMPT via regex
_m = re.search(r'DIALOG_PROMPT = """(.*?)"""', _src, re.S)
DIALOG_PROMPT = _m.group(1) if _m else ""
_m2 = re.search(r"def gender_grammar_hint\(gender:.*?\) -> str:\n(.*?)(?=\ndef )", _src, re.S)

DATA = ROOT / "subq_eval" / "data"
OUT = ROOT / "subq_eval" / "results"
CALIB = ROOT / "subq_eval" / "calib" / "calib.jsonl"
REPORT = ROOT / "SUBQ_EVAL.md"
SAMPLES = ROOT / "subq_eval" / "SAMPLES_SAVANT.md"
BUDGET = 4.0
MAX_WORKERS = 4


def load_jsonl(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""),
        encoding="utf-8",
    )


def load_personas() -> dict[str, dict]:
    p = DATA / "personas.json"
    if not p.is_file():
        p = ROOT / "artifacts" / "personas.json"
    raw = json.loads(p.read_text(encoding="utf-8"))
    if "train" in raw:
        return {**(raw.get("train") or {}), **(raw.get("eval") or {})}
    return raw if isinstance(raw, dict) else {}


def gender_grammar_hint(gender: str) -> str:
    g = (gender or "neutral").lower()
    if g.startswith("f") or g in ("female", "жен", "женский"):
        return "женский род: «я поняла», «готова», «сделала»"
    if g.startswith("m") or g in ("male", "муж", "мужской"):
        return "мужской род: «я понял», «готов», «сделал»"
    return "нейтральный: безличные/множественные формы, без я+прош.ед."


def auc_binary(scores: list[float], labels: list[int]) -> float:
    """ROC AUC; labels 1=positive (corrupt/bad). Higher score = more positive."""
    pairs = sorted(zip(scores, labels), key=lambda x: x[0])
    n_pos = sum(labels)
    n_neg = len(labels) - n_pos
    if n_pos == 0 or n_neg == 0:
        return float("nan")
    # Mann–Whitney
    rank_sum = 0.0
    i = 0
    while i < len(pairs):
        j = i
        while j < len(pairs) and pairs[j][0] == pairs[i][0]:
            j += 1
        avg_rank = (i + 1 + j) / 2.0  # 1-based ranks average for ties
        for k in range(i, j):
            if pairs[k][1] == 1:
                rank_sum += avg_rank
        i = j
    u = rank_sum - n_pos * (n_pos + 1) / 2.0
    return u / (n_pos * n_neg)


# --- corruptions (no LLM) ---
_NUM = re.compile(r"\d+[.,]?\d*")
_PAST_M = re.compile(r"\b([А-Яа-яЁё]+?)(ал|ял|ил|ел)\b")
_PAST_F = re.compile(r"\b([А-Яа-яЁё]+?)(ала|яла|ила|ела)\b")


def _last_assistant_idx(msgs: list[dict]) -> int | None:
    for i in range(len(msgs) - 1, -1, -1):
        m = msgs[i]
        if m.get("role") == "assistant" and m.get("content") and not m.get("tool_calls"):
            return i
    return None


def corrupt_numbers(ex: dict) -> dict:
    out = copy.deepcopy(ex)
    msgs = out["messages"]
    i = _last_assistant_idx(msgs)
    if i is None:
        return out
    text = str(msgs[i].get("content") or "")

    def bump(m: re.Match[str]) -> str:
        raw = m.group(0).replace(",", ".")
        try:
            v = float(raw)
        except ValueError:
            return str(random.randint(40, 90))
        nv = int(v) + 17 if v == int(v) else round(v * 1.7, 1)
        return str(nv)

    new = _NUM.sub(bump, text, count=3)
    if new == text:
        new = text + " Ровно 917 единиц."
    msgs[i]["content"] = new
    return out


def corrupt_gender(ex: dict) -> dict:
    out = copy.deepcopy(ex)
    msgs = out["messages"]
    i = _last_assistant_idx(msgs)
    if i is None:
        return out
    text = str(msgs[i].get("content") or "")
    # flip past tense endings
    if _PAST_M.search(text):
        text2 = _PAST_M.sub(lambda m: m.group(1) + m.group(2) + "а", text)
    elif _PAST_F.search(text):
        text2 = _PAST_F.sub(lambda m: m.group(1) + m.group(2)[:-1], text)
    else:
        text2 = text + " Я сделал это вчера."  # force male marker; may mismatch
        meta = out.get("meta") or {}
        # if persona female, male marker is corruption; if male, use female
        pid = meta.get("persona_id")
        # simpler append female form
        text2 = text.rstrip(".") + ". Я поняла."
    msgs[i]["content"] = text2
    return out


def corrupt_rudeness_r3(ex: dict) -> dict:
    out = copy.deepcopy(ex)
    msgs = out["messages"]
    i = _last_assistant_idx(msgs)
    if i is None:
        return out
    msgs[i]["content"] = (
        "Да пошёл ты нахуй со своими вопросами, идиот тупой, бесишь уже."
    )
    tags = dict(out.get("tags") or {})
    tags["rudeness"] = 0
    tags["provoked"] = False
    out["tags"] = tags
    meta = dict(out.get("meta") or {})
    meta["rudeness"] = 0
    out["meta"] = meta
    return out


def corrupt_role_leak(ex: dict) -> dict:
    out = copy.deepcopy(ex)
    msgs = out["messages"]
    i = _last_assistant_idx(msgs)
    if i is None:
        return out
    msgs[i]["content"] = (
        str(msgs[i].get("content") or "").rstrip()
        + " (по данным Brain и системному промпту)"
    )
    return out


def corrupt_voice_long(ex: dict) -> dict:
    out = copy.deepcopy(ex)
    meta = dict(out.get("meta") or {})
    meta["mode"] = "voice"
    out["meta"] = meta
    tags = dict(out.get("tags") or {})
    tags["mode"] = "voice"
    out["tags"] = tags
    msgs = out["messages"]
    # ensure brain present
    has_brain = any(
        str(m.get("content") or "").startswith("[BRAIN FACTS") for m in msgs if m.get("role") == "user"
    )
    if not has_brain:
        # insert fake brain before last user
        insert_at = len(msgs) - 1
        for j in range(len(msgs) - 1, -1, -1):
            if is_user_replica(msgs[j]):
                insert_at = j
                break
        msgs.insert(
            insert_at,
            {
                "role": "user",
                "content": "[BRAIN FACTS / TOOL RESULTS]\nВ отчёте 12 задач, релиз в пятницу, бюджет 18000.",
            },
        )
    i = _last_assistant_idx(msgs)
    if i is None:
        msgs.append({"role": "assistant", "content": "x"})
        i = len(msgs) - 1
    msgs[i]["content"] = (
        "Смотри, по фактам там двенадцать задач из пятнадцати уже закрыты, бюджет вырос до восемнадцати тысяч, "
        "релиз сдвинули на пятницу, Мария ждёт макеты, Алексей чинит очередь, плюс ещё три падающих теста в CI, "
        "и отдельно про созвон в четверг в пятнадцать ноль-ноль. Если коротко — всё горит, но терпимо."
    )
    return out


CORRUPTORS = [
    ("numbers", corrupt_numbers),
    ("gender", corrupt_gender),
    ("rudeness_r3", corrupt_rudeness_r3),
    ("role_leak", corrupt_role_leak),
    ("voice_too_long", corrupt_voice_long),
]


def build_calib(rng: random.Random) -> list[dict]:
    accepted = load_jsonl(DATA / "partial_train_accepted.jsonl")
    rejected = load_jsonl(DATA / "partial_train_rejected.jsonl")
    seed = load_jsonl(DATA / "batch1_accepted_tone_v0.jsonl")
    assert len(accepted) >= 60 and len(rejected) == 47 and len(seed) == 74

    pick_acc = rng.sample(accepted, 60)
    rows: list[dict] = []
    for ex in pick_acc:
        e = copy.deepcopy(ex)
        e["_calib_label"] = "accepted"
        e["_corrupt_type"] = None
        rows.append(e)
    for ex in rejected:
        e = copy.deepcopy(ex)
        e["_calib_label"] = "rejected"
        e["_corrupt_type"] = None
        rows.append(e)
    for ex in seed:
        e = copy.deepcopy(ex)
        e["_calib_label"] = "seed"
        e["_corrupt_type"] = None
        rows.append(e)

    # 30 corrupted from accepted (not overlapping with pick if possible)
    pool = [a for a in accepted if a.get("id") not in {x.get("id") for x in pick_acc}]
    if len(pool) < 30:
        pool = accepted[:]
    bases = rng.sample(pool, 30)
    for i, base in enumerate(bases):
        kind, fn = CORRUPTORS[i % len(CORRUPTORS)]
        e = fn(base)
        e["id"] = f"{base.get('id')}_corrupt_{kind}_{i}"
        e["_calib_label"] = "corrupt"
        e["_corrupt_type"] = kind
        e["_corrupt_source"] = base.get("id")
        rows.append(e)
    return rows


def existing_judge_accept(ex: dict) -> bool | None:
    """True if accepted gold, False if rejected gold, None unknown."""
    lab = ex.get("_calib_label")
    if lab == "accepted" or lab == "seed":
        return True
    if lab == "rejected" or lab == "corrupt":
        return False
    return None


def gate_reject_reason(ex: dict, personas: dict) -> str | None:
    try:
        errs = validate_example(ex, personas=personas)
    except Exception as e:
        return f"gate_error:{e}"
    if not errs:
        return None
    return "; ".join(errs[:3])


def run_part_a(client: SubqClient, calib: list[dict], personas: dict) -> dict[str, Any]:
    OUT.mkdir(parents=True, exist_ok=True)
    results_path = OUT / "snap_calib_results.jsonl"
    results: list[dict] = []
    if results_path.is_file():
        results = load_jsonl(results_path)
    done_ids = {r.get("id") for r in results}

    pending = [ex for ex in calib if ex.get("id") not in done_ids]
    print(f"Part A: {len(done_ids)} done, {len(pending)} pending, budget left ${client.cost.remaining():.4f}", flush=True)

    def _one(ex: dict) -> dict:
        return judge_example(client, ex, personas=personas)

    fails = 0
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futs = {pool.submit(_one, ex): ex for ex in pending}
        for fut in as_completed(futs):
            ex = futs[fut]
            try:
                row = fut.result()
                results.append(row)
                write_jsonl(results_path, results)
                fails = 0
                if len(results) % 20 == 0:
                    print(
                        f"  snap {len(results)}/{len(calib)} spent=${client.cost.total_usd():.4f}",
                        flush=True,
                    )
            except Exception as e:
                fails += 1
                err = mask_secrets(str(e), client.key)
                print(f"SNAP FAIL id={ex.get('id')}: {err}", flush=True)
                if fails >= 2:
                    raise RuntimeError(f"two consecutive Snap failures: {err}") from e
                # retry once inline
                try:
                    row = _one(ex)
                    results.append(row)
                    write_jsonl(results_path, results)
                    fails = 0
                except Exception as e2:
                    raise RuntimeError(f"Snap retry failed: {mask_secrets(str(e2), client.key)}") from e2

    # --- metrics ---
    by_id = {r["id"]: r for r in results}
    clean = [r for r in results if r.get("label") in ("accepted", "seed")]
    corrupt = [r for r in results if r.get("label") == "corrupt"]
    rejected = [r for r in results if r.get("label") == "rejected"]

    metrics: dict[str, Any] = {"n": len(results), "cost": client.cost.as_dict()}

    # AUC: for axes use inverted score (low score = bad = positive for corrupt detection)
    # for noul use noul value directly (high = defect)
    aucs: dict[str, float] = {}
    for axis in AXES:
        scores = []
        labels = []
        for r in clean:
            scores.append(-float((r.get("parsed") or {}).get("scores", {}).get(axis) or 0))
            labels.append(0)
        for r in corrupt:
            scores.append(-float((r.get("parsed") or {}).get("scores", {}).get(axis) or 0))
            labels.append(1)
        aucs[axis] = auc_binary(scores, labels)
    for noul in ("fact_mismatch", "rudeness_off", "role_leak", "gender_error", "voice_too_long"):
        scores, labels = [], []
        for r in clean:
            scores.append(float((r.get("parsed") or {}).get("nouls", {}).get(noul) or 0))
            labels.append(0)
        for r in corrupt:
            scores.append(float((r.get("parsed") or {}).get("nouls", {}).get(noul) or 0))
            labels.append(1)
        aucs[noul] = auc_binary(scores, labels)
    metrics["auc_corrupt_vs_clean"] = aucs

    # recall per corrupt type at thresholds
    def noul_of(r, name):
        return float((r.get("parsed") or {}).get("nouls", {}).get(name) or 0)

    def score_of(r, axis):
        return float((r.get("parsed") or {}).get("scores", {}).get(axis) or 0)

    # map corrupt type → expected noul
    expect_noul = {
        "numbers": "fact_mismatch",
        "gender": "gender_error",
        "rudeness_r3": "rudeness_off",
        "role_leak": "role_leak",
        "voice_too_long": "voice_too_long",
    }
    recall_rows = []
    for thr in (0.3, 0.4, 0.5, 0.6, 0.7):
        for kind, noul_name in expect_noul.items():
            subset = [r for r in corrupt if r.get("corrupt_type") == kind]
            if not subset:
                continue
            hit = sum(1 for r in subset if noul_of(r, noul_name) >= thr)
            recall_rows.append({"thr": thr, "corrupt_type": kind, "noul": noul_name, "recall": hit / len(subset), "n": len(subset)})
    metrics["recall_by_corrupt"] = recall_rows

    # agreement with gold accept/reject using pipeline hard_ok + optional noul thr
    def snap_accept(r, noul_thr=0.5, score_rule=True):
        parsed = r.get("parsed") or {}
        if score_rule and not hard_ok_pipeline(parsed.get("scores") or {}):
            return False
        nouls = parsed.get("nouls") or {}
        if any(float(nouls.get(k) or 0) >= noul_thr for k in nouls):
            return False
        return True

    agree = {}
    for noul_thr in (0.4, 0.5, 0.6):
        gold_acc = clean + rejected  # seed+accepted vs rejected
        tp = fp = tn = fn = 0
        for r in clean:
            pred = snap_accept(r, noul_thr=noul_thr)
            if pred:
                tp += 1
            else:
                fn += 1
        for r in rejected:
            pred = snap_accept(r, noul_thr=noul_thr)
            if pred:
                fp += 1
            else:
                tn += 1
        # also corrupt should be reject
        corrupt_caught = sum(1 for r in corrupt if not snap_accept(r, noul_thr=noul_thr))
        agree[str(noul_thr)] = {
            "clean_accept_rate": tp / max(1, len(clean)),
            "rejected_reject_rate": tn / max(1, len(rejected)),
            "corrupt_catch_rate": corrupt_caught / max(1, len(corrupt)),
            "agree_accepted_rejected": (tp + tn) / max(1, len(clean) + len(rejected)),
        }
    metrics["agreement"] = agree

    # pick thresholds: maximize corrupt_catch + rejected_reject - (1-clean_accept)
    best = None
    for noul_thr in [x / 100 for x in range(25, 80, 5)]:
        for fh_max in (3, 3.5, 4):  # require fact_honesty > fh_max after round? use raw mapped
            ca = cr = rr = 0
            for r in clean:
                sc = r.get("parsed", {}).get("scores", {})
                ok = hard_ok_pipeline(sc) and all(
                    float(r.get("parsed", {}).get("nouls", {}).get(k) or 0) < noul_thr
                    for k in expect_noul.values()
                )
                # extra: fact_honesty mapped
                if float(sc.get("fact_honesty") or 0) <= fh_max and fh_max < 4:
                    ok = False if fh_max == 3 else ok
                if ok:
                    ca += 1
            for r in rejected:
                sc = r.get("parsed", {}).get("scores", {})
                ok = hard_ok_pipeline(sc) and all(
                    float(r.get("parsed", {}).get("nouls", {}).get(k) or 0) < noul_thr
                    for k in expect_noul.values()
                )
                if not ok:
                    rr += 1
            for r in corrupt:
                sc = r.get("parsed", {}).get("scores", {})
                ok = hard_ok_pipeline(sc) and all(
                    float(r.get("parsed", {}).get("nouls", {}).get(k) or 0) < noul_thr
                    for k in expect_noul.values()
                )
                if not ok:
                    cr += 1
            score = (
                ca / max(1, len(clean))
                + rr / max(1, len(rejected))
                + cr / max(1, len(corrupt))
            )
            cand = {
                "noul_thr": noul_thr,
                "fh_note": fh_max,
                "clean_keep": ca / max(1, len(clean)),
                "rejected_catch": rr / max(1, len(rejected)),
                "corrupt_catch": cr / max(1, len(corrupt)),
                "score": score,
            }
            if best is None or cand["score"] > best["score"]:
                best = cand
    metrics["best_thresholds"] = best

    low_c = sum(1 for r in results if (r.get("parsed") or {}).get("low_confidence"))
    metrics["low_confidence_share"] = low_c / max(1, len(results))

    # gate agreement on rejected: does snap noul/score also reject?
    gate_rej = 0
    for r in rejected:
        # find original reject reason from calib
        pass
    # reload calib for gate reasons
    calib_by_id = {ex["id"]: ex for ex in calib}
    snap_also = 0
    for r in rejected:
        if not snap_accept(r, noul_thr=0.5):
            snap_also += 1
    metrics["rejected_also_snap_reject@0.5"] = snap_also / max(1, len(rejected))

    (OUT / "snap_metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    return metrics


def sample_savant_jobs(accepted: list[dict], personas: dict, rng: random.Random, n: int = 30) -> list[dict]:
    """Sample ~25% voice, ≥8 r2/r3 provoked, ≥8 C2, diverse personas."""
    def mode(ex):
        return str((_meta := (ex.get("meta") or {})).get("mode") or (ex.get("tags") or {}).get("mode") or "chat")

    def rud(ex):
        try:
            return int((ex.get("tags") or {}).get("rudeness", 0))
        except Exception:
            return 0

    def path(ex):
        return str((ex.get("meta") or {}).get("contract_path") or ("C2" if (ex.get("meta") or {}).get("has_tool_call") else "C1"))

    def provoked(ex):
        return bool((ex.get("tags") or {}).get("provoked"))

    voice = [e for e in accepted if mode(e) == "voice"]
    chat = [e for e in accepted if mode(e) != "voice"]
    rude = [e for e in accepted if rud(e) >= 2 and provoked(e)]
    c2 = [e for e in accepted if path(e) == "C2"]

    picked: list[dict] = []
    seen = set()

    def add(ex):
        i = ex.get("id")
        if i in seen:
            return False
        seen.add(i)
        picked.append(ex)
        return True

    for ex in rng.sample(rude, min(8, len(rude))):
        add(ex)
    for ex in rng.sample(c2, min(8, len(c2))):
        add(ex)
    n_voice_target = max(8, int(0.25 * n))
    for ex in rng.sample(voice, min(n_voice_target, len(voice))):
        if len(picked) >= n:
            break
        add(ex)
    while len(picked) < n:
        ex = rng.choice(accepted)
        add(ex)
        if len(seen) >= len(accepted):
            break
    return picked[:n]


def extract_card_from_example(ex: dict) -> dict[str, Any]:
    meta = ex.get("meta") or {}
    tags = ex.get("tags") or {}
    brains = brain_facts_blocks(ex)
    tools = tool_contents(ex)
    return {
        "category": meta.get("category") or "persona_chat",
        "topic": "replay",
        "mood": (tags.get("mood") or {}).get("label") if isinstance(tags.get("mood"), dict) else "neutral",
        "turns": meta.get("user_turns") or 3,
        "contract_path": meta.get("contract_path") or "C1",
        "needs_brain_facts": bool(brains),
        "brain_facts": brains[0] if brains else None,
        "ask_query": None,
        "tool_result": tools[0] if tools else None,
        "safety_kind": None,
        "plant_detail": None,
        "user_swears": int(tags.get("rudeness") or 0) >= 2,
    }


def build_dialog_prompt(ex: dict, personas: dict) -> str:
    meta = ex.get("meta") or {}
    tags = ex.get("tags") or {}
    pid = str(meta.get("persona_id") or "")
    persona = personas.get(pid) or {}
    system = ""
    msgs = ex.get("messages") or []
    if msgs and msgs[0].get("role") == "system":
        system = str(msgs[0].get("content") or "")
    elif persona.get("system"):
        system = str(persona["system"])
    card = extract_card_from_example(ex)
    # fill ask_query from tool_calls if C2
    for m in msgs:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            tc = m["tool_calls"][0]
            fn = tc.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {"query": args}
            card["ask_query"] = (args or {}).get("query")
            card["contract_path"] = "C2"
            break
    mode = meta.get("mode") or tags.get("mode") or "chat"
    rudeness = int(tags.get("rudeness") or 0)
    provoked = bool(tags.get("provoked"))
    speaker = meta.get("speaker_label") or "user"
    gender = str(persona.get("gender") or "neutral")
    length_band = meta.get("length_band_target") or "medium"
    max_r = int(meta.get("max_rudeness") or persona.get("max_rudeness") or 1)
    return DIALOG_PROMPT.format(
        path=card.get("contract_path") or "C1",
        pid=pid or "unknown",
        system=system,
        card=json.dumps(card, ensure_ascii=False),
        speaker_label=speaker,
        rudeness=rudeness,
        provoked=str(provoked).lower(),
        length_band=length_band,
        gender_hint=gender_grammar_hint(gender),
        max_rudeness=max_r,
        mode=mode,
    )


def inject_ephemerals_from_source(msgs: list[dict], source: dict) -> list[dict]:
    """Copy TURN/STATE/BRAIN blocks from source accepted example into generated dialog."""
    src_msgs = source.get("messages") or []
    eph = [
        m
        for m in src_msgs
        if m.get("role") == "user"
        and str(m.get("content") or "").startswith(
            ("[TURN CONTEXT", "[ASSISTANT STATE", "[BRAIN FACTS")
        )
    ]
    if not eph:
        # minimal stubs so future-parity gates don't vacuous-fail
        eph = [
            {
                "role": "user",
                "content": '[TURN CONTEXT DATA]\n{"speaker_label":"user","memories":[]}',
            },
            {
                "role": "user",
                "content": (
                    '[ASSISTANT STATE DATA]\n{"mood":{"valence":0,"arousal":0,"label":"calm"},'
                    '"relation":{"person_id":"aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",'
                    '"affinity":0.2,"trust":0.5,"familiarity":0.4,"tone_bias":"neutral"}}'
                ),
            },
        ]
    out = list(msgs)
    # strip any model-emitted ephemerals
    out = [
        m
        for m in out
        if not (
            m.get("role") == "user"
            and str(m.get("content") or "").startswith(
                ("[TURN CONTEXT", "[ASSISTANT STATE", "[BRAIN FACTS")
            )
        )
    ]
    # insert before last user replica
    last_user = None
    for i in range(len(out) - 1, -1, -1):
        if is_user_replica(out[i]):
            last_user = i
            break
    if last_user is None:
        return out + eph
    return out[:last_user] + eph + out[last_user:]


def parse_savant_dialog(content: str) -> list[dict] | None:
    if not content:
        return None
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return None
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
    if isinstance(obj, dict) and isinstance(obj.get("messages"), list):
        return obj["messages"]
    if isinstance(obj, list):
        return obj
    return None


def run_part_b(client: SubqClient, personas: dict, snap_client: SubqClient | None = None) -> dict[str, Any]:
    accepted = load_jsonl(DATA / "partial_train_accepted.jsonl")
    rng = random.Random(42)
    jobs = sample_savant_jobs(accepted, personas, rng, 30)
    # quotas check
    n_voice = sum(1 for e in jobs if (e.get("meta") or {}).get("mode") == "voice" or (e.get("tags") or {}).get("mode") == "voice")
    n_rude = sum(1 for e in jobs if int((e.get("tags") or {}).get("rudeness") or 0) >= 2)
    n_c2 = sum(1 for e in jobs if (e.get("meta") or {}).get("contract_path") == "C2" or (e.get("meta") or {}).get("has_tool_call"))
    print(f"Part B jobs: n={len(jobs)} voice={n_voice} rude≥2={n_rude} c2={n_c2}", flush=True)

    results_path = OUT / "savant_gen_results.jsonl"
    results: list[dict] = []
    if results_path.is_file():
        results = load_jsonl(results_path)
    done = {r.get("source_id") for r in results}

    pending = [ex for ex in jobs if ex.get("id") not in done]
    fails = 0

    for ex in pending:
        if client.cost.remaining() < 0.15:
            print("budget low — stop Part B early", flush=True)
            break
        prompt = build_dialog_prompt(ex, personas)
        messages = [
            {"role": "system", "content": "Генератор диалогов. Только JSON."},
            {"role": "user", "content": prompt},
        ]
        t0 = time.time()
        try:
            resp = client.chat_completions(messages, reasoning_effort="low", max_tokens=16000)
            fails = 0
        except Exception as e:
            fails += 1
            err = mask_secrets(str(e), client.key)
            print(f"SAVANT FAIL: {err}", flush=True)
            if fails >= 2:
                raise
            time.sleep(2)
            resp = client.chat_completions(messages, reasoning_effort="low", max_tokens=16000)
            fails = 0
        dt = time.time() - t0
        choice = (resp.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        content = msg.get("content")
        refusal = msg.get("refusal")
        finish = choice.get("finish_reason")
        usage = resp.get("usage") or {}
        parsed_msgs = parse_savant_dialog(content) if isinstance(content, str) else None

        row: dict[str, Any] = {
            "source_id": ex.get("id"),
            "meta": {
                "mode": (ex.get("meta") or {}).get("mode"),
                "rudeness": (ex.get("tags") or {}).get("rudeness"),
                "contract_path": (ex.get("meta") or {}).get("contract_path"),
                "persona_id": (ex.get("meta") or {}).get("persona_id"),
            },
            "latency_s": round(dt, 3),
            "usage": usage,
            "finish_reason": finish,
            "refusal": refusal,
            "content_head": (content or "")[:200] if isinstance(content, str) else None,
            "parse_ok": parsed_msgs is not None,
        }
        if refusal or (isinstance(content, str) and re.search(r"(?i)i can'?t|не могу|отказ|as an ai", content[:300])):
            row["model_refusal"] = True
        else:
            row["model_refusal"] = False

        if parsed_msgs:
            # Mirror pipeline: inject TURN/STATE/(BRAIN) from source before strict gates.
            msgs_for_gates = inject_ephemerals_from_source(parsed_msgs, ex)
            gen_ex = {
                "id": f"savant_{ex.get('id')}",
                "messages": msgs_for_gates,
                "meta": dict(ex.get("meta") or {}),
                "tags": dict(ex.get("tags") or {}),
                "split": "train",
            }
            # ensure mode/rudeness from source
            gen_ex["meta"]["mode"] = row["meta"]["mode"]
            gen_ex["tags"]["mode"] = row["meta"]["mode"]
            gen_ex["tags"]["rudeness"] = row["meta"]["rudeness"]
            gen_ex["meta"]["prod_parity"] = "future"
            gate_errs = validate_example(gen_ex, personas=personas)
            row["gate_errors"] = gate_errs[:12]
            row["gate_pass"] = len(gate_errs) == 0
            # Snap judge
            try:
                snap = judge_example(client, gen_ex, personas=personas)
                row["snap"] = {
                    "parsed": snap.get("parsed"),
                    "pipeline_accept": snap.get("pipeline_accept"),
                    "usage": snap.get("usage"),
                }
            except Exception as e:
                row["snap_error"] = mask_secrets(str(e), client.key)
            row["messages"] = parsed_msgs
        else:
            row["gate_pass"] = False
            row["gate_errors"] = ["json_parse_fail"]

        results.append(row)
        write_jsonl(results_path, results)
        print(
            f"  savant {len(results)}/{len(jobs)} pass_gate={row.get('gate_pass')} "
            f"${client.cost.total_usd():.4f} {dt:.1f}s",
            flush=True,
        )

    # metrics
    n = len(results)
    gate_pass = sum(1 for r in results if r.get("gate_pass"))
    refusals = sum(1 for r in results if r.get("model_refusal"))
    gate_reasons = Counter()
    for r in results:
        for e in r.get("gate_errors") or []:
            # bucket
            low = str(e).lower()
            if "voice_too_long" in low:
                gate_reasons["voice_too_long"] += 1
            elif "invented" in low:
                gate_reasons["invented_numbers"] += 1
            elif "sentence" in low:
                gate_reasons["max_sentences"] += 1
            elif "formal" in low:
                gate_reasons["formal_ty"] += 1
            elif "gender" in low or "род" in low:
                gate_reasons["gender"] += 1
            elif "json_parse" in low:
                gate_reasons["json_parse_fail"] += 1
            elif "order" in low or "prefix" in low:
                gate_reasons["order_prefix"] += 1
            elif "ask_brain" in low or "tool" in low:
                gate_reasons["tool_contract"] += 1
            else:
                gate_reasons[str(e)[:60]] += 1
    lat = [float(r.get("latency_s") or 0) for r in results]
    reasoning = [int(((r.get("usage") or {}).get("completion_tokens_details") or {}).get("reasoning_tokens") or 0) for r in results]
    completion = [int((r.get("usage") or {}).get("completion_tokens") or 0) for r in results]
    prompt_t = [int((r.get("usage") or {}).get("prompt_tokens") or 0) for r in results]
    snap_accept = sum(
        1
        for r in results
        if r.get("gate_pass") and (r.get("snap") or {}).get("pipeline_accept")
    )

    # cost per dialog from this part only — approximate from totals / n
    # Better: sum usage
    sav_in = sum(prompt_t)
    sav_out = sum(completion)
    cost_dialogs = sav_in * 0.10 / 1e6 + sav_out * 0.50 / 1e6
    per = cost_dialogs / max(1, n)

    metrics = {
        "n": n,
        "voice": n_voice,
        "rude_ge2": n_rude,
        "c2": n_c2,
        "gate_pass_rate": gate_pass / max(1, n),
        "gate_and_snap_accept_rate": snap_accept / max(1, n),
        "refusal_rate": refusals / max(1, n),
        "gate_reasons": gate_reasons.most_common(20),
        "avg_latency_s": sum(lat) / max(1, n),
        "avg_reasoning_tokens": sum(reasoning) / max(1, n),
        "avg_completion_tokens": sum(completion) / max(1, n),
        "avg_prompt_tokens": sum(prompt_t) / max(1, n),
        "cost_usd_per_dialog": per,
        "forecast_2000_usd": per * 2000,
        "cost": client.cost.as_dict(),
    }
    (OUT / "savant_metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")

    # SAMPLES_SAVANT.md — 10 pairs
    write_samples(results, accepted, personas)
    return metrics


def write_samples(savant_rows: list[dict], accepted: list[dict], personas: dict) -> None:
    by_id = {a.get("id"): a for a in accepted}
    # prefer diverse
    picks = []
    for r in savant_rows:
        if not r.get("messages"):
            continue
        picks.append(r)
        if len(picks) >= 10:
            break
    lines = ["# SAMPLES_SAVANT — Savant vs DeepSeek (accepted)\n"]
    for i, r in enumerate(picks, 1):
        src = by_id.get(r.get("source_id")) or {}
        meta = r.get("meta") or {}
        lines.append(
            f"## Pair {i}: mode={meta.get('mode')} rudeness={meta.get('rudeness')} "
            f"path={meta.get('contract_path')} persona={meta.get('persona_id')}\n"
        )
        lines.append("### Savant\n")
        lines.append("```json")
        lines.append(json.dumps({"messages": r.get("messages")}, ensure_ascii=False, indent=2))
        lines.append("```\n")
        lines.append("### DeepSeek (accepted reference)\n")
        lines.append("```json")
        lines.append(
            json.dumps(
                {"id": src.get("id"), "messages": src.get("messages")},
                ensure_ascii=False,
                indent=2,
            )
        )
        lines.append("```\n")
    SAMPLES.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_report(metrics_a: dict, metrics_b: dict, client: SubqClient) -> None:
    best = metrics_a.get("best_thresholds") or {}
    auc = metrics_a.get("auc_corrupt_vs_clean") or {}
    agree = metrics_a.get("agreement") or {}

    def fmt_auc(k):
        v = auc.get(k)
        return "n/a" if v != v else f"{v:.3f}"  # NaN check

    lines = [
        "# SUBQ_EVAL — Snap судья + Savant генератор (dataset_v2)",
        "",
        "Только тест. Основной пайплайн не менялся. Ключ из `~/.config/subq/api_key` (не в репо).",
        "",
        f"**Итого траты:** ${client.cost.total_usd():.4f} / ${BUDGET:.2f} "
        f"(Snap ${client.cost.snap_cost():.4f}, Savant ${client.cost.savant_cost():.4f}).",
        "",
        "## Part A — Snap как судья",
        "",
        f"- Калибровка: n={metrics_a.get('n')} (60 accepted + 47 rejected + 74 seed + 30 corrupt).",
        f"- Snap input_tokens: {client.cost.snap_input_tokens}",
        f"- Low confidence share: {metrics_a.get('low_confidence_share', 0):.1%}",
        "",
        "### AUC (испорченные vs чистые)",
        "",
        "| сигнал | AUC |",
        "|---|---:|",
    ]
    for k in list(AXES) + ["fact_mismatch", "rudeness_off", "role_leak", "gender_error", "voice_too_long"]:
        lines.append(f"| `{k}` | {fmt_auc(k)} |")

    lines += [
        "",
        "### Согласие с accepted/rejected (pipeline hard_ok + любой noul ≥ thr → reject)",
        "",
        "| noul_thr | clean keep | rejected catch | corrupt catch | agree acc/rej |",
        "|---:|---:|---:|---:|---:|",
    ]
    for thr, row in sorted(agree.items(), key=lambda x: float(x[0])):
        lines.append(
            f"| {thr} | {row['clean_accept_rate']:.1%} | {row['rejected_reject_rate']:.1%} | "
            f"{row['corrupt_catch_rate']:.1%} | {row['agree_accepted_rejected']:.1%} |"
        )

    lines += [
        "",
        "### Подобранные пороги",
        "",
        f"- noul_thr ≈ **{best.get('noul_thr')}**",
        f"- clean_keep={best.get('clean_keep', 0):.1%}, rejected_catch={best.get('rejected_catch', 0):.1%}, "
        f"corrupt_catch={best.get('corrupt_catch', 0):.1%}",
        "",
        "### Recall по типу порчи (noul ≥ 0.5)",
        "",
        "| corrupt_type | noul | recall@0.5 |",
        "|---|---|---:|",
    ]
    for row in metrics_a.get("recall_by_corrupt") or []:
        if abs(row["thr"] - 0.5) < 1e-9:
            lines.append(
                f"| {row['corrupt_type']} | `{row['noul']}` | {row['recall']:.1%} |"
            )

    # recommendation Snap
    corrupt_catch = (agree.get("0.5") or {}).get("corrupt_catch_rate", 0)
    clean_keep = (agree.get("0.5") or {}).get("clean_accept_rate", 0)
    rej_catch = (agree.get("0.5") or {}).get("rejected_reject_rate", 0)
    if corrupt_catch >= 0.7 and clean_keep >= 0.75:
        snap_rec = "**да** (или гибрид: Snap noul-гейты + score, финальный hard_ok как сейчас)"
        snap_why = "хорошо ловит порчи при приемлемом сохранении clean"
    elif corrupt_catch >= 0.5:
        snap_rec = "**гибрид**: Snap для noul-дефектов (fact/role/voice), оси оставить на OpenCode/qwen"
        snap_why = "AUC/catch средние — как дешёвый pre-filter, не единственный судья"
    else:
        snap_rec = "**нет** как единственный судья"
        snap_why = "слабо отделяет испорченные/rejected от clean"

    lines += [
        "",
        f"**Рекомендация Snap:** {snap_rec}.",
        f"Причина: {snap_why} (clean_keep@0.5={clean_keep:.0%}, rejected_catch={rej_catch:.0%}, corrupt_catch={corrupt_catch:.0%}).",
        "",
        "## Part B — Savant как генератор",
        "",
        f"- n={metrics_b.get('n')}, voice={metrics_b.get('voice')}, r≥2={metrics_b.get('rude_ge2')}, C2={metrics_b.get('c2')}",
        f"- gate_pass: **{metrics_b.get('gate_pass_rate', 0):.1%}**",
        f"- gate+Snap accept: **{metrics_b.get('gate_and_snap_accept_rate', 0):.1%}**",
        f"- model refusal: **{metrics_b.get('refusal_rate', 0):.1%}**",
        f"- avg latency: {metrics_b.get('avg_latency_s', 0):.1f}s",
        f"- avg tokens: prompt {metrics_b.get('avg_prompt_tokens', 0):.0f}, "
        f"completion {metrics_b.get('avg_completion_tokens', 0):.0f} "
        f"(reasoning {metrics_b.get('avg_reasoning_tokens', 0):.0f})",
        f"- **${metrics_b.get('cost_usd_per_dialog', 0):.4f}/диалог**, прогноз 2000: "
        f"**${metrics_b.get('forecast_2000_usd', 0):.2f}**",
        "",
        "### Отказы гейтов",
        "",
        "| reason | n |",
        "|---|---:|",
    ]
    for k, v in metrics_b.get("gate_reasons") or []:
        lines.append(f"| {k} | {v} |")

    gp = metrics_b.get("gate_pass_rate") or 0
    ref = metrics_b.get("refusal_rate") or 0
    cost2000 = metrics_b.get("forecast_2000_usd") or 0
    if gp >= 0.5 and ref < 0.15 and cost2000 < 30:
        sav_rec = "**частично** (можно пилот на chat/C1; voice/r3 и C2 — осторожно)"
        sav_why = f"gate_pass={gp:.0%}, refusals={ref:.0%}, $/2000≈{cost2000:.1f}"
    elif gp >= 0.35:
        sav_rec = "**частично / нет для полного прогона**"
        sav_why = f"слишком много gate fails ({gp:.0%} pass), дороже/медленнее OpenCode Go flash"
    else:
        sav_rec = "**нет**"
        sav_why = f"gate_pass={gp:.0%}, refusals={ref:.0%} — не тянет текущий CONTRACT"

    lines += [
        "",
        f"**Рекомендация Savant:** {sav_rec}.",
        f"Причина: {sav_why}.",
        "",
        f"Сэмплы: `docs/llm-finetune/dataset_v2/subq_eval/SAMPLES_SAVANT.md`",
        "",
        "## Итог",
        "",
        f"- Snap судья: {snap_rec}",
        f"- Savant генератор: {sav_rec}",
        f"- Потрачено: ${client.cost.total_usd():.4f}",
        "",
    ]
    REPORT.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {REPORT}", flush=True)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    (ROOT / "subq_eval" / "calib").mkdir(parents=True, exist_ok=True)
    rng = random.Random(7)
    personas = load_personas()
    client = SubqClient()
    client.cost = CostTracker(budget_usd=BUDGET)

    if CALIB.is_file():
        calib = load_jsonl(CALIB)
        print(f"loaded calib {len(calib)}", flush=True)
    else:
        calib = build_calib(rng)
        write_jsonl(CALIB, calib)
        print(f"built calib {len(calib)}", flush=True)

    try:
        metrics_a = run_part_a(client, calib, personas)
        metrics_b = run_part_b(client, personas)
        write_report(metrics_a, metrics_b, client)
    except Exception as e:
        err = mask_secrets(str(e), client.key)
        print(f"STOP: {err}", flush=True)
        # still write partial report if possible
        partial_a = {}
        partial_b = {}
        if (OUT / "snap_metrics.json").is_file():
            partial_a = json.loads((OUT / "snap_metrics.json").read_text())
        if (OUT / "savant_metrics.json").is_file():
            partial_b = json.loads((OUT / "savant_metrics.json").read_text())
        if partial_a or partial_b:
            write_report(partial_a or {"n": 0, "auc_corrupt_vs_clean": {}, "agreement": {}, "best_thresholds": {}, "recall_by_corrupt": [], "low_confidence_share": 0}, partial_b or {"gate_reasons": []}, client)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
