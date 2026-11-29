import asyncio

import pytest

from core.llm.limits import ProviderBusy, QueueLimiter


def test_limits_concurrency_and_skips_owner_at_cap():
    async def scenario():
        limiter = QueueLimiter(max_concurrent=2, queue_timeout=1, per_owner=1)
        await limiter.acquire("a")
        await limiter.acquire("b")
        order = []

        async def waiter(owner):
            await limiter.acquire(owner)
            order.append(owner)
            await asyncio.sleep(0)
            limiter.release(owner)

        tasks = [asyncio.create_task(waiter(owner)) for owner in ("a", "a", "c")]
        await asyncio.sleep(0.01)
        assert limiter.snapshot()["active"] == 2
        assert limiter.snapshot()["queued"] == 3
        limiter.release("b")
        await asyncio.sleep(0.01)
        # "a" уже занимает слот, поэтому честно получает "c".
        assert order == ["c"]
        limiter.release("a")
        await asyncio.sleep(0.01)
        assert order[:2] == ["c", "a"]
        await asyncio.gather(*tasks, return_exceptions=True)
        assert limiter.snapshot()["active"] == 0

    asyncio.run(scenario())


def test_queue_timeout_is_busy_and_does_not_leak_a_slot():
    async def scenario():
        limiter = QueueLimiter(max_concurrent=1, queue_timeout=0.05)
        await limiter.acquire("a")
        with pytest.raises(ProviderBusy) as busy:
            await limiter.acquire("b")
        assert busy.value.retry_after >= 1
        assert limiter.snapshot()["queued"] == 0
        limiter.release("a")
        await limiter.acquire("c")
        limiter.release("c")
        assert limiter.snapshot()["active"] == 0

    asyncio.run(scenario())


def test_queue_is_bounded():
    async def scenario():
        limiter = QueueLimiter(max_concurrent=1, queue_timeout=10, max_queue=1)
        await limiter.acquire("a")
        waiting = asyncio.create_task(limiter.acquire("b"))
        await asyncio.sleep(0.01)
        with pytest.raises(ProviderBusy):
            await limiter.acquire("c")
        limiter.release("a")
        await waiting
        limiter.release("b")

    asyncio.run(scenario())


def test_cancelled_waiter_is_removed_and_does_not_steal_a_slot():
    async def scenario():
        limiter = QueueLimiter(max_concurrent=1, queue_timeout=10)
        await limiter.acquire("a")
        waiting = asyncio.create_task(limiter.acquire("b"))
        await asyncio.sleep(0.01)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert limiter.snapshot()["queued"] == 0
        limiter.release("a")
        await limiter.acquire("c")
        limiter.release("c")

    asyncio.run(scenario())


def test_public_busy_message_is_not_generic_failure():
    from core.agent.public_errors import public_chat_error

    text = public_chat_error({"code": "provider_busy"})
    assert "занята" in text.lower()
    assert "не удалось" not in text.lower()


def test_free_slot_is_not_blocked_by_owner_at_cap():
    async def scenario():
        limiter = QueueLimiter(max_concurrent=4, queue_timeout=0.5, per_owner=1)
        await limiter.acquire("a")
        blocked = asyncio.create_task(limiter.acquire("a"))
        await asyncio.sleep(0.01)
        assert limiter.snapshot()["active"] == 1
        # B не должен ждать, пока A упрётся в per_owner: свободные слоты есть.
        await asyncio.wait_for(limiter.acquire("b"), timeout=0.1)
        assert limiter.snapshot()["active"] == 2
        limiter.release("b")
        limiter.release("a")
        await blocked
        limiter.release("a")

    asyncio.run(scenario())


def test_cancel_after_grant_hands_slot_to_next_waiter():
    async def scenario():
        limiter = QueueLimiter(max_concurrent=1, queue_timeout=1)
        await limiter.acquire("a")
        first = asyncio.create_task(limiter.acquire("b"))
        second = asyncio.create_task(limiter.acquire("c"))
        await asyncio.sleep(0.01)
        limiter.release("a")          # слот выдан b
        first.cancel()                # b отменили до пробуждения
        with pytest.raises(asyncio.CancelledError):
            await first
        await asyncio.wait_for(second, timeout=0.5)  # c должен получить слот
        limiter.release("c")
        assert limiter.snapshot()["active"] == 0

    asyncio.run(scenario())


