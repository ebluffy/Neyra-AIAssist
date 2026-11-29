"""When the brain planner is worth a second LLM call.

Brain is not a summarizer only: it owns the tool loop (desktop/MCP) and native
vision planning. For plain text turns talk already receives the code-assembled
context, so a second call is pure latency. The policy keeps brain for:
deep think (explicit), native vision, and messages that look like tool actions.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

logger = logging.getLogger("neyra.agent.brain_policy")

BRAIN_MODES = frozenset({"auto", "off", "always"})

# Phrases are grouped by tool family and cover both RU and EN. Keep this list
# next to the actual tool catalog: a new tool without a phrase must fail CI.
_TOOL_FAMILY_HINTS: dict[str, tuple[str, ...]] = {
    "shell": ("выполни команду", "в терминале", "execute command", "in terminal"),
    "fs": (
        "открой файл", "прочитай файл", "запиши в файл", "создай файл", "удали файл",
        "найди файл", "покажи файлы", "список файлов", "перемести файл",
        "открой папку", "создай папку", "удали папку", "покажи папку",
        "покажи что в загрузках", "что в загрузках", "покажи загрузки",
        "open file", "read file", "write file", "create file", "delete file",
        "find file", "list files", "move file", "open folder", "create folder", "delete folder",
        "what's in downloads", "show downloads",
    ),
    "screenshot": (
        "сделай скрин", "скриншот", "что на экране", "take a screenshot",
        "what is on screen", "what's on my screen", "что у меня на экране",
    ),
    "input": (
        "кликни", "нажми enter", "нажми кнопку", "напечатай", "введи",
        "click on", "press enter", "press the button", "type text", "key press",
    ),
    "computer": ("элемент окна", "кликни по кнопке", "введи в поле", "accessibility tree", "click element"),
    "open_url": (
        "открой сайт", "открой ссылку", "открой ютуб", "открой браузер",
        "open url", "open website", "open youtube", "open browser",
    ),
    "search_web": ("найди в интернете", "поищи в интернете", "загугли", "search the web", "google it", "google for"),
    "apps": (
        "открой приложение", "запусти приложение", "open app", "launch app",
        "открой ворд",
    ),
    "windows": (
        "список окон", "какие окна", "list windows", "focus window",
    ),
    "media": (
        "поставь на паузу", "продолжи музыку", "следующий трек", "следующая песня",
        "предыдущий трек", "предыдущая песня", "включи музыку",
        "pause music", "pause the music", "next track", "next song", "previous track",
        "previous song", "play the music",
    ),
    "volume": (
        "сделай громче", "сделай погромче", "сделай тише", "сделай потише",
        "выключи звук", "включи звук", "volume up", "volume down", "mute volume",
        "mute the sound",
    ),
    "remember": ("запомни", "сохрани в память", "remember that", "save to memory"),
    "person_fact": ("запомни обо мне", "это про меня", "remember about me"),
    "person_info": ("кто такой", "кто такая", "что известно о", "who is", "what do you know about"),
    "recall": (
        "что мы обсуждали", "о чём говорили", "о чём мы говорили", "говорили вчера",
        "помнишь", "discussed", "remember when",
    ),
    "merge": ("объедини людей", "merge people", "дубликат"),
    "time": ("который час", "сколько времени", "what time", "current time"),
    "system": ("проверь систему", "статус системы", "system status", "health check"),
    "weather": (
        "погода", "курс доллара", "курс евро", "новости за сегодня", "последние новости",
        "weather", "exchange rate", "latest news", "search news",
    ),
    "memory_search": ("найди в памяти", "что помнишь", "search memory"),
    "profile": ("профиль персонажа", "character profile"),
    "deep_logic": ("подумай глубже", "deep logic", "delegate to deep logic"),
    "plugin": ("создай плагин", "edit plugin"),
}

# Actual tool names → family. Both desktop bridge and server builtins are covered.
TOOL_FAMILY: dict[str, str] = {
    "client.shell_exec": "shell",
    "client.fs_list": "fs",
    "client.fs_read": "fs",
    "client.fs_search": "fs",
    "client.fs_write": "fs",
    "client.fs_mkdir": "fs",
    "client.fs_move": "fs",
    "client.screenshot": "screenshot",
    "client.input": "input",
    "client.computer_snapshot": "computer",
    "client.computer_click": "computer",
    "client.computer_type": "input",
    "client.computer_press": "input",
    "client.open_url": "open_url",
    "client.search_web": "search_web",
    "client.list_apps": "apps",
    "client.open_app": "apps",
    "client.list_windows": "windows",
    "client.focus_window": "windows",
    "client.close_window": "windows",
    "client.media": "media",
    "client.volume": "volume",
    "get_current_time": "time",
    "check_system": "system",
    "web_search": "weather",
    "search_memory": "memory_search",
    "recall_chat": "recall",
    "remember_knowledge": "remember",
    "update_person_fact": "person_fact",
    "propose_people_merge": "merge",
    "get_person_info": "person_info",
    "get_character_profile": "profile",
    "delegate_to_deep_logic": "deep_logic",
    "create_or_edit_plugin": "plugin",
}

TOOL_FAMILY_HINTS = _TOOL_FAMILY_HINTS
_TOOL_HINTS = tuple(hint for hints in _TOOL_FAMILY_HINTS.values() for hint in hints)
_ASCII_HINT_RES = {
    hint: re.compile(rf"(?<![a-z]){re.escape(hint)}(?![a-z])")
    for hint in _TOOL_HINTS
    if hint.isascii()
}
_RU_WHOLE_HINTS = frozenset({"запомни", "кликни", "введи", "напечатай", "скриншот", "помнишь"})
_RU_HINT_RES = {
    hint: re.compile(
        rf"(?<![а-яё]){re.escape(hint)}" + (r"(?![а-яё])" if hint in _RU_WHOLE_HINTS else "")
    )
    for hint in _TOOL_HINTS
    if not hint.isascii()
}


def brain_mode(config: dict[str, Any]) -> str:
    section = config.get("agent") if isinstance(config.get("agent"), dict) else {}
    brain = section.get("brain") if isinstance(section.get("brain"), dict) else {}
    mode = str(brain.get("mode") or "auto").strip().lower()
    return mode if mode in BRAIN_MODES else "auto"


# Only meaningful action/object pairs: a generic cross-product turned ordinary
# phrases ("take your time", "next time") into false tool intents.
_EN_PAIRS: tuple[tuple[str, str], ...] = (
    (
        r"(?:open|close|read|write|create|delete|remove|move|rename|find|search|list|show)",
        r"(?:files?|folders?|director(?:y|ies)|commands?|programs?|apps?|applications?|"
        r"urls?|websites?|pages?|plugins?|elements?|buttons?|memory|persons?)",
    ),
    (r"take", r"(?:screenshots?|screens?)"),
    (r"(?:run|execute)", r"(?:programs?|commands?)"),
    (r"(?:click|press|type|focus)", r"(?:elements?|buttons?|windows?|texts?)"),
    (r"(?:turn|lower|raise)", r"(?:volume|sound)"),
    (r"(?:pause|stop|resume|skip)", r"(?:music|songs?|tracks?)"),
    (r"focus", r"(?:window|apps?|applications?|programs?)"),
)
_EN_ACTION_OBJECT_RES = tuple(
    re.compile(rf"(?<![a-z]){action}(?:\s+\w+){{0,3}}\s+{obj}(?![a-z])")
    for action, obj in _EN_PAIRS
)
# Imperative app commands: product names may have trailing words (tool-loop
# handles "open chrome and ..."); generic nouns require the phrase to end or a
# product/Latin name after them.
_EN_PRODUCTS = (
    r"(?:google\s+chrome|chrome|firefox|edge|steam|discord|telegram|spotify|browser|"
    r"explorer|notepad|calculator|terminal|visual\s+studio\s+code|vs\s*code|excel|"
    r"slack|zoom|obs|minecraft)"
)
_RU_PRODUCTS = (
    r"(?:гугл\s+хром|хром|firefox|edge|стим|steam|дискорд|telegram|телеграм|телег\w*|"
    r"спотиф(?:ай|ая|аю|аем|ае)|spotify|браузер|проводник|блокнот|калькулятор|терминал|visual\s+studio\s+code|"
    r"vs\s*code|excel|slack|zoom|obs|майнкрафт|minecraft|ворд|word|chrome|discord|browser|safari|"
    r"opera|опер(?:а|у|е|ы|ой)|сафари|yandex|яндекс)"
)
_EN_GENERIC = (
    r"(?:games?|windows?|tabs?|settings|task\s+manager|programs?|apps?|applications?)"
)
_RU_GENERIC = (
    r"(?:игр\w*|окн\w*|вкладк\w*|настройк\w*|диспетчер\s+задач|программ\w*|приложени\w*)"
)
_EN_PREFIX = r"^(?:(?:hey\s+)?neyra[,\s]+|please[,\s]+)*(?:(?:can|could)\s+you\s+)?"
_RU_PREFIX = r"^(?:(?:нейра|пожалуйста)[,\s]+)*(?:(?:ты\s+)?можешь\s+)?"
_EN_PRODUCT_RE = re.compile(
    rf"{_EN_PREFIX}(?:open|launch|close|minimize|maximize|start)\s+"
    rf"(?:(?:the|my|a|an)\s+)?{_EN_PRODUCTS}\b"
)
_RU_PRODUCT_RE = re.compile(
    rf"{_RU_PREFIX}(?:открой|открыть|запусти|запустить|закрой|закрыть|сверни|свернуть|"
    rf"разверни|развернуть|включи|включить)(?:\s*,\s*|\s+)(?:пожалуйста(?:\s*,\s*|\s+))?"
    rf"(?:мне\s+)?{_RU_PRODUCTS}\b"
)
_EN_GENERIC_RE = re.compile(
    rf"{_EN_PREFIX}(?:open|launch|close|minimize|maximize|start|focus)\s+"
    rf"(?:(?:the|this|that|these|those|all|a|an|my|new|a\s+new|the\s+current|the\s+active)\s+)?{_EN_GENERIC}"
    rf"(?:\s+(?:(?:in|on)\s+(?:(?:the|my)\s+)?)?(?:{_EN_PRODUCTS}|safari|opera)(?:\s+.*)?"
    rf"|\s+{_EN_GENERIC})?\s*(?:please)?[.!?]?$"
)
_RU_GENERIC_RE = re.compile(
    rf"{_RU_PREFIX}(?:открой|открыть|запусти|запустить|закрой|закрыть|сверни|свернуть|"
    rf"разверни|развернуть|переключись|переключиться|включи|включить)"
    rf"(?:\s*,\s*|\s+)(?:пожалуйста(?:\s*,\s*|\s+))?"
    rf"(?:(?:это|эти|эту|все|текущее|текущую|новое|новую|активное|активную|последнее|последнюю|мне)\s+)?{_RU_GENERIC}"
    rf"(?:\s+(?:(?:в|во|на)\s+)?{_RU_PRODUCTS}(?:а|у|ом|е|ы|ов)?(?![а-яё])(?:\s+.*)?"
    rf"|\s+(?:(?:в|во|на)\s+)?[A-Za-z][\w.-]*(?:\s+[A-Za-z][\w.-]*)*"
    rf"|\s+{_RU_GENERIC})?\s*[.!?]?$"
)
_EN_SWITCH_RE = re.compile(
    rf"{_EN_PREFIX}switch\s+to\s+(?:the\s+)?{_EN_PRODUCTS}\b"
)
_EN_SWITCH_GENERIC_RE = re.compile(
    rf"{_EN_PREFIX}switch\s+to\s+(?:the\s+)?{_EN_GENERIC}"
    rf"(?:\s+(?:(?:in|on)\s+(?:(?:the|my)\s+)?)?(?:{_EN_PRODUCTS}|safari|opera)(?:\s+.*)?)?"
    rf"\s*(?:please)?[.!?]?$"
)
_EN_WORD_RE = re.compile(
    rf"{_EN_PREFIX}(?:open|launch|start|close)\s+(?:microsoft\s+)?word\s*(?:please)?[.!?]?$"
)
_EN_BROWSER_TAIL = r"(?:\s+(?:right\s+now|now|for\s+me))?"
_EN_BROWSER_AND = r"(?:\s+and\s+(?:go|open|search|find|navigate|look)\b.*)?"
_EN_BROWSER_RE = re.compile(
    rf"{_EN_PREFIX}(?:"
    rf"(?:open|launch|close)\s+(?:(?:safari|opera)(?:\s+browser)?{_EN_BROWSER_TAIL}{_EN_BROWSER_AND}"
    rf"|the\s+(?:safari|opera)\s+browser{_EN_BROWSER_TAIL}{_EN_BROWSER_AND}"
    rf"|the\s+(?:safari|opera){_EN_BROWSER_TAIL})"
    rf"|start\s+(?:safari|opera)(?:\s+browser)?{_EN_BROWSER_TAIL}{_EN_BROWSER_AND}"
    rf"|switch\s+to\s+(?:(?:safari|opera)(?:\s+browser)?{_EN_BROWSER_TAIL}{_EN_BROWSER_AND}"
    rf"|the\s+(?:safari|opera)\s+browser{_EN_BROWSER_TAIL}{_EN_BROWSER_AND}"
    rf"|the\s+(?:safari|opera){_EN_BROWSER_TAIL})"
    rf")\s*(?:please)?[.!?]?$"
)
_RU_SWITCH_RE = re.compile(
    rf"{_RU_PREFIX}(?:переключись|переключиться)(?:\s*,\s*|\s+)(?:пожалуйста(?:\s*,\s*|\s+))?"
    rf"на\s+(?:мне\s+)?{_RU_PRODUCTS}\b"
)
_RU_SWITCH_GENERIC_RE = re.compile(
    rf"{_RU_PREFIX}(?:переключись|переключиться)(?:\s*,\s*|\s+)(?:пожалуйста(?:\s*,\s*|\s+))?"
    rf"на\s+(?:мне\s+)?(?:вкладк\w*\s+с\s+.*|{_RU_GENERIC}"
    rf"(?:\s+(?:(?:в|во|на)\s+)?{_RU_PRODUCTS}(?:а|у|ом|е|ы|ов)?(?![а-яё])(?:\s+.*)?"
    rf"|\s+(?:(?:в|во|на)\s+)?[A-Za-z][\w.-]*(?:\s+[A-Za-z][\w.-]*)*)?"
    rf"\s*(?:пожалуйста\s*)?[.!?]?)$"
)
_RU_PAIR_RE = re.compile(
    r"(?<![а-яё])(?:удали|перемести|открой|откройте|закрой|покажи|запусти|выполни|"
    r"прочитай|запиши|создай|найди|лежит|нажми|кликни|напечатай|введи|включи|выключи|"
    r"поставь|останови|убавь|прибавь|переключи)\s+"
    r"(?:\S+\s+){0,3}(?:файл|папк|музык|звук|сайт|ссылк|"
    r"страниц|кнопк|клавиш|enter|ютуб|браузер|громкост|песн)"
)
_RU_SCREENSHOT_RE = re.compile(
    r"(?<![а-яё])(?:скинь|покажи|сделай)\s+(?:\S+\s+){0,2}(?:скрин|скриншот|файл)"
)
_RU_VOLUME_RE = re.compile(
    r"(?<![а-яё])(?:(?:ты\s+)?можешь\s+)?(?:сделай|сделать|сделайте|убавь|прибавь)\s+"
    r"(?:звук\s+)?(?:громче|тише|погромче|потише)"
)
_RU_WHOLE_COMMAND_RE = re.compile(
    r"^(?:(?:нейра|пожалуйста)[,\s]+)*(?:громче|тише|погромче|потише|пауза)[?!.]?"
    r"(?:\s*,?\s*пожалуйста)?[?!.]?$"
)
_EN_WHOLE_COMMAND_RE = re.compile(
    r"^(?:(?:hey\s+)?neyra[,\s]+|please[,\s]+)?(?:mute|unmute|pause|resume|louder|quieter)"
    r"[?!.]?(?:\s+please)?[?!.]?$"
)


def looks_like_tool_request(text: str) -> bool:
    raw = " ".join((text or "").split())
    normalized = re.sub(r",?\s*(?:пожалуйста|please)\s*,?", " ", raw.lower())
    normalized = " ".join(normalized.split())
    if not normalized:
        return False
    for hint in _TOOL_HINTS:
        matcher = _ASCII_HINT_RES.get(hint) or _RU_HINT_RES.get(hint)
        if matcher is not None and matcher.search(normalized):
            return True
    if any(pattern.search(normalized) for pattern in _EN_ACTION_OBJECT_RES):
        return True
    if _EN_WHOLE_COMMAND_RE.match(normalized) or _RU_WHOLE_COMMAND_RE.match(normalized):
        return True
    if (
        _EN_PRODUCT_RE.search(normalized)
        or _RU_PRODUCT_RE.search(normalized)
        or _EN_GENERIC_RE.search(normalized)
        or _RU_GENERIC_RE.search(normalized)
        or _EN_WORD_RE.search(normalized)
        or _EN_BROWSER_RE.search(normalized)
        or _EN_SWITCH_RE.search(normalized)
        or _EN_SWITCH_GENERIC_RE.search(normalized)
        or _RU_SWITCH_RE.search(normalized)
        or _RU_SWITCH_GENERIC_RE.search(normalized)
    ):
        return True
    if _RU_SCREENSHOT_RE.search(normalized) or _RU_VOLUME_RE.search(normalized):
        return True
    return bool(_RU_PAIR_RE.search(normalized))


def tools_available(agent: Any) -> bool:
    """Desktop tools count only while a session is active; MCP only when enabled."""
    try:
        from core.desktop.bridge import brain_tools

        if brain_tools():
            return True
    except Exception:
        logger.debug("desktop tools probe failed", exc_info=True)
    mcp_cfg = agent.config.get("mcp_client") if isinstance(getattr(agent, "config", None), dict) else {}
    mcp_on = bool(isinstance(mcp_cfg, dict) and mcp_cfg.get("llm_tool_calls"))
    return bool(mcp_on and getattr(agent, "tools", None))


def should_run_brain(
    agent: Any,
    prep: Any,
    *,
    deep_think: bool,
    user_message: str,
    vision_images: Optional[list] = None,
    tools_available_override: Optional[bool] = None,
) -> tuple[bool, str]:
    """Return (run, reason) for logs and tests."""
    if deep_think:
        return True, "deep_think"
    # Native vision is a capability requirement, not an optional auto turn:
    # disabling auto must not silently drop image understanding.
    if vision_images and bool(getattr(prep, "brain_native_vis", False)):
        return True, "native_vision"
    mode = brain_mode(getattr(agent, "config", {}) or {})
    if mode == "always":
        return True, "mode_always"
    if mode == "off":
        return False, "mode_off"
    available = tools_available(agent) if tools_available_override is None else tools_available_override
    if not available:
        return False, "no_tools"
    capabilities = getattr(agent, "llm_brain_capabilities", None)
    if isinstance(capabilities, dict) and not capabilities.get("supports_tool_calls", True):
        return False, "tools_unsupported"
    if looks_like_tool_request(user_message):
        return True, "tool_intent"
    return False, "plain_chat"
