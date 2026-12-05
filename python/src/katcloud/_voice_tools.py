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


def _spoken(name: str, description: str, what: str) -> Dict[str, Any]:
    parameters = {"type": "object", "properties": {"message": {"type": "string", "description": what}}, "required": ["message"]}
    return {"name": name, "description": description, "parameters": parameters}


# For text models: they rarely put words and a tool call in one reply, so the last words travel inside the
# tool call and the SDK speaks them when the model did not.
ACTION_SPECS = {
    "hang_up": _spoken(
        "hang_up",
        "End the phone call. Use it when the caller asks to hang up or the conversation is finished. "
        "The call stays open until you call this.",
        "A short goodbye, spoken to the caller before the call ends.",
    ),
    "transfer_call": _spoken(
        "transfer_call",
        "Hand the call to a human staff member. Use it when the caller asks for a person or you cannot help.",
        "What to tell the caller before connecting them, for example that you are putting them through.",
    ),
}


# transfer_call for a warm transfer: the model also writes what the staff member hears before the caller is put through.
WARM_TRANSFER_SPEC = {
    "name": "transfer_call",
    "description": ACTION_SPECS["transfer_call"]["description"],
    "parameters": {
        "type": "object",
        "properties": {
            "message": ACTION_SPECS["transfer_call"]["parameters"]["properties"]["message"],
            "summary": {
                "type": "string",
                "description": (
                    "A short briefing for the staff member, spoken only to them before the caller is connected: "
                    "who is calling and what they need, in one or two sentences, in the caller's language."
                ),
            },
        },
        "required": ["message", "summary"],
    },
}


# transfer_call for a warm transfer on a speech-to-speech model: it says its words to the caller itself, so only the summary.
WARM_TRANSFER = {
    "name": "transfer_call",
    "description": TRANSFER["description"],
    "parameters": {
        "type": "object",
        "properties": {"summary": WARM_TRANSFER_SPEC["parameters"]["properties"]["summary"]},
        "required": ["summary"],
    },
}


def briefing_note(summary: str) -> str:
    """What a speech-to-speech model is told when the staff member of a warm transfer answers."""
    return (
        "(System: a staff member has answered the transfer. Only they can hear you now; the caller is on hold. "
        "Say exactly this to them, word for word, and nothing else: %s)" % summary
    )


def last_words(arguments: Any, key: str = "message") -> str:
    """The ``message`` argument of a hang_up / transfer_call call ("" when there is none)."""
    try:
        if isinstance(arguments, str):
            arguments = json.loads(arguments) if arguments.strip() else {}
        return str((arguments or {}).get(key) or "").strip()
    except (ValueError, AttributeError):
        return ""


DTMF = {
    "name": "send_dtmf",
    "description": (
        "Press keys on the phone keypad, for example to choose an option in an automated phone menu "
        "or to enter a number it asks for. Keys are 0-9, * and #; a comma waits half a second. "
        "After pressing, stay silent and listen to what the menu says next."
    ),
    "parameters": {
        "type": "object",
        "properties": {"digits": {"type": "string", "description": 'The keys to press in order, for example "1" or "1234#".'}},
        "required": ["digits"],
    },
}
DTMF_MAX = 20
DTMF_PAUSE_SECONDS = 0.5
TRANSFER_FAILED = "(System: the transfer failed, nobody answered. Tell the caller.)"
WARM_AGENT_HANGUP = "(System: the staff member hung up before the caller was connected. Tell the caller.)"
WARM_TRANSFER_FAILED = "(System: the transfer failed, the caller was not connected. Tell the caller.)"


def transfer_failed_note(event: Any) -> str:
    """What the model is told after a ``transfer.failed`` event."""
    info = (getattr(event, "data", None) or {}).get("transfer") or {}
    if info.get("mode") != "warm":
        return TRANSFER_FAILED
    return WARM_AGENT_HANGUP if info.get("reason") == "AGENT_HANGUP" else WARM_TRANSFER_FAILED


def key_pressed(digit: Any) -> str:
    """What the model is told when the caller presses a key."""
    return "(The caller pressed %s on the keypad.)" % digit


