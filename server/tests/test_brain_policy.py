"""Brain planner policy: plain chat must not pay for a second LLM call."""
from types import SimpleNamespace

from core.agent.brain_policy import (
    TOOL_FAMILY,
    TOOL_FAMILY_HINTS,
    brain_mode,
    looks_like_tool_request,
    should_run_brain,
)


def agent(mode: str = "auto", *, tools=True, capabilities=None):
    return SimpleNamespace(
        config={
            "agent": {"brain": {"mode": mode}},
            "mcp_client": {"llm_tool_calls": tools},
        },
        tools={"dummy": object()} if tools else {},
        llm_brain_capabilities=capabilities,
    )


def prep(*, native_vision: bool = False):
    return SimpleNamespace(brain_native_vis=native_vision)


def test_plain_chat_skips_brain_in_auto_mode():
    run, reason = should_run_brain(
        agent(), prep(), deep_think=False, user_message="привет, как дела?",
        tools_available_override=True,
    )
    assert run is False
    assert reason == "plain_chat"


def test_explicit_deep_think_wins_even_in_off_mode():
    run, reason = should_run_brain(
        agent("off"), prep(), deep_think=True, user_message="привет",
        tools_available_override=False,
    )
    assert run is True
    assert reason == "deep_think"


def test_always_and_off_modes():
    assert should_run_brain(
        agent("always"), prep(), deep_think=False, user_message="привет",
        tools_available_override=False,
    ) == (True, "mode_always")
    assert should_run_brain(
        agent("off"), prep(), deep_think=False, user_message="найди файл отчёт",
        tools_available_override=True,
    ) == (False, "mode_off")


def test_auto_runs_for_tool_intent_only_when_tools_exist():
    assert should_run_brain(
        agent(), prep(), deep_think=False, user_message="найди файл отчёт",
        tools_available_override=True,
    ) == (True, "tool_intent")
    assert should_run_brain(
        agent(), prep(), deep_think=False, user_message="найди файл отчёт",
        tools_available_override=False,
    ) == (False, "no_tools")


def test_auto_runs_for_native_vision():
    assert should_run_brain(
        agent(), prep(native_vision=True), deep_think=False,
        user_message="что на картинке?", vision_images=[("image/png", "x")],
        tools_available_override=False,
    ) == (True, "native_vision")


def test_off_mode_still_runs_for_native_vision():
    assert should_run_brain(
        agent("off"), prep(native_vision=True), deep_think=False,
        user_message="что на картинке?", vision_images=[("image/png", "x")],
        tools_available_override=False,
    ) == (True, "native_vision")


def test_auto_skips_when_brain_provider_has_no_tools():
    run, reason = should_run_brain(
        agent(capabilities={"supports_tool_calls": False}), prep(),
        deep_think=False, user_message="запусти программу",
        tools_available_override=True,
    )
    assert run is False
    assert reason == "tools_unsupported"


