"""Non-streaming talk lane (single ainvoke)."""

from __future__ import annotations

import logging
from typing import Any, Optional

from core.agent.public_errors import chat_error_code, public_chat_error
from core.agent.reply_pipeline import (
    clip_visible_reply,
    log_micro_plan_metrics,
    polish_clean_reply,
    responses_output_exceeds_visible,
    sanitize_raw_reply,
    visible_token_budget,
)
from core.agent.talk_messages import build_talk_messages, build_talk_system_prompt
from core.agent.chat_log import origin_from_discord_context
from core.agent.turn_finalize import finalize_successful_turn
from core.agent.turn_prep import prepare_turn

logger = logging.getLogger("neyra.agent.chat")


async def run_chat(agent: Any, **kwargs) -> dict:
    """Run one non-streaming chat turn inside one LLM queue slot."""
    from core.llm.limits import ProviderBusy, turn_slot
    from core.text_resources import message_text

    try:
        async with turn_slot(agent):
            return await _run_chat(agent, **kwargs)
    except ProviderBusy:
        from core.agent.turn_events import internal_uid_for_turn

        agent._publish_chat_turn_failed(
            internal_user_id=internal_uid_for_turn(
                agent,
                discord_user_id=kwargs.get("discord_user_id"),
                username=kwargs.get("username"),
                person_id=kwargs.get("person_id"),
            ),
            channel_id=kwargs.get("channel_id"),
            error="provider_busy",
        )
        return {
            "code": "provider_busy",
            "text": message_text("provider.busy"),
            "sounds": [],
            "thoughts": "",
            "raw": "",
        }