def test_talk_stream_gets_busy_before_first_token_timer_and_does_not_retry():
    from types import SimpleNamespace

    from core.agent.llm_stream import astream_text_with_fallback
    from core.llm.limits import limiter_for

    class Model:
        provider_name = "fake"
        calls = 0

        async def astream(self, messages):
            type(self).calls += 1
            raise AssertionError("provider must not be called while the queue is full")

    async def scenario():
        agent = SimpleNamespace(config={"llm": {"max_concurrent_requests": 1, "queue_timeout_seconds": 0.05}})
        limiter = limiter_for(agent)
        await limiter.acquire("")
        try:
            with pytest.raises(ProviderBusy):
                async for _ in astream_text_with_fallback(agent, [], llm=Model()):
                    pass
            assert Model.calls == 0
        finally:
            limiter.release("")

    asyncio.run(scenario())


def test_invoke_releases_slot_after_provider_exception(tmp_path):
    import asyncio

    from core.agent.model_trace import invoke
    from core.llm.limits import limiter_stats
    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "invoke-fail")
    agent.config["llm"]["max_concurrent_requests"] = 1
    agent.llm_talk.errors.append(RuntimeError("provider down"))

    async def scenario():
        try:
            await invoke(agent, agent.llm_talk, [], lane="talk", purpose="reply")
        except RuntimeError:
            pass
        stats = limiter_stats()
        assert stats is not None
        assert stats["active"] == 0 and stats["queued"] == 0

    try:
        asyncio.run(scenario())
    finally:
        agent.memory_hub.close()


def test_busy_at_turn_entry_returns_provider_busy_not_exception(tmp_path):
    from core.llm.limits import limiter_for
    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "turn-busy")
    agent.config["llm"]["max_concurrent_requests"] = 1
    agent.config["llm"]["queue_timeout_seconds"] = 0.05
    published = []
    agent._publish_chat_turn_failed = lambda **kwargs: published.append(kwargs)

    async def scenario():
        limiter = limiter_for(agent)
        await limiter.acquire("other")
        try:
            discord_id = "discord-test-user"
            out = await agent.chat("привет", discord_user_id=discord_id, channel_id="77")
            assert out["code"] == "provider_busy"
            chunks = [chunk async for chunk in agent.chat_stream("привет", discord_user_id=discord_id, channel_id="77")]
            errors = [chunk for chunk in chunks if chunk.get("type") == "error"]
            assert errors and errors[-1]["code"] == "provider_busy"
            expected = agent._resolve_internal_user_id(discord_id, None, None)
            assert len(published) == 2
            assert all(item["internal_user_id"] == expected for item in published)
            assert published[-1]["error"] == "provider_busy"
        finally:
            limiter.release("other")

    try:
        asyncio.run(scenario())
    finally:
        agent.memory_hub.close()


def test_invoke_none_inside_turn_reuses_the_turn_slot(tmp_path):
    from core.agent.model_trace import invoke
    from core.llm.limits import turn_slot
    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "nested-bg")
    agent.config["llm"]["max_concurrent_requests"] = 1
    agent.config["llm"]["queue_timeout_seconds"] = 0.05

    async def scenario():
        async with turn_slot(agent):
            from langchain_core.messages import HumanMessage

            response = await invoke(None, agent.llm_talk, [HumanMessage(content="x")], lane="talk", purpose="rewrite")
            assert response.content

    try:
        asyncio.run(scenario())
    finally:
        agent.memory_hub.close()


def test_background_invoke_uses_bg_bucket_and_timeout(monkeypatch, tmp_path):
    import core.llm.limits as limits
    from core.agent.model_trace import invoke
    from langchain_core.messages import HumanMessage
    from offline_support import offline_agent

    monkeypatch.setattr(limits, "DEFAULT_BACKGROUND_TIMEOUT", 0.05)
    agent = offline_agent(tmp_path / "bg-bucket")

    async def scenario():
        limiter = limits.background_limiter()
        await limiter.acquire("bg:anonymous")
        try:
            with pytest.raises(ProviderBusy):
                await invoke(None, agent.llm_talk, [HumanMessage(content="x")], lane="memory", purpose="memory")
        finally:
            limiter.release("bg:anonymous")

    try:
        asyncio.run(scenario())
    finally:
        agent.memory_hub.close()