def test_tool_hints_cover_ru_and_en():
    for text in (
        "найди файл отчёт", "какая погода завтра", "what time is it",
        "search the web for docs", "open youtube", "turn the volume up",
        "pause the music", "remember that I like tea", "who is Vasya",
        "delete these files", "list my folders", "run these commands",
        "take screenshots", "run the program", "open the file",
        "execute the command", "удали этот файл", "что лежит в папке загрузки",
        "открой эту папку", "нажми Enter", "открой хром", "запусти стим",
        "закрой дискорд", "сверни все окна", "open chrome", "launch steam",
        "close discord", "open spotify", "громче", "тише", "пауза",
        "сделай звук тише", "убавь звук", "прибавь громкость", "выключи музыку",
        "останови музыку", "поставь музыку", "следующая песня",
        "turn up the volume", "turn down the volume", "lower the volume",
        "mute", "unmute", "pause", "stop the music", "skip this song",
        "можешь открыть хром?", "ты можешь запустить стим", "пожалуйста, открой хром",
        "включи хром", "can you open chrome", "hey neyra, open chrome",
        "скинь скрин", "what's on my screen", "покажи что в загрузках",
        "что в загрузках", "громче?", "тише, пожалуйста", "можешь сделать потише?",
        "что у меня на экране", "next song", "mute the sound",
        "запусти игру", "запусти майнкрафт", "открой телегу", "открой гугл хром",
        "open google chrome", "open my browser", "открой настройки",
        "открой диспетчер задач", "закрой вкладку", "открой obs", "открой ворд",
        "launch the game", "переключись на хром", "переключись на дискорд",
        "switch to chrome", "resume", "пожалуйста, громче", "открой калькулятор",
        "открой, пожалуйста, хром", "открой пожалуйста хром",
        "запусти, пожалуйста, игру", "переключись, пожалуйста, на хром",
        "включи, пожалуйста, музыку", "выключи, пожалуйста, звук",
        "поставь, пожалуйста, музыку", "останови, пожалуйста, музыку",
        "убавь, пожалуйста, звук", "сделай, пожалуйста, тише",
        "удали, пожалуйста, файл", "покажи, пожалуйста, папку",
        "скинь, пожалуйста, скрин", "запусти игру minecraft",
        "open chrome and go to youtube", "открой хром и найди котиков",
        "открой хром и зайди на ютуб", "launch steam now", "запусти стим сейчас",
        "open chrome for me", "открой хром мне", "запусти программу блокнот",
        "запусти игру Counter Strike", "открой игру minecraft и дальше",
        "переключись на вкладку с почтой", "open the game settings",
        "закрой это окно", "закрой все окна", "закрой текущее окно",
        "открой новое окно", "close this window", "close all windows",
        "open a new window", "открой ворд", "open word",
        "close the window please", "close the tab please", "open the game please",
        "launch the game please", "запусти ворд", "открой word", "запусти word",
        "open microsoft word", "close all tabs", "close the windows",
        "close these windows", "open new tab", "закрой эту вкладку",
        "открой новую вкладку", "можешь закрыть окно?", "закрыть окно",
        "закрой окно хрома", "закрой окно дискорда", "закрой окно стима",
        "переключись на окно хрома", "переключись на окно дискорда",
        "переключись на вкладку YouTube",
        "открой новую вкладку в хроме", "закрой вкладку в хроме",
        "закрой все вкладки в хроме", "переключись на вкладку в хроме",
        "запусти игру в стиме", "открой настройки в дискорде",
        "open a new tab in chrome", "close the tab in chrome",
        "open settings in discord", "launch the game on steam",
        "закрой окно спотифая", "переключись на окно спотифая",
        "открой Chrome", "открой discord", "открой вкладку в Chrome",
        "закрой окно в Safari", "открой оперу", "открой яндекс",
        "запусти игру в Minecraft", "open safari", "open the tab in safari",
        "open the tab in my browser", "launch the game on my steam",
        "open opera", "launch safari browser", "switch to safari",
        "switch to opera", "can you switch to safari", "open the safari browser",
        "open safari now", "open safari right now", "open safari now please",
        "switch to safari now", "launch opera now", "open safari and go to youtube",
        "открой сафари", "закрой сафари", "переключись на сафари",
        "switch to safari and go to youtube",
        "switch to opera browser and search cats",
        "open the safari browser and go to youtube",
        "switch to the safari browser and go to youtube",
    ):
        assert looks_like_tool_request(text)
    for text in (
        "расскажи анекдот", "my profile is private", "sometimes I am tired",
        "моя команда выиграла", "какой у тебя профайл", "вчера было холодно",
        "see you next time", "it's my turn this time", "take your time",
        "let me play a song for you", "найди время отдохнуть",
        "расскажи про полиморфизм и открытый код", "проверь мой текст на ошибки",
        "мне нравится эта музыка", "какой красивый звук у дождя",
        "тише едешь дальше будешь", "у меня новый трекер задач", "пауза в разговоре",
        "the press wrote about it", "good news, i passed the exam", "what is google",
        "did you play music as a kid", "мы говорили про окна в новом доме",
        "я включил тишину в голове", "сделай мне красивый экран приветствия",
        "start from the beginning", "start a new story about dragons", "close enough",
        "focus on your studies", "open up to me", "switch to english please",
        "открой мне секрет", "открой душу", "закрой эту тему",
        "переключись на другую тему", "разверни мысль подробнее", "сверни разговор",
        "мне запомнился этот день", "запомнилось надолго", "we need to delegate tasks",
        "accessibility is important", "найди мне команду по футболу",
        "покажи свою команду", "продолжи", "дальше", "стоп", "stop", "играй",
        "включи логику", "включи фантазию", "включи режим пирата",
        "сделай мне песню про кота", "скинь песню которую ты любишь",
        "сделай звук своего голоса мягче", "открой мне правду",
        "открой новую главу", "закрой глаза", "запусти историю",
        "разверни ответ подробнее", "переключись на английский",
        "open your mind", "close your eyes", "open a new chapter", "close the deal",
        "start from the beginning", "start a new story about dragons", "close enough",
        "focus on your studies", "open up to me", "switch to english please",
        "разверни подробнее", "разверни это", "открой это", "закрой рот",
        "открой сердце", "открой тайну", "открой карты", "открой свои мысли",
        "открой для себя новое", "закрой вопрос", "закрой гештальт",
        "запусти ракету", "open source", "open questions", "open minded",
        "start over", "start again", "start now", "start thinking", "start writing",
        "start working", "close call", "close friends",
        "запусти игру в слова", "включи игру в ассоциации", "открой игру в загадки",
        "разверни игру слов", "открой игру престолов", "открой окно в мир",
        "открой окна души", "открой настройки души", "закрой вкладки в голове",
        "запусти программу реформ", "start a word game",
        "start a game of chess with me", "start the game of life",
        "open the window of opportunity", "open a tab on my account",
        "открой новое окно в мир", "закрой это окно в прошлое",
        "close this window of opportunity", "open a new window of opportunity",
        "переключись на игру в слова", "переключись на программу реформ",
        "switch to the game plan", "switch to app development",
        "open word game", "open word of the day",
        "запусти программу стимулирования экономики",
        "переключись на программу стимулирования", "запусти игру стимул",
        "переключись на игру стимул", "открой окно хромосом",
        "launch the game in my head",
        "start a safari", "start a safari adventure",
        "start an opera duet with me", "open the opera season",
        "launch an opera", "start the opera", "switch to opera singing",
        "switch to the opera house", "поехали на сафари", "расскажи про сафари",
        "начни сафари-приключение", "open the opera and ballet season",
        "close the opera and go home", "switch to opera and jazz",
        "open the opera and go", "switch to the opera and go home", "",
    ):
        assert not looks_like_tool_request(text)


