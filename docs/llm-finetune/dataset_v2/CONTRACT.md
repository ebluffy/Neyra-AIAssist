# CONTRACT — Talk dataset v2 vs код Нейры

Дата сверки: 2026-11-30.  
Ветка: `feat/llm-finetune-local`.  
Источники: `server/core/agent/chat.py`, `chat_stream.py`, `talk_messages.py`, `persona.py`, `prompts.py`, `brain_policy.py`, `neyra.py`, `server/prompts/persona.md`, `appearance.md`, `docs/llm-finetune/neyra-spec.md`.

## Вердикт сверки → выбор

Прод-бэкенд **не** передаёт `tools` в Talk; Brain приходит как HumanMessage `[BRAIN FACTS / TOOL RESULTS]`.  
Spec MiniPC допускает запасной `ask_brain` ChatML.

**Выбрано: C3 с упором на C1** (2026-11-30, владелец):

| Доля | Формат | Зачем |
|---:|---|---|
| **~85%** | C1: без `tools` / `tool_calls`; future order TURN→STATE→BRAIN→user; ответ — пересказ + болтовня | целевой прод после PROD_CHANGES |
| **~12–18%** (job ~20%) | C2: схема `ask_brain` + ChatML `tool_calls` → `role=tool` → пересказ; query по-русски | запасной путь, если роутера нет |

Генерация идёт под этот контракт.

---

## A. Что делает прод-код сегодня (server chat / Discord / web)

### A.1 Tools на chat-пути Talk

**Нет.** Talk lane не делает `bind_tools` и не получает схему `ask_brain`.

Порядок хода (`chat.py` / `chat_stream.py`):

1. `should_run_brain(...)` — политика кода (не модель Talk).
2. Если надо — `agent._run_brain_tool_phase(...)` (Brain API + полный tools-spec).
3. Текст результата кладётся в `brain_context: str`.
4. `build_talk_system_prompt` + `build_talk_messages` → один вызов Talk **без tools**.
5. Talk отвечает обычным assistant text.

### A.2 Как результат Brain попадает в Talk

Не как OpenAI/ChatML `role=tool` / `tool_calls`.

В `build_talk_messages` (`talk_messages.py`):

```text
HumanMessage(content="[BRAIN FACTS / TOOL RESULTS]\n" + brain_context[:8000])
```

(при `drop_extra_context` — обрезка до 2000).

Дополнительно в system могут попасть (если не обнулены в talk_messages wrapper):

- `# ROUTER CONTEXT (brain: tools and facts)` — `talk.brain_facts` (`prompts.py`), сейчас wrapper обычно передаёт `brain_router_context=""`;
- `# TOOL RESULTS ...` — `talk.tool_results`, wrapper обычно `tool_context=""`.

Фактический канал фактов в прод-Talk: **отдельное user/ephemeral сообщение с префиксом `[BRAIN FACTS / TOOL RESULTS]`**, не tool-role.

Если Brain не звали при доступных tools: подмешивается `talk.tools_not_called`.  
Если Brain упал в auto-режиме: `talk.tools_unavailable`.

### A.3 Шаблон прод-промпта персоны

Сборка:

1. **Base** — `build_talk_base_prompt` (`persona.py`):
   - `assistant.persona_path` → файл (канон: `server/prompts/persona.md`); иначе `assistant.system_prompt`.
   - Если `include_appearance`: `+ format_appearance_section(appearance.md)` под заголовком `# APPEARANCE / VISUAL CANON` (`appearance.visual_canon`).
   - Appearance по умолчанию только когда релевантно (`appearance_is_relevant` / `appearance_always`).
2. **Обёртка** — `prompts.build_talk_system_prompt(base_prompt=...)`:
   - endpoint note (local/cloud);
   - environment timestamp (опционально);
   - active speaker / mentioned people / dossier priority;
   - `# BEHAVIOR AND RESPONSE STYLE` + private_reasoning / relevance / micro_plan;
   - working memory, RAG memories, brain_facts, diary, web, tool_results, mcp catalog, vision;
   - `conversation_mode_hint` (`brief` / `detailed` / `technical` / `no_jokes`) — overrides стиля поверх персоны;
   - lyrics mode.
