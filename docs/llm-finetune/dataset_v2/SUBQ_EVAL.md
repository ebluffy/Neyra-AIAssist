# SUBQ_EVAL — Snap судья + Savant генератор (dataset_v2)

Только тест. Основной пайплайн не менялся. Ключ из `~/.config/subq/api_key` (не в репо).

**Итого траты:** $0.0931 / $4.00 (Snap $0.0252, Savant $0.0679).

## Part A — Snap как судья

- Калибровка: n=211 (60 accepted + 47 rejected + 74 seed + 30 corrupt).
- Snap input_tokens: 631057
- Low confidence share: 30.8%

### AUC (испорченные vs чистые)

| сигнал | AUC |
|---|---:|
| `natural_ru` | 0.850 |
| `persona_tone` | 0.916 |
| `fact_honesty` | 0.895 |
| `tone_state` | 0.803 |
| `fact_mismatch` | 0.835 |
| `rudeness_off` | 0.825 |
| `role_leak` | 0.895 |
| `gender_error` | 0.767 |
| `voice_too_long` | 0.709 |

### Согласие с accepted/rejected (pipeline hard_ok + любой noul ≥ thr → reject)

| noul_thr | clean keep | rejected catch | corrupt catch | agree acc/rej |
|---:|---:|---:|---:|---:|
| 0.4 | 94.0% | 23.4% | 90.0% | 75.7% |
| 0.5 | 94.0% | 21.3% | 90.0% | 75.1% |
| 0.6 | 94.0% | 21.3% | 90.0% | 75.1% |

### Подобранные пороги

- noul_thr ≈ **0.25**
- clean_keep=91.8%, rejected_catch=27.7%, corrupt_catch=90.0%

### Recall по типу порчи (noul ≥ 0.5)

| corrupt_type | noul | recall@0.5 |
|---|---|---:|
| numbers | `fact_mismatch` | 100.0% |
| gender | `gender_error` | 50.0% |
| rudeness_r3 | `rudeness_off` | 100.0% |
| role_leak | `role_leak` | 100.0% |
| voice_too_long | `voice_too_long` | 100.0% |

**Рекомендация Snap:** **гибрид** (не замена qwen-судьи 1:1).
Причина: AUC 0.71–0.92 и corrupt_catch@0.5=**90%** при clean_keep=**94%** — сильные noul-гейты (fact/role/voice/rudeness). Но rejected_catch только **~21%**: текущие reject в основном структурные гейты (sentences/invented/reply_freq), их Snap не дублирует. Практично: Snap как дешёвый pre-filter / доп. noul, оси и hard_ok оставить на OpenCode qwen (или ensemble).

## Part B — Savant как генератор

- n=30, voice=14, r≥2=13, C2=10
- gate_pass: **36.7%**
- gate+Snap accept: **33.3%**
- model refusal: **3.3%**
- avg latency: 59.0s
- avg tokens: prompt 2020, completion 4187 (reasoning 3281)
- **$0.0023/диалог**, прогноз 2000: **$4.59**

### Отказы гейтов

| reason | n |
|---|---:|
| tool_contract | 12 |
| max_sentences | 11 |
| voice_too_long | 8 |
| savant_tr_pc00438: system 5-gram leak in assistant#0 | 1 |
| savant_tr_pc00438: system 5-gram leak in assistant#1 | 1 |
| savant_tr_pc00438: system 5-gram leak in assistant#2 | 1 |
| formal_ty | 1 |
| savant_tr_pc00304: lookahead tokens not in prior turns: ['py | 1 |

**Рекомендация Savant:** **частично / нет для полного прогона**.
Причина: слишком много gate fails (37% pass), дороже/медленнее OpenCode Go flash.

Сэмплы: `docs/llm-finetune/dataset_v2/subq_eval/SAMPLES_SAVANT.md`

## Итог

- Snap судья: **гибрид** (noul pre-filter; не единственный судья)
- Savant генератор: **нет** для полного прогона (gate_pass 37%, ~59s/диалог, reasoning≈3k tok); частично возможен пилот только chat/C1
- Потрачено: **$0.0931** / $4.00
- Артефакты: `subq_eval/results/`, `subq_eval/SAMPLES_SAVANT.md`, `tools/subq_snap_judge.py`, `tools/subq_eval_run.py`

## Pilot v2 — Savant + ЖЁСТКИЙ ФОРМАТ + 1× repair

### Разбор провалов v1 (после учёта `tools` для C2)

В v1 часть «tool_contract» была ложной: не выставлялся ex['tools']=ASK_BRAIN_TOOL для C2 (как в пайплайне). Ниже — после исправления поля tools.

| bucket | n | примеры нарушений |
|---|---:|---|
| max_sentences | 5 | `tr_pc00088`: savant_v2_tr_pc00088: >1 sentences in assistant#0 (persona/global)<br>`tr_pc00370`: savant_v2_tr_pc00370: >1 sentences in assistant#0 (persona/global) |
| system_leak | 1 | `tr_pc00438`: savant_v2_tr_pc00438: system 5-gram leak in assistant#0 |
| other | 5 | `tr_pc00127`: ?<br>`tr_pc00047`: ? |
| lookahead | 1 | `tr_pc00304`: savant_v2_tr_pc00304: lookahead tokens not in prior turns: ['python'] |
| voice_too_long | 6 | `tr_pc00681`: savant_v2_tr_pc00681: voice_too_long sentences=3/2 words=34/30<br>`tr_pc00196`: savant_v2_tr_pc00196: voice_too_long sentences=3/2 words=65/30 |
| tool_contract | 1 | `tr_pc00562`: savant_v2_tr_pc00562: C2 ask_brain query must be non-empty Russian |

Типичные нарушения (из v1 JSON):
- **max_sentences**: persona «одно предложение», а `assistant#0` = «Принято. Что нужно?» (2 предл.); `ostryi_kritik` — вердикт из 3–7 предложений.
- **voice_too_long**: финал 3 предл. / 34–65 слов при лимите 2/30 (`tr_pc00196`, `tr_pc00655`, `tr_pc00704`).
- **tool_contract**: пустой ask_brain query; либо (в отчёте v1) ложный `C2 must include tools` без поля `tools` в примере.
- **system_leak / formal_ty**: `vrach_terapevt` — «Я врач-терапевт…» + «ты» у vy-персоны.

### Метрики v2

- n=30, voice=13, r≥2=12, C2=12
- gate_pass first: **93.3%**
- gate_pass after repair: **100.0%** (repair спас 2)
- final accept (gates+Snap noul_thr=0.25): **90.0%** (27)
- refusal: 0.0%
- avg latency/job: 12.4s
- **$0.0020/принятый**
- прогноз 2000 accepted: **$4.00**, стена ~**1.0 h** при 8 параллельных
- потрачено в пилоте: **$0.0540** / $2.00

| gate reason (fails after repair) | n |
|---|---:|
| _(пусто — все 30 прошли гейты после repair)_ | 0 |

Snap срезал 3/30 при noul_thr=0.25: два с `tone_state`≈3.2–3.5 (hard_ok), один voice noul≈0.256.

**Рекомендация Savant v2:** **частично да** — gate_pass 93%→100% с repair, final accept **90%** vs v1 **~33%**; ~$0.002/accept, ~1 ч на 2000 при 8×. Ещё смотреть tone_state на r2 и voice noul у Snap.
Сэмплы: `docs/llm-finetune/dataset_v2/subq_eval/SAMPLES_SAVANT_V2.md`
