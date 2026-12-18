# Neyra Talk v2 — фиксация базы

_Зафиксировано: 18 декабря 2026._

## Решение

Рабочая база Talk — **v2** (Qwen3.5-2B QLoRA → GGUF Q4_K_M).

| Метрика (EVAL_V2, holdout 60, n≈18 voice) | v2 |
|---|---|
| Snap (majority) | **75%** |
| voice | **78%** |
| tool C2 | **100%** |
| invent | **0%** |
| avg_words | 8.6 |

**v3 не берём** (`EVAL_V3.md`): majority Snap ≈75%, но per-pass 68–73%; voice 78%; invent ~4% на C1 — регресс по выдумкам.

Если позже понадобится **v4** — точечное дообучение: voice-приветствия ≤2 предл. + анти-выдумки на C1. Полный пересбор датасета не планируем.

## Артефакты

- Eval: `dataset_v2/EVAL_V1.md`, `dataset_v2/EVAL_V2.md`, `dataset_v5/EVAL_V3.md`
- Веса (gitignored): `kaggle/out_v2/gguf/Qwen3.5-2B.Q4_K_M.gguf`
- Продуктовая рамка: `PRODUCT_SCOPE.md` (корень репо)

## Следующий шаг продукта

1. Подключить Talk v2 на MiniPC (`llama-server` + `llm.yaml`, API как fallback).
2. Выровнять порядок сообщений в `talk_messages.py` под CONTRACT (history → … → BRAIN → user).
