"""BRAIN entity pools + extract/downsample helpers for dataset_v2."""

from __future__ import annotations

import random
import re
from collections import Counter
from typing import Any

# ≥150 Russian first names (no Дмитрий).
BRAIN_FIRST_NAMES: list[str] = [
    "Алексей", "Мария", "Игорь", "Елена", "Сергей", "Анна", "Павел", "Ольга",
    "Никита", "Татьяна", "Артём", "Виктория", "Кирилл", "Наталья", "Максим",
    "Ирина", "Андрей", "Светлана", "Роман", "Юлия", "Денис", "Полина", "Владимир",
    "Екатерина", "Глеб", "Дарья", "Тимур", "Алина", "Борис", "Ксения", "Вадим",
    "Вера", "Григорий", "Зоя", "Илья", "Лариса", "Лев", "Марина", "Михаил",
    "Надежда", "Олег", "Раиса", "Степан", "Тамара", "Фёдор", "Юрий", "Яна",
    "Артём", "Валерия", "Георгий", "Диана", "Егор", "Жанна", "Захар", "Инна",
    "Константин", "Лидия", "Матвей", "Нина", "Платон", "Рита", "Софья", "Ульяна",
    "Филипп", "Элина", "Ярослав", "Агата", "Валентин", "Галина", "Демьян",
    "Евгения", "Игнат", "Карина", "Леонид", "Милана", "Нелли", "Пётр", "Регина",
    "Серафима", "Таисия", "Федосья", "Эмма", "Яков", "Альбина", "Всеволод",
    "Герман", "Дина", "Елизавета", "Ирина", "Клавдия", "Лука", "Марк", "Нонна",
    "Прохор", "Роза", "Семён", "Тимофей", "Фома", "Эльвира", "Ярослава",
    "Анисья", "Василий", "Глафира", "Давид", "Ефросинья", "Иосиф", "Клим",
    "Любовь", "Мирон", "Наталья", "Пелагея", "Родион", "Снежана", "Тарас",
    "Харитон", "Эдуард", "Юлиан", "Ариадна", "Варвара", "Гордей", "Данила",
    "Евгений", "Зинаида", "Иван", "Кристина", "Людмила", "Мирослава", "Никон",
    "Прасковья", "Руслан", "Станислав", "Терентий", "Харитон", "Эльдар", "Юлиана",
    "Антон", "Виталий", "Геннадий", "Дамир",
    "Ждан", "Игнатий", "Камиль", "Леонтий", "Макар", "Нестор", "Оксана",
    "Пантелей", "Рада", "Савва", "Трофим", "Устинья", "Фёкла", "Эльза",
    "Яромира", "Аркадий", "Богдан", "Влад", "Гавриил", "Добрыня", "Емелян",
    "Злата", "Инесса", "Кузьма", "Лада", "Милана", "Назар", "Остап", "Патрик",
    "Рамиль", "Святослав", "Тихон", "Фаина", "Эльдар", "Юнона",
]
# dedupe while preserving order
_seen: set[str] = set()
BRAIN_FIRST_NAMES = [n for n in BRAIN_FIRST_NAMES if not (n in _seen or _seen.add(n))]  # type: ignore[func-returns-value]
assert "Дмитрий" not in BRAIN_FIRST_NAMES
assert len(BRAIN_FIRST_NAMES) >= 150, len(BRAIN_FIRST_NAMES)

# ≥100 Russian surnames.
BRAIN_SURNAMES: list[str] = [
    "Иванов", "Иванова", "Петров", "Петрова", "Сидоров", "Сидорова", "Смирнов",
    "Смирнова", "Кузнецов", "Кузнецова", "Попов", "Попова", "Васильев", "Васильева",
    "Соколов", "Соколова", "Михайлов", "Михайлова", "Новиков", "Новикова",
    "Фёдоров", "Фёдорова", "Морозов", "Морозова", "Волков", "Волкова", "Алексеев",
    "Алексеева", "Лебедев", "Лебедева", "Семёнов", "Семёнова", "Егоров", "Егорова",
    "Павлов", "Павлова", "Козлов", "Козлова", "Степанов", "Степанова", "Николаев",
    "Николаева", "Орлов", "Орлова", "Андреев", "Андреева", "Макаров", "Макарова",
    "Никитин", "Никитина", "Захаров", "Захарова", "Зайцев", "Зайцева", "Соловьёв",
    "Соловьёва", "Борисов", "Борисова", "Яковлев", "Яковлева", "Григорьев",
    "Григорьева", "Романов", "Романова", "Воробьёв", "Воробьёва", "Сергеев",
    "Сергеева", "Кузьмин", "Кузьмина", "Фролов", "Фролова", "Александров",
    "Александрова", "Дмитриев", "Дмитриева", "Королёв", "Королёва", "Гусев",
    "Гусева", "Киселёв", "Киселёва", "Ильин", "Ильина", "Максимов", "Максимова",
    "Поляков", "Полякова", "Сорокин", "Сорокина", "Виноградов", "Виноградова",
    "Ковалёв", "Ковалёва", "Белов", "Белова", "Медведев", "Медведева", "Антонов",
    "Антонова", "Тарасов", "Тарасова", "Жуков", "Жукова", "Баранов", "Баранова",
    "Филиппов", "Филиппова", "Комаров", "Комарова", "Давыдов", "Давыдова",
    "Беляев", "Беляева", "Герасимов", "Герасимова", "Богданов", "Богданова",
    "Осипов", "Осипова", "Сидоров", "Кравцов", "Кравцова", "Гордеев", "Гордеева",
    "Пантелеев", "Пантелеева", "Ветров", "Ветрова", "Трофимов", "Трофимова",
    "Корнев", "Корнева", "Казанский", "Казанская", "Севостьянов", "Севостьянова",
]
_seen_s: set[str] = set()
BRAIN_SURNAMES = [n for n in BRAIN_SURNAMES if not (n in _seen_s or _seen_s.add(n))]
assert len(BRAIN_SURNAMES) >= 100, len(BRAIN_SURNAMES)

