"""Loss mask for Qwen3.5 Talk FT: learn assistant (+ tool_calls), mask system/tool.

Qwen3.5 jinja inserts empty <think></think> only on the LAST assistant turn.
Options implemented here: (B) render each supervised cut so the trainable
assistant turn is last (slice long dialogs into 2–3 endpoints).
"""

from __future__ import annotations
from typing import Any

IGNORE = -100


def iter_supervised_cuts(messages: list[dict]) -> list[list[dict]]:
    """Each cut ends on an assistant message (text or tool_calls)."""
    cuts = []
    for i, m in enumerate(messages):
        if m.get("role") != "assistant":
            continue
        if not m.get("content") and not m.get("tool_calls"):
            continue
        cuts.append(messages[: i + 1])
    # keep last 3 cuts max for long dialogs
    if len(cuts) > 3:
        cuts = [cuts[0], cuts[len(cuts)//2], cuts[-1]]
    return cuts or [messages]


def build_labels(tokenizer, messages: list[dict], tools=None) -> dict[str, Any]:
    """Return input_ids + labels with IGNORE on non-assistant tokens (approx via segments)."""
    # Practical approach used in many SFT scripts: mask everything before last assistant.
    kwargs = {"tokenize": False, "add_generation_prompt": False}
    if tools:
        full = tokenizer.apply_chat_template(messages, tools=tools, **kwargs)
    else:
        full = tokenizer.apply_chat_template(messages, **kwargs)
    # prefix without last assistant
    prefix_msgs = messages[:-1]
    if tools:
        prefix = tokenizer.apply_chat_template(prefix_msgs, tools=tools, add_generation_prompt=True, tokenize=False)
    else:
        prefix = tokenizer.apply_chat_template(prefix_msgs, add_generation_prompt=True, tokenize=False)
    full_ids = tokenizer(full, add_special_tokens=False)["input_ids"]
    pref_ids = tokenizer(prefix, add_special_tokens=False)["input_ids"]
    labels = [IGNORE] * len(pref_ids) + full_ids[len(pref_ids) :]
    # pad/truncate handled by trainer
    assert len(labels) == len(full_ids)
    return {"input_ids": full_ids, "labels": labels, "prefix_token_len": len(pref_ids)}


def demo_print(tokenizer, example: dict) -> None:
    for cut in iter_supervised_cuts(example["messages"]):
        pack = build_labels(tokenizer, cut, tools=example.get("tools"))
        ids, labels = pack["input_ids"], pack["labels"]
        print("--- cut ---")
        for tid, lab in list(zip(ids, labels))[-40:]:
            tok = tokenizer.decode([tid])
            mark = "LOSS" if lab != IGNORE else "mask"
            print(f"{mark:4} {tok!r}")