def check_digits(digits: Any) -> str:
    """The keys to press, without spaces. Raises ValueError for anything but 0-9, *, # and commas."""
    text = "".join(str(digits if digits is not None else "").split())
    if not text.replace(",", ""):
        raise ValueError("no keys to press")
    if len(text) > DTMF_MAX:
        raise ValueError("at most %d keys at a time" % DTMF_MAX)
    bad = sorted(set(c for c in text if c not in "0123456789*#,"))
    if bad:
        raise ValueError("only 0-9, * and # can be pressed, not %s" % "".join(bad))
    return text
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

    def __init__(
        self,
        call: Any,
        tools: Any,
        hangup: bool,
        transfer_to: Any,
        quiet_seconds: float = 8.0,
        dtmf: bool = False,
        warm: bool = False,
        bridge_timeout: Optional[int] = None,
    ) -> None:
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
        self.dtmf = bool(dtmf) and "send_dtmf" not in self.tools
        self.pending: Optional[str] = None
        self.last_audio = time.monotonic()
        self._settle: Optional["asyncio.Future[Any]"] = None
        self._jobs: "set[asyncio.Future[Any]]" = set()
        self.dtmf_pause = DTMF_PAUSE_SECONDS
        # warm transfer: the model's briefing for the staff member, spoken before bridging
        self.warm = bool(warm)
        self.bridge_timeout = bridge_timeout
        self.summary = ""
        self._briefing = False  # a briefing was started and the staff member may still be hearing it

    @property
    def specs(self) -> List[Dict[str, Any]]:
        """``{"name", "description", "parameters"}`` for every tool, your own first."""
        own = [{k: s[k] for k in ("name", "description", "parameters")} for s in self.tools.values()]
        def builtin_spec(name: str) -> Dict[str, Any]:
            if name == "hang_up":
                return dict(HANGUP)
            return dict(WARM_TRANSFER if self.warm else TRANSFER)

        builtin = [builtin_spec(a) for a in self.actions if a not in self.tools]
        return own + builtin + ([dict(DTMF)] if self.dtmf else [])

    @property
    def spoken_specs(self) -> List[Dict[str, Any]]:
        """Like :attr:`specs`, but the built-in hang_up / transfer_call take the last words as ``message``."""
        def spoken(name: str) -> Dict[str, Any]:
            return dict(WARM_TRANSFER_SPEC if self.warm and name == "transfer_call" else ACTION_SPECS[name])

        return [spoken(s["name"]) if self.is_action(s["name"]) else s for s in self.specs]

    def knows(self, name: Any) -> bool:
        return name in self.tools or name in self.actions or (self.dtmf and name == "send_dtmf")

    def wants_reply(self, name: Any, output: str) -> bool:
        """Should the model speak about this result? Not after pressing keys: the phone menu talks next."""
        return not (self.dtmf and name == "send_dtmf" and not output.startswith("error:"))

    def is_action(self, name: Any) -> bool:
        return name in self.actions and name not in self.tools

    async def run(self, name: str, arguments: Any) -> str:
        """Run one tool and return its result as text. Errors come back as text too, for the model to read."""
        if self.is_action(name):
            self.pending = name
            if name == "transfer_call":
                self.summary = last_words(arguments, "summary") if self.warm else ""
            self.trace.event(name + " requested")
            if self._settle is None:
                self._settle = asyncio.ensure_future(self._wait_quiet())
            return "ok"
        if self.dtmf and name == "send_dtmf":
            return await self._press(arguments)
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

    async def _press(self, arguments: Any) -> str:
        try:
            if isinstance(arguments, str):
                arguments = json.loads(arguments) if arguments.strip() else {}
            digits = check_digits((arguments or {}).get("digits"))
        except (ValueError, AttributeError) as error:
            self.trace.event("send_dtmf refused", 30, error=str(error))
            return "error: %s" % error
        for i, group in enumerate(digits.split(",")):
            if i:
                await asyncio.sleep(self.dtmf_pause)
            if group and not await self.call.send_dtmf(group):
                return "error: the call has ended"
        self.trace.event("send_dtmf", keys=len(digits.replace(",", "")))  # not the keys: they may be a PIN
        return "pressed " + digits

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
        """Handle a non-audio event from the phone.

        Returns "end" to finish the call, "transfer_failed", "dtmf", "briefing" (a warm transfer was answered:
        speak :attr:`summary`, then :meth:`briefed`) or None.
        """
        if event.type == "stop":
            return "end"
        if event.type == "dtmf" and event.digit:
            self.trace.debug("key pressed")
            return "dtmf"
        if event.type == "mark" and event.name == MARK_PREFIX + "hang_up":
            self.trace.event("hanging up")
            return "end"  # the handler returns, which hangs up
        if event.type == "mark" and event.name == MARK_PREFIX + "transfer_call":
            warm = self.warm and bool(self.summary)  # nothing to tell the staff member: a direct transfer
            self.trace.event("transferring", numbers=len(self.transfer_to), warm=warm)
            if warm:
                await self.call.transfer(*self.transfer_to, on_fail="resume", warm=True, bridge_timeout=self.bridge_timeout)
            else:
                await self.call.transfer(*self.transfer_to, on_fail="resume")
        elif event.type == "transfer.answered" and self.warm and (event.data.get("transfer") or {}).get("mode") == "warm":
            self.trace.event("briefing the staff member")
            self._briefing = True
            return "briefing"
        elif event.type == "mark" and event.name == MARK_PREFIX + "bridge":
            if self.call.briefing:  # not after the staff member hung up in the meantime
                self.trace.event("bridging")
                await self.call.bridge_transfer()
        elif event.type == "transfer.failed":
            self.trace.event("transfer failed", 30)
            if self._briefing:  # the caller is back: drop what has not played of the briefing
                self._briefing = False
                await self.call.clear()
            return "transfer_failed"
        return None

    async def briefed(self) -> None:
        """The briefing has been sent: connect the caller once it has played."""
        await self.call.mark(MARK_PREFIX + "bridge")

    async def briefed_when_quiet(self, since: float, wait_seconds: float = 10.0) -> None:
        """For models that do not report the end of a turn: once the briefing has been spoken
        (audio arrived after ``since``, then none for :attr:`quiet_seconds`), connect the caller.
        Without any audio for ``wait_seconds`` the caller is connected anyway."""
        while self.call.briefing:
            now = time.monotonic()
            if self.last_audio > since:
                if now - self.last_audio >= self.quiet_seconds:
                    break
            elif now - since >= wait_seconds:
                self.trace.event("briefing not spoken", 30)
                break
            await asyncio.sleep(0.1)
        if self.call.briefing:  # not after the staff member hung up in the meantime
            await self.briefed()

    def close(self) -> None:
        for job in list(self._jobs):
            job.cancel()
        if self._settle is not None:
            self._settle.cancel()
