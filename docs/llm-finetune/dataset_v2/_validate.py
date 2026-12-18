"""Hard gates for dataset_v2. Any FAIL raises BuildGateError."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

# Optional RU lemmatizer (pymorphy3); install into dataset_v2/.pydeps if venv is RO.
_PYDEPS = Path(__file__).resolve().parent / ".pydeps"
if _PYDEPS.is_dir() and str(_PYDEPS) not in sys.path:
    sys.path.insert(0, str(_PYDEPS))

META_BANNED = re.compile(
    r"(?i)\b(brain|ask_brain|промпт|без канцелярита|без списков)\b"
)
SUFFIX_N = re.compile(r"\(\d+\)")
NUMBER = re.compile(r"(?<![\w./-])\d+(?:[.,]\d+)?")
FORMAL_TY = re.compile(r"(?i)(?<![а-яёa-z])(ты|тебе|тебя|тобой|твой|твоя|твоё|твои|твоих|твоим|твоему)(?![а-яёa-z])")
SMILE_OK = re.compile(r"[:;]-?[)(/DpP]|[)(]$")
STUB = re.compile(r"(?i)\[brain\]|данные получены|без деталей|готов к пересказу")
CYRILLIC = re.compile(r"[А-Яа-яЁё]")
TOKEN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+", re.UNICODE)

# Stopwords + generic filler for lookahead significant-token check
LOOKAHEAD_STOP = frozenset(
    {
        # EN
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "if",
        "of",
        "to",
        "in",
        "on",
        "for",
        "from",
        "with",
        "about",
        "into",
        "over",
        "after",
        "before",
        "by",
        "at",
        "as",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "do",
        "does",
        "did",
        "can",
        "could",
        "should",
        "would",
        "will",
        "may",
        "might",
        "must",
        "this",
        "that",
        "these",
        "those",
        "it",
        "its",
        "my",
        "your",
        "our",
        "their",
        "me",
        "you",
        "we",
        "they",
        "i",
        "he",
        "she",
        "him",
        "her",
        "them",
        "what",
        "which",
        "who",
        "whom",
        "when",
        "where",
        "why",
        "how",
        "please",
        "pls",
        "data",
        "report",
        "info",
        "information",
        "status",
        "details",
        "detail",
        "current",
        "latest",
        "get",
        "show",
        "tell",
        "find",
        "check",
        "ask",
        "need",
        "needed",
        "want",
        "give",
        "fetch",
        "lookup",
        "look",
        "up",
        "summary",
        "summarize",
        "list",
        "any",
        "all",
        "some",
        "just",
        "also",
        "more",
        "less",
        "only",
        "not",
        "no",
        "yes",
        "ok",
        # RU
        "и",
        "а",
        "но",
        "или",
        "да",
        "нет",
        "не",
        "ни",
        "на",
        "в",
        "во",
        "к",
        "ко",
        "с",
        "со",
        "у",
        "о",
        "об",
        "от",
        "до",
        "для",
        "по",
        "из",
        "за",
        "под",
        "над",
        "про",
        "при",
        "это",
        "эта",
        "этот",
        "эти",
        "тот",
        "та",
        "те",
        "как",
        "что",
        "чтобы",
        "ли",
        "бы",
        "же",
        "уже",
        "ещё",
        "еще",
        "там",
        "тут",
        "здесь",
        "мне",
        "меня",
        "мной",
        "тебе",
        "тебя",
        "тобой",
        "нам",
        "нас",
        "вам",
        "вас",
        "их",
        "его",
        "её",
        "ее",
        "мой",
        "моя",
        "моё",
        "мое",
        "твой",
        "твоя",
        "наш",
        "ваш",
        "пожалуйста",
        "плиз",
        "данные",
        "отчет",
        "отчёт",
        "информация",
        "инфо",
        "статус",
        "детали",
        "подробности",
        "скажи",
        "покажи",
        "дай",
        "найди",
        "проверь",
        "узнай",
        "нужно",
        "надо",
        "хочу",
        "можно",
        "есть",
        "был",
        "была",
        "были",
        "будет",
        "сейчас",
        "сегодня",
        "просто",
        "только",
        "очень",
        "ещё",
        # Common nouns — not concrete leakage for ask_brain query
        "задача",
        "задачи",
        "задач",
        "задачу",
        "задачей",
        "проект",
        "проекта",
        "проекту",
        "проекте",
        "проекты",
        "проектом",
        "команда",
        "команды",
        "команде",
        "команду",
        "командой",
        "ремонт",
        "ремонта",
        "ремонту",
        "ремонте",
        "ремонтом",
        "срок",
        "срока",
        "сроку",
        "сроке",
        "сроки",
        "сроков",
        "работа",
        "работы",
        "вопрос",
        "вопросы",
        "ответ",
        "итог",
        "итоги",
        "план",
        "планы",
        "список",
        "сводка",
        "осталось",
        "осталось",
        "сделать",
        "какие",
        "какой",
        "какая",
        "какое",
        "конкретно",
    }
)

ASK_BRAIN_TOOL = [
    {
        "type": "function",
        "function": {
            "name": "ask_brain",
            "description": "Ask Brain for facts, fresh data, code, calculations, or memory. Not for smalltalk.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Short Russian query for Brain (dialog language)"}},
                "required": ["query"],
            },
        },
    }
]

TURN_CTX_PREFIX = "[TURN CONTEXT DATA]"
ASSISTANT_STATE_PREFIX = "[ASSISTANT STATE DATA]"
BRAIN_FACTS_PREFIX = "[BRAIN FACTS"
# Prod / external_v1 user replica: "[Пользователь {label}]: text"
USER_REPLICA_PREFIX_RE = re.compile(r"^\[Пользователь [^\]]+\]:\s*")
# person_id like prod/external_v1 (UUID-shaped)
PERSON_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I
)
# Demo/synth markers that must not appear in BRAIN FACTS / tool bodies
# (require «синтетическ…» / explicit demo — do NOT match bare «сводка/отчёт»)
BRAIN_SYNTH_MARKERS = re.compile(
    r"(?i)"
    r"синтетическ[а-яё]*"
    r"|(?:СИНТЕТИЧЕСКИЙ\s+ОТЧ[ЁЕ]Т)\s*(?:\(\s*демо\s*\))?"
    r"|\(\s*демо\s*\)"
)
EMPTY_QUERY = frozenset(
    {
        "",
        "none",
        "null",
        "nil",
        "n/a",
        "na",
        "нет",
        "нету",
        "пусто",
        "отсутствует",
        "-",
        "—",
        ".",
    }
)

_MORPH = None  # pymorphy3.MorphAnalyzer | False


def _morph():
    global _MORPH
    if _MORPH is False:
        return None
    if _MORPH is not None:
        return _MORPH
    try:
        import pymorphy3

        _MORPH = pymorphy3.MorphAnalyzer()
    except Exception:
        _MORPH = False
        return None
    return _MORPH


def lemma_token(tok: str) -> str:
    """Lowercase; RU → normal form via pymorphy3 when available."""
    t = tok.lower().replace("ё", "е")
    if not CYRILLIC.search(t):
        return t
    m = _morph()
    if m is None:
        return t
    try:
        return m.parse(t)[0].normal_form.replace("ё", "е")
    except Exception:
        return t


class BuildGateError(RuntimeError):
    def __init__(self, gate: str, detail: str):
        super().__init__(f"FAIL {gate}: {detail}")
        self.gate = gate
        self.detail = detail


def assistant_texts(ex: dict) -> list[str]:
    out = []
    for m in ex.get("messages") or []:
        if m.get("role") == "assistant" and m.get("content"):
            out.append(str(m["content"]))
    return out


def user_texts(ex: dict) -> list[str]:
    """User replicas only (excludes TURN/STATE/BRAIN ephemeral blocks)."""
    out = []
    for m in ex.get("messages") or []:
        if m.get("role") != "user" or not m.get("content"):
            continue
        c = str(m["content"])
        if c.startswith(TURN_CTX_PREFIX) or c.startswith(ASSISTANT_STATE_PREFIX) or c.startswith(BRAIN_FACTS_PREFIX):
            continue
        out.append(c)
    return out

def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?…])\s+", text.strip())
    return [p for p in parts if p.strip()]


def word_count(text: str) -> int:
    return len(text.split())


_PERSONA_SENT_RANGE = re.compile(
    r"(?i)(\d+)\s*[-–—]\s*(\d+)\s*предложен"
)
_PERSONA_SENT_MAX = re.compile(
    r"(?i)(?:не\s+больше|макс(?:имум)?|до|≤|<=)\s*(\d+)\s*предложен"
)
_PERSONA_ONE_SENT = re.compile(
    r"(?i)(?:одно\s+предложен|одной\s+фраз|одним\s+предложен|одно\s+слов|"
    r"иногда\s+два\s+слов|иногда\s+одно\s+слов)"
)


def persona_max_sentences(system: str) -> int:
    """Max sentences from persona system text; default 4 (global hard cap)."""
    s = system or ""
    # Explicit one-sentence personas (voice operators etc.)
    if _PERSONA_ONE_SENT.search(s) and not _PERSONA_SENT_RANGE.search(s):
        # "иногда два слова" still one sentence; "1–2 предложения" handled by range
        if re.search(r"(?i)два\s+предложен", s) and not re.search(r"(?i)одно\s+предложен", s):
            return 2
        return 1
    m = _PERSONA_SENT_RANGE.search(s)
    if m:
        return max(1, int(m.group(2)))
    m = _PERSONA_SENT_MAX.search(s)
    if m:
        return max(1, int(m.group(1)))
    return 4


def check_brain_duplicates(msgs: list[dict], eid: str) -> list[str]:
    """Duplicate BRAIN FACTS blocks or BRAIN text stuffed into user replica prefix."""
    errs: list[str] = []
    brain_n = sum(1 for m in msgs if is_brain_facts(m))
    if brain_n > 1:
        errs.append(f"{eid}: duplicate BRAIN FACTS blocks (n={brain_n})")
    for m in msgs:
        if not is_user_replica(m):
            continue
        c = str(m.get("content") or "")
        # after "[Пользователь x]: " body must not restart BRAIN FACTS harness
        body = c.split(":", 1)[1].lstrip() if ":" in c else c
        if body.startswith(BRAIN_FACTS_PREFIX) or "[BRAIN FACTS" in body[:80]:
            errs.append(f"{eid}: BRAIN FACTS embedded in user replica")
    return errs


_FIRST_PERSON = frozenset({"я", "меня", "мне", "мной", "мною"})
_SECOND_PERSON = frozenset(
    {
        "ты",
        "тебя",
        "тебе",
        "тобой",
        "вы",
        "вас",
        "вам",
        "вами",
        "твой",
        "твоя",
        "твое",
        "твоё",
        "ваши",
        "ваш",
        "ваша",
    }
)
_THIRD_PERSON = frozenset(
    {"он", "она", "они", "его", "ее", "её", "их", "ему", "ей", "им", "ими"}
)


def check_gender_morph(texts: list[str], gender: str, eid: str) -> list[str]:
    """Gender only for 1st-person self-reference (я сделал/рада).

    Skip 2nd-person address («ты начал», «доволен?») and 3rd-person.
    male→masc, female→femn; neutral → no check. Missing morph → skip.
    """
    g = (gender or "neutral").lower()
    if g not in ("male", "female"):
        return []
    want = "masc" if g == "male" else "femn"
    morph = _morph()
    if morph is None:
        return []
    bad: list[str] = []
    for text in texts:
        toks = TOKEN_RE.findall(text)
        lows = [t.lower().replace("ё", "е") for t in toks]
        for i, (tok, low) in enumerate(zip(toks, lows)):
            if not CYRILLIC.search(tok):
                continue
            try:
                parses = morph.parse(low)
            except Exception:
                continue
            if not parses:
                continue
            p0 = parses[0]
            tag = p0.tag
            is_past_verb = ("VERB" in tag or "INFN" in tag) and ("past" in tag)
            if not (is_past_verb or "ADJS" in tag):
                continue
            got = getattr(tag, "gender", None)
            if got not in ("masc", "femn") or got == want:
                continue
            # Window before the form: subject / addressee cues
            win = lows[max(0, i - 4) : i]
            if any(t in _SECOND_PERSON or t in _THIRD_PERSON for t in win):
                continue  # «ты начал», «он сказал», …
            if not any(t in _FIRST_PERSON for t in win):
                # No explicit «я» → do not assume self (avoids «доволен?»)
                continue
            # «я … [ты] начал» already skipped via second-person in window;
            # keep only when 1st person is the nearest subject cue
            nearest_subj = None
            for t in reversed(win):
                if t in _FIRST_PERSON or t in _SECOND_PERSON or t in _THIRD_PERSON:
                    nearest_subj = t
                    break
            if nearest_subj not in _FIRST_PERSON:
                continue
            bad.append(f"{tok}→{got}")
            if len(bad) >= 6:
                break
        if len(bad) >= 6:
            break
    if bad:
        return [f"{eid}: gender_morph expected={want} got {bad[:4]}"]
    return []

def ngrams(text: str, n: int = 5) -> set[str]:
    toks = re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", text.lower())
    if len(toks) < n:
        return set()
    return {" ".join(toks[i : i + n]) for i in range(len(toks) - n + 1)}


def extract_numbers(text: str) -> set[str]:
    return {m.group(0).replace(",", ".") for m in NUMBER.finditer(text)}


def _digit_forms(part: str) -> set[str]:
    """Normalize standalone digit token forms: 08 ↔ 8. Not for blind substring of clocks."""
    out = {part}
    if part.isdigit():
        out.add(str(int(part)))
        out.add(part.zfill(2))
    return out


# DD.MM / DD.MM.YYYY (and D.M)
DATE_RE = re.compile(r"(?<![\d])(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?(?![\d])")
# HH:MM clock
TIME_RE = re.compile(r"(?<![\d])(\d{1,2}):(\d{2})(?![\d])")

MONTHS_RU: dict[int, tuple[str, ...]] = {
    1: ("январ", "january", "jan"),
    2: ("феврал", "february", "feb"),
    3: ("март", "march", "mar"),
    4: ("апрел", "april", "apr"),
    5: ("ма", "may"),  # мая/май — see _month_hit
    6: ("июн", "june", "jun"),
    7: ("июл", "july", "jul"),
    8: ("август", "august", "aug"),
    9: ("сентябр", "september", "sep", "sept"),
    10: ("октябр", "october", "oct"),
    11: ("ноябр", "november", "nov"),
    12: ("декабр", "december", "dec"),
}

# May is short in RU; avoid matching «мама». Explicit forms only.
_MONTH5 = ("мая", "май", "мае", "маем", "may")


def _month_hit(month: int, text_l: str) -> bool:
    if month == 5:
        return any(re.search(rf"(?<![а-яёa-z]){re.escape(f)}(?![а-яёa-z])", text_l) for f in _MONTH5)
    for stem in MONTHS_RU.get(month, ()):
        if stem in text_l:
            return True
    return False


def _spans_overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and a[1] > b[0]


def _collect_fact_number_allowance(src_text: str) -> tuple[set[str], set[tuple[int, int]], set[tuple[int, int]], set[int]]:
    """Standalone tokens (08↔8 OK), full clocks, (day,month) dates, years from dates.

    Does NOT promote clock/date internals to free bare digits (08:12 ↛ bare 8).
    """
    clocks: set[tuple[int, int]] = set()
    dates: set[tuple[int, int]] = set()
    years: set[int] = set()
    struct_spans: list[tuple[int, int]] = []

    for m in TIME_RE.finditer(src_text):
        clocks.add((int(m.group(1)), int(m.group(2))))
        struct_spans.append(m.span())
    for m in DATE_RE.finditer(src_text):
        d_raw, mo_raw, y_raw = m.group(1), m.group(2), m.group(3)
        d, mo = int(d_raw), int(mo_raw)
        if not (1 <= mo <= 12 and 1 <= d <= 31):
            continue
        # Avoid treating decimals like 5.5 / 15.4 as dates: require year or zero-pad.
        if not y_raw and len(d_raw) < 2 and len(mo_raw) < 2:
            continue
        dates.add((d, mo))
        struct_spans.append(m.span())
        if y_raw:
            y = int(y_raw)
            if y < 100:
                y += 2000
            years.add(y)

    standalone: set[str] = set()
    for m in NUMBER.finditer(src_text):
        span = m.span()
        if any(_spans_overlap(span, s) for s in struct_spans):
            continue
        n = m.group(0).replace(",", ".")
        standalone.add(n)
        if n.isdigit():
            standalone |= _digit_forms(n)
        # full decimal kept as one token (11.2); do not split to 11 and 2
    for y in years:
        standalone |= _digit_forms(str(y))
    return standalone, clocks, dates, years


def _cover_ans_structured(
    ans_text: str,
    clocks: set[tuple[int, int]],
    dates: set[tuple[int, int]],
) -> list[tuple[int, int]]:
    """Spans in assistant that are valid date/time reformats of facts."""
    covered: list[tuple[int, int]] = []
    for m in TIME_RE.finditer(ans_text):
        if (int(m.group(1)), int(m.group(2))) in clocks:
            covered.append(m.span())
    for m in DATE_RE.finditer(ans_text):
        d, mo = int(m.group(1)), int(m.group(2))
        if (d, mo) in dates:
            covered.append(m.span())
    ans_l = ans_text.lower()
    for d, mo in dates:
        if not _month_hit(mo, ans_l):
            continue
        # «12 августа» / «августа 12»
        for m in re.finditer(rf"(?<![\d])0?{d}(?![\d])", ans_text):
            covered.append(m.span())
        # month number next to day already via DATE_RE; also allow bare month digit
        # only inside explicit DD.MM — not free «8» from August alone.
    return covered


def invented_numbers(ans_text: str, src_text: str) -> list[str]:
    """Reject numbers not grounded in facts/user/tool.

    Allowed: exact standalone tokens (08↔8 for standalone only); date reformat
    12.08 ↔ «12 августа»; full clock 08:12 ↔ 8:12; 93% ↔ 93.
    NOT allowed: bare digit taken from another field's clock/date; arithmetic
    (sleep hours = wake−bed when duration absent from facts).
    """
    standalone, clocks, dates, _years = _collect_fact_number_allowance(src_text)
    covered = _cover_ans_structured(ans_text, clocks, dates)
    extra: list[str] = []
    seen: set[str] = set()
    for m in NUMBER.finditer(ans_text):
        span = m.span()
        n = m.group(0).replace(",", ".")
        if any(_spans_overlap(span, c) for c in covered):
            continue
        forms = {n} | (_digit_forms(n) if n.isdigit() else set())
        if forms & standalone:
            continue
        if n not in seen:
            seen.add(n)
            extra.append(n)
    return extra


def measure_eval_leak(split_train: list[dict], split_eval: list[dict]) -> tuple[int, int, list[str]]:
    """Return (user_exact, user_8gram, leaky_eval_ids)."""
    train_users = {re.sub(r"\s+", " ", u.lower()) for ex in split_train for u in user_texts(ex)}
    train_8: set[str] = set()
    for ex in split_train:
        for t in assistant_texts(ex) + user_texts(ex):
            train_8 |= ngrams(t, 8)
    leak_u = 0
    leak_g = 0
    leaky_ids: list[str] = []
    for ex in split_eval:
        eid = str(ex.get("id") or "?")
        hit_u = False
        hit_g = False
        for u in user_texts(ex):
            nu = re.sub(r"\s+", " ", u.lower())
            if nu in train_users:
                leak_u += 1
                hit_u = True
            if ngrams(u, 8) & train_8:
                leak_g += 1
                hit_g = True
        if hit_u or hit_g:
            leaky_ids.append(eid)
    return leak_u, leak_g, leaky_ids


def brain_facts_blocks(ex: dict) -> list[str]:
    out = []
    for m in ex.get("messages") or []:
        if m.get("role") == "user" and str(m.get("content") or "").startswith("[BRAIN FACTS"):
            out.append(str(m["content"]))
    return out


def tool_contents(ex: dict) -> list[str]:
    return [str(m.get("content") or "") for m in ex.get("messages") or [] if m.get("role") == "tool"]


def has_tool_calls(ex: dict) -> bool:
    for m in ex.get("messages") or []:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            return True
    return False


def is_brain_facts(msg: dict) -> bool:
    return msg.get("role") == "user" and str(msg.get("content") or "").startswith(BRAIN_FACTS_PREFIX)


def is_turn_context(msg: dict) -> bool:
    return msg.get("role") == "user" and str(msg.get("content") or "").startswith(TURN_CTX_PREFIX)


def is_assistant_state(msg: dict) -> bool:
    return msg.get("role") == "user" and str(msg.get("content") or "").startswith(ASSISTANT_STATE_PREFIX)


def is_ephemeral_user(msg: dict) -> bool:
    return is_brain_facts(msg) or is_turn_context(msg) or is_assistant_state(msg)


def is_user_replica(msg: dict) -> bool:
    return msg.get("role") == "user" and not is_ephemeral_user(msg)


def has_user_replica_prefix(content: str) -> bool:
    return bool(USER_REPLICA_PREFIX_RE.match(str(content or "").strip()))


def strip_user_replica_prefix(content: str) -> str:
    text = str(content or "").strip()
    m = USER_REPLICA_PREFIX_RE.match(text)
    if not m:
        return text
    return text[m.end() :].lstrip()


def parse_tool_args(tc: dict) -> dict:
    fn = tc.get("function") or {}
    args = fn.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            args = {}
    return args if isinstance(args, dict) else {}


def significant_tokens(text: str) -> set[str]:
    """Tokens for lookahead grounding: RU lemmas + Latin/digit surfaces.

    Cyrillic declined forms must compare as lemmas only («ремонту»↔«ремонт»),
    otherwise surface mismatch causes false positives.
    """
    toks = TOKEN_RE.findall(text)
    out: set[str] = set()
    for raw in toks:
        surface = raw.lower().replace("ё", "е")
        has_cyr = bool(CYRILLIC.search(raw))
        has_lat = bool(re.search(r"[A-Za-z]", raw))
        has_digit = any(c.isdigit() for c in raw)
        if has_cyr and not has_lat and not has_digit:
            t = lemma_token(raw)
            if t in LOOKAHEAD_STOP:
                continue
            if t.isalpha() and len(t) < 3:
                continue
            out.add(t)
            continue
        # Latin / digits / mixed tech ids: keep surface (+ lemma if useful)
        if surface in LOOKAHEAD_STOP:
            continue
        if surface.isalpha() and len(surface) < 3:
            continue
        out.add(surface)
        t = lemma_token(raw)
        if t not in LOOKAHEAD_STOP and not (t.isalpha() and len(t) < 3):
            out.add(t)
    return out


def concrete_lookahead_tokens(text: str) -> set[str]:
    """Only concrete leakage candidates: numbers, dates, ports/PIDs, proper-ish names.

    Generic nouns (задача/проект/ремонт/…) are ignored even if not in STOP.
    """
    toks = significant_tokens(text)
    out: set[str] = set()
    for t in toks:
        if t in LOOKAHEAD_STOP:
            continue
        if any(c.isdigit() for c in t):
            out.add(t)
            continue
        # Latin tech / brand fragments
        if re.search(r"[a-z]", t) and len(t) >= 3:
            out.add(t)
            continue
        # Cyrillic: keep only if looks like a proper name seed (capitalized in source)
        # significant_tokens lowercases — recover via raw scan
    # Proper names / titles from original casing
    for raw in TOKEN_RE.findall(text):
        if not CYRILLIC.search(raw) and not re.search(r"[A-Za-z]", raw):
            continue
        if any(c.isdigit() for c in raw):
            out.add(lemma_token(raw) if CYRILLIC.search(raw) else raw.lower())
            continue
        # Capitalized token (not sentence-start alone): treat as name/title candidate
        if raw[0].isupper() and len(raw) >= 3:
            low = lemma_token(raw) if CYRILLIC.search(raw) else raw.lower()
            if low not in LOOKAHEAD_STOP:
                out.add(low)
    return out


def check_c1_message_order(msgs: list[dict], eid: str) -> list[str]:
    """CONTRACT future order: history → TURN → STATE → BRAIN? → user → assistant."""
    errs: list[str] = []
    for i, m in enumerate(msgs):
        if is_turn_context(m):
            if i + 1 >= len(msgs) or not is_assistant_state(msgs[i + 1]):
                errs.append(f"{eid}: c1_order TURN CONTEXT must be followed by ASSISTANT STATE")
        if is_assistant_state(m):
            if i + 1 >= len(msgs):
                errs.append(f"{eid}: c1_order ASSISTANT STATE at end without user/facts")
            else:
                nxt = msgs[i + 1]
                if not (is_brain_facts(nxt) or is_user_replica(nxt)):
                    errs.append(f"{eid}: c1_order ASSISTANT STATE must be followed by BRAIN FACTS or user replica")
        if is_brain_facts(m):
            if i + 1 >= len(msgs):
                errs.append(f"{eid}: c1_order facts at end without user replica")
            else:
                nxt = msgs[i + 1]
                if not is_user_replica(nxt):
                    errs.append(f"{eid}: c1_order facts not followed by user replica")

        # Text assistant reply (not a tool_calls-only turn)
        if m.get("role") == "assistant" and str(m.get("content") or "").strip() and not m.get("tool_calls"):
            j = i - 1
            while j >= 0 and msgs[j].get("role") == "tool":
                j -= 1
            if j < 0:
                errs.append(f"{eid}: c1_order assistant without prior non-tool message")
                continue
            prev = msgs[j]
            # C2 path: tool_calls → tool(s) → final reply
            if prev.get("role") == "assistant" and prev.get("tool_calls"):
                continue
            if is_ephemeral_user(prev):
                errs.append(f"{eid}: c1_order assistant directly after ephemeral context")
            elif not is_user_replica(prev):
                errs.append(f"{eid}: c1_order assistant previous non-tool must be user replica")
    return errs


def check_ask_brain_lookahead(msgs: list[dict], eid: str) -> list[str]:
    """ask_brain query: RU dialog language; only concrete tokens must be grounded.

    Concrete = numbers/dates/IDs/ports + proper names/titles. Generic nouns
    (задача/проект/команда/ремонт/…) are not leakage.
    """
    errs: list[str] = []
    for i, m in enumerate(msgs):
        if m.get("role") != "assistant" or not m.get("tool_calls"):
            continue
        prior_parts: list[str] = []
        for pm in msgs[:i]:
            if pm.get("role") in ("system", "user", "assistant"):
                prior_parts.append(str(pm.get("content") or ""))
                for tc in pm.get("tool_calls") or []:
                    args = parse_tool_args(tc)
                    prior_parts.append(str(args.get("query") or ""))
            if pm.get("role") == "tool":
                prior_parts.append(str(pm.get("content") or ""))
        prior_text = "\n".join(prior_parts)
        # Grounding set: all lemmas/surfaces in prior (incl. BRAIN/tool already said)
        prior_toks = significant_tokens(prior_text)

        for tc in m["tool_calls"]:
            fn = tc.get("function") or {}
            name = fn.get("name") or ""
            if name and name != "ask_brain":
                continue
            args = parse_tool_args(tc)
            if not isinstance((tc.get("function") or {}).get("arguments"), dict):
                raw_args = (tc.get("function") or {}).get("arguments")
                if isinstance(raw_args, str):
                    errs.append(f"{eid}: tool arguments must be dict not string")
            query = str(args.get("query") or "").strip()
            q_norm = re.sub(r"\s+", " ", query).strip().lower().replace("ё", "е")
            if not query or q_norm in EMPTY_QUERY:
                errs.append(f"{eid}: empty/forbidden ask_brain query")
                continue
            if not CYRILLIC.search(query):
                errs.append(f"{eid}: ask_brain query must be Russian (dialog language)")

            # Only concrete candidates can fail
            q_concrete = concrete_lookahead_tokens(query)
            missing = sorted(t for t in q_concrete if t not in prior_toks)
            if missing:
                errs.append(
                    f"{eid}: lookahead tokens not in prior turns: {missing[:8]}"
                )
    return errs


def check_tool_contract(ex: dict, eid: str | None = None) -> list[str]:
    """Deterministic tool_decision: C2 requires ask_brain+RU query; C1 forbids tools & grounds on BRAIN."""
    eid = eid or str(ex.get("id") or "?")
    meta = ex.get("meta") or {}
    path = str(meta.get("contract_path") or "C1")
    errs: list[str] = []
    tools = ex.get("tools")
    called = has_tool_calls(ex)

    if path == "C1":
        if tools:
            errs.append(f"{eid}: C1 must not include tools key")
        if called:
            errs.append(f"{eid}: C1 must not call ask_brain/tools")
        # If BRAIN FACTS present, final assistant text replies after facts must share fact tokens
        brains = brain_facts_blocks(ex)
        if brains:
            facts_src = "\n".join(brains + tool_contents(ex) + user_texts(ex))
            ftoks = set(re.findall(r"[A-Za-zА-Яа-яЁё]{4,}", facts_src.lower()))
            saw = False
            for m in ex.get("messages") or []:
                c = str(m.get("content") or "")
                if m.get("role") == "user" and c.startswith(BRAIN_FACTS_PREFIX):
                    saw = True
                    continue
                if m.get("role") == "assistant" and m.get("content") and saw and not m.get("tool_calls"):
                    atoks = set(re.findall(r"[A-Za-zА-Яа-яЁё]{4,}", c.lower()))
                    if ftoks and not (ftoks & atoks):
                        errs.append(f"{eid}: C1 reply after BRAIN shares no fact tokens")
                    break
    else:  # C2
        if not tools:
            errs.append(f"{eid}: C2 must include tools")
        if not called:
            errs.append(f"{eid}: C2 must call ask_brain")
        found_ab = False
        for m in ex.get("messages") or []:
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "ask_brain")
                if name != "ask_brain":
                    continue
                found_ab = True
                q = str(parse_tool_args(tc).get("query") or "").strip()
                if not q or not CYRILLIC.search(q):
                    errs.append(f"{eid}: C2 ask_brain query must be non-empty Russian")
        if called and not found_ab:
            errs.append(f"{eid}: C2 tool_calls present but not ask_brain")
    return errs


def validate_example(ex: dict, *, personas: dict[str, dict]) -> list[str]:
    errs: list[str] = []
    eid = ex.get("id", "?")
    meta = ex.get("meta") or {}
    msgs = ex.get("messages") or []
    if not msgs or msgs[0].get("role") != "system":
        errs.append(f"{eid}: first message must be system")
    system = str(msgs[0].get("content") or "") if msgs else ""
    sys_5 = ngrams(system, 5)

    errs.extend(check_tool_contract(ex, eid))
    errs.extend(check_c1_message_order(msgs, eid))
    errs.extend(check_ask_brain_lookahead(msgs, eid))
    errs.extend(check_brain_duplicates(msgs, eid))

    # future parity: TURN CONTEXT + ASSISTANT STATE required
    if meta.get("prod_parity", "future") == "future":
        has_turn = any(is_turn_context(m) for m in msgs)
        has_state = any(is_assistant_state(m) for m in msgs)
        if not has_turn:
            errs.append(f"{eid}: missing [TURN CONTEXT DATA]")
        if not has_state:
            errs.append(f"{eid}: missing [ASSISTANT STATE DATA]")

    cat = meta.get("category")
    tags = ex.get("tags") if isinstance(ex.get("tags"), dict) else {}
    mode = str(meta.get("mode") or tags.get("mode") or "chat")
    max_sents = persona_max_sentences(system)
    has_facts = bool(brain_facts_blocks(ex) or tool_contents(ex))
    asst_texts = assistant_texts(ex)
    for i, text in enumerate(asst_texts):
        if STUB.search(text):
            errs.append(f"{eid}: stub phrase in assistant#{i}")
        if META_BANNED.search(text):
            errs.append(f"{eid}: banned meta token in assistant#{i}")
        if SUFFIX_N.search(text):
            errs.append(f"{eid}: (N) suffix in assistant#{i}")
        if sys_5 & ngrams(text, 5):
            errs.append(f"{eid}: system 5-gram leak in assistant#{i}")
        sents = sentences(text)
        if len(sents) > max_sents:
            errs.append(f"{eid}: >{max_sents} sentences in assistant#{i} (persona/global)")
        # duplicate sentence
        norm = [re.sub(r"\s+", " ", s.strip().lower()) for s in sents]
        if len(norm) != len(set(norm)):
            errs.append(f"{eid}: duplicate sentence in assistant#{i}")
        # terminal punct
        t = text.rstrip()
        if t and not re.search(r"[.!?…)]$|[.!?…][\"»)]?$", t) and not SMILE_OK.search(t[-3:]):
            # allow short vibe tokens ending without punct only if smile
            if word_count(t) >= 1 and not t.endswith((")", "D", "p", "P")):
                if not re.search(r"[.!?…)]$", t):
                    errs.append(f"{eid}: no terminal punct assistant#{i}")
        wc = word_count(text)
        # brain_paraphrase may retell facts up to 60 words; others: never >80
        if cat == "brain_paraphrase":
            if wc > 60:
                errs.append(f"{eid}: >60 words assistant#{i} (brain_paraphrase)")
        elif wc > 80:
            errs.append(f"{eid}: >80 words assistant#{i}")

    # Voice + facts: last answer ≤2 sentences (or persona-1) and ≤30 words.
    if mode == "voice" and has_facts and asst_texts:
        last = asst_texts[-1]
        voice_max_s = min(2, max_sents)
        n_s = len(sentences(last))
        n_w = word_count(last)
        if n_s > voice_max_s or n_w > 30:
            errs.append(
                f"{eid}: voice_too_long sentences={n_s}/{voice_max_s} words={n_w}/30"
            )

    for u in user_texts(ex):
        if SUFFIX_N.search(u):
            errs.append(f"{eid}: (N) in user")
        if not has_user_replica_prefix(u):
            errs.append(f"{eid}: user replica missing [Пользователь …]: prefix")

    # Gender morphology (deterministic); judge keeps gender only as a hint
    pid0 = meta.get("persona_id")
    p0 = personas.get(pid0) or {}
    errs.extend(
        check_gender_morph(
            assistant_texts(ex),
            str(p0.get("gender") or meta.get("gender") or "neutral"),
            eid,
        )
    )
    # BRAIN FACTS / tool realism: no demo/synth markers, no fixed «Дмитрий»
    for bi, block in enumerate(brain_facts_blocks(ex) + tool_contents(ex)):
        if BRAIN_SYNTH_MARKERS.search(block):
            errs.append(f"{eid}: synth/demo marker in brain/tool#{bi}")
        if re.search(r"(?i)\bдмитрий\b", block):
            errs.append(f"{eid}: forbidden name Дмитрий in brain/tool#{bi}")

    # person_id UUID-shaped (prod / external_v1)
    for m in msgs:
        if not is_assistant_state(m):
            continue
        raw = str(m.get("content") or "")
        body = raw.split("\n", 1)[1] if "\n" in raw else ""
        try:
            state = json.loads(body) if body.strip().startswith("{") else {}
        except Exception:
            state = {}
        pid = str(((state.get("relation") or {}) if isinstance(state, dict) else {}).get("person_id") or "")
        if not PERSON_ID_RE.fullmatch(pid):
            errs.append(f"{eid}: person_id not UUID-shaped ({pid[:40]!r})")

    # post-tool / post-brain grounding
    facts_src = "\n".join(brain_facts_blocks(ex) + tool_contents(ex) + user_texts(ex))
    if brain_facts_blocks(ex) or tool_contents(ex):
        # Once facts/tool appear, EVERY later text assistant must stay grounded
        # (incl. later turns that invent caffeine/math not in context).
        saw_facts = False
        paraphrase_checked = False
        for m in msgs:
            role = m.get("role")
            content = str(m.get("content") or "")
            if role == "user" and content.startswith("[BRAIN FACTS"):
                saw_facts = True
                continue
            if role == "tool":
                saw_facts = True
                continue
            if role == "assistant" and m.get("content") and saw_facts and not m.get("tool_calls"):
                ans = content
                extra = invented_numbers(ans, facts_src)
                if extra:
                    errs.append(f"{eid}: invented numbers {extra[:5]}")
                if (
                    not paraphrase_checked
                    and meta.get("category") in ("brain_paraphrase", "ask_brain_call")
                    and facts_src
                ):
                    ftoks = set(re.findall(r"[A-Za-zА-Яа-яЁё]{4,}", facts_src.lower()))
                    atoks = set(re.findall(r"[A-Za-zА-Яа-яЁё]{4,}", ans.lower()))
                    if not (ftoks & atoks):
                        errs.append(f"{eid}: post-facts reply shares no fact tokens")
                    paraphrase_checked = True

    # formal
    pid = meta.get("persona_id")
    pinfo = personas.get(pid) or {}
    if pinfo.get("formality") == "vy" or pinfo.get("address") == "вы":
        for text in assistant_texts(ex):
            if FORMAL_TY.search(text):
                errs.append(f"{eid}: formal persona used ты")

    # recall only after question
    if meta.get("early_recall"):
        errs.append(f"{eid}: early_recall flag set")

    return errs


def count_order_violations(rows: list[dict]) -> int:
    n = 0
    for ex in rows:
        errs = check_c1_message_order(ex.get("messages") or [], ex.get("id", "?"))
        n += len(errs)
    return n


def count_lookahead_rejects(reject_rows: list[dict]) -> int:
    n = 0
    for ex in reject_rows:
        reason = str(ex.get("reject_reason") or "")
        if "lookahead" in reason.lower():
            n += 1
            continue
        for e in (ex.get("gate_errors") or []):
            if "lookahead" in str(e).lower():
                n += 1
                break
    return n


def validate_corpus(
    rows: list[dict],
    personas: dict[str, dict],
    *,
    split_train: list[dict],
    split_eval: list[dict],
    relax_corpus: bool = False,
) -> dict[str, Any]:
    gates: dict[str, Any] = {}
    errors: list[str] = []
    for ex in rows:
        errors.extend(validate_example(ex, personas=personas))
    order_n = count_order_violations(rows)
    gates["per_example"] = {"status": "PASS" if not errors else "FAIL", "n_errors": len(errors), "sample": errors[:20]}
    gates["c1_order"] = {
        "status": "PASS" if order_n == 0 else "FAIL",
        "violations": order_n,
    }

    # uniqueness
    a_texts = [t for ex in rows for t in assistant_texts(ex)]
    u_texts = [t for ex in rows for t in user_texts(ex)]
    a_uniq = len(set(a_texts)) / max(1, len(a_texts))
    u_uniq = len(set(u_texts)) / max(1, len(u_texts))
    gates["uniq_assistant"] = {"status": "PASS" if a_uniq >= 0.90 else "FAIL", "value": round(a_uniq, 4)}
    gates["uniq_user"] = {"status": "PASS" if u_uniq >= 0.85 else "FAIL", "value": round(u_uniq, 4)}

    # reply frequency
    cnt = Counter(a_texts)
    n = len(a_texts)
    bad_freq = [(t, c) for t, c in cnt.items() if c / max(1, n) > 0.002 and c > 2]
    # same reply must not appear across different personas (dedup)
    by_text_personas: dict[str, set[str]] = defaultdict(set)
    for ex in rows:
        pid = (ex.get("meta") or {}).get("persona_id")
        for t in assistant_texts(ex):
            by_text_personas[t].add(pid)
    multi = [t for t, ps in by_text_personas.items() if len({p for p in ps if p}) > 1]
    gates["reply_freq"] = {
        "status": "PASS" if not bad_freq and len(multi) == 0 else "FAIL",
        "over_0_2pct": len(bad_freq),
        "multi_persona": len(multi),
    }

    # query uniqueness
    queries = []
    for ex in rows:
        for m in ex.get("messages") or []:
            for tc in m.get("tool_calls") or []:
                args = parse_tool_args(tc)
                q = str((args or {}).get("query") or "").strip()
                if q:
                    queries.append(q)
    if queries:
        qcnt = Counter(queries)
        q_uniq = len(qcnt) / len(queries)
        max_rep = max(qcnt.values())
        gates["query_uniq"] = {
            "status": "PASS" if q_uniq >= 0.90 and max_rep <= 3 else "FAIL",
            "uniq": round(q_uniq, 4),
            "max_repeat": max_rep,
        }
    else:
        gates["query_uniq"] = {"status": "PASS", "uniq": None, "note": "no queries"}

    # length bands
    lens = [word_count(t) for t in a_texts]
    def share(pred):
        return round(sum(1 for w in lens if pred(w)) / max(1, len(lens)), 4)
    bands = {
        "1_5": share(lambda w: 1 <= w <= 5),
        "6_25": share(lambda w: 6 <= w <= 25),
        "26_60": share(lambda w: 26 <= w <= 60),
        "over_80": share(lambda w: w > 80),
    }
    if relax_corpus:
        # Mini / small-N: only hard-fail inventively long answers; mix noise expected.
        ok = bands["over_80"] == 0
    else:
        ok = (
            0.15 <= bands["1_5"] <= 0.30
            and 0.45 <= bands["6_25"] <= 0.60
            and 0.10 <= bands["26_60"] <= 0.25
            and bands["over_80"] == 0
        )
    gates["length_bands"] = {
        "status": "PASS" if ok else "FAIL",
        **bands,
        **({"relaxed": True} if relax_corpus else {}),
    }

    # eval leakage
    leak_u, leak_g, _leaky_ids = measure_eval_leak(split_train, split_eval)
    gates["eval_leak"] = {
        "status": "PASS" if leak_u == 0 and leak_g == 0 else "FAIL",
        "user_exact": leak_u,
        "user_8gram": leak_g,
    }

    # contract mix
    c1 = sum(1 for ex in rows if (ex.get("meta") or {}).get("contract_path") == "C1")
    c2 = sum(1 for ex in rows if (ex.get("meta") or {}).get("contract_path") == "C2")
    c2_share = c2 / max(1, len(rows))
    if relax_corpus:
        # Mini/small-N: C2 share is noisy; only fail extreme imbalance on larger mini sets.
        mix_ok = (0.05 <= c2_share <= 0.35) or len(rows) < 50
    else:
        # Full/pilot: C2 ask_brain 12–18% of accepts.
        mix_ok = 0.12 <= c2_share <= 0.18
    gates["contract_mix"] = {
        "status": "PASS" if mix_ok else "FAIL",
        "c1": c1,
        "c2": c2,
        "c2_share": round(c2_share, 4),
        **({"relaxed": True} if relax_corpus else {}),
    }

    failed = [k for k, v in gates.items() if v.get("status") == "FAIL"]
    if failed:
        # Keep full gate map for STATS; raise with all statuses (PASS+FAIL).
        raise BuildGateError(
            ",".join(failed),
            json.dumps(gates, ensure_ascii=False)[:8000],
        )
    return gates


def _has_unicode_escape_for_cyrillic(rendered: str, source_blob: str) -> bool:
    """True if Cyrillic present in source but rendered as \\uXXXX escapes."""
    if not CYRILLIC.search(source_blob):
        return False
    # literal backslash-u hex in rendered template output
    return bool(re.search(r"\\u[0-9a-fA-F]{4}", rendered))


def apply_chat_template_check(rows: list[dict], jinja_path: Path) -> dict[str, Any]:
    try:
        from transformers import AutoTokenizer
    except ImportError as e:
        # transformers required for pilot gates — FAIL (not silent SKIP) when expected
        raise BuildGateError(
            "qwen_template",
            f"transformers missing in active interpreter: {e}. "
            "Use server/.venv/bin/python or pip install transformers into that venv.",
        ) from e

    tok_dir = Path("/run/media/ebluffy/Games/!Other/!Dev/AIAssist/docs/llm-finetune/kaggle/out/adapter")
    if tok_dir.exists():
        tok = AutoTokenizer.from_pretrained(str(tok_dir), trust_remote_code=True)
    else:
        tok = AutoTokenizer.from_pretrained("Qwen/Qwen3.5-2B", trust_remote_code=True)
    tok.chat_template = jinja_path.read_text(encoding="utf-8")
    errs: list[str] = []
    ok = 0
    escape_hits = 0
    for ex in rows:
        eid = ex.get("id", "?")
        msgs = []
        for m in ex["messages"]:
            mm = {k: v for k, v in m.items() if k in ("role", "content", "tool_calls", "tool_call_id", "name")}
            # tool arguments must be dict
            if mm.get("tool_calls"):
                fixed = []
                for tc in mm["tool_calls"]:
                    tc2 = dict(tc)
                    fn = dict(tc2.get("function") or {})
                    args = fn.get("arguments")
                    if isinstance(args, str):
                        errs.append(f"{eid}: tool arguments are string (must be dict)")
                        try:
                            fn["arguments"] = json.loads(args)
                        except Exception:
                            fn["arguments"] = {"query": args}
                    elif not isinstance(args, dict):
                        errs.append(f"{eid}: tool arguments type {type(args).__name__} (must be dict)")
                        fn["arguments"] = {"query": str(args)}
                    tc2["function"] = fn
                    fixed.append(tc2)
                mm["tool_calls"] = fixed
            msgs.append(mm)
        try:
            kw = {"tokenize": False, "add_generation_prompt": False}
            tools = ex.get("tools")
            if tools:
                rendered = tok.apply_chat_template(msgs, tools=tools, **kw)
            else:
                rendered = tok.apply_chat_template(msgs, **kw)
            if not isinstance(rendered, str) or not rendered.strip():
                errs.append(f"{eid}: empty template render")
                continue
            # Cyrillic in messages/tools must not become \\uXXXX
            source_blob = json.dumps(
                {"messages": msgs, "tools": tools or []},
                ensure_ascii=False,
            )
            if _has_unicode_escape_for_cyrillic(rendered, source_blob):
                # Only fail if tools/args caused escapes (description/query); message content
                # may be fine as raw UTF-8 in jinja. Flag tools JSON specifically.
                tools_blob = json.dumps(tools or [], ensure_ascii=False)
                args_blobs = []
                for m in msgs:
                    for tc in m.get("tool_calls") or []:
                        args_blobs.append(json.dumps(parse_tool_args(tc), ensure_ascii=False))
                check_src = tools_blob + "\n" + "\n".join(args_blobs)
                if CYRILLIC.search(check_src) and re.search(r"\\u[0-9a-fA-F]{4}", rendered):
                    escape_hits += 1
                    errs.append(f"{eid}: Cyrillic in tools/args became \\uXXXX in template")
            ok += 1
        except Exception as e:
            errs.append(f"{eid}: {e}")
    status = "PASS" if not errs else "FAIL"
    result = {
        "status": status,
        "ok": ok,
        "n": len(rows),
        "escape_hits": escape_hits,
        "sample_errors": errs[:8],
    }
    if errs:
        raise BuildGateError("qwen_template", json.dumps(result, ensure_ascii=False)[:4000])
    return result
