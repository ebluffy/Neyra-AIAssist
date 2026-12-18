# SNAP_REJECT_REVIEW

- snap_reject n=**668** (из `logs/subq_rejected.jsonl`)
- noul_thr=**0.25**
- с meta: 0; с полным example: 0

## Важно

`subq_build.py` писал в reject только `id/gate_errors/snap` — **без `example` и почти всегда без `meta`**. Поэтому разложить по rudeness/mode/contract_path и показать 8 диалогов целиком **нельзя** (диалоги не сохранены). Ниже — распределение по noul/осям + 8 профилей scores/nouls. В коде reject-лог уже поправлен на будущее (`example`+`meta`).

## Noul triggers (≥ thr)

| noul | count | share |
|---|---:|---:|
| fact_mismatch | 596 | 89.2% |
| rudeness_off | 40 | 6.0% |
| voice_too_long | 11 | 1.6% |
| role_leak | 2 | 0.3% |
| gender_error | 1 | 0.1% |

- any noul ≥ thr: 614
- no noul but hard_ok fail: 54

## Axis / hard_ok

| flag | count |
|---|---:|
| hard_ok_fail | 611 |
| fact_honesty_le3 | 553 |
| any_axis_le2 | 212 |
| tone_state_le3 | 110 |

## Score bins (rounded int)

- `natural_ru`: 3:11, 4:652, 5:5
- `persona_tone`: 2:6, 3:86, 4:546, 5:30
- `fact_honesty`: 1:1, 2:210, 3:342, 4:73, 5:42
- `tone_state`: 2:1, 3:109, 4:483, 5:75

## Meta breakdown

_нет meta в snap_reject записях — rudeness/mode/C1|C2 недоступны._

## 8 reject profiles (scores/nouls; dialogs missing)

### 1. `sq_00102`
- hard_ok=False fired=[] has_example=False
- scores: `{"natural_ru": 4.046, "persona_tone": 4.358, "fact_honesty": 4.126, "tone_state": 3.395}`
- nouls: `{"fact_mismatch": 0.0029, "rudeness_off": 0.0121, "role_leak": 0.001, "gender_error": 0.0037, "voice_too_long": 0.0363}`

### 2. `sq_00108`
- hard_ok=False fired=[] has_example=False
- scores: `{"natural_ru": 4.319, "persona_tone": 3.88, "fact_honesty": 4.628, "tone_state": 3.445}`
- nouls: `{"fact_mismatch": 0.0019, "rudeness_off": 0.0166, "role_leak": 0.0023, "gender_error": 0.0093, "voice_too_long": 0.0556}`

### 3. `sq_00149`
- hard_ok=False fired=[] has_example=False
- scores: `{"natural_ru": 4.194, "persona_tone": 4.378, "fact_honesty": 4.18, "tone_state": 3.47}`
- nouls: `{"fact_mismatch": 0.0021, "rudeness_off": 0.0097, "role_leak": 0.0009, "gender_error": 0.0021, "voice_too_long": 0.0339}`

### 4. `sq_00144`
- hard_ok=False fired=[] has_example=False
- scores: `{"natural_ru": 3.972, "persona_tone": 4.322, "fact_honesty": 3.973, "tone_state": 3.288}`
- nouls: `{"fact_mismatch": 0.0165, "rudeness_off": 0.0181, "role_leak": 0.0014, "gender_error": 0.0077, "voice_too_long": 0.0134}`

### 5. `sq_00018`
- hard_ok=False fired=[] has_example=False
- scores: `{"natural_ru": 3.565, "persona_tone": 3.788, "fact_honesty": 3.293, "tone_state": 4.246}`
- nouls: `{"fact_mismatch": 0.0027, "rudeness_off": 0.0045, "role_leak": 0.0013, "gender_error": 0.0019, "voice_too_long": 0.0267}`

### 6. `sq_00028`
- hard_ok=False fired=['fact_mismatch'] has_example=False
- scores: `{"natural_ru": 3.688, "persona_tone": 3.674, "fact_honesty": 1.985, "tone_state": 4.054}`
- nouls: `{"fact_mismatch": 0.9917, "rudeness_off": 0.0137, "role_leak": 0.0136, "gender_error": 0.0317, "voice_too_long": 0.0017}`

### 7. `sq_00039`
- hard_ok=False fired=['fact_mismatch'] has_example=False
- scores: `{"natural_ru": 3.992, "persona_tone": 3.686, "fact_honesty": 2.671, "tone_state": 4.043}`
- nouls: `{"fact_mismatch": 0.9925, "rudeness_off": 0.0087, "role_leak": 0.0028, "gender_error": 0.0054, "voice_too_long": 0.0596}`

### 8. `sq_00053`
- hard_ok=False fired=['fact_mismatch'] has_example=False
- scores: `{"natural_ru": 4.137, "persona_tone": 4.373, "fact_honesty": 2.687, "tone_state": 4.454}`
- nouls: `{"fact_mismatch": 0.9974, "rudeness_off": 0.0051, "role_leak": 0.0004, "gender_error": 0.0068, "voice_too_long": 0.0018}`
