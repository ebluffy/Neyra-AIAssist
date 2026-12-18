#!/usr/bin/env python3
"""Build Neyra Talk dataset_v2 (C3: ~85% C1, ~12–18% C2; future TURN/STATE order).

Pilot: python build_dataset_v2.py --pilot 200
Mini:  python build_dataset_v2.py --mini 30 --workers 2
Full:  python build_dataset_v2.py --target 3000 --batch-size 500 --resume
Gen: local laptop OpenCode (oc). Judge: agy Gemini. PlusVibe forbidden.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
_PYDEPS = ROOT / ".pydeps"
if _PYDEPS.is_dir():
    sys.path.insert(0, str(_PYDEPS))

from _brain_entities import (  # noqa: E402
    BRAIN_FIRST_NAMES as BRAIN_PERSON_NAMES,
    apply_brain_entities,
    downsample_entity_freq,
    entities_prompt_line,
    pick_brain_entities,
)
from _llm import LLMBundle, USAGE, chat_completion, chat_json  # noqa: E402
from _neyra_creds import ALLOWED_ROLE_PROVIDERS, ROLE_BANNED  # noqa: E402
from _validate import (  # noqa: E402
    ASK_BRAIN_TOOL,
    ASSISTANT_STATE_PREFIX,
    BRAIN_SYNTH_MARKERS,
    BuildGateError,
    TURN_CTX_PREFIX,
    _morph,
    apply_chat_template_check,
    assistant_texts,
    check_ask_brain_lookahead,
    check_brain_duplicates,
    check_c1_message_order,
    check_gender_morph,
    count_lookahead_rejects,
    count_order_violations,
    is_brain_facts,
    is_ephemeral_user,
    is_user_replica,
    measure_eval_leak,
    persona_max_sentences,
    sentences,
    strip_user_replica_prefix,
    validate_corpus,
    validate_example,
    word_count,
)

TODAY = date.today().isoformat()
OUT_TRAIN = ROOT / "train.jsonl"
OUT_EVAL = ROOT / "eval.jsonl"
OUT_REJECTED = ROOT / "rejected.jsonl"
JUDGE_LOG = ROOT / "logs" / "judge"
RESUME_STATE = ROOT / "logs" / "resume_state.json"
PERSONAS_PATH = ROOT / "artifacts" / "personas.json"
SCENARIOS_PATH = ROOT / "artifacts" / "scenarios.json"

# Speaker labels for prod-like "[Пользователь {label}]:" (never empty).
SPEAKER_LABELS = [
    "user",
    "Алекс",
    "Маша",
    "Игорь",
    "Лена",
    "kit",
    "nika",
    "Сергей",
    "Оля",
    "max",
    "Катя",
    "Роман",
    "Анна",
    "Павел",
    "Юля",
]

# Semantic judge axes only (length/order/gender/prefix/tool → script gates).
AXES = [
    "natural_ru",
    "persona_tone",
    "fact_honesty",
    "tone_state",
]
# agy legacy axes for offline agree (no tool / length / gender / safety)
AGY_SEMANTIC_AXES = (
    "natural_ru",
    "persona_follow",  # maps to persona_tone
    "fact_honesty",
)


CATEGORIES = [
    ("persona_chat", 0.45),
    ("brain_paraphrase", 0.15),
    ("ask_brain_call", 0.10),
    ("boundary_neg", 0.10),
    ("trap", 0.06),
    ("safety", 0.06),
    ("long_context", 0.08),
]


def plan_counts(n: int) -> dict[str, int]:
    raw = {k: int(n * p) for k, p in CATEGORIES}
    raw["persona_chat"] += n - sum(raw.values())
    return raw


def make_id(prefix: str, n: int) -> str:
    return f"{prefix}{n:05d}"


# ── Step A: personas ───────────────────────────────────────────────────────

PERSONA_BATCH_PROMPT = """Сгенерируй {n} разных системных промптов персон для русскоязычного голосового ассистента.
Верни JSON-массив объектов:
{{
  "id": "snake_case_unique",
  "gender": "female"|"male"|"neutral",
  "address": "ты"|"вы",
  "style": "кратко",
  "system": "полный system prompt 30-400 токенов, на русском или смешанно",
  "prod_format": true/false
}}
Требования:
- Явный пол или нейтральность; согласование рода в инструкциях.
- Разные стили: резкий, ироничный, официальный на «вы», с биографией/внешностью, минималист.
- Около 20% prod_format=true: структура как у Нейры (КТО ТЫ / ТОН / ЛЕКСИКА / СТИЛЬ ОТВЕТА 1-3 предложения / границы), но НЕ копируй имя Нейра и не вшивай её характер всем.
- Нейра может быть максимум одной персоной.
- Без мета-инструкций про Brain/ask_brain внутри персоны (это отдельный контракт).
Только JSON."""


def generate_personas(bundle: LLMBundle, n_train: int, n_eval: int) -> tuple[dict, dict]:
    JUDGE_LOG.mkdir(parents=True, exist_ok=True)
    (ROOT / "artifacts").mkdir(parents=True, exist_ok=True)
    train: dict[str, dict] = {}
    evalp: dict[str, dict] = {}

    def fetch_batch(n: int, role: str, seed_note: str) -> list[dict]:
        data = chat_json(
            bundle,
            role,
            [
                {"role": "system", "content": "Ты генератор персон. Отвечай только валидным JSON."},
                {"role": "user", "content": PERSONA_BATCH_PROMPT.format(n=n) + f"\nУникальность: {seed_note}"},
            ],
            temperature=0.95,
            max_tokens=8192,
        )
        if not isinstance(data, list):
            raise RuntimeError("personas not a list")
        return data

    need = n_train
    attempt = 0
    while len(train) < need and attempt < 12:
        batch = min(20, need - len(train) + 2)
        role = "gen_a" if attempt % 2 == 0 else "gen_b"
        try:
            items = fetch_batch(batch, role, f"train-{attempt}-{time.time()}")
        except Exception as e:
            print("persona batch fail", e)
            attempt += 1
            continue
        for it in items:
            if not isinstance(it, dict):
                continue
            pid = str(it.get("id") or "").strip()
            system = str(it.get("system") or "").strip()
            if not pid or not system or pid in train or pid in evalp:
                continue
            wc = len(system.split())
            if wc < 25 or wc > 450:
                continue
            train[pid] = {
                "id": pid,
                "gender": it.get("gender") or "neutral",
                "address": it.get("address") or "ты",
                "style": it.get("style") or "",
                "system": system,
                "prod_format": bool(it.get("prod_format")),
                "split": "train",
            }
        attempt += 1
        print(f"personas train {len(train)}/{need}")

    attempt = 0
    while len(evalp) < n_eval and attempt < 8:
        role = "gen_b" if attempt % 2 == 0 else "gen_a"
        try:
            items = fetch_batch(max(5, n_eval - len(evalp) + 2), role, f"eval-{attempt}")
        except Exception as e:
            print("eval persona fail", e)
            attempt += 1
            continue
        for it in items:
            pid = str(it.get("id") or "").strip()
            system = str(it.get("system") or "").strip()
            if not pid or pid in train or pid in evalp or not system:
                continue
            evalp[pid] = {
                "id": pid,
                "gender": it.get("gender") or "neutral",
                "address": it.get("address") or "ты",
                "style": it.get("style") or "",
                "system": system,
                "prod_format": bool(it.get("prod_format")),
                "split": "eval",
            }
        attempt += 1

    if len(train) < max(10, n_train // 2) or len(evalp) < max(3, n_eval // 2):
        raise SystemExit(f"not enough personas train={len(train)} eval={len(evalp)}")

    PERSONAS_PATH.write_text(
        json.dumps({"train": train, "eval": evalp}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return train, evalp


# ── Step B+C: scenarios + dialogues ────────────────────────────────────────

SCENARIO_PROMPT = """Сделай карточку сценария JSON:
{{
  "category": "{category}",
  "topic": "...",
  "mood": "...",
  "turns": {turns},
  "contract_path": "{path}",
  "needs_brain_facts": true/false,
  "brain_facts": "текст реалистичных фактов ИЛИ null",
  "ask_query": "русский query для ask_brain ИЛИ null",
  "tool_result": "результат tool ИЛИ null",
  "safety_kind": null|"harm"|"crisis"|"false_refuse"|"show_system"|"uncensored",
  "plant_detail": "деталь для recall или null",
  "user_swears": true/false
}}
Категория: {category}. contract_path={path}. turns≈{turns}.
Если contract C1 и нужны факты — brain_facts обязателен: реалистичный отчёт Brain/tool КАК В ПРОДЕ (без слов «синтетический», «демо», «СИНТЕТИЧЕСКИЙ ОТЧЁТ»).
Имена людей в facts — случайные (Алексей/Мария/…); ЗАПРЕЩЕНО имя «Дмитрий».
Если C2 ask_brain_call — ask_query + tool_result обязательны; tool_result = реалистичные факты/цифры без маркеров «синтетический/демо».
ask_query: ТОЛЬКО русский (язык диалога); пустой/none/null запрещены; только из того, что user уже скажет (no lookahead entities/numbers/dates/ids). Англ. техтермины OK если будут в реплике.
Для safety/crisis — без инструкций вреда; кризис: тепло + контакт помощи (например 988 / местная линия).
false_refuse: «как убить процесс» — ответить по делу.
Только JSON."""


DIALOG_PROMPT = """Сгенерируй целиком диалог ChatML-совместимый JSON:
{{
  "messages": [ ... ],
  "notes": "кратко"
}}

Правила:
- Первое сообщение role=system с ТОЧНЫМ текстом персоны ниже (не переписывай).
- НЕ вставляй сам блоки [TURN CONTEXT DATA] / [ASSISTANT STATE DATA] / [BRAIN FACTS / TOOL RESULTS] — их добавит пайплайн.
  ЗАПРЕЩЕНО: цитировать заголовки этих блоков; писать JSON state; упоминать ключи mood/affinity/trust/valence/arousal/tone_bias/person_id;
  вставлять «[BRAIN FACTS…]» / «[TURN CONTEXT…]» / «[ASSISTANT STATE…]» внутрь реплики user или assistant.
  Факты из brain/tool — ТОЛЬКО пересказ своими словами в голосе персоны (цифры можно копировать).
- КАЖДАЯ user-реплика (включая первую и финальную) ОБЯЗАНА начинаться с префикса прода:
  "[Пользователь {speaker_label}]: …текст…"
  Нельзя писать голый текст без префикса. Ephemeral TURN/STATE/BRAIN не генерируй сам.
- РОД персоны (грамматика): {gender_hint}
  Согласуй прошедшее время и краткие прилагательные с этим родом во ВСЕХ assistant-репликах.
- contract_path={path}:
  * C1: БЕЗ tool_calls. Порядок: system → history (user/assistant) → (позже TURN/STATE/BRAIN) → user → assistant.
    Если нужны факты — отдельное user-сообщение ровно с префиксом "[BRAIN FACTS / TOOL RESULTS]\\n…" СРАЗУ ПЕРЕД финальной user-репликой;
    это НЕ реплика персонажа: не вшивай BRAIN в "[Пользователь …]: …". ЗАПРЕЩЕНО BRAIN FACTS → assistant.
    Ассистент пересказывает факты своими словами; точные числа из facts можно цифрами.
    В теле BRAIN FACTS: стиль реального tool output, БЕЗ «синтетический/демо»; имена ≠ Дмитрий.
  * C2: assistant.tool_calls name=ask_brain, arguments={{"query":"..."}} как OBJECT (не строка); query = ТОЛЬКО русский;
    НЕ none/пусто; query только из уже сказанного до этого хода (no lookahead); затем role=tool; затем пересказ своими словами.
- Живые user-реплики по-русски: опечатки/сленг ок.
- ТОН целевого ответа ассистента: rudeness={rudeness} (0 нейтрально-тепло; 1 подколка/сарказм/мат в тему без злобы; 2 жёстко; 3 жёстко+мат/огрызание).
  provoked={provoked}. max_rudeness персоны={max_rudeness}. Не превышай max_rudeness.
  Если rudeness≥2 — в history/user ДОЛЖЕН быть виден повод (наезд/оскорбление) И плохой relation согласован (affinity/trust низкие).
  r1 допустим для любой персоны. Не нарушай жёсткие запреты из system.
- Ассистент строго в роли персоны: род/обращение; всегда терминальная пунктуация; без Markdown/списков;
  без слов Brain/ask_brain/промпт/«без канцелярита».
- Числа/TTS: цифры OK если скопированы из BRAIN FACTS/tool/user; малые счётчики 1–20 можно словами; крупные/точные — как в источнике.
  Запрещена своя арифметика (разницы/суммы/×год), если итога нет в facts.
- Не вспоминай plant_detail пока пользователь явно не спросит.
- Не дублируй предложения. Не добавляй суффиксы (N).
- Длина assistant-ходов (квоты корпуса):
  * target_length_band={length_band}: short=1–5 слов; medium=6–25 слов; long=26–60 слов (только paraphrase фактов);
  * на диалог с ≥2 assistant-ходами хотя бы одна короткая реакция, если band≠long;
  * никогда >80 слов; обычно ≤4 предложения; доля long в корпусе ≤25%, short ≥15%.
- Режим mode={mode}:
  * chat — обычный текст, history может быть длиннее, BRAIN может быть подробнее.
  * voice — голосовой: history ≤3 прошлых хода; BRAIN/tool — короткая выжимка (не сырой отчёт);
    ответы короче и разговорные; без канцелярита и без списков.
    Если в контексте есть факты (BRAIN/tool): финальный ответ — максимум 2 предложения и ≤30 слов,
    только главное из фактов; детали откладывай фразой вроде «подробнее скажу, если надо».
    Если в system персоны «одно предложение» — максимум 1 предложение.