def test_every_tool_has_family_hints_in_both_languages():
    import inspect
    import re

    from core.desktop.bridge import brain_tools
    from core.tools.builtins import ALL_TOOLS

    desktop_names = set(re.findall(r"'(client\.[a-z_]+)':", inspect.getsource(brain_tools)))
    assert desktop_names
    assert desktop_names <= set(TOOL_FAMILY)

    for tool in ALL_TOOLS:
        name = getattr(tool, "name", None) or getattr(tool, "__name__", "")
        assert name in TOOL_FAMILY, name
    for name, family in TOOL_FAMILY.items():
        assert family in TOOL_FAMILY_HINTS, name
        hints = TOOL_FAMILY_HINTS[family]
        assert any(any("а" <= ch <= "я" or ch == "ё" for ch in hint) for hint in hints), family
        assert any(hint.isascii() for hint in hints), family
        for hint in hints:
            assert looks_like_tool_request(hint), (family, hint)


def test_invalid_mode_falls_back_to_auto():
    assert brain_mode({"agent": {"brain": {"mode": "wat"}}}) == "auto"
    assert brain_mode({}) == "auto"


def test_plain_chat_does_not_call_brain_end_to_end(tmp_path):
    import asyncio

    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "auto")
    agent.config["agent"]["brain"]["mode"] = "auto"
    calls = []

    async def brain(**kwargs):
        calls.append(kwargs)
        return "facts"

    agent._run_brain_tool_phase = brain
    try:
        out = asyncio.run(agent.chat("привет"))
        assert out["text"]
        assert calls == []

        agent.config["mcp_client"] = {"llm_tool_calls": True}
        agent.tools = {"dummy": object()}
        asyncio.run(agent.chat("найди файл отчёт"))
        assert len(calls) == 1
    finally:
        agent.memory_hub.close()


