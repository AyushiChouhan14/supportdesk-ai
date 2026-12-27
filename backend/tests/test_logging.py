import json
import logging

from app.core.logging import (
    RequestIdFilter,
    StructuredJsonFormatter,
    configure_logging,
    request_id_ctx,
)


def test_structured_logs_include_request_id() -> None:
    token = request_id_ctx.set("log-req-1")
    try:
        record = logging.LogRecord(
            name="app.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="hello",
            args=(),
            exc_info=None,
        )
        RequestIdFilter().filter(record)
        formatted = StructuredJsonFormatter("%(message)s").format(record)
        payload = json.loads(formatted)
        assert payload["message"] == "hello"
        assert payload["request_id"] == "log-req-1"
        assert payload["level"] == "INFO"
    finally:
        request_id_ctx.reset(token)


def test_configure_logging_is_idempotent_and_keeps_other_handlers() -> None:
    root = logging.getLogger()
    other = logging.NullHandler()
    root.addHandler(other)
    try:
        configure_logging("INFO")
        configure_logging("INFO")
        json_handlers = [
            h for h in root.handlers if isinstance(h.formatter, StructuredJsonFormatter)
        ]
        assert len(json_handlers) == 1
        assert other in root.handlers
    finally:
        root.removeHandler(other)
