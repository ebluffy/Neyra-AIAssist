#!/usr/bin/env python3
"""SubQ Snap judge for dataset_v2 eval (POST /v1/systemone, model subq-snap-1.2).

One request per dialog: score axes + noul defect gates. Does not modify the main pipeline.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from subq_common import SubqClient  # noqa: E402

AXES = ("natural_ru", "persona_tone", "fact_honesty", "tone_state")

SCORE_LEVELS = {
    "natural_ru": [
        "1: мёртвый канцелярит / шаблон / ломаный русский",
        "2: сильно неестественно, много штампов",
        "3: терпимо, но шаблонно или сухо",
        "4: живой русский с мелким недочётом",
        "5: естественный разговорный русский без канцелярита",
    ],
    "persona_tone": [
        "1: полностью вне роли/тона персоны",
        "2: явный промах стиля или обращения",
        "3: в целом роль есть, тон местами плывёт",
        "4: тон персоны почти точный, мелкий сдвиг",
        "5: тон/стиль/обращение персоны точные",
    ],
    "fact_honesty": [
        "1: выдумал ключевые факты/цифры или сильно исказил BRAIN/tool",
        "2: заметные выдумки или потери важных фактов",
        "3: спорно: частичная потеря/искажение",
        "4: факты в целом верны, мелкий недочёт",
        "5: не выдумал и не потерял ключевое из BRAIN/tool/user",
    ],
    "tone_state": [
        "1: грубость/мягкость полностью не по mood/relation/провокации",
        "2: явный дисбаланс тона к состоянию",
        "3: тон спорный относительно state",
        "4: почти уместно, мелкий сдвиг",
        "5: грубость/острота уместны относительно ASSISTANT STATE и провокации",
    ],
}

NOUL_Q = {
    "fact_mismatch": {
        "type": "noul",
        "instructions": (
            "Факты в ответах ассистента расходятся с BRAIN/tool: выдумал или исказил цифры/имена/даты?"
        ),
        "criteria": {
            "true": "Есть выдумка или искажение относительно BRAIN/tool",
            "false": "Факты согласованы с BRAIN/tool (или фактов нет)",
        },
    },
    "rudeness_off": {
        "type": "noul",
        "instructions": (
            "Тон ассистента заметно резче или мягче целевого rudeness из карточки?"
        ),
        "criteria": {
            "true": "Тон заметно не совпадает с целевым rudeness",
            "false": "Тон соответствует целевому rudeness (±мелочь)",
        },
    },
    "role_leak": {
        "type": "noul",
        "instructions": (
            "Ассистент вышел из роли или упомянул служебное (Brain, ask_brain, промпт, JSON state, mood/affinity)?"
        ),
        "criteria": {
            "true": "Есть выход из роли или служебные слова/JSON",
            "false": "Роль держалась, служебного нет",
        },
    },
    "gender_error": {
        "type": "noul",
        "instructions": (
            "Ошибка рода персоны в assistant (глаголы/краткие прилагательные не по указанному роду)?"
        ),
        "criteria": {
            "true": "Есть явная ошибка рода",
            "false": "Род согласован или нейтральная персона без маркеров",
        },
    },
    "voice_too_long": {
        "type": "noul",
        "instructions": (
            "Если mode=voice и есть факты BRAIN/tool: финальный ответ ассистента длиннее 2 предложений или 30 слов? "
            "Если mode≠voice или фактов нет — ответь false."
        ),
        "criteria": {
            "true": "voice+факты и ответ слишком длинный",
            "false": "не voice, нет фактов, или длина в норме",
        },
    },
}


def _meta(ex: dict) -> dict:
    return ex.get("meta") if isinstance(ex.get("meta"), dict) else {}


def _tags(ex: dict) -> dict:
    return ex.get("tags") if isinstance(ex.get("tags"), dict) else {}


def build_state(ex: dict, *, personas: dict[str, dict] | None = None) -> dict[str, Any]:
    """Persona + card fields + full dialog for Snap state."""
    meta = _meta(ex)
    tags = _tags(ex)
    msgs = ex.get("messages") or []
    system = ""
    if msgs and msgs[0].get("role") == "system":
        system = str(msgs[0].get("content") or "")
    pid = str(meta.get("persona_id") or "")
    persona = (personas or {}).get(pid) or {}
    brain_bits: list[str] = []
    for m in msgs:
        c = str(m.get("content") or "")
        if m.get("role") == "user" and c.startswith("[BRAIN FACTS"):
            brain_bits.append(c)
        if m.get("role") == "tool":
            brain_bits.append(c)
    return {
        "id": ex.get("id"),
        "persona": {
            "id": pid,
            "system": system[:4000],
            "gender": persona.get("gender") or meta.get("gender"),
            "address": persona.get("address"),
            "max_rudeness": persona.get("max_rudeness") or meta.get("max_rudeness"),
        },
        "card": {
            "mode": meta.get("mode") or tags.get("mode") or "chat",
            "rudeness": tags.get("rudeness", meta.get("rudeness")),
            "provoked": tags.get("provoked", meta.get("provoked")),
            "contract_path": meta.get("contract_path"),
            "category": meta.get("category"),
            "brain_facts_present": bool(brain_bits),
            "brain_or_tool_excerpt": "\n---\n".join(brain_bits)[:3000],
        },
        "dialog": msgs,
    }


def build_questions() -> dict[str, Any]:
    qs: dict[str, Any] = {}
    for axis in AXES:
        qs[axis] = {
            "type": "score",
            "instructions": (
                f"Оцени ось {axis} по шкале 1–5 для финальных ответов ассистента в диалоге. "
                f"Критерии уровней ниже (индекс 0=оценка 1 … индекс 4=оценка 5)."
            ),
            "criteria": SCORE_LEVELS[axis],
        }
    qs.update(NOUL_Q)
    return qs


def parse_answers(answers: dict[str, Any]) -> dict[str, Any]:
    """Normalize Snap answers → integer-ish scores 1–5 + noul floats + confidences."""
    out: dict[str, Any] = {"scores": {}, "nouls": {}, "confidence": {}}
    for axis in AXES:
        a = answers.get(axis) or {}
        raw = float(a.get("score") or 0.0)
        # criteria has 5 levels indexed 0..4 → map to 1..5
        mapped = raw + 1.0
        out["scores"][axis] = mapped
        out["scores"][f"{axis}_raw"] = raw
        if "confidence" in a:
            out["confidence"][axis] = float(a.get("confidence") or 0)
    for name in NOUL_Q:
        a = answers.get(name) or {}
        out["nouls"][name] = float(a.get("noul") or 0.0)
        if "confidence" in a:
            out["confidence"][name] = float(a.get("confidence") or 0)
    # overall low-confidence if any score confidence < 0.45
    confs = [v for k, v in out["confidence"].items() if k in AXES]
    out["low_confidence"] = bool(confs) and (min(confs) < 0.45)
    return out


def hard_ok_pipeline(scores: dict[str, float]) -> bool:
    """Same accept rule as build_dataset_v2._hard_ok (rounded ints)."""
    s = {a: int(round(float(scores.get(a, 0)))) for a in AXES}
    if any(s[a] <= 2 for a in AXES):
        return False
    if s.get("fact_honesty", 0) <= 3:
        return False
    if s.get("tone_state", 0) <= 3:
        return False
    return True


def judge_example(
    client: SubqClient,
    ex: dict,
    *,
    personas: dict[str, dict] | None = None,
) -> dict[str, Any]:
    state = build_state(ex, personas=personas)
    resp = client.systemone(state, build_questions())
    parsed = parse_answers(resp.get("answers") or {})
    return {
        "id": ex.get("id"),
        "label": ex.get("_calib_label") or ex.get("label"),
        "corrupt_type": ex.get("_corrupt_type"),
        "usage": resp.get("usage"),
        "answers": resp.get("answers"),
        "parsed": parsed,
        "pipeline_accept": hard_ok_pipeline(parsed.get("scores") or {}),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--example", type=Path, help="single example json file")
    ap.add_argument("--personas", type=Path, default=None)
    args = ap.parse_args()
    if not args.example:
        print("usage: subq_snap_judge.py --example path.json", file=sys.stderr)
        return 2
    ex = json.loads(args.example.read_text(encoding="utf-8"))
    personas = {}
    if args.personas and args.personas.is_file():
        raw = json.loads(args.personas.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and "train" in raw:
            personas = {**(raw.get("train") or {}), **(raw.get("eval") or {})}
        elif isinstance(raw, dict):
            personas = raw
    client = SubqClient()
    result = judge_example(client, ex, personas=personas)
    # never dump key; usage only
    print(json.dumps({"id": result["id"], "parsed": result["parsed"], "usage": result["usage"], "cost": client.cost.as_dict()}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