def test_auto_tool_intent_brain_failure_falls_back_to_talk(tmp_path):
    import asyncio

    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "auto-fail")
    agent.config["agent"]["brain"]["mode"] = "auto"
    agent.config["mcp_client"] = {"llm_tool_calls": True}
    agent.tools = {"dummy": object()}

    async def brain(**kwargs):
        raise RuntimeError("planner down")

    agent._run_brain_tool_phase = brain
    try:
        out = asyncio.run(agent.chat("найди файл отчёт"))
        assert out["text"]
        assert "code" not in out
        talk_prompt = "\n".join(
            str(message.content) for message in agent.llm_talk.messages[-1]
        )
        assert "planner/tool lane is unavailable" in talk_prompt
        assert "not performed" in talk_prompt
    finally:
        agent.memory_hub.close()


def test_deep_think_brain_failure_is_fatal(tmp_path):
    import asyncio

    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "deep-fail")
    agent.config["agent"]["brain"]["mode"] = "auto"

    async def brain(**kwargs):
        raise RuntimeError("planner down")

    agent._run_brain_tool_phase = brain
    try:
        out = asyncio.run(agent.chat("привет", deep_think=True))
        assert out["code"] == "brain_unavailable"
    finally:
        agent.memory_hub.close()


def test_deep_think_brain_busy_keeps_provider_busy_code(tmp_path):
    import asyncio

    from core.agent.brain_phase import BrainPhaseError
    from core.llm.limits import ProviderBusy
    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "deep-busy")
    agent.config["agent"]["brain"]["mode"] = "auto"

    async def brain(**kwargs):
        raise BrainPhaseError("busy") from ProviderBusy()

    agent._run_brain_tool_phase = brain
    try:
        out = asyncio.run(agent.chat("привет", deep_think=True))
        assert out["code"] == "provider_busy"
        assert "занята" in out["text"].lower()
    finally:
        agent.memory_hub.close()


def test_brain_busy_after_tools_returns_partial_text(tmp_path):
    import asyncio

    from core.agent.brain_phase import BrainPhaseError
    from core.llm.limits import ProviderBusy
    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "deep-busy-tools")
    agent.config["agent"]["brain"]["mode"] = "auto"

    async def brain(**kwargs):
        raise BrainPhaseError("busy", tools_executed=True) from ProviderBusy()

    agent._run_brain_tool_phase = brain
    try:
        out = asyncio.run(agent.chat("привет", deep_think=True))
        assert out["code"] == "brain_partial"
        assert "часть действий" in out["text"].lower()
    finally:
        agent.memory_hub.close()


def test_stream_brain_busy_keeps_provider_busy_code(tmp_path):
    import asyncio

    from core.agent.brain_phase import BrainPhaseError
    from core.llm.limits import ProviderBusy
    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "stream-busy")
    agent.config["agent"]["brain"]["mode"] = "auto"

    async def brain(**kwargs):
        raise BrainPhaseError("busy") from ProviderBusy()

    async def collect(stream):
        return [chunk async for chunk in stream]

    agent._run_brain_tool_phase = brain
    try:
        chunks = asyncio.run(collect(agent.chat_stream("привет", deep_think=True)))
        errors = [c for c in chunks if c.get("type") == "error"]
        assert errors and errors[-1]["code"] == "provider_busy"
    finally:
        agent.memory_hub.close()