async def _run_chat(
    agent: Any,
    *,
    user_message: str,
    username: Optional[str],
    discord_user_id: Optional[str],
    vision_images: Optional[list[tuple[str, str]]],
    channel_id: Optional[str],
    author_display_name: Optional[str],
    lyrics_marker: str,
    avatar_url: Optional[str] = None,
    discord_context=None,
    person_id: Optional[str] = None,
    model: Optional[str] = None,
    speaker_name: Optional[str] = None,
    deep_think: bool = False,
) -> dict:
    """Run one non-streaming chat turn; return text/sounds/thoughts/raw."""
    try:
        from core.agent.fast_path import try_handle_fast_path

        fp = await try_handle_fast_path(
            agent,
            user_message=user_message,
            username=username,
            discord_user_id=discord_user_id,
            channel_id=channel_id,
            author_display_name=author_display_name,
            vision_images=vision_images,
            lyrics_marker=lyrics_marker,
            source="chat",
            person_id=person_id,
            origin=origin_from_discord_context(discord_context),
            speaker_name=speaker_name,
        )
        if fp is not None:
            return fp
    except Exception as fp_e:
        from core.agent.talk_sessions import ConversationReset
        if isinstance(fp_e, ConversationReset):
            raise
        logger.warning("fast_path failed (soft, continue brain): %s", fp_e)

    prep = await prepare_turn(
        agent,
        user_message=user_message,
        username=username,
        discord_user_id=discord_user_id,
        vision_images=vision_images,
        channel_id=channel_id,
        author_display_name=author_display_name,
        lyrics_marker=lyrics_marker,
        log_lane="chat",
        avatar_url=avatar_url,
        discord_context=discord_context,
        person_id=person_id,
        model=model,
        speaker_name=speaker_name,
    )
    try:
        try:
            from core.agent.session_archive import archive_session, should_archive_stm_threshold

            if should_archive_stm_threshold(agent):
                arch = await archive_session(
                    agent,
                    reason="stm_threshold",
                    user_id=prep.internal_uid,
                    channel_id=channel_id,
                    apply_stm_policy=True,
                )
                if not arch.get("stm_cleared"):
                    agent.short_memory.trim_to_half()
        except Exception as thr_e:
            logger.warning("session_archive stm_threshold failed (soft): %s", thr_e)

        caption_ok = (prep.attached_caption or "").strip()
        from core.agent.brain_policy import brain_mode, should_run_brain, tools_available

        run_brain, brain_reason = should_run_brain(
            agent,
            prep,
            deep_think=deep_think,
            user_message=user_message,
            vision_images=vision_images,
        )
        brain_context = ""
        brain_trace: dict = {}
        if not run_brain:
            logger.debug("Brain skipped | reason=%s", brain_reason)
            if tools_available(agent):
                from core.text_resources import prompt_text

                brain_context = prompt_text("talk.tools_not_called")
        else:
            brain_trace["mode"] = brain_reason
            try:
                from core.agent.brain_phase import BRAIN_TRACE

                trace_token = BRAIN_TRACE.set(brain_trace)
                try:
                    brain_context = await agent._run_brain_tool_phase(
                        user_message=user_message,
                        speaker_label=prep.speaker_label,
                        vision_caption=caption_ok or None,
                        vision_images=vision_images if prep.brain_native_vis else None,
                        brain_system=prep.brain_sys,
                        **({"context_data": prep.brain_data} if getattr(prep, "brain_data", "") else {}),
                        **({"discord_context": prep.discord_context} if getattr(prep, "discord_context", None) is not None else {}),
                        lyrics_mode=prep.lyrics_mode,
                    )
                finally:
                    BRAIN_TRACE.reset(trace_token)
            except Exception as e:
                # A tool-loop may have already changed the PC/memory before it failed:
                # do not tell talk to retry blindly.
                tools_executed = bool(getattr(e, "tools_executed", False))
                # Explicit Deep Think and native vision have no fallback: talk would
                # answer without the requested analysis or image facts.
                from core.llm.limits import ProviderBusy

                if isinstance(e, ProviderBusy) or isinstance(getattr(e, "__cause__", None), ProviderBusy):
                    from core.text_resources import message_text

                    agent._publish_chat_turn_failed(
                        internal_user_id=prep.internal_uid,
                        channel_id=channel_id,
                        error=f"brain: {e}",
                    )
                    return {
                        "code": "brain_partial" if tools_executed else "provider_busy",
                        "text": message_text("brain.partial") if tools_executed else message_text("provider.busy"),
                        "sounds": [],
                        "thoughts": "",
                        "raw": "",
                        "brain_trace": brain_trace,
                    }
                if tools_executed or deep_think or prep.brain_native_vis or brain_mode(agent.config) == "always":
                    from core.agent.brain_phase import BRAIN_DOWN_USER_MESSAGE
                    from core.text_resources import message_text

                    logger.error("Brain phase failed — abort talk: %s", e)
                    agent._publish_chat_turn_failed(
                        internal_user_id=prep.internal_uid,
                        channel_id=channel_id,
                        error=f"brain: {e}",
                    )
                    return {
                        "code": "brain_unavailable",
                        "text": message_text("brain.partial") if tools_executed else BRAIN_DOWN_USER_MESSAGE,
                        "sounds": ["bruh"],
                        "thoughts": "",
                        "raw": "",
                        "brain_trace": brain_trace,
                    }
                # Auto tool intent: a planner failure must not kill a normal reply.
                from core.text_resources import prompt_text

                logger.warning("Brain phase failed (auto, continue talk-only): %s", e)
                brain_context = prompt_text("talk.tools_unavailable")

        system_prompt = build_talk_system_prompt(agent, prep, brain_context=brain_context)
        messages = build_talk_messages(
            agent, prep, system_prompt, user_message=user_message, vision_images=vision_images, brain_context=brain_context
        )
        final_messages_used = messages

        try:
            from core.agent.llm_setup import talk_model_for
            base_talk = talk_model_for(agent, model)
            cap_llm = (
                base_talk.bind(
                    max_tokens=max(agent.reply_max_tokens, agent.lyrics_reply_max_tokens)
                )
                if prep.lyrics_mode
                else base_talk
            )
            from core.agent.talk_sessions import responses_talk_model
            cap_llm = responses_talk_model(agent, cap_llm)
            from core.agent.model_trace import invoke
            response = await invoke(agent, cap_llm, messages, lane="talk", purpose="reply", images=bool(prep.talk_vm), invoker=agent._ainvoke_text_with_fallback)
            agent._log_model_route(agent._extract_model_name(response), lane="talk")
            raw_response = response.content if hasattr(response, "content") else str(response)
        except Exception as e:
            logger.error("Ошибка вызова LLM: %s", e)
            agent._publish_chat_turn_failed(
                internal_user_id=prep.internal_uid,
                channel_id=channel_id,
                error=str(e),
            )
            code = chat_error_code(e)
            return {
                "code": code,
                "text": public_chat_error({"code": code}),
                "sounds": ["bruh"],
                "thoughts": "",
                "raw": "",
            }

        clean_text, thoughts, sounds = sanitize_raw_reply(
            agent, raw_response, lyrics_mode=prep.lyrics_mode, mode_label="chat"
        )
        clean_text = await polish_clean_reply(
            agent,
            user_message=user_message,
            clean_text=clean_text,
            messages=final_messages_used,
            lyrics_mode=prep.lyrics_mode,
        )
        if responses_output_exceeds_visible(agent, cap_llm, prep.lyrics_mode):
            budget = visible_token_budget(agent, prep.lyrics_mode)
            clipped = clip_visible_reply(clean_text, budget)
            if len(clipped) < len(clean_text or ""):
                from core.agent.model_trace import ACTIVE_TRACE, note_terminal
                trace = ACTIVE_TRACE.get()
                call = None
                if trace is not None:
                    for item in reversed(trace.calls):
                        if item.get("lane") == "talk" and item.get("purpose") == "reply":
                            call = item
                            break
                if call is not None and not call.get("truncated"):
                    note_terminal(call, "visible_cap", "visible_cap", truncated=True)
            clean_text = clipped

        await finalize_successful_turn(
            agent,
            user_message=user_message,
            clean_text=clean_text,
            thoughts=thoughts,
            sounds=sounds,
            username=username,
            discord_user_id=discord_user_id,
            channel_id=channel_id,
            speaker_label=prep.speaker_label,
            internal_uid=prep.internal_uid,
            vision_images=vision_images,
            saved_facts=prep.saved_facts,
            source="chat",
            stm_trimmed=False,
            origin=origin_from_discord_context(discord_context),
        )
        log_micro_plan_metrics(agent)
        return {
            "text": clean_text,
            "sounds": sounds,
            "thoughts": thoughts,
            "raw": raw_response,
            "brain_trace": brain_trace,
        }
    finally:
        try:
            from core.tools.builtins import clear_turn_memory_scope

            clear_turn_memory_scope()
        except Exception:
            pass
