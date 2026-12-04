"""Tools a voice model can call during a phone call: your own functions, hang-up and transfer.

Imported by :mod:`katcloud.voice`; use the names from there.
"""

import asyncio
import inspect
import json
import time
import typing
from typing import Any, Callable, Dict, List, Optional

from ._voice_trace import trace_of

MARK_PREFIX = "katcloud:"
HANGUP = {
    "name": "hang_up",
    "description": (
        "End the phone call. Use it when the caller asks to hang up or the conversation is finished. "
        "Say a short goodbye first, in the same turn, then call this."
    ),
    "parameters": {"type": "object", "properties": {}},
}
TRANSFER = {
    "name": "transfer_call",
    "description": (
        "Hand the call to a human staff member. Use it when the caller asks for a person or you cannot help. "
        "Tell the caller you are connecting them first, in the same turn, then call this."
    ),
    "parameters": {"type": "object", "properties": {}},
}
TRANSFER_FAILED = "(System: the transfer failed, nobody answered. Tell the caller.)"
_ACTIONS = ("hang_up", "transfer_call")
_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"}


def tool(
    fn: Optional[Callable[..., Any]] = None,
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
    parameters: Optional[Dict[str, Any]] = None,
) -> Any:
    """Mark a function as a tool the voice model may call.

    Plain functions work without this; use it to set the name, the description
    or the JSON schema of the arguments yourself::

        @tool(description="Look up an order.")
        async def check_order(order_id: str) -> str: ...
    """

    def mark(f: Callable[..., Any]) -> Callable[..., Any]:
        f.__katcloud_tool__ = {"name": name, "description": description, "parameters": parameters}  # type: ignore[attr-defined]
        return f

    return mark(fn) if fn is not None else mark


def _schema(annotation: Any) -> Dict[str, Any]:
    origin = typing.get_origin(annotation)
    if origin is typing.Union:  # Optional[X]
        inner = [a for a in typing.get_args(annotation) if a is not type(None)]
        return _schema(inner[0]) if len(inner) == 1 else {}
    if origin is typing.Literal:
        values = list(typing.get_args(annotation))
        return {"type": _JSON_TYPES.get(type(values[0]), "string"), "enum": values}
    if origin in (list, tuple, set):
        args = typing.get_args(annotation)
        return {"type": "array", "items": _schema(args[0])} if args else {"type": "array"}
    kind = _JSON_TYPES.get(origin or annotation)
    return {"type": kind} if kind else {}


def describe(item: Any) -> Dict[str, Any]:
    """Turn a function or a ``{"name", "description", "parameters", "handler"}`` dict into one tool."""
    if isinstance(item, dict):
        if not item.get("name") or not callable(item.get("handler")):
            raise ValueError("a tool dict needs 'name' and a callable 'handler'")
        return {
            "name": item["name"],
            "description": item.get("description") or "",
            "parameters": item.get("parameters") or {"type": "object", "properties": {}},
            "handler": item["handler"],
            "wants_call": _wants_call(item["handler"]),
        }
    if not callable(item):
        raise TypeError("a tool must be a function or a dict, not %r" % type(item).__name__)
    meta = getattr(item, "__katcloud_tool__", None) or {}
    parameters = meta.get("parameters")
    if parameters is None:
        try:
            hints = typing.get_type_hints(item)
        except Exception:
            hints = {}
        properties: Dict[str, Any] = {}
        required: List[str] = []
        for pname, param in inspect.signature(item).parameters.items():
            if pname == "call" or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                continue
            properties[pname] = _schema(hints.get(pname, str))
            if param.default is param.empty:
                required.append(pname)
        parameters = {"type": "object", "properties": properties}
        if required:
            parameters["required"] = required
    return {
        "name": meta.get("name") or item.__name__,
        "description": meta.get("description") or inspect.getdoc(item) or "",
        "parameters": parameters,
        "handler": item,
        "wants_call": _wants_call(item),
    }


def _wants_call(fn: Callable[..., Any]) -> bool:
    try:
        return "call" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


