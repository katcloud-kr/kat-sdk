"""Logs and OpenTelemetry traces for voice calls.

Logs go to the standard ``logging`` logger ``katcloud.voice``: the start and end
of each call, tool calls, hang-ups and transfers at INFO, and what the caller
said at DEBUG. Turn them on with ``logging.basicConfig(level=logging.INFO)``.

When the ``opentelemetry-api`` package is installed (``pip install
"katcloud[otel]"``), each call is also traced: a ``katcloud.call`` span, with
``katcloud.tool`` and ``katcloud.turn`` spans inside it. Nothing is sent until
your program sets up the OpenTelemetry SDK and an exporter. Your handler runs
inside the call span, so spans you make in your own tools sit under the call.
Phone numbers, tool arguments and what was said are kept out of spans.
"""

import contextlib
import logging
import time
from typing import Any, Dict, Iterator, Optional

log = logging.getLogger("katcloud.voice")

try:  # optional
    from opentelemetry import trace as _otel
except ImportError:  # pragma: no cover - depends on the environment
    _otel = None  # type: ignore[assignment]


def _tracer() -> Any:
    return _otel.get_tracer("katcloud") if _otel is not None else None


class _Span:
    """What the code inside a span may add to it."""

    def __init__(self, span: Any) -> None:
        self._span = span

    def set(self, key: str, value: Any) -> None:
        if self._span is not None and value is not None:
            self._span.set_attribute("katcloud." + key, value)

    def error(self, error: Any) -> None:
        if self._span is None:
            return
        if isinstance(error, BaseException):
            self._span.record_exception(error)
        self._span.set_status(_otel.Status(_otel.StatusCode.ERROR, str(error)[:200]))


class CallTrace:
    """Logs and spans for one call. Every call has one, as ``call._trace``."""

    def __init__(self, call: Any) -> None:
        self.call = call
        self._span: Any = None
        self._started: Optional[float] = None

    def _label(self) -> str:
        return "call %s" % (getattr(self.call, "call_id", "") or getattr(self.call, "stream_id", "") or "?")

    def _attributes(self) -> Dict[str, Any]:
        call = self.call
        values = {
            "katcloud.call_id": getattr(call, "call_id", None),
            "katcloud.stream_id": getattr(call, "stream_id", None),
            "katcloud.direction": getattr(call, "direction", None),
            "katcloud.codec": getattr(call, "codec", None),
            "katcloud.test": bool(getattr(call, "is_test", False)),
        }
        return {k: v for k, v in values.items() if v not in (None, "")}

    def _context(self) -> Any:
        """The parent for a new span: the current one if it belongs to this call (a turn), else the call."""
        if self._span is None:
            return None
        current = _otel.get_current_span().get_span_context()
        if current.is_valid and current.trace_id == self._span.get_span_context().trace_id:
            return None  # use the current context
        return _otel.set_span_in_context(self._span)

    def start(self) -> None:
        self._started = time.monotonic()
        tracer = _tracer()
        if tracer is not None:
            self._span = tracer.start_span("katcloud.call", kind=_otel.SpanKind.SERVER, attributes=self._attributes())
        log.info("%s: started (%s, %s)", self._label(), getattr(self.call, "direction", None) or "-", getattr(self.call, "codec", "-"))

    @contextlib.contextmanager
    def active(self) -> Iterator[None]:
        """Run the handler with the call span as the current span."""
        if self._span is None:
            yield
            return
        with _otel.use_span(self._span, end_on_exit=False):
            yield

    def finish(self, error: Optional[BaseException] = None) -> None:
        seconds = time.monotonic() - self._started if self._started is not None else 0.0
        if error is not None:
            log.warning("%s: handler failed after %.1fs: %r", self._label(), seconds, error)
        else:
            log.info("%s: ended after %.1fs", self._label(), seconds)
        if self._span is not None:
            result = getattr(self.call, "transfer_result", None)
            if result:  # "bridged:request", "failed:NO_TARGET_ANSWERED", ...: never a phone number
                self._span.set_attribute("katcloud.transfer_result", result)
            if error is not None:
                _Span(self._span).error(error)
            self._span.end()
            self._span = None

    @contextlib.contextmanager
    def span(self, name: str, **attributes: Any) -> Iterator[_Span]:
        """A child span of the call (or nothing, without OpenTelemetry)."""
        tracer = _tracer()
        if tracer is None:
            yield _Span(None)
            return
        attrs = {"katcloud." + k: v for k, v in attributes.items() if v is not None}
        with tracer.start_as_current_span(
            name, context=self._context(), attributes=attrs, record_exception=False, set_status_on_exception=False
        ) as span:
            yield _Span(span)

    def event(self, name: str, level: int = logging.INFO, **attributes: Any) -> None:
        """Something that happened at one moment: a log line, and an event on the call span."""
        if log.isEnabledFor(level):
            details = " ".join("%s=%s" % (k, v) for k, v in attributes.items() if v is not None)
            log.log(level, "%s: %s%s", self._label(), name, " " + details if details else "")
        if self._span is not None:
            self._span.add_event(name, {"katcloud." + k: v for k, v in attributes.items() if v is not None})

    def debug(self, message: str, *args: Any) -> None:
        if log.isEnabledFor(logging.DEBUG):
            log.debug("%s: " + message, self._label(), *args)


def trace_of(call: Any) -> CallTrace:
    """The call's trace, made on first use (calls built by hand in tests have none yet)."""
    trace = getattr(call, "_trace", None)
    if trace is None:
        trace = CallTrace(call)
        try:
            call._trace = trace
        except AttributeError:
            pass
    return trace
