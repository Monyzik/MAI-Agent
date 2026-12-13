"""Run the pinned Hermes ACP entry point with payload-free process diagnostics."""

import logging
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps


@dataclass
class _TurnStatus:
    failed: bool = False


_active_turn: ContextVar[_TurnStatus | None] = ContextVar("acp_turn_status", default=None)


def _is_processing_error(exit_reason: str) -> bool:
    return exit_reason.partition("(")[0] in {
        "local_processing_error",
        "error_near_max_iterations",
    }


def install_safe_logging() -> None:
    # Hermes installs its own factory on import to inject the raw session tag.
    # Wrap it before ACP creates handlers (including its asynchronous file queue).
    import hermes_logging  # noqa: F401

    factory = logging.getLogRecordFactory()

    def make_record(*args, **kwargs):
        record = factory(*args, **kwargs)
        component = record.name.partition(".")[0]
        if component not in {"agent", "tools", "acp_adapter", "run_agent", "hermes_cli"}:
            component = "other"
        record.name = "hermes." + component
        record.session_tag = ""
        record.msg = "event=hermes_runtime channel=acp severity=" + record.levelname
        record.args = ()
        record.exc_info = record.exc_text = record.stack_info = None
        return record

    logging.setLogRecordFactory(make_record)



def install_safe_prompt_errors() -> None:
    # Hermes 0.19 flattens conversation failures to assistant text in ACP.
    # Carry the structured status from its context-copying executor instead.
    from acp import RequestError
    from acp_adapter.server import HermesACPAgent
    from agent import turn_finalizer
    from run_agent import AIAgent

    finalize_turn = turn_finalizer.finalize_turn
    run_conversation = AIAgent.run_conversation
    prompt = HermesACPAgent.prompt

    @wraps(finalize_turn)
    def finalize(agent, **kwargs):
        if _active_turn.get() is not None and _is_processing_error(kwargs["_turn_exit_reason"]):
            # Hermes appends these local errors to the transcript before finalization.
            # Preserve role alternation on resume using a constant message.
            if kwargs["messages"] and kwargs["messages"][-1].get("role") == "assistant":
                tail = kwargs["messages"][-1]
                if tail.get("content") == kwargs["final_response"]:
                    tail["content"] = "Hermes response unavailable"
            kwargs["final_response"] = "Hermes response unavailable"
        return finalize_turn(agent, **kwargs)

    @wraps(run_conversation)
    def run(agent, *args, **kwargs):
        turn = _active_turn.get()
        if turn is None:
            return run_conversation(agent, *args, **kwargs)
        try:
            result = run_conversation(agent, *args, **kwargs)
        except Exception:
            turn.failed = True
            return {"final_response": ""}
        if (
            result.get("failed")
            or result.get("error")
            or _is_processing_error(result.get("turn_exit_reason", ""))
        ):
            turn.failed = True
            return {**result, "final_response": ""}
        return result

    @wraps(prompt)
    async def prompt_with_status(agent, *args, **kwargs):
        turn = _TurnStatus()
        token = _active_turn.set(turn)
        try:
            response = await prompt(agent, *args, **kwargs)
            if turn.failed:
                raise RequestError.internal_error()
            return response
        finally:
            _active_turn.reset(token)

    turn_finalizer.finalize_turn = finalize
    AIAgent.run_conversation = run
    HermesACPAgent.prompt = prompt_with_status


if __name__ == "__main__":
    import hermes_bootstrap  # noqa: F401

    install_safe_logging()
    install_safe_prompt_errors()
    from acp_adapter.entry import main

    main()