class Toolbox:
    """The tools of one call: runs them and carries out hang-up / transfer once the model's words have played."""

    def __init__(self, call: Any, tools: Any, hangup: bool, transfer_to: Any, quiet_seconds: float = 8.0) -> None:
        self.call = call
        self.trace = trace_of(call)
        self.transfer_to = list(transfer_to or [])
        self.quiet_seconds = quiet_seconds
        self.tools: Dict[str, Dict[str, Any]] = {}
        for item in tools or []:
            spec = describe(item)
            self.tools[spec["name"]] = spec
        self.actions: List[str] = []
        if hangup:
            self.actions.append("hang_up")
        if self.transfer_to and call.direction != "outbound":
            self.actions.append("transfer_call")
        self.pending: Optional[str] = None
        self.last_audio = time.monotonic()
        self._settle: Optional["asyncio.Future[Any]"] = None
        self._jobs: "set[asyncio.Future[Any]]" = set()

    @property
    def specs(self) -> List[Dict[str, Any]]:
        """``{"name", "description", "parameters"}`` for every tool, your own first."""
        own = [{k: s[k] for k in ("name", "description", "parameters")} for s in self.tools.values()]
        return own + [dict(HANGUP if a == "hang_up" else TRANSFER) for a in self.actions if a not in self.tools]

    def knows(self, name: Any) -> bool:
        return name in self.tools or name in self.actions

    def is_action(self, name: Any) -> bool:
        return name in self.actions and name not in self.tools

    async def run(self, name: str, arguments: Any) -> str:
        """Run one tool and return its result as text. Errors come back as text too, for the model to read."""
        if self.is_action(name):
            self.pending = name
            self.trace.event(name + " requested")
            if self._settle is None:
                self._settle = asyncio.ensure_future(self._wait_quiet())
            return "ok"
        spec = self.tools.get(name)
        if spec is None:
            self.trace.event("unknown tool", 30, tool=name)
            return "error: unknown tool %s" % name
        started = time.monotonic()
        with self.trace.span("katcloud.tool", tool=name) as span:
            try:
                if isinstance(arguments, str):
                    arguments = json.loads(arguments) if arguments.strip() else {}
                kwargs = dict(arguments or {})
                if spec["wants_call"]:
                    kwargs["call"] = self.call
                result = spec["handler"](**kwargs)
                if inspect.isawaitable(result):
                    result = await result
            except Exception as error:  # the model should hear about it rather than the call dying
                span.error(error)
                self.trace.event("tool failed", 30, tool=name, ms=int((time.monotonic() - started) * 1000), error=repr(error))
                return "error: %s" % (error or type(error).__name__)
        self.trace.event("tool", tool=name, ms=int((time.monotonic() - started) * 1000))
        if result is None:
            return "ok"
        return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)

    def spawn(self, coro: Any) -> None:
        """Run a slow tool without holding up the audio."""
        job = asyncio.ensure_future(coro)
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    def heard_audio(self) -> None:
        self.last_audio = time.monotonic()

    async def turn_done(self) -> None:
        """The model finished speaking: ask KAT to tell us when everything said so far has played."""
        if self.pending:
            action, self.pending = self.pending, None
            await self.call.mark(MARK_PREFIX + action)

    async def _wait_quiet(self) -> None:
        # Fallback for models that do not report the end of a turn: act once no speech has arrived for a while.
        try:
            started = time.monotonic()
            while self.pending:
                now = time.monotonic()
                if now - max(self.last_audio, started) >= self.quiet_seconds:
                    await self.turn_done()
                    break
                await asyncio.sleep(0.2)
        finally:
            self._settle = None

    async def phone_event(self, event: Any) -> Optional[str]:
        """Handle a non-audio event from the phone. Returns "end" to finish the call, "transfer_failed", or None."""
        if event.type == "stop":
            return "end"
        if event.type == "mark" and event.name == MARK_PREFIX + "hang_up":
            self.trace.event("hanging up")
            return "end"  # the handler returns, which hangs up
        if event.type == "mark" and event.name == MARK_PREFIX + "transfer_call":
            self.trace.event("transferring", numbers=len(self.transfer_to))
            await self.call.transfer(*self.transfer_to, on_fail="resume")
        elif event.type == "transfer.failed":
            self.trace.event("transfer failed", 30)
            return "transfer_failed"
        return None

    def close(self) -> None:
        for job in list(self._jobs):
            job.cancel()
        if self._settle is not None:
            self._settle.cancel()
