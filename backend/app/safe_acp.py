"""Run the pinned Hermes ACP entry point with payload-free process diagnostics."""

import logging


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


if __name__ == "__main__":
    import hermes_bootstrap  # noqa: F401

    install_safe_logging()
    from acp_adapter.entry import main

    main()
