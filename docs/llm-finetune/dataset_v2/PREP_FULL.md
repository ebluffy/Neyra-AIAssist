# Full-run prep (dataset_v2)

Gen: `oc` / `opencode-go/deepseek-v4.1-flash`  
Judge: `agy` / `gemini-4-hydrogen-medium`  
PlusVibe — **запрещён**. Python: `server/.venv/bin/python`.

## Mini-check (до full)

```bash
cd /run/media/ebluffy/Games/!Other/!Dev/AIAssist/docs/llm-finetune/dataset_v2
PY=/run/media/ebluffy/Games/!Other/!Dev/AIAssist/server/.venv/bin/python
$PY build_dataset_v2.py --mini 30 --workers 2 2>&1 | tee logs/mini30.log
```

Ожидание: все gates **PASS** (для mini corpus length/contract — **relaxed**).  
Артефакты: `STATS.md`, `train.jsonl`, `eval.jsonl`, `logs/mini30.log`.

### Mini vs full gates

| gate | mini-30 (relaxed) | full / pilot (strict) |
|---|---|---|
| `length_bands` | только `over_80 == 0` | `1_5` 15–30%, `6_25` 45–60%, `26_60` 10–25%, `over_80=0` |
| `contract_mix` | C2 5–35% (или n&lt;50) | C2 **12–18%** |

## Full run — батчи 500 + resume

План jobs: train ≈ 2700, eval = 300 (`--target 3000`).  
За один вызов обрабатывается до `--batch-size` **новых** train-jobs; eval стартует, когда train plan закрыт (или без batch).

```bash
cd /run/media/ebluffy/Games/!Other/!Dev/AIAssist/docs/llm-finetune/dataset_v2
PY=/run/media/ebluffy/Games/!Other/!Dev/AIAssist/server/.venv/bin/python

# Батч 1 (с нуля; не --resume)
$PY build_dataset_v2.py --target 3000 --batch-size 500 --workers 2

# Батчи 2…N — тот же CLI + --resume (читает partial_* + logs/resume_state.json)
$PY build_dataset_v2.py --target 3000 --batch-size 500 --resume --workers 2

# Повторять --resume, пока в логе не будет FULL PLAN DONE / gates finalized
```

Checkpoint’ы: `logs/partial_{train,eval}_{accepted,rejected}.jsonl`, `logs/judge/*_judge.jsonl`, `logs/resume_state.json`.  
Mid-batch gates не гоняются (`BATCH CHECKPOINT`); финализация — когда plan закрыт (или `--batch-size 0`).

Принудительно не финализировать: `--no-finalize`.

## agy RESOURCE_EXHAUSTED

В `_llm.py`: Individual quota / `RESOURCE_EXHAUSTED` → sleep до reset (+30s) → retry той же модели (до 4 wait’ов). Paid fallback нет. Лог: `agy Individual quota — sleep …`.

## OpenCode Go quota vs forecast

Forecast full (~3000 accept @ pilot~59.5%): **~20k req / ~114M tok** (см. `STATS.md` после pilot200_v4).

CLI (`opencode-cli` 2.4.3 `stats --models`) показывает **исторический** расход Go DeepSeek (токены/steps, cost $0), **остаток лимита Go не отдаёт**. Remaining quota — **unknown** из CLI/account; перед full сверяй лимит в UI OpenCode Go / биллинге вручную.