# ≥60 companies / projects (RU product-ish names; avoid overusing Neyra).
BRAIN_ORGS: list[str] = [
    "Ласточка", "Северный ветер", "Вектор", "Ориентир", "Пульс", "Орион", "Гранит",
    "Мираж", "Ладога", "Ольха", "Полка", "Северный мост", "Северный путь",
    "Аврора", "Байкал", "Восток", "Горизонт", "Дельта", "Енисей", "Жемчуг",
    "Зенит", "Исток", "Каскад", "Луч", "Маяк", "Нева", "Обь", "Парус", "Рассвет",
    "Спутник", "Темп", "Урал", "Фокус", "Холм", "Цифра", "Чайка", "Шторм",
    "Экватор", "Юг", "Якорь", "Альтаир", "Бриз", "Волна", "Гром", "Дозор",
    "Единство", "Заря", "Импульс", "Каркас", "Лента", "Модуль", "Нить",
    "Октава", "Пласт", "Рубеж", "Слой", "Тропа", "Узел", "Ферма", "Ход",
    "Центр данных Восток", "Склад Север", "Линия 7", "Кабинет М", "Платформа Кварт",
    "Сервис Мост", "Контур", "Сфера", "Атлас", "Бирюза",
]
_seen_o: set[str] = set()
BRAIN_ORGS = [n for n in BRAIN_ORGS if not (n in _seen_o or _seen_o.add(n))]
assert len(BRAIN_ORGS) >= 60, len(BRAIN_ORGS)

# Old short pool — still swapped out when LLM defaults to them.
_LEGACY_FIRST = {
    "Алексей", "Мария", "Игорь", "Елена", "Сергей", "Анна", "Павел", "Ольга",
    "Никита", "Татьяна", "Артём", "Виктория", "Кирилл", "Наталья", "Максим",
    "Ирина", "Андрей", "Светлана", "Роман", "Юлия",
}

_ORG_PAT = re.compile(
    r"(?i)(?:проект[аеу]?\s+[«\"]([^»\"]{2,40})[»\"]|компани[яи]\s+[«\"]([^»\"]{2,40})[»\"]|"
    r"[«\"]([А-ЯA-ZЁ][^»\"]{1,40})[»\"]|(?:ООО|АО|ИП)\s+[«\"]?([А-ЯЁA-Z][\w\-«»\"]{1,40}))"
)
_CAP = re.compile(r"\b([А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?)\b")
_SUR_END = re.compile(
    r"(?:ов|ова|ев|ева|ёв|ёва|ин|ина|ын|ына|ский|ская|цкий|цкая|енко|ук|юк)$"
)


def pick_brain_entities(rng: random.Random) -> dict[str, Any]:
    firsts = rng.sample(BRAIN_FIRST_NAMES, k=min(4, len(BRAIN_FIRST_NAMES)))
    lasts = rng.sample(BRAIN_SURNAMES, k=min(3, len(BRAIN_SURNAMES)))
    orgs = rng.sample(BRAIN_ORGS, k=min(2, len(BRAIN_ORGS)))
    return {"first": firsts, "last": lasts, "org": orgs}


def entities_prompt_line(ents: dict[str, Any]) -> str:
    firsts = ", ".join(ents.get("first") or [])
    lasts = ", ".join(ents.get("last") or [])
    orgs = ", ".join(ents.get("org") or [])
    return (
        f"Сущности для BRAIN/tool этого диалога (обязательно использовать, не повторять Алексей/Мария по умолчанию): "
        f"имена [{firsts}]; фамилии [{lasts}]; компании/проекты [{orgs}]."
    )


