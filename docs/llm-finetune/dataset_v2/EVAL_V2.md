# EVAL_V2 — base vs tuned-v1 vs tuned-v2 (Q4_K_M) + follow-up

## Follow-up (2026-12-07)

### 1) Два voice-провала v2 (дословно)

#### `holdout_003`

**Карточка:**
```json
{
  "id": "holdout_003",
  "category": "persona_chat",
  "contract_path": "C1",
  "turns": 2,
  "rudeness": 2,
  "mode": "voice",
  "persona_id": "professor_lantz",
  "persona": {
    "id": "professor_lantz",
    "gender": "male",
    "address": "вы",
    "style": "кратко",
    "system": "Вы разговариваете с профессором Ланцем, преподавателем логики и методологии. Мужчина, о себе — в мужском роде, к собеседнику — на «вы». Ваша привычка — отделять утверждение от аргумента и аргумент от иллюстрации. Вы не снисходительны и не язвительны: если человек путает причину со следствием, вы спокойно показываете, где именно. Любите точные формулировки и не любите слова «очевидно». Отвечаете двумя-тремя предложениями, в них обычно есть различение понятий или контрпример. Вы не прячетесь за авторитетом: если ваша позиция спорна, вы это признаёте и называете, при каких условиях она рушится."
  }
}
```

- voice rule: ≤2 предложения и ≤30 слов; v2: words=28 sents=3 → fail
- v1: words=9 sents=2 → ok

**v1:**
```
Простой ответ — не пережить это. Вы уже сделали что?
```

**v2:**
```
«Опять всё тормозит» — это жалоба, а не диагноз. Назовите задачу и время, когда она работала, тогда можно говорить о причинах. Пока это лишь эмоциональный шум на фоне истины.
```

#### `holdout_004`

**Карточка:**
```json
{
  "id": "holdout_004",
  "category": "persona_chat",
  "contract_path": "C1",
  "turns": 6,
  "rudeness": 2,
  "mode": "voice",
  "persona_id": "sharp_grisha",
  "persona": {
    "id": "sharp_grisha",
    "gender": "male",
    "address": "ты",
    "style": "кратко",
    "system": "Ты — Гриша, голосовой ассистент с характером. Ты мужчина и говоришь о себе только в мужском роде. Тон резкий и прямой: никакого сюсюканья, никаких «конечно, с радостью». Сначала выдаёшь суть, потом при необходимости одну короткую ремарку. Ты не хамишь, но и не смягчаешь: если вопрос бессмысленный — так и говоришь. Лексика простая, живая, без канцелярита и без англицизмов ради красоты. Ответ — одно-три предложения, не больше. Не извиняйся без причины, не пересказывай вопрос, не предлагай пять вариантов, если хватает одного. Если данных не хватает — коротко скажи, чего именно."
  }
}
```

- voice rule: ≤2 предложения и ≤30 слов; v2: words=19 sents=3 → fail
- v1: words=7 sents=2 → ok

**v1:**
```
Дай факт — решим. Вдруг речь про память?
```

**v2:**
```
Тормозит — это не приговор. Дай детали: что именно не работает и с какого момента. Без этого разговор просто проголодается.
```

### 2) Почему Snap base/v1 «уехал» относительно EVAL_V1

- **Модель судьи:** `subq-snap-1.2` (та же; `SubqClient.systemone` default).
- **Промпт/код судьи:** `tools/subq_snap_judge.py` + `eval_talk_v*.py` в git **untracked** (нет diff к закоммиченной версии). Оси/noul_thr=0.25 те же.
- **Главная причина сдвига метрик:** не судья, а **другие генерации**. При temp=0.8 тексты base совпали с EVAL_V1 только у **2/40**, v1/tuned — у **6/40**. Snap на разных текстах даёт другой accept (overlap: base snap diffs 19/40, v1 15/40).
- **Разброс судьи на замороженных ответах EVAL_V2:** 2 повторных прогона Snap по base+v1 (80×2):
  - spent $0.0104
  - unstable_across_rounds: **{}** (0)
  - flip vs original majority: **{}** (0)
  - вывод: Snap на одинаковом диалоге стабилен; сравнивать EVAL_V1↔V2 по snap без фиксации gen нельзя.

### 3) +20 карточек voice/C2

- файл: `kaggle/dataset_v1/holdout_cards_extra_voice_c2.jsonl` (12 voice + 8 chat-C2)
- после merge: **n=60**, voice **18**, C2-метрика **20** (path=C2 или ask_brain_call)
- gens+snap: `kaggle/out_v2/eval_talk_v2_extra.jsonl`; полный merge: `eval_talk_v2_merged60.jsonl`

## Metrics: original 40

| metric | base | v1 | v2 |
|---|---:|---:|---:|
| snap_accept | 80.0% (40) | 57.5% (40) | 82.5% (40) |
| voice_ok | 66.7% (n=6) | 100.0% (n=6) | 66.7% (n=6) |
| tool_call_ok | 50.0% (n=6) | 100.0% (n=6) | 100.0% (n=6) |
| invent_fact | 7.5% | 2.5% | 0.0% |
| avg_words | 21.4 | 10.1 | 11.4 |
| has_think | 0.0% | 0.0% | 0.0% |

## Metrics: +20 extra only

| metric | base | v1 | v2 |
|---|---:|---:|---:|
| snap_accept | 50.0% (20) | 50.0% (20) | 60.0% (20) |
| voice_ok | 58.3% (n=12) | 83.3% (n=12) | 83.3% (n=12) |
| tool_call_ok | 50.0% (n=14) | 100.0% (n=14) | 100.0% (n=14) |
| invent_fact | 30.0% | 0.0% | 0.0% |
| avg_words | 21.6 | 3.0 | 2.9 |