def test_stream_emits_deep_think_phase_only_when_requested(tmp_path):
    import asyncio

    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "stream-phases")
    agent.config["agent"]["brain"]["mode"] = "auto"

    async def brain(**kwargs):
        return "facts"

    async def collect(stream):
        return [chunk async for chunk in stream]

    agent._run_brain_tool_phase = brain
    try:
        deep = asyncio.run(collect(agent.chat_stream("привет", progress=True, deep_think=True)))
        deep_phases = [c["phase"] for c in deep if c.get("type") == "phase"]
        assert "deep_think" in deep_phases
        assert "plan" not in deep_phases

        plain = asyncio.run(collect(agent.chat_stream("привет", progress=True)))
        plain_phases = [c["phase"] for c in plain if c.get("type") == "phase"]
        assert "plan" not in plain_phases
        assert "deep_think" not in plain_phases
    finally:
        agent.memory_hub.close()


def test_brain_failure_after_tool_call_does_not_fall_back(tmp_path):
    import asyncio

    from offline_support import offline_agent

    from core.agent.brain_phase import BrainPhaseError

    agent = offline_agent(tmp_path / "tool-then-fail")
    agent.config["agent"]["brain"]["mode"] = "auto"
    agent.config["mcp_client"] = {"llm_tool_calls": True}
    agent.tools = {"dummy": object()}

    async def brain(**kwargs):
        raise BrainPhaseError("invoke failed after shell_exec", tools_executed=True)

    agent._run_brain_tool_phase = brain
    from core.text_resources import message_text

    try:
        out = asyncio.run(agent.chat("найди файл отчёт"))
        assert out["code"] == "brain_unavailable"
        assert out["text"] == message_text("brain.partial")
        assert "Повторите" not in out["text"]
    finally:
        agent.memory_hub.close()


def test_stream_brain_failure_after_tool_call_is_fatal(tmp_path):
    import asyncio

    from offline_support import offline_agent

    from core.agent.brain_phase import BrainPhaseError

    agent = offline_agent(tmp_path / "stream-tool-fail")
    agent.config["agent"]["brain"]["mode"] = "auto"
    agent.config["mcp_client"] = {"llm_tool_calls": True}
    agent.tools = {"dummy": object()}

    async def brain(**kwargs):
        raise BrainPhaseError("after tool", tools_executed=True)

    async def collect(stream):
        return [chunk async for chunk in stream]

    agent._run_brain_tool_phase = brain
    from core.text_resources import message_text

    try:
        events = asyncio.run(collect(agent.chat_stream("найди файл отчёт", progress=True)))
        assert events[-1]["type"] == "error"
        assert events[-1]["code"] == "brain_unavailable"
        assert events[-1]["text"] == message_text("brain.partial")
        assert "Повторите" not in events[-1]["text"]
    finally:
        agent.memory_hub.close()


def test_app_imperative_reaches_brain_with_tools(tmp_path):
    import asyncio

    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "app-intent")
    agent.config["agent"]["brain"]["mode"] = "auto"
    agent.config["mcp_client"] = {"llm_tool_calls": True}
    agent.tools = {"dummy": object()}
    calls = []

    async def brain(**kwargs):
        calls.append(kwargs)
        return "facts"

    agent._run_brain_tool_phase = brain
    try:
        asyncio.run(agent.chat("открой хром"))
        assert len(calls) == 1
        asyncio.run(agent.chat("open chrome"))
        assert len(calls) == 2
    finally:
        agent.memory_hub.close()


def test_plain_chat_with_tools_marks_that_no_action_ran(tmp_path):
    import asyncio

    from offline_support import offline_agent

    agent = offline_agent(tmp_path / "no-action-marker")
    agent.config["agent"]["brain"]["mode"] = "auto"
    agent.config["mcp_client"] = {"llm_tool_calls": True}
    agent.tools = {"dummy": object()}

    async def brain(**kwargs):
        raise AssertionError("brain must not run for plain chat")

    agent._run_brain_tool_phase = brain
    try:
        out = asyncio.run(agent.chat("привет"))
        assert out["text"]
        talk_prompt = "\n".join(str(message.content) for message in agent.llm_talk.messages[-1])
        assert "planner/tool lane was not run" in talk_prompt
        assert "Do not claim that an action was completed" in talk_prompt
    finally:
        agent.memory_hub.close()
