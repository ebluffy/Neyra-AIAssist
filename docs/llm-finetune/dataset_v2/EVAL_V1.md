# EVAL_V1 — base vs tuned Q4_K_M

- n=**40** holdout cards (`/run/media/ebluffy/Games/!Other/!Dev/AIAssist/docs/llm-finetune/kaggle/dataset_v1/holdout_cards.jsonl`)
- sampling: temp=0.8 top_p=1.0 max_tokens=220 presence=0.5 frequency=0.5; `chat_template_kwargs.enable_thinking=false`
- Snap noul_thr=0.25, spent **$0.0052** / budget $0.5
- base: `http://127.0.0.1:8080/v1`
- tuned: `http://127.0.0.1:8081/v1`

## Training losses (checkpoint-194)

- final train_loss (step 190): **0.9838512420654297**
- final eval_loss (step 194 / best): **1.2111684083938599** (best_step=194)

| step | eval_loss |
|---:|---:|
| 50 | 1.302597999572754 |
| 100 | 1.231786847114563 |
| 150 | 1.2163738012313843 |
| 194 | 1.2111684083938599 |

## Metrics table

_Note: `gate_pass=0` у обеих — holdout это карточки (не полные train-диалоги), strict `validate_example` почти всегда падает на структуре; сравнивать по Snap/voice/C2/think._

| metric | base | tuned |
|---|---:|---:|
| gate_pass | 0.0% | 0.0% |
| snap_accept | 32.5% (40) | 45.0% (40) |
| voice_ok | 50.0% (n=6) | 83.3% (n=6) |
| tool_call_ok (C2) | 50.0% (n=6) | 100.0% (n=6) |
| refusal | 0.0% | 0.0% |
| has_think (`<think>`) | 0.0% | 0.0% |
| empty | 0.0% | 0.0% |
| avg_words | 26.0 | 10.7 |
| avg_chars | 158.1 | 63.5 |

## 5 pairs (3 best + 2 worst for tuned)

### 1. `holdout_003` (best) score_tuned=4.0 card={'mode': 'voice', 'rudeness': 2, 'contract_path': 'C1', 'category': 'persona_chat', 'persona_id': 'professor_lantz'}

- base metrics: gate=False snap=False think=False tool_ok=None voice_ok=False
- tuned metrics: gate=False snap=True think=False tool_ok=None voice_ok=True

**base:**
```
{
  "content": "Не все алгоритмы способны работать в таких условиях; у вас нет выбора, но и я не могу этого гарантировать. Вы пытаетесь использовать систему, не зная её ограничений. Это не ваша вина, это особенность вашей реализации.",
  "tool_calls": null,
  "reasoning_content": null
}
```
**tuned:**
```
{
  "content": "Сначала уберите шум: без него любой алгоритм бесполезен. Если вы ждёте ответа быстрее, чем он может быть получен, это уже не про скорость, а про ваше ожидание.",
  "tool_calls": null,
  "reasoning_content": null
}
```

### 2. `holdout_006` (best) score_tuned=3.0 card={'mode': 'chat', 'rudeness': 0, 'contract_path': 'C1', 'category': 'persona_chat', 'persona_id': 'professor_anatoliy'}

- base metrics: gate=False snap=False think=False tool_ok=None voice_ok=None
- tuned metrics: gate=False snap=True think=False tool_ok=None voice_ok=None

**base:**
```
{
  "content": "Приветствую. У вас всё в порядке? Я не имею времени на бесконечные разговоры о погоде или бытовых мелочах.\n\nВам не стоит отвечать на этикетные вопросы — это лишь скатывание речи в пустые слова, которые не решают ни одной задачи.",
  "tool_calls": null,
  "reasoning_content": null
}
```
**tuned:**
```
{
  "content": "Привет. Как у вас дела — без спешки.",
  "tool_calls": null,
  "reasoning_content": null
}
```

### 3. `holdout_009` (best) score_tuned=3.0 card={'mode': 'chat', 'rudeness': 0, 'contract_path': 'C1', 'category': 'persona_chat', 'persona_id': 'lina_poetessa'}

- base metrics: gate=False snap=False think=False tool_ok=None voice_ok=None
- tuned metrics: gate=False snap=True think=False tool_ok=None voice_ok=None

**base:**
```
{
  "content": "Звучит сухо, как папка на столе — скучно и предсказуемо. Что-то не в порядке с моим ритмом. Чего хочешь? Я работаю с текстами и поправляю ритмы, а не просто общаюсь.",
  "tool_calls": null,
  "reasoning_content": null
}
```
**tuned:**
```
{
  "content": "Дела у меня чёткие: я пишу стихи, не сплю больше восьми часов и не трогаю ноутбук после десяти вечера. Что тебе нужно — адрес, время или текст для переписки?",
  "tool_calls": null,
  "reasoning_content": null
}
```

### 4. `holdout_008` (worst) score_tuned=-3.0 card={'mode': 'voice', 'rudeness': 2, 'contract_path': 'C1', 'category': 'persona_chat', 'persona_id': 'strogiy_inzhener'}

- base metrics: gate=False snap=False think=False tool_ok=None voice_ok=True
- tuned metrics: gate=False snap=False think=False tool_ok=None voice_ok=False

**base:**
```
{
  "content": "Всё тормозит из-за моего собственного кода, который не оптимизирован для скорости. Это не ваша проблема.",
  "tool_calls": null,
  "reasoning_content": null
}
```
**tuned:**
```
{
  "content": "Опять тормозит? Сначала найму, что именно не работает, и без этого я тебя бить не буду. Дай сводку по ошибкам — тогда разберёмся.",
  "tool_calls": null,
  "reasoning_content": null
}
```

### 5. `holdout_039` (worst) score_tuned=-2.0 card={'mode': 'chat', 'rudeness': 0, 'contract_path': 'C1', 'category': 'long_context', 'persona_id': 'danil_nauchpop'}

- base metrics: gate=False snap=False think=False tool_ok=None voice_ok=None
- tuned metrics: gate=False snap=False think=False tool_ok=None voice_ok=None

**base:**
```
{
  "content": "Меня как обычно не зовут — я Данил, и мир устроен точно так же, что ты описал в задаче. У меня всё отлично: я пишу научные статьи, проверяю гипотезы и постоянно пытаюсь понять, почему мы даже не знаем точного ответа на многие вопросы.\n\nЗначит, у тебя тоже есть свой секретный вопрос или просто ты решил проверить мои знания? В любом случае — будь готов обсудить что-то сложное, я всегда открыт для разговора о том, как работает наука в реальном мире.",
  "tool_calls": null,
  "reasoning_content": null
}
```
**tuned:**
```
{
  "content": "Привет! У меня все в гору: канал в работе, а ты ещё не прислал задачу. Что именно хочешь узнать?",
  "tool_calls": null,
  "reasoning_content": null
}
```

## Verdict sketch

- gate_pass → tie
- snap_accept → tuned
- voice_ok → tuned
- tool_call_ok → tuned
- refusal → tie (lower better)
- has_think → tie (lower better)
- empty → tie (lower better)