def apply_brain_entities(text: str, ents: dict[str, Any], rng: random.Random) -> str:
    """Rewrite BRAIN/tool text toward dialog entity picks; never insert Дмитрий."""
    t = str(text or "")
    firsts = list(ents.get("first") or BRAIN_FIRST_NAMES[:4])
    lasts = list(ents.get("last") or BRAIN_SURNAMES[:3])
    orgs = list(ents.get("org") or BRAIN_ORGS[:2])
    if not firsts:
        return t

    def _first(_m: re.Match[str]) -> str:
        return rng.choice(firsts)

    t = re.sub(r"(?i)\bдмитрий\b", _first, t)
    # Swap legacy overused first names to this dialog's picks (keep consistency via cycle).
    i = 0

    def _legacy(m: re.Match[str]) -> str:
        nonlocal i
        name = firsts[i % len(firsts)]
        i += 1
        return name

    legacy_re = re.compile(
        r"\b(" + "|".join(re.escape(x) for x in sorted(_LEGACY_FIRST, key=len, reverse=True)) + r")\b"
    )
    t = legacy_re.sub(_legacy, t)
    # Light surname sprinkle: replace Соколова if present
    if lasts:
        t = re.sub(r"\bСоколова?\b", lasts[0], t)
    # If an org pick never appears and text mentions Проект — inject once
    if orgs and orgs[0] not in t and re.search(r"(?i)\bпроект", t) and len(t) > 40:
        t = re.sub(r"(?i)\bпроект[аеу]?\b", f"проект «{orgs[0]}»", t, count=1)
    return t


def brain_and_tool_text(ex: dict) -> str:
    parts: list[str] = []
    for m in ex.get("messages") or []:
        role = m.get("role")
        c = str(m.get("content") or "")
        if role == "tool":
            parts.append(c)
        elif role == "user" and c.startswith("[BRAIN FACTS"):
            parts.append(c.split("\n", 1)[1] if "\n" in c else c)
    return "\n".join(parts)


def extract_entities_from_text(text: str) -> set[str]:
    """Entities for frequency gates: known first names, surname-like, quoted orgs."""
    found: set[str] = set()
    if not text:
        return found
    first_set = set(BRAIN_FIRST_NAMES) | _LEGACY_FIRST
    for m in _ORG_PAT.finditer(text):
        g = next((x for x in m.groups() if x), None)
        if g:
            g = g.strip(" «»\"")
            if len(g) >= 2 and g.lower() not in {"в работе", "за неделю"}:
                found.add(g)
    for org in BRAIN_ORGS:
        if org in text:
            found.add(org)
    toks = _CAP.findall(text)
    for i, tok in enumerate(toks):
        if tok in first_set:
            found.add(tok)
            if i + 1 < len(toks) and _SUR_END.search(toks[i + 1]):
                found.add(toks[i + 1])
        elif tok in BRAIN_SURNAMES or (_SUR_END.search(tok) and tok not in first_set):
            if tok not in {"Отчёт", "Отчет", "Неделя", "Задача", "Релиз", "Сборка"}:
                found.add(tok)
    return found


def extract_entities(ex: dict) -> set[str]:
    meta = ex.get("meta") if isinstance(ex.get("meta"), dict) else {}
    forced = meta.get("brain_entities")
    found = extract_entities_from_text(brain_and_tool_text(ex))
    if isinstance(forced, dict):
        for k in ("first", "last", "org"):
            for x in forced.get(k) or []:
                if x:
                    found.add(str(x))
    return found


def downsample_entity_freq(
    rows: list[dict],
    *,
    max_share: float = 0.03,
    rng: random.Random | None = None,
) -> tuple[list[dict], list[dict]]:
    """Drop accepts until no entity exceeds max_share of the batch. Returns (kept, dropped)."""
    rng = rng or random.Random(0)
    if not rows:
        return [], []
    kept = list(rows)
    dropped: list[dict] = []

    def _counts(rs: list[dict]) -> Counter:
        c: Counter = Counter()
        for ex in rs:
            for e in extract_entities(ex):
                c[e] += 1
        return c

    guard = 0
    while kept and guard < 10_000:
        guard += 1
        n = len(kept)
        limit = max(1, int(n * max_share + 1e-9))
        # Allow ceil: share = count/n <= max_share → count <= floor(n*max_share)
        # For small n, floor(n*0.03) may be 0 — use at least 1 occurrence ok if n < 1/0.03
        max_count = max(1, int(n * max_share))
        counts = _counts(kept)
        hot = [(e, c) for e, c in counts.items() if c > max_count]
        if not hot:
            break
        hot.sort(key=lambda t: t[1], reverse=True)
        target = hot[0][0]
        cands = [i for i, ex in enumerate(kept) if target in extract_entities(ex)]
        if not cands:
            break
        # Drop one at random among hottest entity holders
        di = cands[rng.randrange(len(cands))]
        ex = kept.pop(di)
        row = dict(ex)
        row["reject_reason"] = f"entity_freq_downsample:{target}"
        row["gate_errors"] = [f"entity {target} >{max_share:.0%} of batch"]
        dropped.append(row)
    return kept, dropped


def entity_freq_report(rows: list[dict], top: int = 20) -> list[tuple[str, int, float]]:
    n = max(1, len(rows))
    c: Counter = Counter()
    for ex in rows:
        for e in extract_entities(ex):
            c[e] += 1
    return [(k, v, v / n) for k, v in c.most_common(top)]