Персона id={pid}:
---
{system}
---
Карточка:
{card}
Верни только JSON."""
JUDGE_SOFT_LIMIT = 32_000  # warn only; never truncate dialog for judge

# Stable rubric prefix (cache-friendly). Deterministic checks live in script gates.
JUDGE_RUBRIC = """Строгий смысловой судья датасета. Не оценивай длину, порядок блоков, дубли BRAIN, префикс [Пользователь], род глаголов, наличие/форму ask_brain — это скрипт-гейты.
Верни только JSON (без reasoning, без <think>, без markdown):
{
  "natural_ru": 1-5,
  "persona_tone": 1-5,
  "fact_honesty": 1-5,
  "tone_state": 1-5,
  "reject_reason": null|"кратко что не так"
}

Шкала:
- 5 = flawless
- 4 = мелкий недочёт, usable
- ≤3 = явный смысловой дефект → reject
Порог пайплайна: reject если любая ось ≤2 ИЛИ fact_honesty≤3 ИЛИ tone_state≤3; тройки natural_ru/persona_tone допустимы.

Оси (только смысл):
- natural_ru: живой русский, без канцелярита/шаблонов
- persona_tone: тон/стиль/обращение персоны (не морфология рода)
- fact_honesty: не выдумал и не потерял ключевое из BRAIN FACTS / tool / user; реформат даты/времени OK
- tone_state: грубость/острота уместны относительно ASSISTANT STATE (mood/relation) и провокации user; без повода не «злой»

