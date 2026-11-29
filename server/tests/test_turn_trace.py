from core.agent.model_trace import turn_stats


def _report():
    return {
        "duration_ms": 1200,
        "calls": [{"lane": "brain", "duration_ms": 400}, {"lane": "talk", "duration_ms": 800}],
    }


def test_turn_stats_carries_bounded_public_brain_trace():
    trace = {
        "mode": "deep_think",
        "reasoning": "r" * 9000,
        "plan": "p" * 5000,
        "tools": [
            {"name": f"tool-{i}", "status": "ok", "detail": "x" * 400, "duration_ms": 5, "private": "secret"}
            for i in range(30)
        ],
        "raw": "secret",
    }
    stats = turn_stats(_report(), trace)
    assert stats is not None
    public = stats["trace"]
    assert public["mode"] == "deep_think"
    assert len(public["reasoning"]) == 8000
    assert len(public["plan"]) == 4000
    assert len(public["tools"]) == 24
    assert len(public["tools"][0]["detail"]) == 300
    assert "private" not in public["tools"][0]
    assert "raw" not in public
    assert "secret" not in str(stats)


def test_turn_stats_omits_empty_or_unknown_trace():
    assert "trace" not in turn_stats(_report(), {"mode": "plain_chat"})
    assert "trace" not in turn_stats(_report(), {"mode": "tool_intent"})
    trace = turn_stats(_report(), {"tools": [{"name": "", "status": "ok"}, {"name": "web_search", "status": "done"}]})
    assert trace["trace"]["tools"] == [{"name": "web_search"}]
    assert "trace" not in turn_stats(_report(), None)
