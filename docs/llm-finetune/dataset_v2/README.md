# dataset_v2 — Neyra Talk (C3)

Контракт: `CONTRACT.md` — **~85% C1** (future: TURN→STATE→BRAIN→user), **~12–18% C2** (`ask_brain`, query RU).
Hard-judge only (all axes ≥4) → `train.jsonl` / `eval.jsonl`; rejects → `rejected.jsonl`.

User replicas: `[Пользователь {label}]: …` (prod). BRAIN FACTS — без «синтетический/демо».
Gen: local OpenCode `opencode-go/deepseek-v4.1-flash`. Judge: `agy` `gemini-4-hydrogen-medium`.
PlusVibe / AIHope / OpenRouter — запрещены для датасета.

```bash
# mini gate-check
/run/media/ebluffy/Games/!Other/!Dev/AIAssist/server/.venv/bin/python build_dataset_v2.py \
  --mini 30 --workers 2

# full in batches of 500 (resume)
/run/media/ebluffy/Games/!Other/!Dev/AIAssist/server/.venv/bin/python build_dataset_v2.py \
  --target 3000 --batch-size 500 --resume --workers 2
```

См. `PREP_FULL.md`. Mode: mini20_rude.