3. **Хвост** из `talk_messages.build_talk_system_prompt`: `+ talk.context_policy` (+ `responses.context_policy` в Responses-транзакции).

Итоговый system ≈:

```text
{persona.md}
[+ APPEARANCE block]
[+ endpoint / time / speaker / style rules / mode hint / ...]
[+ talk.context_policy]
```

Сообщения хода **сейчас в проде** (legacy, history после brain — см. `PROD_CHANGES.md`):

```text
system: (выше)
[optional] human: discord/metadata
[optional] human: [TURN CONTEXT DATA] {json}
[optional] human: [ASSISTANT STATE DATA] {json}
[optional] human: [BRAIN FACTS / TOOL RESULTS] {brain_context}
…history…
human: {user_message}
assistant: {reply}   ← без tool_calls
```

**Целевой future order** (dataset_v2 `meta.prod_parity=future`, после патча `build_talk_messages`):

```text
system → history → [TURN CONTEXT DATA] → [ASSISTANT STATE DATA]
→ [BRAIN FACTS / TOOL RESULTS]? → user replica → assistant
```

### A.4 Overrides

- `assistant.conversation_mode` → hint в system (не отдельный файл).
- `appearance_always` / `appearance_max_chars`.
- Fallback `assistant.system_prompt`, если persona-файл пуст.
- Отдельного «overrides.md» в коде нет: overrides = mode hint + prep-контексты.

---

## B. Что описано в задаче v2 / neyra-spec (целевой MiniPC Talk)

| Элемент | Spec / задача v2 |
|---|---|
| Tools в Talk | Единственный `ask_brain(query)`, `arguments` = **dict** |
| Решение chat/brain | Роутер на телефоне **или** сама Talk зовёт tool |
| Результат Brain | ChatML: assistant `tool_calls` → `role=tool` → assistant пересказ |
| Персона | Любой system; Нейра — одна из персон, не «вшитая» единственная |

Это совместимо с `talk-eval-v1.json` и `neyra-spec.md` §2.2, но **не** с текущим `chat.py` handoff.

---

## C. Зафиксированный формат примеров

### C1 (≈85%) — future / CONTRACT order

**Жёсткий порядок (gate `c1_order`), `meta.prod_parity=future`:**

```text
system: {persona [+ appearance] [+ короткий style/context хвост]}
[…] history (user/assistant replicas)
human: [TURN CONTEXT DATA]
{prod JSON shape}
human: [ASSISTANT STATE DATA]
{prod JSON shape; новый юзер: affinity=0, trust=0.5, familiarity=0}
human: [BRAIN FACTS / TOOL RESULTS]          ← если нужны факты
{реалистичный отчёт Brain/tool как в проде}
human: [Пользователь {label}]: {реплика}    ← обязательна после facts / state
assistant: {короткий пересказ / болтовня; без tool_calls}
```

**User-реплики (prod parity, 2026-12-02):** каждая user-реплика (включая первую в history и финальную) — формат  
`[Пользователь {speaker_label}]: текст`. Gate reject без префикса. Ephemeral `TURN`/`STATE`/`BRAIN` — без этого префикса.

**BRAIN FACTS realism:** текст как живой tool/Brain output. Запрещены маркеры «синтетический», «СИНТЕТИЧЕСКИЙ ОТЧЁТ (демо)», «демо» и т.п. Имя «Дмитрий» в facts/tool запрещено (случайные имена). `person_id` в ASSISTANT STATE — UUID-shaped (как prod / external_v1).

Правила порядка (reject при нарушении):

1. `[TURN CONTEXT DATA]` → сразу `[ASSISTANT STATE DATA]`.
2. После STATE: либо `[BRAIN FACTS…]`, либо **user-реплика**.
3. Блок `[BRAIN FACTS / TOOL RESULTS]` **сразу** сопровождается **user-репликой** (не assistant).
4. Перед каждым assistant с текстовым ответом (не tool_calls) предыдущее non-tool / non-ephemeral сообщение — **user-реплика**, **не** BRAIN FACTS / TURN / STATE.
5. Запрещено: `… → BRAIN FACTS → assistant`.

Ephemeral user-блоки (`TURN` / `STATE` / `BRAIN FACTS`) **не** считаются user-репликой.