def test_one_limiter_is_shared_between_event_loops():
    import threading
    from types import SimpleNamespace

    from core.llm import limits

    agent = SimpleNamespace(config={"llm": {"max_concurrent_requests": 1, "queue_timeout_seconds": 0.2}})
    acquired = threading.Event()
    release = threading.Event()
    result = {}

    def holder():
        async def run():
            limiter = limits.limiter_for(agent)
            await limiter.acquire("holder")
            acquired.set()
            await asyncio.to_thread(release.wait)
            limiter.release("holder")

        asyncio.run(run())

    def contender():
        acquired.wait()
        async def run():
            limiter = limits.limiter_for(agent)
            try:
                await limiter.acquire("contender")
                result["ok"] = True
                limiter.release("contender")
            except ProviderBusy:
                result["busy"] = True

        asyncio.run(run())

    first = threading.Thread(target=holder)
    second = threading.Thread(target=contender)
    first.start()
    second.start()
    try:
        second.join(timeout=5)
        assert result.get("busy") is True
    finally:
        release.set()
        first.join(timeout=5)
    assert limits.limiter_stats()["active"] == 0


def test_spawn_background_does_not_inherit_turn_slot(tmp_path):
    from core.agent.model_trace import spawn_background
    from core.llm.limits import TURN_SLOT, turn_slot
    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "spawn-bg")
    seen = {}

    async def factory():
        seen["slot"] = TURN_SLOT.get()
        return "done"

    async def scenario():
        async with turn_slot(agent):
            job = spawn_background(agent, "test_background", factory)
            await job
        assert seen["slot"] is None

    try:
        asyncio.run(scenario())
    finally:
        agent.memory_hub.close()


def test_provider_busy_is_retryable_for_background():
    from core.llm.limits import ProviderBusy
    from core.llm.retry import is_retryable_llm_error

    assert is_retryable_llm_error(ProviderBusy()) is True


def test_snapshot_separates_background_counts():
    limiter = QueueLimiter(max_concurrent=2, queue_timeout=1, per_owner=2)
    asyncio.run(limiter.acquire("bg:one"))
    snap = limiter.snapshot()
    assert snap["bg_active"] == 1 and snap["active"] == 1
    limiter.release("bg:one")


def test_background_trace_uses_bg_bucket(tmp_path, monkeypatch):
    import core.llm.limits as limits
    from core.agent.model_trace import ACTIVE_TRACE, TurnTrace, invoke
    from langchain_core.messages import HumanMessage
    from offline_support import offline_agent

    monkeypatch.setattr(limits, "DEFAULT_BACKGROUND_TIMEOUT", 0.05)
    agent = offline_agent(tmp_path / "bg-trace")
    trace = TurnTrace(None, None, agent.config, kind="background")

    async def scenario():
        limiter = limits.background_limiter()
        await limiter.acquire("bg:anonymous")
        token = ACTIVE_TRACE.set(trace)
        try:
            with pytest.raises(ProviderBusy):
                await invoke(agent, agent.llm_talk, [HumanMessage(content="x")], lane="memory", purpose="memory")
        finally:
            ACTIVE_TRACE.reset(token)
            limiter.release("bg:anonymous")

    try:
        asyncio.run(scenario())
    finally:
        agent.memory_hub.close()


def test_turn_slot_owner_is_canonical_user_not_anonymous(tmp_path):
    from core.llm.limits import limiter_for
    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "owner-key")
    agent.config["llm"]["max_concurrent_requests"] = 2
    agent.config["llm"]["queue_timeout_seconds"] = 1

    async def scenario():
        limiter = limiter_for(agent)
        alice = agent._resolve_internal_user_id(None, "alice")
        await limiter.acquire(alice)
        try:
            busy = await agent.chat("привет", username="alice")
            assert busy["code"] == "provider_busy"
            bob = await agent.chat("привет", username="bob")
            assert "code" not in bob
            alice_stream = [chunk async for chunk in agent.chat_stream("привет", username="alice")]
            assert any(chunk.get("code") == "provider_busy" for chunk in alice_stream if chunk.get("type") == "error")
            bob_stream = [chunk async for chunk in agent.chat_stream("привет", username="bob")]
            assert not any(chunk.get("type") == "error" for chunk in bob_stream)
        finally:
            limiter.release(alice)

    try:
        asyncio.run(scenario())
    finally:
        agent.memory_hub.close()