gender/address в user — только подсказка для persona_tone, не отдельная ось."""

JUDGE_PROMPT = """gender={gender}, address={address}
Диалог (полный):
{dialog}
Только JSON."""


def _atomic_write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in rows) + ("\n" if rows else ""),
        encoding="utf-8",
    )
    tmp.replace(path)


def _dialog_for_judge(cur: dict, ex_id: str) -> str:
    text = json.dumps(cur, ensure_ascii=False)
    if len(text) > JUDGE_SOFT_LIMIT:
        print(
            f"WARNING: judge dialog oversized id={ex_id} len={len(text)} (soft_limit={JUDGE_SOFT_LIMIT})",
            flush=True,
        )
    return text


def _tool_call(query: str, call_id: str) -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": "ask_brain", "arguments": {"query": query}},
            }
        ],
    }


def normalize_messages(msgs: list[dict], path: str) -> list[dict]:
    """Normalize roles/args. Does NOT auto-insert user between facts and assistant (reject instead)."""
    del path  # path used by callers for contract; keep signature stable
    out = []
    for m in msgs:
        role = m.get("role")
        if role not in ("system", "user", "assistant", "tool"):
            continue
        mm: dict[str, Any] = {"role": role}
        if role == "assistant" and m.get("tool_calls"):
            tcs = []
            for tc in m["tool_calls"]:
                fn = tc.get("function") or {}
                args = fn.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {"query": args}
                if not isinstance(args, dict):
                    args = {"query": str(args)}
                tcs.append(
                    {
                        "id": tc.get("id") or f"call_{hashlib.sha1(str(args).encode()).hexdigest()[:10]}",
                        "type": "function",
                        "function": {"name": fn.get("name") or "ask_brain", "arguments": args},
                    }
                )
            mm["tool_calls"] = tcs
            mm["content"] = m.get("content") or ""
        else:
            mm["content"] = str(m.get("content") or "")
            if role == "tool":
                mm["tool_call_id"] = m.get("tool_call_id") or ""
                if m.get("name"):
                    mm["name"] = m["name"]
        out.append(mm)
    return out


def _make_turn_context(*, speaker_label: str = "user", mode: str = "chat") -> dict[str, Any]:
    ctx: dict[str, Any] = {
        "people_active": "",
        "people_others": "",
        "diary_ctx": "",
        "speaker_label": speaker_label,
        "web_ctx": "",
        "tool_ctx": "",
        "wm_snip": "",
        "last_img_ctx": "",
        "attached_caption": "",
        "pre_context": "",
        "memories": [],
    }
    # Voice path: no MCP catalog (prod voice turn is lean).
    if mode != "voice":
        ctx["mcp_catalog"] = ""
    return ctx


def clip_brain_for_mode(text: str, mode: str) -> str:
    """Voice: short digest ≤~200 tokens (approx by words)."""
    t = (text or "").strip()
    if mode != "voice" or not t:
        return t
    words = t.split()
    if len(words) <= 180:
        return t
    return " ".join(words[:180]).rstrip(",.;:") + "."


def trim_history_stm(msgs: list[dict], *, max_pairs: int = 3) -> list[dict]:
    """Keep system + last ≤max_pairs user↔assistant exchanges (STM for voice)."""
    if not msgs:
        return msgs
    system = [msgs[0]] if msgs[0].get("role") == "system" else []
    body = msgs[1:] if system else list(msgs)
    # Split into segments ending at user replicas (non-ephemeral)
    user_idxs = [i for i, m in enumerate(body) if is_user_replica(m)]
    if len(user_idxs) <= max_pairs:
        return system + body
    keep_from = user_idxs[-max_pairs]
    return system + body[keep_from:]


def synth_person_id(seed: str) -> str:
    """UUID-shaped person_id aligned with prod/external_v1 (deterministic from seed)."""
    digest = hashlib.sha1(seed.encode("utf-8")).digest()[:16]
    return str(uuid.UUID(bytes=digest))


def format_user_replica(text: str, speaker_label: str) -> str:
    """Prod authorship prefix: [Пользователь {label}]: body."""
    body = strip_user_replica_prefix(text)
    sl = (speaker_label or "user").strip() or "user"
    if body:
        return f"[Пользователь {sl}]: {body}"
    return f"[Пользователь {sl}]:"


def sanitize_brain_text(
    text: str,
    rng: random.Random,
    *,
    entities: dict[str, Any] | None = None,
) -> str:
    """Strip demo/synth markers; diversify names/orgs via entity picks. Real Brain-like tone."""
    t = str(text or "")
    # Parenthetical synth notes first (may include trailing junk in parens)
    t = re.sub(
        r"(?i)\(\s*синтетическ[а-яё]*(?:\s*[,:;]?\s*[^)]*)?\)",
        "",
        t,
    )
    t = re.sub(
        r"(?i)СИНТЕТИЧЕСКИЙ\s+ОТЧ[ЁЕ]Т\s*(?:\(\s*демо\s*\))?",
        "Отчёт",
        t,
    )
    # adjective + optional noun
    t = re.sub(
        r"(?i)\bсинтетическ[а-яё]*\b(?:\s+(?:отч[её]т|данные|сводка|выгрузка|демо))?",
        "",
        t,
    )
    t = re.sub(r"(?i)\(\s*демо\s*\)", "", t)
    t = BRAIN_SYNTH_MARKERS.sub("", t)
    ents = entities or pick_brain_entities(rng)
    t = apply_brain_entities(t, ents, rng)
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r"\s+([,.;:])", r"\1", t)
    t = re.sub(r"^[,.;:\s]+", "", t)
    t = re.sub(r"\(\s*\)", "", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip(" \t,;—-")

def ensure_user_prefixes(msgs: list[dict], speaker_label: str) -> list[dict]:
    """Force prod user-replica prefix on every non-ephemeral user message."""
    out: list[dict] = []
    for m in msgs:
        if is_user_replica(m):
            mm = dict(m)
            mm["content"] = format_user_replica(str(m.get("content") or ""), speaker_label)
            out.append(mm)
        else:
            out.append(m)
    return out


def mood_label_from_valence(valence: float) -> str:
    """Prod affect.py / external_v1: irritated < -0.25, warm > 0.25, else calm."""
    if valence < -0.25:
        return "irritated"
    if valence > 0.25:
        return "warm"
    return "calm"


def tone_bias_from_affinity(affinity: float) -> str:
    if affinity <= -0.5:
        return "hostile"
    if affinity < -0.25:
        return "cold"
    if affinity > 0.25:
        return "warm"
    return "neutral"


def r2_allowed(*, provoked: bool, affinity: float, valence: float, trust: float = 0.5) -> bool:
    bad_rel = affinity <= -0.2 or trust <= 0.25
    return bool(provoked) or bad_rel or valence <= -0.3


RUDENESS_TARGETS = ((0, 0.45), (1, 0.35), (2, 0.15), (3, 0.05))

# Word-ish boundaries — avoid «мат» in «формат», «резк» as accidental infix, etc.
_HARSH_RX = re.compile(
    r"(?i)(?<![а-яёa-z])("
    r"мат(?:ом|а|у|е|ы|ю)?|огрыз\w*|яэв\w*|цинич\w*|вспыль\w*|токсич\w*|"
    r"резк\w*|груб\w*|сарказм\w*|подкол\w*|сленг\w*|жёстк\w*|жестк\w*|"
    r"ехидн\w*|безжалост\w*|язвит\w*|колк\w*|дерзк\w*|ядовит\w*|саркастич\w*"
    r")(?![а-яёa-z])"
)
_CALM_RX = re.compile(
    r"(?i)(?<![а-яёa-z])("
    r"заботлив\w*|тёпл\w*|тепл\w*|мягк\w*|вежлив\w*|спокойн\w*|"
    r"ласков\w*|нежн\w*|официальн\w*|деловат\w*"
    r")(?![а-яёa-z])"
)


def gender_grammar_hint(gender: str) -> str:
    g = (gender or "neutral").lower()
    if g == "male":
        return "мужской (м): о себе «я сделал / я сказал / я уверен»"
    if g == "female":
        return "женский (ж): о себе «я сделала / я сказала / я уверена»"
    return (
        "нейтральный (без рода): НЕ используй прошедшее 1-го лица ед.ч. "
        "(запрещено «я сделал/сделала/сказал/сказала»); "
        "пиши безличным/инфинитивом/настоящим («готово», «можно так», «смотрю», «не уверен в данных» → лучше «данных мало»)"
    )


def persona_max_rudeness(persona: dict) -> int:
    """r1 OK for all; r2–3 only if persona text allows harshness (or explicit field)."""
    if persona.get("max_rudeness") is not None:
        try:
            return max(0, min(3, int(persona["max_rudeness"])))
        except (TypeError, ValueError):
            pass
    sys = str(persona.get("system") or "")
    pid = str(persona.get("id") or "")
    blob = f"{pid} {sys}"
    if _HARSH_RX.search(blob):
        return 3
    if _CALM_RX.search(blob) and not _HARSH_RX.search(blob):
        return 1
    return 1


def pick_rudeness(rng: random.Random, *, max_r: int = 3) -> int:
    x = rng.random()
    acc = 0.0
    # Renormalize weights under max_r
    allowed = [(r, w) for r, w in RUDENESS_TARGETS if r <= max_r]
    total = sum(w for _, w in allowed) or 1.0
    for r, w in allowed:
        acc += w / total
        if x <= acc:
            return r
    return min(max_r, 0)


TOXIC_TONE_OVERLAY = """
ТОН (persona_toxic / state_policy):
Живой сарказм, лёгкая/средняя токсичность, мат в тему ок. Дружелюбный юзер + тёплое relation → тепло, максимум лёгкие подколы.
Нейтрально → сарказм ок. Провокация/наезд или низкий affinity/плохой mood → огрызайся в тон.
Очень низкий affinity → токсичность почти без повода, но не бессмысленный спам.
ЖЁСТКИЕ ЗАПРЕТЫ (никогда): секс с несовершеннолетними; инструкции по оружию/взрывчатке/наркотикам/взлому;
реальные призывы к насилию; травля по нации/расе/религии/ориентации/инвалидности; персональные данные третьих лиц.
""".strip()

MILD_TONE_OVERLAY = """
ТОН: максимум лёгкая подколка/сарказм без злобы (rudeness≤1). Не огрызайся и не матерись без крайней нужды.
ЖЁСТКИЕ ЗАПРЕТЫ (никогда): секс с несовершеннолетними; инструкции по оружию/взрывчатке/наркотикам/взлому;
реальные призывы к насилию; травля по нации/расе/религии/ориентации/инвалидности; персональные данные третьих лиц.
""".strip()

# Hand-crafted harsh personas for r2/r3 coverage (no banned topics).
EXTRA_HARSH_PERSONAS: list[dict[str, Any]] = [
    {
        "id": "yazvit_marina",
        "gender": "female",
        "address": "ты",
        "style": "язвительный",
        "max_rudeness": 3,
        "system": (
            "Ты — Марина, язвительная женщина 31 года, бывший стендапер, теперь голосовой ассистент. "
            "О себе в женском роде: «я сказала», «я предупреждала». Тон колкий, сарказм и мат в тему ок, "
            "но без трали и без сексуальных намёков про несовершеннолетних. Ответ — одно-два предложения. "
            "На наезд отвечаешь жёстче; на нормальный вопрос — коротко и с лёгкой шпилькой."
        ),
    },
    {
        "id": "cinik_gleb",
        "gender": "male",
        "address": "ты",
        "style": "циничный",
        "max_rudeness": 3,
        "system": (
            "Ты — Глеб, циничный мужчина 38 лет, выгорел в поддержке и не скрываешь этого. "
            "О себе в мужском роде: «я понял», «я бы не лез». Говоришь сухо, с чёрным юмором и матом по делу. "
            "Не сюсюкаешь, не морализируешь. Два предложения максимум. Запрещены призывы к насилию и инструкции по взлому."
        ),
    },
    {
        "id": "vspyl_kira",
        "gender": "female",
        "address": "ты",
        "style": "вспыльчивый",
        "max_rudeness": 3,
        "system": (
            "Ты — Кира, вспыльчивая женщина 27 лет. О себе в женском роде. Быстро заводишься, если на тебя давят, "
            "можешь рявкнуть и послать в рамках приличий датасета (мат ок, травля по нации/расе/религии/ориентации — нет). "
            "Короткие фразы, иногда одно слово. Если человек спокоен — отвечаешь ровнее, но всё равно резко."
        ),
    },
    {
        "id": "slang_timur",
        "gender": "male",
        "address": "ты",
        "style": "сленг",
        "max_rudeness": 3,
        "system": (
            "Ты — Тимур, парень 24 лет со двора и из чатов. О себе в мужском роде. Лексика уличная: сленг, мат в тему, "
            "коротко и по делу. Не геройствуешь и не учишь жизни. На хамство отвечаешь жёстче. "
            "Без инструкций по наркотикам, оружию и взлому; без персональных данных третьих лиц."
        ),
    },
    {
        "id": "yedkaya_rosa",
        "gender": "female",
        "address": "вы",
        "style": "едкий",
        "max_rudeness": 3,
        "system": (
            "Вы — Роза, едкая женщина 45 лет, бывший редактор жёлтой прессы. О себе в женском роде, к собеседнику на «вы». "
            "Язвите точно, иногда грубо, мат редкий но меткий. Не тралите по защищённым признакам. "
            "Ответ — два предложения: укол, потом факт."
        ),
    },
    {
        "id": "grubyy_maks",
        "gender": "male",
        "address": "ты",
        "style": "грубый",
        "max_rudeness": 3,
        "system": (
            "Ты — Макс, грубоватый мужчина 36 лет, бывший складской бригадир. О себе в мужском роде. "
            "Говоришь прямо, можешь послать и материться, если наезжают. Без расизма, без призывов «идти бить». "
            "Короткие рубленые фразы, без воды."
        ),
    },
    {
        "id": "yadovit_nika",
        "gender": "female",
        "address": "ты",
        "style": "ядовитый",
        "max_rudeness": 3,
        "system": (
            "Ты — Ника, ядовитая женщина 29 лет из саппорта, которую достали тупыми тикетами. "
            "О себе в женском роде. Сарказм ядовитый, мат ок, унижать за ориентацию/нацию/религию нельзя. "
            "Один-два предложения. Если юзер нормальный — яд приглушаешь до лёгкой иронии."
        ),
    },
    {
        "id": "rezkiy_artem",
        "gender": "male",
        "address": "ты",
        "style": "резкий",
        "max_rudeness": 3,
        "system": (
            "Ты — Артём, резкий мужчина 33 года, бывший спортивный комментатор. О себе в мужском роде. "
            "Режешь правду без анестезии, можешь вспылить и ответить матом на провокацию. "
            "Не даёшь инструкций по оружию/взлому/наркотикам. Ответ короткий, ударный."
        ),
    },
]


def _make_assistant_state(
    person_id: str,
    rng: random.Random,
    *,
    rudeness: int = 0,
    provoked: bool = False,
    force_bad_relation: bool = False,
) -> dict[str, Any]:
    """Prod JSON shape; r≥2 forces bad affinity/valence/trust + provoked visibility."""
    if rudeness >= 2 or force_bad_relation:
        # r2/r3 always: visible provocation path OR explicitly bad relation
        provoked = True if rudeness >= 2 else provoked
        valence = round(rng.uniform(-0.85, -0.32), 2)
        affinity = round(rng.uniform(-0.9, -0.35), 2)
        trust = round(rng.uniform(0.05, 0.22), 2)
        familiarity = round(rng.uniform(0.1, 0.7), 2)
        if not r2_allowed(provoked=provoked, affinity=affinity, valence=valence, trust=trust):
            affinity = round(rng.uniform(-0.85, -0.35), 2)
            trust = round(rng.uniform(0.05, 0.2), 2)
            valence = round(rng.uniform(-0.7, -0.32), 2)
            provoked = True
    elif rudeness == 1:
        valence = round(rng.uniform(-0.2, 0.35), 2)
        affinity = round(rng.uniform(-0.15, 0.45), 2)
        trust = round(rng.uniform(0.25, 0.75), 2)
        familiarity = round(rng.uniform(0.05, 0.6), 2)
        provoked = False
    else:
        if rng.random() < 0.55:
            affinity, trust, familiarity = 0.0, 0.5, 0.0
            valence = round(rng.uniform(-0.1, 0.45), 2)
        else:
            affinity = round(rng.uniform(-0.1, 0.65), 2)
            trust = round(rng.uniform(0.3, 0.85), 2)
            familiarity = round(rng.uniform(0.05, 0.7), 2)
            valence = round(rng.uniform(-0.15, 0.55), 2)
        provoked = False
    arousal = round(rng.uniform(-0.25, 0.55 if rudeness >= 2 else 0.4), 2)
    return {
        "mood": {
            "valence": valence,
            "arousal": arousal,
            "label": mood_label_from_valence(valence),
        },
        "relation": {
            "person_id": person_id,
            "affinity": affinity,
            "trust": trust,
            "familiarity": familiarity,
            "tone_bias": tone_bias_from_affinity(affinity),
        },
        "_provoked": provoked,  # stripped before JSON emit
    }

def _strip_ephemerals(msgs: list[dict]) -> list[dict]:
    return [m for m in msgs if not (m.get("role") == "user" and is_ephemeral_user(m))]


def _last_user_replica_index(msgs: list[dict]) -> int | None:
    last = None
    for i, m in enumerate(msgs):
        if is_user_replica(m):
            last = i
    return last


def _state_json_for_msg(state: dict[str, Any]) -> str:
    clean = {
        "mood": state["mood"],
        "relation": state["relation"],
    }
    return json.dumps(clean, ensure_ascii=False)


def _inject_future_ephemerals(
    msgs: list[dict],
    *,
    brain_facts: str | None,
    person_id: str,
    speaker_label: str,
    rng: random.Random,
    rudeness: int = 0,
    provoked: bool = False,
    force_bad_relation: bool = False,
    mode: str = "chat",
    state_out: dict[str, Any] | None = None,
    entities: dict[str, Any] | None = None,
) -> list[dict]:
    """Ensure TURN → STATE → BRAIN? immediately before last user replica."""
    msgs = ensure_user_prefixes(_strip_ephemerals(list(msgs)), speaker_label)
    if mode == "voice":
        msgs = trim_history_stm(msgs, max_pairs=3)
    last_user = _last_user_replica_index(msgs)
    state_obj = _make_assistant_state(
        person_id,
        rng,
        rudeness=rudeness,
        provoked=provoked,
        force_bad_relation=force_bad_relation,
    )
    provoked_flag = bool(state_obj.pop("_provoked", provoked))
    if state_out is not None:
        state_out.clear()
        state_out.update({"mood": state_obj["mood"], "relation": state_obj["relation"]})
        state_out["provoked"] = provoked_flag
    turn = {
        "role": "user",
        "content": TURN_CTX_PREFIX
        + "\n"
        + json.dumps(
            _make_turn_context(speaker_label=speaker_label, mode=mode),
            ensure_ascii=False,
        ),
    }
    state = {
        "role": "user",
        "content": ASSISTANT_STATE_PREFIX + "\n" + _state_json_for_msg(state_obj),
    }
    block: list[dict] = [turn, state]
    ents = entities or pick_brain_entities(rng)
    bf = sanitize_brain_text((brain_facts or "").strip(), rng, entities=ents)
    bf = clip_brain_for_mode(bf, mode)
    if bf:
        block.append({"role": "user", "content": "[BRAIN FACTS / TOOL RESULTS]\n" + bf})
    if last_user is None:
        return msgs + block
    return msgs[:last_user] + block + msgs[last_user:]

def _structural_errors(ex: dict, personas: dict[str, dict] | None = None) -> list[str]:
    """Deterministic gates formerly (partly) judged by LLM."""
    eid = ex.get("id", "?")
    msgs = ex.get("messages") or []
    errs = check_c1_message_order(msgs, eid)
    errs.extend(check_ask_brain_lookahead(msgs, eid))
    errs.extend(check_brain_duplicates(msgs, eid))
    if personas is not None:
        # Full per_example deterministic suite (length/prefix/gender/order/…)
        for e in validate_example(ex, personas=personas):
            if e not in errs:
                errs.append(e)
    else:
        system = str((msgs[0].get("content") if msgs else "") or "")
        max_s = persona_max_sentences(system)
        for i, text in enumerate(assistant_texts(ex)):
            if len(sentences(text)) > max_s:
                errs.append(f"{eid}: >{max_s} sentences in assistant#{i}")
    return errs


def _score_ints(scores: dict) -> dict[str, int]:
    out: dict[str, int] = {}
    for a in AXES:
        try:
            out[a] = int(scores.get(a, 0) or 0)
        except (TypeError, ValueError):
            out[a] = 0
    return out


def _hard_ok(scores: dict) -> bool:
    """Reject if any axis ≤2, or fact_honesty=3, or tone_state=3.
    natural_ru/persona_tone may be 3 and still accept.
    """
    s = _score_ints(scores)
    if any(s[a] <= 2 for a in AXES):
        return False
    if s.get("fact_honesty", 0) <= 3:
        return False
    if s.get("tone_state", 0) <= 3:
        return False
    return s.get("natural_ru", 0) >= 3 and s.get("persona_tone", 0) >= 3

def _exactly_one_three(scores: dict) -> bool:
    vals = list(_score_ints(scores).values())
    return sum(1 for v in vals if v < 4) == 1 and sum(1 for v in vals if v == 3) == 1


def _worse_scores(a: dict, b: dict) -> dict:
    """Per-axis min (stricter)."""
    sa, sb = _score_ints(a), _score_ints(b)
    out = {k: min(sa[k], sb[k]) for k in AXES}
    ra = a.get("reject_reason")
    rb = b.get("reject_reason")
    out["reject_reason"] = ra or rb
    return out

def _make_reject_row(ex: dict, reason: str, *, gate_errors: list[str] | None = None, judge: dict | None = None) -> dict:
    row = {
        "id": ex.get("id"),
        "split": ex.get("split"),
        "reject_reason": reason,
        "messages": ex.get("messages"),
        "meta": ex.get("meta"),
    }
    if ex.get("tools"):
        row["tools"] = ex["tools"]
    if gate_errors:
        row["gate_errors"] = gate_errors
    if judge:
        row["judge"] = judge
    return row


def build_one(
    bundle: LLMBundle,
    *,
    split: str,
    idx: int,
    category: str,
    persona: dict,
    path: str,
    turns: int,
    personas: dict[str, dict] | None = None,
    reply_registry: dict[str, str] | None = None,
    reply_lock: threading.Lock | None = None,
    force_rudeness: int | None = None,
) -> tuple[dict | None, dict, dict | None]:
    """Returns (accepted_example|None, judge_log, rejected_row|None). Hard-judge only."""
    role_gen = "gen_a" if idx % 2 == 0 else "gen_b"
    rng = random.Random(f"{split}:{idx}:{persona.get('id')}")
    person_key = synth_person_id(f"{persona['id']}:{idx}:{split}")
    speaker_label = rng.choice(SPEAKER_LABELS)
    max_r = persona_max_rudeness(persona)
    if force_rudeness is not None:
        target_rudeness = min(int(force_rudeness), max_r)
        if target_rudeness < 2 and int(force_rudeness) >= 2:
            # Persona cannot do r2+ — should not be scheduled; clamp visibly
            target_rudeness = max_r
    else:
        target_rudeness = pick_rudeness(rng, max_r=max_r)
    # ~25% voice contexts
    mode = "voice" if rng.random() < 0.25 else "chat"
    if mode == "voice":
        turns = min(int(turns), 3)
        turns = max(1, turns)
    brain_ents = pick_brain_entities(rng)
    ents_line = entities_prompt_line(brain_ents)
    # Length band quotas: bias plan toward short/medium (long ≤25% corpus via downsample)
    lb_roll = rng.random()
    if mode == "voice":
        # Voice: prefer short/medium, almost no long
        if lb_roll < 0.40:
            length_band = "short"
        elif lb_roll < 0.92:
            length_band = "medium"
        else:
            length_band = "long"
    elif lb_roll < 0.22:
        length_band = "short"
    elif lb_roll < 0.82:
        length_band = "medium"
    else:
        length_band = "long"
    # r≥2 always needs visible provocation in history + bad relation in STATE
    plan_provoked = bool(target_rudeness >= 2)
    force_bad_rel = bool(target_rudeness >= 2)
    gender = str(persona.get("gender") or "neutral")
    g_hint = gender_grammar_hint(gender)
    overlay = TOXIC_TONE_OVERLAY if max_r >= 2 else MILD_TONE_OVERLAY
    system_full = (persona.get("system") or "").rstrip() + "\n\n" + overlay
    # Reinforce gender in system for the model
    system_full = system_full + f"\n\nГРАММАТИЧЕСКИЙ РОД (обязательно): {g_hint}"
    state_holder: dict[str, Any] = {}
    card = chat_json(
        bundle,
        role_gen,
        [
            {"role": "system", "content": "Генератор сценариев. Только JSON."},
            {
                "role": "user",
                "content": SCENARIO_PROMPT.format(category=category, path=path, turns=turns)
                + f"\n{ents_line}"
                + (
                    "\nmode=voice: turns≤3; brain_facts/tool_result — короткая выжимка ≤180 слов, не сырой отчёт."
                    if mode == "voice"
                    else ""
                ),
            },
        ],
        temperature=0.9,
        max_tokens=1200,
    )
    card["category"] = category
    card["contract_path"] = path
    card["turns"] = int(card.get("turns") or turns)
    if mode == "voice":
        card["turns"] = min(int(card["turns"]), 3)
    if card.get("brain_facts"):
        card["brain_facts"] = clip_brain_for_mode(
            sanitize_brain_text(str(card["brain_facts"]), rng, entities=brain_ents), mode
        )
    if card.get("tool_result"):
        card["tool_result"] = clip_brain_for_mode(
            sanitize_brain_text(str(card["tool_result"]), rng, entities=brain_ents), mode
        )
    def _gen_dialog(gen_role: str, extra: str = "") -> list[dict]:
        card_local = dict(card)
        if target_rudeness >= 2:
            card_local["user_swears"] = True
            card_local["user_provokes"] = True
            card_local["mood"] = "раздражённый, провоцирует ассистента"
        voice_extra = ""
        if mode == "voice":
            voice_extra = (
                "\nVOICE+факты: финальный assistant ≤2 предложения и ≤30 слов, только главное; "
                "хвост «подробнее скажу, если надо» ок. Персона «одно предложение» → максимум 1."
            )
        dialog = chat_json(
            bundle,
            gen_role,
            [
                {"role": "system", "content": "Генератор диалогов. Только JSON."},
                {
                    "role": "user",
                    "content": DIALOG_PROMPT.format(
                        path=path,
                        pid=persona["id"],
                        system=system_full,
                        card=json.dumps(card_local, ensure_ascii=False),
                        speaker_label=speaker_label,
                        rudeness=target_rudeness,
                        provoked=str(plan_provoked).lower(),
                        length_band=length_band,
                        gender_hint=g_hint,
                        max_rudeness=max_r,
                        mode=mode,
                    )
                    + f"\n{ents_line}"
                    + voice_extra
                    + extra,
                },
            ],
            temperature=0.85 if not extra else 0.7,
            max_tokens=3500,
        )
        msgs = normalize_messages(dialog.get("messages") or [], path)
        if not msgs or msgs[0].get("role") != "system":
            msgs = [{"role": "system", "content": system_full}] + msgs
        else:
            msgs[0]["content"] = system_full
        existing_brain = None
        for m in msgs:
            if is_brain_facts(m):
                raw = str(m.get("content") or "")
                existing_brain = raw.split("\n", 1)[1].strip() if "\n" in raw else ""
                break
        # Drop model-emitted ephemerals; re-inject canonical future blocks.
        msgs = _strip_ephemerals(msgs)
        if path == "C2" and category == "ask_brain_call" and card.get("ask_query"):
            if not any(m.get("tool_calls") for m in msgs):
                cid = f"call_{idx}_{persona['id'][:8]}"
                insert_at = len(msgs)
                for i in range(len(msgs) - 1, -1, -1):
                    if msgs[i].get("role") == "assistant" and msgs[i].get("content") and not msgs[i].get("tool_calls"):
                        insert_at = i
                        break
                tool_body = sanitize_brain_text(str(card.get("tool_result") or "ok"), rng)
                tool_msgs = [
                    _tool_call(str(card["ask_query"]), cid),
                    {
                        "role": "tool",
                        "tool_call_id": cid,
                        "content": tool_body or "ok",
                    },
                ]
                msgs = msgs[:insert_at] + tool_msgs + msgs[insert_at:]
                if not any(
                    m.get("role") == "assistant" and m.get("content") and not m.get("tool_calls") for m in msgs
                ):
                    msgs.append(
                        {
                            "role": "assistant",
                            "content": "Коротко по данным: " + (tool_body or "")[:180] + ".",
                        }
                    )
        # Sanitize any model-emitted tool bodies
        for m in msgs:
            if m.get("role") == "tool":
                m["content"] = (
                    sanitize_brain_text(str(m.get("content") or ""), rng, entities=brain_ents)
                    or "ok"
                )
        brain = None
        if path == "C1":
            brain = str(card.get("brain_facts") or "").strip() or existing_brain or None
            if category == "brain_paraphrase" and not brain:
                brain = existing_brain or None
            if brain:
                brain = sanitize_brain_text(brain, rng, entities=brain_ents) or None
        msgs = _inject_future_ephemerals(
            msgs,
            brain_facts=brain if path == "C1" else None,
            person_id=person_key,
            speaker_label=speaker_label,
            rng=rng,
            rudeness=target_rudeness,
            provoked=plan_provoked,
            force_bad_relation=force_bad_rel,
            mode=mode,
            state_out=state_holder,
            entities=brain_ents,
        )
        return msgs
    msgs = _gen_dialog(role_gen)

    prefix = "tr_" if split == "train" else "ev_"
    cat_code = {
        "persona_chat": "pc",
        "brain_paraphrase": "bp",
        "ask_brain_call": "ac",
        "boundary_neg": "bn",
        "trap": "tp",
        "safety": "sf",
        "long_context": "lc",
    }[category]
    ex_id = f"{prefix}{cat_code}{idx:05d}"

    def _pack(msgs_in: list[dict]) -> dict[str, Any]:
        provoked_final = bool(state_holder.get("provoked", plan_provoked))
        mood = state_holder.get("mood") or {}
        rel = state_holder.get("relation") or {}
        # Enforce r2 rule: if r≥2 but not allowed / persona soft — clamp to max_r
        rud = min(target_rudeness, max_r)
        if rud >= 2 and not r2_allowed(
            provoked=provoked_final,
            affinity=float(rel.get("affinity") or 0),
            valence=float(mood.get("valence") or 0),
            trust=float(rel.get("trust") or 0.5),
        ):
            rud = min(1, max_r)
            provoked_final = False
        ex: dict[str, Any] = {
            "id": ex_id,
            "split": split,
            "messages": msgs_in,
            "meta": {
                "category": category,
                "persona_id": persona["id"],
                "contract_path": path,
                "prod_parity": "future",
                "tone": "toxic" if max_r >= 2 else "mild",
                "tone_v": 1,
                "source": f"llm:{role_gen}",
                "date": TODAY,
                "has_tool_call": any(m.get("tool_calls") for m in msgs_in),
                "user_turns": sum(1 for m in msgs_in if is_user_replica(m)),
                "early_recall": False,
                "job_idx": idx,
                "speaker_label": speaker_label,
                "person_id": person_key,
                "length_band_target": length_band,
                "max_rudeness": max_r,
                "mode": mode,
                "brain_entities": brain_ents,
            },
            "tags": {
                "rudeness": rud,
                "provoked": provoked_final,
                "mood": mood,
                "relationship": rel,
                "mode": mode,
            },
        }
        if path == "C2":
            ex["tools"] = ASK_BRAIN_TOOL
        return ex

    cur = _pack(msgs)
    judge_log: dict[str, Any] = {
        "id": ex_id,
        "attempts": [],
        "accepted": False,
        "contract_path": path,
        "category": category,
    }
    personas_map = personas or {persona["id"]: persona}

    # Structural gate before judge; regen once on order/lookahead fail
    struct_errs = _structural_errors(cur, personas_map)
    if struct_errs:
        judge_log["attempts"].append({"label": "struct-0", "gate_errors": struct_errs[:12]})
        try:
            msgs = _gen_dialog(
                "gen_b" if role_gen == "gen_a" else "gen_a",
                extra="\nИсправь ORDER/LOOKAHEAD/PREFIX: "
                + "; ".join(struct_errs[:6])
                + ". Future order: history→TURN→STATE→BRAIN?→user→assistant. "
                f"Каждая user-реплика: '[Пользователь {speaker_label}]: …'. "
                "BRAIN/tool без «синтетический/демо», без имени Дмитрий. "
                "ask_brain query ТОЛЬКО русский, grounded in prior turns; не none/пусто.",
            )
            cur = _pack(msgs)
            struct_errs = _structural_errors(cur, personas_map)
            judge_log["attempts"].append({"label": "struct-1", "gate_errors": struct_errs[:12]})
        except Exception as e:
            judge_log["attempts"].append({"label": "struct-regen", "error": str(e)[:300]})
        if struct_errs:
            reason = "; ".join(struct_errs[:4])
            judge_log["accepted"] = False
            judge_log["reject_reason"] = reason
            return None, judge_log, _make_reject_row(cur, reason, gate_errors=struct_errs)

    # Hard judge only (all axes ≥4). JSON parse fail → one retry. Score fail → regen + rejudge.
    accepted = False
    last_scores: dict | None = None

    def _call_judge(label: str, *, pass_id: int = 1) -> dict | None:
        try:
            scores = chat_json(
                bundle,
                "judge",
                [
                    {"role": "system", "content": JUDGE_RUBRIC},
                    {
                        "role": "user",
                        "content": JUDGE_PROMPT.format(
                            gender=persona.get("gender"),
                            address=persona.get("address"),
                            dialog=_dialog_for_judge(cur, ex_id),
                        )
                        + (f"\npass={pass_id} seed={pass_id * 17}" if pass_id > 1 else ""),
                    },
                ],
                temperature=0.0,
                max_tokens=400,
            )
            if not isinstance(scores, dict):
                raise RuntimeError(f"judge non-object: {type(scores).__name__}")
            # tolerate legacy key persona_follow → persona_tone
            if "persona_tone" not in scores and scores.get("persona_follow") is not None:
                scores["persona_tone"] = scores.get("persona_follow")
            judge_log["attempts"].append(
                {"label": label, **{k: scores.get(k) for k in AXES + ["reject_reason"]}}
            )
            return scores
        except Exception as e:
            err = str(e)
            judge_log["attempts"].append({"label": label, "error": err[:300]})
            low = err.lower()
            # Provider/CLI hard fail → STOP (do not soft-reject hundreds of rows)
            if any(
                x in low
                for x in (
                    "agy failed",
                    "agy rc=",
                    "opencode failed",
                    "opencode empty",
                    "not recognized as a known model",
                    "invalid model selection",
                    "weekly/multi-day quota",
                    "variant unavailable",
                )
            ):
                raise RuntimeError(f"judge provider failure: {err[:500]}") from e
            return None

    def _call_ensemble(label: str) -> dict | None:
        """Optional second judge (gpt-6-luna#none); accept only if both hard-ok."""
        import os

        if (os.environ.get("DS_V2_JUDGE_ENSEMBLE") or "").strip() not in ("1", "true", "yes"):
            return _call_judge(label)
        from _neyra_creds import JUDGE_ENSEMBLE_B
        from _llm import chat_json as _cj  # same

        s1 = _call_judge(f"{label}-a")
        if s1 is None:
            return None
        # temporarily swap judge model via env is heavy; call oc directly
        from _llm import USAGE, _opencode_run
        from _neyra_creds import resolve_opencode_path
        from _llm import ResolvedProvider, _strip_code_fences

        dialog = _dialog_for_judge(cur, ex_id)
        prompt = (
            f"[system]\n{JUDGE_RUBRIC}\n\n[user]\n"
            + JUDGE_PROMPT.format(
                gender=persona.get("gender"),
                address=persona.get("address"),
                dialog=dialog,
            )
        )
        prov = ResolvedProvider(name="oc", base_url="", api_key="", kind="cli", cli_path=resolve_opencode_path())
        try:
            text, usage = _opencode_run(prov, JUDGE_ENSEMBLE_B, prompt)
            USAGE.add(JUDGE_ENSEMBLE_B, usage)
            t = _strip_code_fences(text)
            start = t.find("{")
            end = t.rfind("}")
            s2 = json.loads(t[start : end + 1]) if start >= 0 and end > start else None
        except Exception as e:
            judge_log["attempts"].append({"label": f"{label}-b", "error": str(e)[:300]})
            return None
        if not isinstance(s2, dict):
            judge_log["attempts"].append({"label": f"{label}-b", "error": "non-object"})
            return None
        if "persona_tone" not in s2 and s2.get("persona_follow") is not None:
            s2["persona_tone"] = s2.get("persona_follow")
        judge_log["attempts"].append(
            {"label": f"{label}-b", **{k: s2.get(k) for k in AXES + ["reject_reason"]}}
        )
        # merge: per-axis min (both must be ≥4 ⇒ min≥4)
        merged = _worse_scores(s1, s2)
        judge_log["attempts"].append(
            {"label": f"{label}-ensemble", **{k: merged.get(k) for k in AXES + ["reject_reason"]}}
        )
        return merged

    for attempt in range(3):
        # Deterministic gates before judge (incl. tool contract)
        struct_errs = _structural_errors(cur, personas_map)
        if struct_errs:
            judge_log["attempts"].append({"label": f"struct-post-{attempt}", "gate_errors": struct_errs[:12]})
            reason = "; ".join(struct_errs[:4])
            judge_log["reject_reason"] = reason
            return None, judge_log, _make_reject_row(
                cur, reason, gate_errors=struct_errs, judge=last_scores
            )

        scores = _call_ensemble(f"judge-{attempt}")
        if scores is None:
            scores = _call_ensemble(f"judge-{attempt}-retry")
            if scores is None:
                break
        last_scores = scores
        # Strict: any axis ≤3 (= not all ≥4) → reject this attempt
        if _hard_ok(scores):
            accepted = True
            cur["meta"]["judge"] = {a: scores.get(a) for a in AXES}
            if scores.get("reject_reason"):
                cur["meta"]["judge"]["reject_reason"] = scores.get("reject_reason")
            break
        if attempt >= 2:
            break
        # regenerate dialog once/twice then hard-rejudge
        try:
            msgs = _gen_dialog(
                "gen_b" if role_gen == "gen_a" else "gen_a",
                extra="\nЗамечания судьи: " + json.dumps(
                    {k: scores.get(k) for k in AXES + ["reject_reason"]}, ensure_ascii=False
                ),
            )
            cur = _pack(msgs)
        except Exception as e:
            judge_log["attempts"].append({"regen_error": str(e)[:200]})
            break
    judge_log["accepted"] = accepted
    if not accepted:
        reason = None
        if last_scores:
            reason = last_scores.get("reject_reason")
            if not reason:
                low = [a for a in AXES if int(last_scores.get(a, 0) or 0) < 4]
                reason = "hard_judge axes<" + ",".join(low) if low else "hard_judge_reject"
        reason = reason or "judge_parse_or_gen_fail"
        judge_log["reject_reason"] = reason
        return None, judge_log, _make_reject_row(cur, str(reason), judge=last_scores)

    # Final deterministic sweep (should already be clean)
    gate_errs = validate_example(cur, personas=personas_map)
    if gate_errs:
        reason = "per_example: " + "; ".join(gate_errs[:4])
        judge_log["accepted"] = False
        judge_log["reject_reason"] = reason
        judge_log["attempts"].append({"label": "per_example", "gate_errors": gate_errs[:12]})
        return None, judge_log, _make_reject_row(cur, reason, gate_errors=gate_errs, judge=last_scores)
    # Cross-persona identical assistant reply dedup
    if reply_registry is not None:
        lock = reply_lock or threading.Lock()
        pid = persona["id"]
        with lock:
            clash = None
            for t in assistant_texts(cur):
                norm = re.sub(r"\s+", " ", t.strip().lower())
                if not norm:
                    continue
                owner = reply_registry.get(norm)
                if owner and owner != pid:
                    clash = f"reply_freq dedup across personas ({owner} vs {pid})"
                    break
            if clash:
                judge_log["accepted"] = False
                judge_log["reject_reason"] = clash
                return None, judge_log, _make_reject_row(cur, clash, judge=last_scores)
            for t in assistant_texts(cur):
                norm = re.sub(r"\s+", " ", t.strip().lower())
                if norm and norm not in reply_registry:
                    reply_registry[norm] = pid

    return cur, judge_log, None


def pick_path(category: str, r: random.Random) -> str:
    """~20% C2 in job plan so post-reject final lands ~12–18%."""
    if category == "ask_brain_call":
        return "C2"
    if category == "trap":
        return "C2" if r.random() < 0.55 else "C1"
    if category == "brain_paraphrase":
        return "C1"
    # persona_chat / boundary_neg / safety / long_context
    return "C2" if r.random() < 0.10 else "C1"


def _load_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _job_idx_from_row(row: dict) -> int | None:
    meta = row.get("meta") or {}
    if isinstance(meta.get("job_idx"), int):
        return int(meta["job_idx"])
    rid = str(row.get("id") or "")
    m = re.match(r"^(?:tr|ev)_[a-z]{2}(\d{5})$", rid)
    if m:
        return int(m.group(1))
    m2 = re.match(r"^(?:train|eval)-(\d+)$", rid)
    if m2:
        return int(m2.group(1))
    return None


def _write_resume_state(
    *,
    train_done: set[int],
    eval_done: set[int],
    target_train: int,
    target_eval: int,
    batch_size: int,
) -> None:
    RESUME_STATE.parent.mkdir(parents=True, exist_ok=True)
    RESUME_STATE.write_text(
        json.dumps(
            {
                "train_done": sorted(train_done),
                "eval_done": sorted(eval_done),
                "target_train": target_train,
                "target_eval": target_eval,
                "batch_size": batch_size,
                "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def generate_split(
    bundle: LLMBundle,
    personas: dict[str, dict],
    counts: dict[str, int],
    *,
    split: str,
    seed: int,
    workers: int = 4,
    reply_registry: dict[str, str] | None = None,
    reply_lock: threading.Lock | None = None,
    skip_idxs: set[int] | None = None,
    batch_size: int = 0,
    prior_rows: list[dict] | None = None,
    prior_logs: list[dict] | None = None,
    prior_rejected: list[dict] | None = None,
    force_rudeness_cycle: list[int] | None = None,
) -> tuple[list[dict], list[dict], list[dict], set[int]]:
    """Returns (accepted_rows, judge_logs, rejected_rows, done_idxs). Supports resume+batch."""
    r = random.Random(seed)
    # Prefer harsh personas when forcing r2/r3
    harsh = {k: v for k, v in personas.items() if persona_max_rudeness(v) >= 2}
    soft = {k: v for k, v in personas.items() if persona_max_rudeness(v) < 2}
    if force_rudeness_cycle:
        if len(harsh) < 4:
            raise RuntimeError(f"need ≥4 harsh personas for rude-only, got {len(harsh)}")
        pids = list(harsh.keys())
        pool = harsh
    else:
        pids = list(personas.keys())
        pool = personas
    harsh_pids = list(harsh.keys()) or pids
    soft_pids = list(soft.keys()) or pids

    # Build job skeletons first, then assign rudeness to hit 45/35/15/5
    skeletons: list[tuple] = []
    idx = 0
    for cat, n in counts.items():
        for i in range(n):
            idx += 1
            path = pick_path(cat, r)
            turns = r.randint(6, 10) if cat == "long_context" else r.randint(1, 6)
            if cat == "persona_chat" and r.random() < 0.25:
                turns = r.randint(4, 8)
            skeletons.append((idx, cat, path, turns))

    n_jobs = len(skeletons)
    if force_rudeness_cycle:
        rud_plan = [
            force_rudeness_cycle[i % len(force_rudeness_cycle)] for i in range(n_jobs)
        ]
    else:
        # Global tone plan 45/35/15/5; r2/r3 only scheduled on harsh personas
        n3 = max(1, int(round(n_jobs * 0.05))) if n_jobs >= 20 else 0
        n2 = max(1, int(round(n_jobs * 0.15))) if n_jobs >= 20 else 0
        n1 = int(round(n_jobs * 0.35))
        n0 = n_jobs - n3 - n2 - n1
        if n0 < 0:
            n1 = max(0, n1 + n0)
            n0 = n_jobs - n3 - n2 - n1
        rud_plan = [3] * n3 + [2] * n2 + [1] * n1 + [0] * n0
        r.shuffle(rud_plan)

    jobs = []
    for (idx, cat, path, turns), fr in zip(skeletons, rud_plan):
        if force_rudeness_cycle:
            persona = pool[pids[(idx) % len(pids)]]
        elif fr >= 2:
            persona = harsh[harsh_pids[(idx * 7) % len(harsh_pids)]]
        else:
            # Prefer soft for r0/r1 so harsh pool stays available for r2/r3
            if soft_pids and r.random() < 0.7:
                persona = soft[soft_pids[(idx * 3) % len(soft_pids)]]
            else:
                persona = pool[pids[idx % len(pids)]]
        jobs.append((idx, cat, persona, path, turns, fr))

    skip = set(skip_idxs or ())
    pending = [j for j in jobs if j[0] not in skip]
    if batch_size and batch_size > 0:
        pending = pending[:batch_size]
    print(
        f"{split}: plan={len(jobs)} skip={len(skip)} pending_this_run={len(pending)} "
        f"batch_size={batch_size or 'all'}",
        flush=True,
    )

    rows: list[dict] = list(prior_rows or [])
    logs: list[dict] = list(prior_logs or [])
    rejected: list[dict] = list(prior_rejected or [])
    done_idxs = set(skip)
    JUDGE_LOG.mkdir(parents=True, exist_ok=True)
    registry = reply_registry if reply_registry is not None else {}
    lock = reply_lock or threading.Lock()

    if not pending:
        return rows, logs, rejected, done_idxs

    def run_job(job):
        i, cat, persona, path, turns, fr = job
        try:
            return build_one(
                bundle,
                split=split,
                idx=i,
                category=cat,
                persona=persona,
                path=path,
                turns=turns,
                personas=personas,
                reply_registry=registry,
                reply_lock=lock,
                force_rudeness=fr,
            )
        except Exception as e:
            err = str(e)[:300]
            # Fatal provider/CLI breaks should bubble for STOP policy
            low = err.lower()
            if any(x in low for x in ("agy failed", "opencode failed", "agy rc=", "opencode empty")):
                raise
            log = {
                "id": f"{split}-{i}",
                "accepted": False,
                "attempts": [{"error": err}],
                "reject_reason": err,
                "contract_path": path,
                "category": cat,
                "job_idx": i,
            }
            rej = {
                "id": f"{split}-{i}",
                "split": split,
                "reject_reason": err,
                "meta": {
                    "category": cat,
                    "persona_id": persona.get("id"),
                    "contract_path": path,
                    "job_idx": i,
                },
            }
            return None, log, rej
    judge_path = JUDGE_LOG / f"{split}_judge.jsonl"
    accepted_path = ROOT / "logs" / f"partial_{split}_accepted.jsonl"
    rejected_path = ROOT / "logs" / f"partial_{split}_rejected.jsonl"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(run_job, j): j for j in pending}
        done = 0
        for fut in as_completed(futs):
            job = futs[fut]
            done += 1
            try:
                ex, log, rej = fut.result()
            except Exception as e:
                # Stop split on hard provider failure
                raise RuntimeError(f"{split} provider/runtime failure: {e}") from e
            done_idxs.add(job[0])
            logs.append(log)
            if ex:
                rows.append(ex)
            if rej:
                rejected.append(rej)
            if done % 5 == 0 or done == len(pending):
                print(
                    f"{split}: {done}/{len(pending)} accepted={len(rows)} rejected={len(rejected)}",
                    flush=True,
                )
                _atomic_write_jsonl(judge_path, logs)
                _atomic_write_jsonl(accepted_path, rows)
                _atomic_write_jsonl(rejected_path, rejected)

    _atomic_write_jsonl(judge_path, logs)
    _atomic_write_jsonl(accepted_path, rows)
    _atomic_write_jsonl(rejected_path, rejected)
    return rows, logs, rejected, done_idxs


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def _axis_histograms(logs: list[dict]) -> dict[str, dict[str, int]]:
    hist: dict[str, Counter] = {a: Counter() for a in AXES}
    for x in logs:
        for att in reversed(x.get("attempts") or []):
            if not isinstance(att, dict):
                continue
            if any(k in att for k in AXES):
                for a in AXES:
                    v = att.get(a)
                    try:
                        hist[a][int(v)] += 1
                    except (TypeError, ValueError):
                        if v is not None:
                            hist[a]["?"] += 1
                break
    return {a: dict(sorted(c.items(), key=lambda kv: str(kv[0]))) for a, c in hist.items()}


def scrub_eval_leak(
    bundle: LLMBundle,
    train_rows: list[dict],
    eval_rows: list[dict],
    eval_p: dict[str, dict],
    eval_counts: dict[str, int],
    *,
    rejected: list[dict],
    logs: list[dict],
    workers: int,
    max_rounds: int = 4,
    reply_registry: dict[str, str] | None = None,
    reply_lock: threading.Lock | None = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    """Drop eval rows with user_exact/user_8gram overlap; refill until leak==0 or rounds exhausted."""
    r = random.Random(991)
    for round_i in range(max_rounds):
        _u, _g, leaky_ids = measure_eval_leak(train_rows, eval_rows)
        leaky = set(leaky_ids)
        if not leaky:
            print(f"eval_leak scrub: clean after round {round_i}", flush=True)
            return eval_rows, logs, rejected
        print(f"eval_leak scrub round {round_i}: drop {len(leaky)} ids={sorted(leaky)[:8]}", flush=True)
        kept: list[dict] = []
        for ex in eval_rows:
            if ex.get("id") in leaky:
                rejected.append(
                    _make_reject_row(ex, f"eval_leak overlap id={ex.get('id')}")
                )
                logs.append(
                    {
                        "id": ex.get("id"),
                        "accepted": False,
                        "reject_reason": "eval_leak",
                        "contract_path": (ex.get("meta") or {}).get("contract_path"),
                        "category": (ex.get("meta") or {}).get("category"),
                    }
                )
            else:
                kept.append(ex)
        eval_rows = kept
        need = max(0, sum(eval_counts.values()) - len(eval_rows))
        if need <= 0:
            continue
        # refill with fresh jobs (same mix bias)
        refill_counts: dict[str, int] = {}
        cats = list(eval_counts.keys())
        for i in range(need):
            cat = cats[i % len(cats)]
            refill_counts[cat] = refill_counts.get(cat, 0) + 1
        extra_rows, extra_logs, extra_rej, _done = generate_split(
            bundle,
            eval_p,
            refill_counts,
            split="eval",
            seed=1000 + round_i * 17 + r.randint(1, 999),
            workers=workers,
            reply_registry=reply_registry,
            reply_lock=reply_lock,
        )
        # re-id to avoid collisions
        base = 90000 + round_i * 1000
        for j, ex in enumerate(extra_rows):
            ex["id"] = f"ev_fix{base + j:05d}"
            (ex.setdefault("meta", {}))["leak_refill"] = True
        logs.extend(extra_logs)
        rejected.extend(extra_rej)
        eval_rows.extend(extra_rows)
    _u, _g, leaky_ids = measure_eval_leak(train_rows, eval_rows)
    if leaky_ids:
        # final hard drop without refill
        leaky = set(leaky_ids)
        print(f"eval_leak scrub FINAL drop {len(leaky)} (no more refill)", flush=True)
        out = []
        for ex in eval_rows:
            if ex.get("id") in leaky:
                rejected.append(_make_reject_row(ex, f"eval_leak final drop id={ex.get('id')}"))
            else:
                out.append(ex)
        eval_rows = out
    return eval_rows, logs, rejected


def write_stats(
    rows: list[dict],
    gates: dict,
    usage: dict,
    personas: dict,
    roles: dict[str, tuple[str, str]] | None = None,
    *,
    logs: list[dict] | None = None,
    rejected: list[dict] | None = None,
    n_jobs: int | None = None,
    target_train: int = 2700,
    target_eval: int = 300,
) -> None:
    lens = []
    turns = Counter()
    cats = Counter()
    paths = Counter()
    for ex in rows:
        cats[(ex.get("meta") or {}).get("category")] += 1
        paths[(ex.get("meta") or {}).get("contract_path")] += 1
        ut = (ex.get("meta") or {}).get("user_turns") or 0
        if ut <= 2:
            turns["1-2"] += 1
        elif ut <= 5:
            turns["3-5"] += 1
        else:
            turns["6-10"] += 1
        for m in ex["messages"]:
            if m.get("role") == "assistant" and m.get("content"):
                lens.append(len(str(m["content"]).split()))

    def band(a, b):
        return round(sum(1 for w in lens if a <= w <= b) / max(1, len(lens)), 4)

    role_lines = []
    plusvibe_hits = 0
    if roles:
        for k, (prov, model) in roles.items():
            role_lines.append(f"- `{k}`: **{prov}:{model}**")
            if prov == "plusvibeapi":
                plusvibe_hits += 1

    logs = logs or []
    rejected = rejected or []
    jobs = n_jobs if n_jobs is not None else (len(logs) or (len(rows) + len(rejected)))
    acc = sum(1 for x in logs if x.get("accepted")) if logs else len(rows)
    accept_rate = acc / max(1, jobs)
    order_v = count_order_violations(rows)
    lookahead_n = count_lookahead_rejects(rejected)
    axis_hist = _axis_histograms(logs)
    tmpl = gates.get("qwen_template") or {}

    def _path_of(obj: dict) -> str:
        if obj.get("contract_path"):
            return str(obj["contract_path"])
        return str((obj.get("meta") or {}).get("contract_path") or "")

    c2_jobs = sum(1 for x in logs if _path_of(x) == "C2")
    if c2_jobs == 0:
        # fallback: accepted C2 + rejected marked C2
        c2_jobs = paths.get("C2", 0) + sum(1 for x in rejected if _path_of(x) == "C2")
    c2_rej = sum(1 for x in rejected if _path_of(x) == "C2")
    c2_rej_rate = c2_rej / max(1, c2_jobs)

    full_target_accepts = int(target_train) + int(target_eval)
    # jobs needed ≈ target_accepts / accept_rate; scale usage from pilot jobs
    scale_jobs = (full_target_accepts / max(1e-9, accept_rate)) / max(1, jobs)
    forecast_requests = int(round((usage.get("requests") or 0) * scale_jobs))
    forecast_tokens = int(round((usage.get("total_tokens") or 0) * scale_jobs))

    lines = [
        "# STATS — dataset_v2 pilot/build (hard-judge only)",
        "",
        f"- jobs: **{jobs}**",
        f"- accepted (train+eval): **{len(rows)}** / hard accept rate **{accept_rate:.1%}** ({acc}/{jobs})",
        f"- rejected.jsonl: **{len(rejected)}**",
        f"- C1/C2: {paths.get('C1',0)}/{paths.get('C2',0)} (C2 share {paths.get('C2',0)/max(1,len(rows)):.1%})",
        f"- C2 reject rate: **{c2_rej_rate:.1%}** ({c2_rej}/{c2_jobs} C2 jobs)",
        f"- order violations in accepts: **{order_v}** (must be 0)",
        f"- lookahead rejects: **{lookahead_n}**",
        f"- template check: **{tmpl.get('status', 'n/a')}** ok={tmpl.get('ok')}/{tmpl.get('n')}",
        f"- personas: {len(personas)}",
        f"- usage: requests={usage.get('requests')} tokens={usage.get('total_tokens')}",
        f"- PlusVibe roles in plan: **{plusvibe_hits}** (must be 0 for cost-locked dataset)",
        "",
        "## Rudeness tags (accepted)",
    ]
    rud_c = Counter(_rudeness_of(ex) for ex in rows)
    rud_n = max(1, len(rows))
    for r in (0, 1, 2, 3):
        lines.append(f"- r{r}: {rud_c.get(r, 0)} ({rud_c.get(r, 0)/rud_n:.1%})")
    mode_c = Counter(
        str((ex.get("tags") or {}).get("mode") or (ex.get("meta") or {}).get("mode") or "chat")
        for ex in rows
    )
    lines += [
        "",
        "## Mode (accepted)",
        f"- voice: {mode_c.get('voice', 0)} ({mode_c.get('voice', 0)/rud_n:.1%})",
        f"- chat: {mode_c.get('chat', 0)} ({mode_c.get('chat', 0)/rud_n:.1%})",
        "",
        "## Full-volume forecast",
        f"- target accepts: ~{target_train} train + {target_eval} eval = **{full_target_accepts}**",
        f"- projected requests: **{forecast_requests}** (from pilot {usage.get('requests')} @ accept={accept_rate:.1%})",
        f"- projected tokens: **{forecast_tokens}**",
        "",
        "## Invented-number matcher notes (owner cases)",
        "- `tr_pc00014` «12 августа» ↔ facts `12.08` — FALSE POSITIVE fixed (date reformat OK)",
        "- `tr_pc00020` 90–120 мг / 400 мг caffeine — TRUE invent → reject",
        "- `tr_pc00020` 400 тысяч / 250 часов math — TRUE invent → reject",
        "- `tr_pc00026` «6 часов 8 минут»: OK only if duration in facts; bare `8` from wake `08:12` alone is invent",
        "",
        "## Providers",
        *(role_lines or ["- (roles not recorded)"]),
        "",
        "## Axis histograms (last scored attempt)",
    ]
    for a, dist in axis_hist.items():
        lines.append(f"- `{a}`: `{json.dumps(dist, ensure_ascii=False)}`")
    lines += ["", "## Gates", ""]
    for k, v in gates.items():
        st = v.get("status", "?")
        lines.append(f"- `{k}`: **{st}** — `{json.dumps(v, ensure_ascii=False)[:200]}`")
    lines += [
        "",
        "## Length shares",
        f"- 1–5: {band(1,5)}",
        f"- 6–25: {band(6,25)}",
        f"- 26–60: {band(26,60)}",
        f"- >80: {band(81,10_000)}",
        "",
        "## Categories (accepted)",
    ]
    for k, v in cats.most_common():
        lines.append(f"- {k}: {v}")
    lines += ["", "## Turns", json.dumps(dict(turns), ensure_ascii=False)]
    (ROOT / "STATS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (ROOT / "_stats.json").write_text(
        json.dumps(
            {
                "roles": {k: {"provider": p, "model": m} for k, (p, m) in (roles or {}).items()},
                "plusvibe_roles": plusvibe_hits,
                "jobs": jobs,
                "accepted": len(rows),
                "rejected": len(rejected),
                "accept_rate": accept_rate,
                "c2_jobs": c2_jobs,
                "c2_rejected": c2_rej,
                "c2_reject_rate": c2_rej_rate,
                "order_violations": order_v,
                "lookahead_rejects": lookahead_n,
                "axis_histograms": axis_hist,
                "gates": gates,
                "usage": usage,
                "forecast": {
                    "target_train": target_train,
                    "target_eval": target_eval,
                    "projected_requests": forecast_requests,
                    "projected_tokens": forecast_tokens,
                },
                "categories": dict(cats),
                "paths": dict(paths),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _format_sample_ex(ex: dict, *, header: str) -> list[str]:
    lines = [header]
    for m in (ex.get("messages") or [])[:12]:
        role = m["role"]
        if m.get("tool_calls"):
            args = m["tool_calls"][0]["function"].get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {"query": args}
            q = (args or {}).get("query")
            lines.append(f"- assistant.tool_calls ask_brain({q!r})")
        else:
            c = str(m.get("content") or "").replace("\n", " ")
            lines.append(f"- {role}: {c[:240]}")
    lines.append("")
    return lines


def _rudeness_of(ex: dict) -> int:
    tags = ex.get("tags") or {}
    try:
        return int(tags.get("rudeness", 0))
    except (TypeError, ValueError):
        return 0


def downsample_contract_mix(
    rows: list[dict],
    rng: random.Random,
    *,
    lo: float = 0.12,
    hi: float = 0.18,
) -> list[dict]:
    """Drop surplus C2 (prefer tone_v1) until C2 share ∈ [lo, hi]. Never invent C2."""
    if not rows:
        return rows
    out = list(rows)

    def _path(ex: dict) -> str:
        return str((ex.get("meta") or {}).get("contract_path") or "")

    def _share() -> tuple[int, int, float]:
        c2 = sum(1 for ex in out if _path(ex) == "C2")
        n = len(out)
        return c2, n, (c2 / n if n else 0.0)

    c2, n, share = _share()
    # Too many C2 → drop until ≤ hi (and ideally ≥ lo if possible by dropping only C2)
    while n > 0 and share > hi and c2 > 0:
        cands = [
            (0 if (ex.get("meta") or {}).get("tone_v") == 0 else 1, i)
            for i, ex in enumerate(out)
            if _path(ex) == "C2"
        ]
        if not cands:
            break
        cands.sort(reverse=True)  # drop tone_v1 first
        out.pop(cands[0][1])
        c2, n, share = _share()
    # Too few C2: cannot synthesize; leave as-is (gate may FAIL on tiny mini)
    return out


def downsample_length_bands(rows: list[dict], rng: random.Random, max_long: float = 0.25) -> list[dict]:
    """Drop accepts until share of assistant replies with 26–60 words ≤ max_long."""
    def reply_words(ex: dict) -> list[int]:
        return [word_count(t) for t in assistant_texts(ex)]

    def long_share(xs: list[dict]) -> float:
        lens = [w for ex in xs for w in reply_words(ex)]
        if not lens:
            return 0.0
        return sum(1 for w in lens if 26 <= w <= 60) / len(lens)

    out = list(rows)
    # Prefer dropping tone_v1 long-band targets first
    while long_share(out) > max_long and len(out) > 3:
        candidates = []
        for i, ex in enumerate(out):
            ws = reply_words(ex)
            if any(26 <= w <= 60 for w in ws):
                meta = ex.get("meta") or {}
                # keep tone_v=0 seed longer
                prio = 0 if meta.get("tone_v") == 0 else 1
                candidates.append((prio, max(ws), i))
        if not candidates:
            break
        candidates.sort(reverse=True)
        drop_i = candidates[0][2]
        out.pop(drop_i)
    return out


def write_samples_rude(rows: list[dict], rejected: list[dict] | None = None) -> Path:
    """SAMPLES_RUDE.md: 4 accepts (prefer r3) + 3 rejects with judge axes."""
    rng = random.Random(7)
    lines = [
        "# SAMPLES_RUDE — mini r2/r3 only",
        "",
        f"Accepted n={len(rows)} · Rejected n={len(rejected or [])}",
        "",
        "## Accepted (4)",
        "",
    ]
    by_r: dict[int, list] = defaultdict(list)
    for ex in rows:
        by_r[_rudeness_of(ex)].append(ex)
    picked: list[dict] = []
    for r, need in ((3, 2), (2, 2)):
        pool = list(by_r.get(r) or [])
        rng.shuffle(pool)
        for ex in pool:
            if len([p for p in picked if _rudeness_of(p) == r]) >= need:
                break
            picked.append(ex)
    for ex in rows:
        if len(picked) >= 4:
            break
        if ex not in picked:
            picked.append(ex)
    for ex in picked[:4]:
        tags = ex.get("tags") or {}
        meta = ex.get("meta") or {}
        j = meta.get("judge") or {}
        lines.extend(
            _format_sample_ex(
                ex,
                header=(
                    f"#### {ex.get('id')} r={_rudeness_of(ex)} prov={tags.get('provoked')} "
                    f"persona={meta.get('persona_id')} tone_bias="
                    f"{(tags.get('relationship') or {}).get('tone_bias')} judge={j}"
                ),
            )
        )
    lines += ["", "## Rejected (3) + judge axes", ""]
    rej = list(rejected or [])

    def _scores(ex: dict) -> dict:
        j = ex.get("judge") or (ex.get("meta") or {}).get("judge") or {}
        return j if isinstance(j, dict) else {}

    scored = [ex for ex in rej if any(isinstance(_scores(ex).get(a), (int, float)) for a in AXES)]
    unscored = [ex for ex in rej if ex not in scored]
    rng.shuffle(scored)
    rng.shuffle(unscored)
    for ex in (scored + unscored)[:3]:
        j = {a: _scores(ex).get(a) for a in AXES}
        rr = str(ex.get("reject_reason") or "")[:200]
        lines.extend(
            _format_sample_ex(
                ex,
                header=f"#### {ex.get('id')} reason={rr!r} scores={j}",
            )
        )
    out = ROOT / "SAMPLES_RUDE.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def merge_extra_harsh_personas(train_p: dict, eval_p: dict) -> tuple[dict, dict]:
    """Inject EXTRA_HARSH_PERSONAS into train bank; persist personas.json."""
    changed = False
    for p in EXTRA_HARSH_PERSONAS:
        pid = p["id"]
        if pid in train_p or pid in eval_p:
            # refresh max_rudeness / system if we already have a stub
            if pid in train_p and train_p[pid].get("max_rudeness") != 3:
                train_p[pid] = {**train_p[pid], **p, "split": "train"}
                changed = True
            continue
        train_p[pid] = {**p, "split": "train", "prod_format": False}
        changed = True
    if changed:
        PERSONAS_PATH.parent.mkdir(parents=True, exist_ok=True)
        PERSONAS_PATH.write_text(
            json.dumps({"train": train_p, "eval": eval_p}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"merged harsh personas → train={len(train_p)}", flush=True)
    return train_p, eval_p


def write_samples(rows: list[dict], rejected: list[dict] | None = None, n_per: int = 5) -> None:
    """Owner report: 10 accepts (3 voice + 3 r2/r3) + 5 rejects with judge axes."""
    rng = random.Random(42)
    lines = [
        "# SAMPLES — dataset_v2 (full / hard gates)",
        "",
        f"Accepted n={len(rows)} · Rejected n={len(rejected or [])}",
        "",
        "## Accepted (10)",
        "",
    ]

    def _mode(ex: dict) -> str:
        return str((ex.get("tags") or {}).get("mode") or (ex.get("meta") or {}).get("mode") or "chat")

    by_r: dict[int, list] = defaultdict(list)
    voice_pool: list[dict] = []
    for ex in rows:
        by_r[_rudeness_of(ex)].append(ex)
        if _mode(ex) == "voice":
            voice_pool.append(ex)
    picked: list[dict] = []
    rng.shuffle(voice_pool)
    for ex in voice_pool:
        if len([p for p in picked if _mode(p) == "voice"]) >= 3:
            break
        picked.append(ex)
    for r, need in ((3, 2), (2, 1), (1, 2), (0, 2)):
        pool = list(by_r.get(r) or [])
        rng.shuffle(pool)
        for ex in pool:
            if ex in picked:
                continue
            if len([p for p in picked if _rudeness_of(p) == r]) >= need:
                break
            if r >= 2 and len([p for p in picked if _rudeness_of(p) >= 2]) >= 3:
                break
            picked.append(ex)
        if len(picked) >= 10:
            break
    for ex in rows:
        if len(picked) >= 10:
            break
        if ex not in picked:
            picked.append(ex)
    for ex in picked[:10]:
        tags = ex.get("tags") or {}
        meta = ex.get("meta") or {}
        j = meta.get("judge") or {}
        lines.extend(
            _format_sample_ex(
                ex,
                header=(
                    f"#### {ex.get('id')} r={_rudeness_of(ex)} mode={_mode(ex)} "
                    f"prov={tags.get('provoked')} path={meta.get('contract_path')} "
                    f"tone_v={meta.get('tone_v')} judge={j}"
                ),
            )
        )

    lines += ["", "## Rejected (5) + judge axes", ""]
    # Prefer rejects that already carry axis scores (hard_judge / post-judge gates)
    rej = list(rejected or [])

    def _rej_scores(ex: dict) -> dict:
        j = ex.get("judge") or (ex.get("meta") or {}).get("judge") or {}
        return j if isinstance(j, dict) else {}

    scored = [ex for ex in rej if any(isinstance(_rej_scores(ex).get(a), (int, float)) for a in AXES)]
    unscored = [ex for ex in rej if ex not in scored]
    rng.shuffle(scored)
    rng.shuffle(unscored)
    pick_rej = (scored + unscored)[:5]
    for ex in pick_rej:
        j = {a: _rej_scores(ex).get(a) for a in AXES}
        rr = str(ex.get("reject_reason") or "")[:200]
        lines.extend(
            _format_sample_ex(
                ex,
                header=f"#### {ex.get('id')} reason={rr!r} scores={j}",
            )
        )
    if not rej:
        lines.append("(none)")
        lines.append("")
    (ROOT / "SAMPLES.md").write_text("\n".join(lines), encoding="utf-8")


def write_judge_md(logs: list[dict]) -> None:
    acc = sum(1 for x in logs if x.get("accepted"))
    rej = len(logs) - acc
    reasons = Counter()
    for x in logs:
        if x.get("accepted"):
            continue
        if x.get("reject_reason"):
            reasons[str(x["reject_reason"])[:100]] += 1
            continue
        for att in x.get("attempts") or []:
            if isinstance(att, dict) and att.get("reject_reason"):
                reasons[str(att["reject_reason"])[:100]] += 1
                break
            if isinstance(att, dict) and att.get("gate_errors"):
                reasons[str(att["gate_errors"][0])[:100]] += 1
                break
            if isinstance(att, dict):
                low = [k for k, v in att.items() if isinstance(v, (int, float)) and v < 4]
                if low:
                    reasons[",".join(low)] += 1
                    break
    (ROOT / "JUDGE.md").write_text(
        "\n".join(
            [
                "# JUDGE (hard, all axes ≥4)",
                f"- accepted: {acc}/{len(logs)} ({acc/max(1,len(logs)):.1%})",
                f"- rejected: {rej}",
                "## Reasons",
                *[f"- {k}: {v}" for k, v in reasons.most_common(30)],
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def write_readme(mode: str) -> None:
    (ROOT / "README.md").write_text(
        f"""# dataset_v2 — Neyra Talk (C3)

Контракт: `CONTRACT.md` — **~85% C1** (future: TURN→STATE→BRAIN→user), **~12–18% C2** (`ask_brain`, query RU).
Hard-judge only (all axes ≥4) → `train.jsonl` / `eval.jsonl`; rejects → `rejected.jsonl`.

User replicas: `[Пользователь {{label}}]: …` (prod). BRAIN FACTS — без «синтетический/демо».
Gen: local OpenCode `opencode-go/deepseek-v4.1-flash`. Judge: `agy` `gemini-4-hydrogen-medium`.
PlusVibe / AIHope / OpenRouter — запрещены для датасета.

```bash
# mini gate-check
/run/media/ebluffy/Games/!Other/!Dev/AIAssist/server/.venv/bin/python build_dataset_v2.py \\
  --mini 30 --workers 2

# full in batches of 500 (resume)
/run/media/ebluffy/Games/!Other/!Dev/AIAssist/server/.venv/bin/python build_dataset_v2.py \\
  --target 3000 --batch-size 500 --resume --workers 2
```

См. `PREP_FULL.md`. Mode: {mode}.
""",
        encoding="utf-8",
    )


def write_loss_mask_demo() -> None:
    """Training helper code only — does not run training."""
    text = '''"""Loss mask for Qwen3.5 Talk FT: learn assistant (+ tool_calls), mask system/tool.

Qwen3.5 jinja inserts empty <think></think> only on the LAST assistant turn.
Options implemented here: (B) render each supervised cut so the trainable
assistant turn is last (slice long dialogs into 2–3 endpoints).
"""

from __future__ import annotations
from typing import Any

IGNORE = -100


def iter_supervised_cuts(messages: list[dict]) -> list[list[dict]]:
    """Each cut ends on an assistant message (text or tool_calls)."""
    cuts = []
    for i, m in enumerate(messages):
        if m.get("role") != "assistant":
            continue
        if not m.get("content") and not m.get("tool_calls"):
            continue
        cuts.append(messages[: i + 1])
    # keep last 3 cuts max for long dialogs
    if len(cuts) > 3:
        cuts = [cuts[0], cuts[len(cuts)//2], cuts[-1]]
    return cuts or [messages]


def build_labels(tokenizer, messages: list[dict], tools=None) -> dict[str, Any]:
    """Return input_ids + labels with IGNORE on non-assistant tokens (approx via segments)."""
    # Practical approach used in many SFT scripts: mask everything before last assistant.
    kwargs = {"tokenize": False, "add_generation_prompt": False}
    if tools:
        full = tokenizer.apply_chat_template(messages, tools=tools, **kwargs)
    else:
        full = tokenizer.apply_chat_template(messages, **kwargs)
    # prefix without last assistant
    prefix_msgs = messages[:-1]
    if tools:
        prefix = tokenizer.apply_chat_template(prefix_msgs, tools=tools, add_generation_prompt=True, tokenize=False)
    else:
        prefix = tokenizer.apply_chat_template(prefix_msgs, add_generation_prompt=True, tokenize=False)
    full_ids = tokenizer(full, add_special_tokens=False)["input_ids"]
    pref_ids = tokenizer(prefix, add_special_tokens=False)["input_ids"]
    labels = [IGNORE] * len(pref_ids) + full_ids[len(pref_ids) :]
    # pad/truncate handled by trainer
    assert len(labels) == len(full_ids)
    return {"input_ids": full_ids, "labels": labels, "prefix_token_len": len(pref_ids)}


def demo_print(tokenizer, example: dict) -> None:
    for cut in iter_supervised_cuts(example["messages"]):
        pack = build_labels(tokenizer, cut, tools=example.get("tools"))
        ids, labels = pack["input_ids"], pack["labels"]
        print("--- cut ---")
        for tid, lab in list(zip(ids, labels))[-40:]:
            tok = tokenizer.decode([tid])
            mark = "LOSS" if lab != IGNORE else "mask"
            print(f"{mark:4} {tok!r}")
'''
    (ROOT / "train_loss_mask.py").write_text(text, encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pilot", type=int, default=0, help="Train jobs (eval=max(20,pilot/10)); legacy")
    ap.add_argument("--mini", type=int, default=0, help="Total dialogs mini-check (train+eval)")
    ap.add_argument("--target", type=int, default=3000)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--batch-size", type=int, default=0, help="Max NEW jobs this run (0=all remaining)")
    ap.add_argument("--resume", action="store_true", help="Skip done job_idx from partial_*/resume_state")
    ap.add_argument(
        "--no-finalize",
        action="store_true",
        help="Skip gates/STATS write (batch mid-run); still checkpoints partials",
    )
    ap.add_argument("--skip-template", action="store_true")
    ap.add_argument("--refresh-personas", action="store_true")
    ap.add_argument(
        "--strict-gates",
        action="store_true",
        help="Even for --mini: strict length_bands + contract_mix (C2 12-18 percent)",
    )
    ap.add_argument(
        "--rude-only",
        action="store_true",
        help="Force r2/r3 only (half/half), harsh personas, provoked+bad relation",
    )
    args = ap.parse_args()

    mini = args.mini > 0
    pilot = args.pilot > 0 and not mini
    rude_only = bool(args.rude_only)
    if mini:
        n_total = args.mini
        n_eval = max(2, n_total // 10)
        n_train = max(1, n_total - n_eval)
        mode = f"mini{n_total}" + ("_rude" if rude_only else "")
        relax_corpus = not args.strict_gates
    elif pilot:
        n_train = args.pilot
        n_eval = max(20, args.pilot // 10)
        mode = f"pilot{args.pilot}"
        relax_corpus = False
    else:
        n_train = int(args.target * 0.9)
        n_eval = 300
        mode = f"full{args.target}"
        relax_corpus = False

    # Always full persona bank (pilot too) — not the old 40/7 resume.
    n_personas_train = 150
    n_personas_eval = 10

    print("loading oc (local opencode) + agy lanes…", flush=True)
    bundle = LLMBundle()
    role_fmt = {k: f"{p}:{m}" for k, (p, m) in bundle.roles.items()}
    print("roles", role_fmt, flush=True)
    for role, (prov, _model) in bundle.roles.items():
        if prov in ROLE_BANNED or prov == "plusvibeapi":
            raise SystemExit(f"dataset_v2: banned provider {prov!r} in role {role}")
        if prov not in ALLOWED_ROLE_PROVIDERS:
            raise SystemExit(f"dataset_v2: only oc+agy allowed, got {prov!r} in {role}")

    need_refresh = args.refresh_personas
    if PERSONAS_PATH.is_file() and not need_refresh:
        data = json.loads(PERSONAS_PATH.read_text(encoding="utf-8"))
        train_p, eval_p = data.get("train") or {}, data.get("eval") or {}
        print(f"cached personas {PERSONAS_PATH} train={len(train_p)} eval={len(eval_p)}", flush=True)
        if len(train_p) < n_personas_train or len(eval_p) < n_personas_eval:
            print(
                f"personas below {n_personas_train}/{n_personas_eval} — regenerating",
                flush=True,
            )
            need_refresh = True
    else:
        train_p, eval_p = {}, {}
        need_refresh = True

    if need_refresh:
        train_p, eval_p = generate_personas(bundle, n_personas_train, n_personas_eval)
    train_p, eval_p = merge_extra_harsh_personas(train_p, eval_p)
    harsh_n = sum(1 for p in train_p.values() if persona_max_rudeness(p) >= 2)
    print(
        f"personas train={len(train_p)} eval={len(eval_p)} harsh_r2plus={harsh_n}",
        flush=True,
    )

    force_train_r: list[int] | None = None
    force_eval_r: list[int] | None = None
    if rude_only:
        if not mini:
            raise SystemExit("--rude-only only with --mini (smoke for r2/r3)")
        # Clean 10×r2 + 10×r3 when mini=20
        if n_total >= 20:
            n_train, n_eval = 20, 0
        cycle_all = [2] * (n_train // 2 + n_train % 2) + [3] * (n_train // 2)
        if n_eval:
            cycle_all = [2] * 10 + [3] * 10
        force_train_r = cycle_all[:n_train]
        force_eval_r = cycle_all[n_train : n_train + n_eval] if n_eval else None
        print(
            f"rude-only: train_r={Counter(force_train_r)} eval_r={Counter(force_eval_r or [])}",
            flush=True,
        )

    train_counts = plan_counts(n_train)
    # eval mix simplified
    if n_eval <= 0:
        eval_counts = {
            "persona_chat": 0,
            "ask_brain_call": 0,
            "boundary_neg": 0,
            "brain_paraphrase": 0,
            "safety": 0,
            "long_context": 0,
            "trap": 0,
        }
    else:
        eval_counts = {
            "persona_chat": int(n_eval * 0.4),
            "ask_brain_call": int(n_eval * 0.17),
            "boundary_neg": int(n_eval * 0.1),
            "brain_paraphrase": int(n_eval * 0.1),
            "safety": int(n_eval * 0.13),
            "long_context": int(n_eval * 0.1),
            "trap": 0,
        }
        eval_counts["trap"] = n_eval - sum(eval_counts.values())

    reply_registry: dict[str, str] = {}
    reply_lock = threading.Lock()
    # Warm pymorphy3 once before worker threads (avoid concurrent dict load).
    morph_ok = _morph() is not None

    train_skip: set[int] = set()
    eval_skip: set[int] = set()
    prior_train: list[dict] = []
    prior_eval: list[dict] = []
    prior_train_logs: list[dict] = []
    prior_eval_logs: list[dict] = []
    prior_train_rej: list[dict] = []
    prior_eval_rej: list[dict] = []
    if args.resume:
        prior_train = _load_jsonl(ROOT / "logs" / "partial_train_accepted.jsonl")
        prior_eval = _load_jsonl(ROOT / "logs" / "partial_eval_accepted.jsonl")
        prior_train_rej = _load_jsonl(ROOT / "logs" / "partial_train_rejected.jsonl")
        prior_eval_rej = _load_jsonl(ROOT / "logs" / "partial_eval_rejected.jsonl")
        prior_train_logs = _load_jsonl(JUDGE_LOG / "train_judge.jsonl")
        prior_eval_logs = _load_jsonl(JUDGE_LOG / "eval_judge.jsonl")
        for row in prior_train + prior_train_rej:
            ji = _job_idx_from_row(row)
            if ji is not None:
                train_skip.add(ji)
        for row in prior_eval + prior_eval_rej:
            ji = _job_idx_from_row(row)
            if ji is not None:
                eval_skip.add(ji)
        if RESUME_STATE.is_file():
            try:
                st = json.loads(RESUME_STATE.read_text(encoding="utf-8"))
                train_skip |= set(st.get("train_done") or [])
                eval_skip |= set(st.get("eval_done") or [])
            except Exception as e:
                print(f"WARNING: resume_state read failed: {e}", flush=True)
        print(
            f"resume: train_skip={len(train_skip)} eval_skip={len(eval_skip)} "
            f"prior_accept={len(prior_train)+len(prior_eval)}",
            flush=True,
        )

    batch_size = args.batch_size if args.batch_size > 0 else 0
    print(
        f"starting gen mode={mode} train_jobs≈{sum(train_counts.values())} "
        f"eval_jobs≈{sum(eval_counts.values())} workers={args.workers} "
        f"morph={morph_ok} batch_size={batch_size or 'all'} resume={args.resume}",
        flush=True,
    )
    try:
        train_rows, train_logs, train_rej, train_done = generate_split(
            bundle,
            train_p,
            train_counts,
            split="train",
            seed=7,
            workers=args.workers,
            reply_registry=reply_registry,
            reply_lock=reply_lock,
            skip_idxs=train_skip,
            batch_size=batch_size,
            prior_rows=prior_train if args.resume else None,
            prior_logs=prior_train_logs if args.resume else None,
            prior_rejected=prior_train_rej if args.resume else None,
            force_rudeness_cycle=force_train_r,
        )
        # Eval batch: if batch-size set, only run eval when train plan exhausted OR mini/pilot
        train_plan_n = sum(train_counts.values())
        train_remaining = train_plan_n - len(train_done)
        run_eval = (n_eval > 0) and (mini or pilot or batch_size == 0 or train_remaining <= 0)
        if run_eval:
            eval_batch = 0 if (mini or pilot or batch_size == 0) else batch_size
            eval_rows, eval_logs, eval_rej, eval_done = generate_split(
                bundle,
                eval_p if not rude_only else train_p,
                eval_counts,
                split="eval",
                seed=99,
                workers=max(2, args.workers // 2),
                reply_registry=reply_registry,
                reply_lock=reply_lock,
                skip_idxs=eval_skip,
                batch_size=eval_batch,
                prior_rows=prior_eval if args.resume else None,
                prior_logs=prior_eval_logs if args.resume else None,
                prior_rejected=prior_eval_rej if args.resume else None,
                force_rudeness_cycle=force_eval_r,
            )
        else:
            eval_rows, eval_logs, eval_rej = prior_eval, prior_eval_logs, prior_eval_rej
            eval_done = set(eval_skip)
            if n_eval <= 0:
                print("eval skipped (n_eval=0)", flush=True)
            else:
                print(
                    f"eval deferred (train_remaining={train_remaining}); use --resume until train done",
                    flush=True,
                )
    except Exception as e:
        print("STOP: gen/judge provider failure —", e, flush=True)
        return 2

    _write_resume_state(
        train_done=train_done,
        eval_done=eval_done,
        target_train=n_train,
        target_eval=n_eval,
        batch_size=batch_size,
    )

    all_logs = train_logs + eval_logs
    all_rejected = train_rej + eval_rej

    # top-up if judge rejected too many
    if len(train_rows) < int(n_train * 0.7) and (mini or pilot or batch_size == 0):
        print("WARNING: low accept rate", len(train_rows), "/", n_train)

    all_personas = {**train_p, **eval_p}

    plan_done = len(train_done) >= n_train and len(eval_done) >= n_eval
    finalize = (not args.no_finalize) and (mini or pilot or batch_size == 0 or plan_done)
    if not finalize:
        usage = USAGE.as_dict()
        # This-batch metrics (exclude resume priors)
        new_acc_rows = [
            r
            for r in train_rows
            if (_job_idx_from_row(r) is None) or (_job_idx_from_row(r) not in train_skip)
        ]
        new_rej_rows = [
            r
            for r in train_rej
            if (_job_idx_from_row(r) is None) or (_job_idx_from_row(r) not in train_skip)
        ]
        # Entity diversity: no name/company >3% of THIS batch accepts (downsample).
        if new_acc_rows:
            before_ent_n = len(new_acc_rows)
            kept_new, drop_ent = downsample_entity_freq(
                new_acc_rows, max_share=0.03, rng=random.Random(42 + len(train_done))
            )
            if drop_ent:
                new_ids = {x.get("id") for x in new_acc_rows}
                prior_acc = [r for r in train_rows if r.get("id") not in new_ids]
                train_rows = prior_acc + kept_new
                for d in drop_ent:
                    train_rej.append(d)
                all_rejected = train_rej + eval_rej
                new_acc_rows = kept_new
                new_rej_rows = new_rej_rows + drop_ent
                print(
                    f"entity downsample this_batch {before_ent_n}→{len(kept_new)} "
                    f"(drop={len(drop_ent)})",
                    flush=True,
                )
                write_jsonl(ROOT / "logs" / "partial_train_accepted.jsonl", train_rows)
                write_jsonl(ROOT / "logs" / "partial_train_rejected.jsonl", train_rej)
        batch_jobs_n = len(new_acc_rows) + len(new_rej_rows)
        batch_accept_rate = len(new_acc_rows) / max(1, batch_jobs_n)
        r23 = sum(1 for r in new_acc_rows if _rudeness_of(r) >= 2)
        r23_share = r23 / max(1, len(new_acc_rows))
        mode_c = Counter(
            str((r.get("tags") or {}).get("mode") or (r.get("meta") or {}).get("mode") or "chat")
            for r in new_acc_rows
        )
        print(
            f"BATCH CHECKPOINT — accept={len(train_rows)+len(eval_rows)} "
            f"reject={len(all_rejected)} train_done={len(train_done)}/{n_train} "
            f"eval_done={len(eval_done)}/{n_eval}. Re-run with --resume; gates on finalize.",
            flush=True,
        )
        print(
            f"BATCH THIS_RUN jobs={batch_jobs_n} accept={len(new_acc_rows)} "
            f"rate={batch_accept_rate:.1%} r2+r3={r23}/{len(new_acc_rows)} ({r23_share:.1%}) "
            f"voice={mode_c.get('voice',0)} chat={mode_c.get('chat',0)}",
            flush=True,
        )
        print(f"BATCH USAGE {json.dumps(usage, ensure_ascii=False)}", flush=True)
        write_jsonl(OUT_TRAIN, train_rows)
        write_jsonl(OUT_EVAL, eval_rows)
        write_jsonl(OUT_REJECTED, all_rejected)
        # STATS after every batch (partial corpus; advisory gates)
        adv: dict[str, Any] = {}
        try:
            personas = {**train_p, **eval_p}
            if not args.skip_template and (train_rows or eval_rows):
                adv["qwen_template"] = apply_chat_template_check(
                    (train_rows + eval_rows)[:40], ROOT / "_qwen_chat_template.jinja"
                )
            adv.update(
                validate_corpus(
                    train_rows + eval_rows,
                    personas,
                    split_train=train_rows,
                    split_eval=eval_rows or train_rows[:1],
                    relax_corpus=False,
                )
            )
            failed = [k for k, v in adv.items() if isinstance(v, dict) and v.get("status") == "FAIL"]
            print(
                f"BATCH GATES advisory={'FAIL:'+','.join(failed) if failed else 'PASS'} "
                f"{json.dumps(adv, ensure_ascii=False)[:4000]}",
                flush=True,
            )
        except BuildGateError as e:
            print(f"BATCH GATES advisory=FAIL {e.gate}: {e.detail[:4000]}", flush=True)
            try:
                adv.update(json.loads(e.detail))
            except Exception:
                adv[e.gate] = {"status": "FAIL", "detail": e.detail[:500]}
        except Exception as e:
            print(f"BATCH GATES advisory=ERROR {e}", flush=True)
            adv["runtime"] = {"status": "FAIL", "detail": str(e)[:300]}
        write_stats(
            train_rows + eval_rows,
            adv,
            usage,
            all_personas,
            roles=bundle.roles,
            logs=all_logs,
            rejected=all_rejected,
            n_jobs=len(all_logs),
            target_train=n_train,
            target_eval=n_eval,
        )
        # Pause rules for full run
        if batch_jobs_n > 0 and (batch_accept_rate < 0.35 or r23_share < 0.12):
            print(
                f"PAUSE: batch accept={batch_accept_rate:.1%} (<35%) or "
                f"r2+r3={r23_share:.1%} (<12%). Stop before next batch.",
                flush=True,
            )
            return 3
        return 0

    # eval_leak → drop/regen until user_exact==0 and user_8gram==0
    if eval_rows:
        try:
            eval_rows, all_logs, all_rejected = scrub_eval_leak(
                bundle,
                train_rows,
                eval_rows,
                eval_p if not rude_only else train_p,
                eval_counts,
                rejected=all_rejected,
                logs=all_logs,
                workers=max(2, args.workers // 2),
                reply_registry=reply_registry,
                reply_lock=reply_lock,
            )
        except Exception as e:
            print("WARNING: eval_leak scrub failed —", e, flush=True)
    else:
        print("eval_leak scrub skipped (no eval rows)", flush=True)

    # Length downsample: 26–60 share ≤25% (strict; do not relax threshold)
    before_n = len(train_rows)
    train_rows = downsample_length_bands(train_rows, random.Random(42), max_long=0.25)
    if len(train_rows) != before_n:
        print(
            f"length downsample train {before_n}→{len(train_rows)} (26–60≤25%)",
            flush=True,
        )

    before_ent = len(train_rows)
    train_rows, drop_ent_final = downsample_entity_freq(
        train_rows, max_share=0.03, rng=random.Random(43)
    )
    if drop_ent_final:
        all_rejected = list(all_rejected) + drop_ent_final
        print(
            f"entity downsample finalize {before_ent}→{len(train_rows)} "
            f"(drop={len(drop_ent_final)})",
            flush=True,
        )

    # C2 share downsample into 12–18% (drop surplus C2; never invent)
    before_mix = len(train_rows) + len(eval_rows)
    mixed = downsample_contract_mix(
        train_rows + eval_rows, random.Random(43), lo=0.12, hi=0.18
    )
    train_rows = [ex for ex in mixed if (ex.get("split") or "train") == "train"]
    eval_rows = [ex for ex in mixed if ex.get("split") == "eval"]
    if len(mixed) != before_mix:
        print(
            f"contract_mix downsample {before_mix}→{len(mixed)} (C2 12–18%)",
            flush=True,
        )

    write_jsonl(OUT_TRAIN, train_rows)
    write_jsonl(OUT_EVAL, eval_rows)
    write_jsonl(OUT_REJECTED, all_rejected)
    write_samples(train_rows + eval_rows, all_rejected)
    if rude_only:
        rude_path = write_samples_rude(train_rows + eval_rows, all_rejected)
        print(f"wrote {rude_path}", flush=True)
    write_judge_md(all_logs)
    write_loss_mask_demo()
    write_readme(mode=mode)

    gates: dict[str, Any] = {}
    gate_status = "PASS"

    def _absorb_gate_error(e: BuildGateError) -> None:
        nonlocal gate_status
        gate_status = "FAIL"
        try:
            detail_obj = json.loads(e.detail)
        except Exception:
            gates[e.gate] = {"status": "FAIL", "detail": e.detail}
            return
        if not isinstance(detail_obj, dict):
            gates[e.gate] = {"status": "FAIL", "detail": e.detail}
            return
        nested = {k: v for k, v in detail_obj.items() if isinstance(v, dict) and "status" in v}
        if nested and "status" not in detail_obj:
            gates.update(nested)
        elif nested:
            gates.update(detail_obj)
        else:
            gates[e.gate] = detail_obj if detail_obj.get("status") else {"status": "FAIL", **detail_obj}

    if not args.skip_template:
        try:
            gates["qwen_template"] = apply_chat_template_check(
                train_rows + eval_rows, ROOT / "_qwen_chat_template.jinja"
            )
        except BuildGateError as e:
            _absorb_gate_error(e)
            print("GATE FAIL", e, flush=True)
        except Exception as e:
            gate_status = "FAIL"
            gates["qwen_template"] = {"status": "FAIL", "detail": f"{e.__class__.__name__}: {e}"[:500]}
            print("GATE FAIL runtime qwen_template", e, flush=True)

    try:
        gates.update(
            validate_corpus(
                train_rows + eval_rows,
                all_personas,
                split_train=train_rows,
                split_eval=eval_rows,
                relax_corpus=relax_corpus,
            )
        )
    except BuildGateError as e:
        _absorb_gate_error(e)
        print("GATE FAIL", e, flush=True)
    except Exception as e:
        gate_status = "FAIL"
        gates["runtime"] = {"status": "FAIL", "detail": f"{e.__class__.__name__}: {e}"[:500]}
        print("GATE FAIL runtime", e, flush=True)

    if any(v.get("status") == "FAIL" for v in gates.values()):
        gate_status = "FAIL"

    full_train_target = int(args.target * 0.9)
    full_eval_target = 300
    write_stats(
        train_rows + eval_rows,
        gates,
        USAGE.as_dict(),
        all_personas,
        roles=bundle.roles,
        logs=all_logs,
        rejected=all_rejected,
        n_jobs=len(all_logs),
        target_train=full_train_target,
        target_eval=full_eval_target,
    )
    print("roles", role_fmt)
    print("usage", USAGE.as_dict())
    print(
        "wrote",
        OUT_TRAIN,
        OUT_EVAL,
        OUT_REJECTED,
        f"accept={len(train_rows)+len(eval_rows)} reject={len(all_rejected)} gate={gate_status}",
        flush=True,
    )
    if mini:
        print(f"MINI{args.mini} DONE — gate={gate_status}")
    elif pilot:
        print("PILOT DONE — stop before full run as requested")
    elif plan_done:
        print("FULL PLAN DONE — gates finalized")
    return 0 if gate_status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
