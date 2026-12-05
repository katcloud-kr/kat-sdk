"""Claude as the text model of :func:`katcloud.voice.pipeline`.

Imported by :mod:`katcloud.voice`; use the name from there. This is the one part
that needs another package: ``pip install "katcloud[anthropic]"``.
"""

import json
from collections import OrderedDict
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from ._voice_pipeline import _Llm

_KEPT_TURNS = 200
_CALL_STARTED = "(The call has just connected.)"


def _to_anthropic(messages: List[Dict[str, Any]], kept: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]]]:
    """Turn the pipeline's history (OpenAI chat shape) into ``system`` and ``messages`` for Claude."""
    system: List[str] = []
    out: List[Dict[str, Any]] = []

    def add(role: str, blocks: List[Any]) -> None:
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)  # Claude wants the roles to alternate
        else:
            out.append({"role": role, "content": list(blocks)})

    for message in messages:
        role, content = message.get("role"), message.get("content")
        if role == "system":
            if content:
                system.append(str(content))
        elif role == "tool":
            add("user", [{"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": str(content or "ok")}])
        elif role == "assistant":
            calls = message.get("tool_calls") or []
            original = kept.get(calls[0]["id"]) if calls else None
            if original is not None:
                add("assistant", original)  # as Claude wrote it, reasoning blocks included
                continue
            blocks: List[Any] = [{"type": "text", "text": content}] if content else []
            for tc in calls:
                try:
                    arguments = json.loads(tc["function"].get("arguments") or "{}")
                except ValueError:
                    arguments = {}
                blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["function"]["name"], "input": arguments})
            if blocks:
                add("assistant", blocks)
        elif content:
            add("user", [{"type": "text", "text": str(content)}])
    if not out or out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": [{"type": "text", "text": _CALL_STARTED}]})  # a greeting came first
    return "\n\n".join(system), out


def anthropic_chat(
    *,
    api_key: Optional[str] = None,
    model: str = "claude-haiku-5-5",
    max_tokens: int = 4096,
    effort: Optional[str] = "low",
    options: Optional[Dict[str, Any]] = None,
    client: Any = None,
) -> _Llm:
    """Claude as the text model, through the official ``anthropic`` package.

    Install it with ``pip install "katcloud[anthropic]"``. The default model is
    ``claude-haiku-5-5``: on calls it answers in about 4-6 s where Opus 5.5 took
    about 11 s; pass ``model="claude-opus-5-5"`` for Opus. Without ``api_key`` the
    package reads ``ANTHROPIC_API_KEY``. ``effort`` (``low`` by default, which
    answers soonest) sets how much the model thinks before it speaks; pass ``None``
    for a model that has no such setting. ``options`` is merged into the request,
    and ``client`` lets you pass your own ``anthropic.AsyncAnthropic``.
    """
    kept: "OrderedDict[str, Any]" = OrderedDict()  # tool-call id -> that turn exactly as Claude wrote it
    state: Dict[str, Any] = {"client": client}

    def connect() -> Any:
        if state["client"] is None:
            try:
                import anthropic
            except ImportError:
                raise ImportError('anthropic_chat needs the anthropic package: pip install "katcloud[anthropic]"') from None
            state["client"] = anthropic.AsyncAnthropic(api_key=api_key) if api_key else anthropic.AsyncAnthropic()
        return state["client"]

    async def stream(messages: List[Dict[str, Any]], tools: List[Dict[str, Any]]) -> AsyncIterator[Tuple[str, Any]]:
        system, turns = _to_anthropic(messages, kept)
        body: Dict[str, Any] = {"model": model, "max_tokens": max_tokens, "messages": turns}
        if system:
            body["system"] = system
        if effort:
            body["output_config"] = {"effort": effort}
        if tools:
            # Tool inputs in a phone call are a few words, so they are left for the API to check
            # before it sends them (no eager input streaming).
            body["tools"] = [
                {
                    "name": t["name"],
                    "description": t.get("description") or "",
                    "input_schema": t.get("parameters") or {"type": "object", "properties": {}},
                }
                for t in tools
            ]
        body.update(options or {})
        async with connect().messages.stream(**body) as events:
            async for event in events:
                if event.type == "text" and event.text:
                    yield "text", event.text
            final = await events.get_final_message()
        if final.stop_reason == "refusal":
            raise RuntimeError("anthropic_chat: the model declined to answer")
        if final.stop_reason == "max_tokens":
            return  # a tool call may be cut off: never run it
        calls = [block for block in final.content if block.type == "tool_use"]
        if calls:
            for block in calls:
                kept[block.id] = list(final.content)
            while len(kept) > _KEPT_TURNS:
                kept.popitem(last=False)
            yield "tool_calls", [{"id": b.id, "name": b.name, "arguments": json.dumps(b.input, ensure_ascii=False)} for b in calls]

    return _Llm(stream)