def test_closed_waiter_loop_returns_slot_to_pool():
    import time

    from core.llm import limits

    limiter = QueueLimiter(max_concurrent=1, queue_timeout=1)
    limiter._active = 1
    limiter._owners["a"] = 1
    dead_loop = asyncio.new_event_loop()
    future = dead_loop.create_future()
    dead_loop.close()
    limiter._waiters.append(limits._Waiter("b", dead_loop, future, time.monotonic()))
    limiter.release("a")
    assert limiter.snapshot()["active"] == 0
    assert limiter.snapshot()["queued"] == 0


def test_turn_owner_never_returns_raw_platform_ids():
    from core.agent.model_trace import ACTIVE_TRACE, TurnTrace
    from core.llm.limits import turn_owner

    trace = TurnTrace("discord-snowflake", "desktop:session")
    token = ACTIVE_TRACE.set(trace)
    try:
        assert turn_owner() == ""
        trace.memory_owner_id = "person-uuid"
        assert turn_owner() == "person-uuid"
    finally:
        ACTIVE_TRACE.reset(token)


def test_internal_uid_prefers_trace_memory_owner(tmp_path):
    from core.agent.model_trace import ACTIVE_TRACE, TurnTrace
    from core.agent.turn_events import internal_uid_for_turn
    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "trace-owner")
    trace = TurnTrace("discord-snowflake", "desktop:session", memory_owner_id="person-uuid")
    token = ACTIVE_TRACE.set(trace)
    try:
        assert internal_uid_for_turn(agent, discord_user_id="discord-snowflake", username="x") == "person-uuid"
    finally:
        ACTIVE_TRACE.reset(token)
        agent.memory_hub.close()


def test_desktop_sessions_of_one_owner_share_queue_key(tmp_path):
    from core.llm.limits import limiter_for
    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "desktop-owner")
    agent.config["llm"]["max_concurrent_requests"] = 2
    agent.config["llm"]["queue_timeout_seconds"] = 1

    async def scenario():
        limiter = limiter_for(agent)
        owner = agent._resolve_internal_user_id(None, "desktop:alice")
        await limiter.acquire(owner)
        try:
            for channel in ("desktop:s1", "desktop:s2"):
                out = await agent.chat("привет", username="desktop:alice", channel_id=channel)
                assert out["code"] == "provider_busy"
            bob = await agent.chat("привет", username="desktop:bob", channel_id="desktop:s3")
            assert "code" not in bob
            alice_stream = [chunk async for chunk in agent.chat_stream("привет", username="desktop:alice", channel_id="desktop:s1")]
            assert any(chunk.get("code") == "provider_busy" for chunk in alice_stream if chunk.get("type") == "error")
            bob_stream = [chunk async for chunk in agent.chat_stream("привет", username="desktop:bob", channel_id="desktop:s3")]
            assert not any(chunk.get("type") == "error" for chunk in bob_stream)
        finally:
            limiter.release(owner)

    try:
        asyncio.run(scenario())
    finally:
        agent.memory_hub.close()


def test_discord_trace_owner_is_canonical_for_chat(tmp_path):
    from core.llm.limits import limiter_for
    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "discord-owner")
    agent.config["llm"]["max_concurrent_requests"] = 2
    agent.config["llm"]["queue_timeout_seconds"] = 1

    async def scenario():
        limiter = limiter_for(agent)
        first = agent._resolve_internal_user_id("discord-test-one", None, None)
        second = agent._resolve_internal_user_id("discord-test-two", None, None)
        assert first != second
        await limiter.acquire(first)
        try:
            busy = await agent.chat("привет", discord_user_id="discord-test-one", channel_id="c1")
            assert busy["code"] == "provider_busy"
            other = await agent.chat("привет", discord_user_id="discord-test-two", channel_id="c2")
            assert "code" not in other
            busy_stream = [chunk async for chunk in agent.chat_stream("привет", discord_user_id="discord-test-one", channel_id="c1")]
            assert any(chunk.get("code") == "provider_busy" for chunk in busy_stream if chunk.get("type") == "error")
            other_stream = [chunk async for chunk in agent.chat_stream("привет", discord_user_id="discord-test-two", channel_id="c2")]
            assert not any(chunk.get("type") == "error" for chunk in other_stream)
        finally:
            limiter.release(first)

    try:
        asyncio.run(scenario())
    finally:
        agent.memory_hub.close()