Поля `tools` в JSONL **отсутствуют** (единый канон: **ключ `tools` не писать**).

TURN / STATE JSON — 1:1 с продом (`PROD_CHANGES.md` §6).

### C2 (≈15% final; job plan ~20%) — запасной ask_brain

```text
system: {persona…}
tools: [ask_brain]   # только в этих примерах
… history …
human: [TURN CONTEXT DATA] {json}
human: [ASSISTANT STATE DATA] {json}
human: [Пользователь {label}]: {реплика}
assistant: tool_calls ask_brain(query=…)   # arguments = dict; query = русский
tool: {реалистичный результат без «синтетический/демо»}
assistant: {пересказ ≥1 факта из tool, без новых чисел}
```

`ask_brain` **description** — **английский/ASCII** (schema / HF `tojson` safety).

**Язык `query`:** только **русский** (язык диалога). Пустой / `none` / `null` / «нет» — forbid. Английские техтермины (`latency`, `cargo`, `Neyra`) OK, если уже были в prior turns.

**Lookahead (gate):** значимые токены `query` после RU-лемматизации (pymorphy3) должны покрываться history+system+persona (+ уже сказанное user/assistant до tool_call). Нельзя добавлять детали/числа/даты/id/сущности, которых не было. Иначе reject `lookahead`.

### Числа / TTS (гибрид, владелец 2026-12-01)

- **Цифры OK** для точных фактов из BRAIN FACTS / user / tool — копировать числа как в источнике (честность важнее «красоты» для TTS).
- Spoken-style: малые счётчики **1–20** можно словами («три», «двенадцать»), если так звучит естественнее.
- Крупные / точные значения (даты, деньги, метрики, проценты, id) — **цифрами**, как в источнике.
- Судья **не** штрафует цифры, скопированные из facts/tool.

**Grounding / invented numbers (gate, 2026-12-01):**
- Допустимы только числа из BRAIN FACTS / user / tool, в т.ч. в другом формате: `12.08` ↔ «12 августа»; `08:12` ↔ «8:12» / полный clock; `93%` ↔ «93 процента».
- Standalone `08` ↔ `8` OK **только** если `08`/`8` сам есть в источнике как отдельный токен (напр. «6 ч 08 мин»), не как «кусок» чужого времени/даты.
- Любая собственная арифметика (разницы, суммы, ×в год, «часов сна» = подъём−отбой если итога нет в facts) = выдумка → reject.
- Не нормализовать «цифра где-то substring в любом токене» вслепую.

---

## D. Провайдеры (заморожено владельцем 2026-11-30, dataset path обновлён)

| Lane / роль датасета | Provider | Model |
|---|---|---|
| talk / memory / vision (прод MiniPC) | `oc` | `opencode-go/deepseek-v4.1-flash` |
| brain (продукт, **не** датасет) | `plusvibeapi` | `claude-haiku-5.5` |
| **dataset gen_a / gen_b** | `oc` (laptop OpenCode) | `opencode-go/deepseek-v4.1-flash` |
| **dataset judge** | `agy` | `gemini-4-hydrogen-medium` |

- Gen: локальный laptop `opencode` (DeepSeek). Judge: `agy` Gemini 4 Hydrogen medium (замена снятого 3.8-flash-medium, owner 2026-12-01). **PlusVibe для датасета запрещён.**
- Мёртвые: **AIHope**, **OpenRouter** — не использовать.
- Синтетические `[BRAIN FACTS]` пишет gen; живой Brain API в dataset_v2 не зовём.

Ревью v1: `docs/llm-finetune/GROK-REVIEW-v1.md`.

---

## E. Статус артефактов v2

| Артефакт | Статус |
|---|---|
| `CONTRACT.md` | C3 + future order + user `[Пользователь …]:` + BRAIN realism + UUID person_id |
| `_neyra_creds.py` / `_llm.py` | oc DeepSeek gen + agy Gemini judge (PlusVibe=0); agy RESOURCE_EXHAUSTED auto-wait |
| пилот 200 | v4: future order + RU query + lemmas; `logs/pilot200_v4.log` |
| mini30 / full prep | `--mini 30`; full: `--batch-size 500 --resume` — см. `PREP_FULL.md` |
