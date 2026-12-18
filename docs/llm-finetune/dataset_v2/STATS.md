# STATS — dataset_v2 train_v2_merged (SubQ fill + batch1)

- file: `artifacts/train_v2_merged.jsonl`
- total: **1621**
- inputs: batch1(entity-fixed)=763 + subq_accepted=859 + rescued=0
- near-dup dropped: 1
- entity rewrite passes: {'pre_dedup': {'rewritten': 117, 'skip_unsure': 8}, 'post_dedup': {}, 'over_3pct': []}
- per_example gates: ok=1444/1621 fail=177 (все 177 — legacy batch1 voice_too_long/>1 sent; subq_accepted 0 fail; rewrite не добавил)
- entity ≤3%: **PASS** (top below)
- SubQ spent (resume): **$6.09**
- PlusVibe/OpenCode: **0**

## Rescue (entity_freq)

- entity_freq rejects: 739
- Snap pass (saved nouls/scores, thr=0.25): 739
- with dialog in reject log: 0
- without dialog (unrecoverable): 739
- rescued into merge: **0**

_Причина 0 rescued: `subq_build` писал entity_freq reject без `example` (только id+meta+reason)._

## Mode

- voice: 507 (31.3%)
- chat: 1114 (68.7%)

## Rudeness

- r0: 798 (49.2%)
- r1: 595 (36.7%)
- r2: 191 (11.8%)
- r3: 37 (2.3%)
- r2+r3: 228 (14.1%)

## Contract

- C1: 1320 (81.4%)
- C2: 301 (18.6%)

## Persona gender

- male: 722 (44.5%)
- female: 636 (39.2%)
- neutral: 263 (16.2%)

## Source

- savant: 858 (52.9%)
- deepseek: 763 (47.1%)

## Top-20 entities

| entity | n | share |
|---|---:|---:|
| Тамара | 48 | 3.0% |
| Рита | 48 | 3.0% |
| Гринёв | 48 | 3.0% |
| Надежда | 48 | 3.0% |
| Анисья | 48 | 3.0% |
| Кравцов | 48 | 3.0% |
| Фаина | 48 | 3.0% |
| Софья | 48 | 3.0% |
| Нина | 48 | 3.0% |
| Алексей | 48 | 3.0% |
| Мария | 48 | 3.0% |
| Евгений | 48 | 3.0% |
| Казанский | 48 | 3.0% |
| Марина | 48 | 3.0% |
| Варвара | 48 | 3.0% |
| Ковалёв | 48 | 3.0% |
| Ласточка | 48 | 3.0% |
| Соколова | 48 | 3.0% |
| Глафира | 48 | 3.0% |
| Клим | 48 | 3.0% |

## Samples

- `SAMPLES_FINAL.md` — 10 random (цель: 3 rescued; факт зависит от rescue)
- `SNAP_REJECT_REVIEW.md` — разбор snap_reject