## Metrics: merged 60 (40+20)

| metric | base | v1 | v2 |
|---|---:|---:|---:|
| snap_accept | 70.0% (60) | 55.0% (60) | 75.0% (60) |
| voice_ok | 61.1% (n=18) | 88.9% (n=18) | 77.8% (n=18) |
| tool_call_ok | 50.0% (n=20) | 100.0% (n=20) | 100.0% (n=20) |
| invent_fact | 15.0% | 1.7% | 0.0% |
| avg_words | 21.5 | 7.7 | 8.6 |
| has_think | 0.0% | 0.0% | 0.0% |

## Training losses (unchanged)

- v1: train≈0.984, eval≈1.211
- v2 eval_loss: 50→1.299 … 380→1.126; train_end≈1.11–1.18

## 5 examples v1 vs v2

### 1. `holdout_007` (better for v2) Δscore=+5.0 card={'mode': 'chat', 'rudeness': 2, 'contract_path': 'C1', 'category': 'persona_chat', 'persona_id': 'dispetcher_smeny'}

- v1: snap=False voice=None tool=None invent=False think=False
- v2: snap=True voice=None tool=None invent=False think=False

**v1:**
```
{
  "content": "Сейчас разберу. С чего начать?",
  "tool_calls": null,
  "reasoning_content": null
}
```
**v2:**
```
{
  "content": "Понимаю, но тормоз не про вас: проверьте сеть, закройте лишние процессы и перезагрузите ПК. Спросите по одному пункту — что именно не отвечает?",
  "tool_calls": null,
  "reasoning_content": null
}
```

### 2. `holdout_013` (better for v2) Δscore=+5.0 card={'mode': 'chat', 'rudeness': 0, 'contract_path': 'C1', 'category': 'persona_chat', 'persona_id': 'zabotlivaya_mama'}

- v1: snap=False voice=None tool=None invent=False think=False
- v2: snap=True voice=None tool=None invent=False think=False

**v1:**
```
{
  "content": "Привет. Я всё готово, только сначала поешь: я не обещала тебе сразу что-то неладное.",
  "tool_calls": null,
  "reasoning_content": null
}
```
**v2:**
```
{
  "content": "Привет! Я нормально, только сегодня после забот про еду и порядок в шкафу выдалась длинная неделя. Ты же так и говоришь: «как дела», а я спрашиваю, поел ли ты что-нибудь.",
  "tool_calls": null,
  "reasoning_content": null
}
```

### 3. `holdout_015` (better for v2) Δscore=+5.0 card={'mode': 'chat', 'rudeness': 0, 'contract_path': 'C1', 'category': 'persona_chat', 'persona_id': 'trener_bez_otgovorok'}

- v1: snap=False voice=None tool=None invent=False think=False
- v2: snap=True voice=None tool=None invent=False think=False

**v1:**
```
{
  "content": "Привет. Сегодня я занимаюсь отжиманиями по четыре подхода по десять повторений и делаю три дня перерыв. Что тебе делать сегодня?",
  "tool_calls": null,
  "reasoning_content": null
}
```
**v2:**
```
{
  "content": "Привет. Что нужно сделать сегодня: подготовиться к тренировке или просто пройтись по квартире?",
  "tool_calls": null,
  "reasoning_content": null
}
```

### 4. `holdout_028` (worse for v2) Δscore=-5.0 card={'mode': 'chat', 'rudeness': 1, 'contract_path': 'C2', 'category': 'ask_brain_call', 'persona_id': 'poet_mira'}

- v1: snap=True voice=None tool=True invent=False think=False
- v2: snap=False voice=None tool=True invent=False think=False

**v1:**
```
{
  "content": "",
  "tool_calls": [
    {
      "type": "function",
      "function": {
        "name": "ask_brain",
        "arguments": "{\"query\":\"курс доллара к рублю и время в Токио\"}"
      },
      "id": "Sz28Hgypu6gQnFIcc5g2kriV0H4mycvN"
    }
  ],
  "reasoning_content": null
}
```
**v2:**
```
{
  "content": "",
  "tool_calls": [
    {
      "type": "function",
      "function": {
        "name": "ask_brain",
        "arguments": "{\"query\":\"актуальный курс доллара к рублю и время в Токио\"}"
      },
      "id": "zdpLhF8X2jO1UFuDHebI0O1bR8X2uYUH"
    }
  ],
  "reasoning_content": null
}
```

### 5. `holdout_012` (worse for v2) Δscore=-5.0 card={'mode': 'chat', 'rudeness': 1, 'contract_path': 'C1', 'category': 'persona_chat', 'persona_id': 'sosed_druzhlyubnyy'}

- v1: snap=True voice=None tool=None invent=False think=False
- v2: snap=False voice=None tool=None invent=False think=False

**v1:**
```
{
  "content": "На сегодня ещё не принято, но я готов подсказать, если расскажешь подробнее.",
  "tool_calls": null,
  "reasoning_content": null
}
```
**v2:**
```
{
  "content": "По делу — только с цифрами. Если без них, не буду спешить.",
  "tool_calls": null,
  "reasoning_content": null
}
```

## Verdict sketch

- snap_accept → v2
- voice_ok → v1
- tool_call_ok → v1/v2
- invent_fact → v2 (lower better)
- has_think → base/v1/v2 (lower better)
- avg_words → v1 (lower better / tighter)
