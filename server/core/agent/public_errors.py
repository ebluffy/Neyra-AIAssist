"""Public chat errors are selected by code, never by upstream exception text."""

from core.text_resources import message_text


def public_chat_error(chunk: dict) -> str:
    code = chunk.get("code")
    if code == "brain_unavailable":
        return message_text("brain.unavailable")
    if code == "brain_partial":
        return message_text("brain.partial")
    if code == "provider_busy":
        return message_text("provider.busy")
    return message_text("reply.failed")


def chat_error_code(exc: BaseException) -> str:
    """Public code for a failed talk/brain call; busy is not a generic failure."""
    from core.llm.limits import ProviderBusy

    return "provider_busy" if isinstance(exc, ProviderBusy) else "generation_failed"


def provider_rate_limit_message() -> str:
    """User-facing text for a provider 429.

    The provider does not tell us its reset time, so the text promises no exact
    hour: it names the limit and says it clears by itself.
    """
    return message_text("provider.rate_limit")
