"""gemini_live, elevenlabs_agent, deepgram_agent against fake model servers. Loopback only."""
import asyncio
import json
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from katcloud import _ws, voice  # noqa: E402
from katcloud.voice import MediaStreamServer, deepgram_agent, elevenlabs_agent, gemini_live  # noqa: E402
from test_voice import START, b64, dial, media, recv_json, run  # noqa: E402

import base64  # noqa: E402


async def with_fake_model(model_fn, make_handler, drive, start=START):
    """Start a fake model server and a media stream server, then let ``drive(ws)`` play the phone side."""
    state = {"messages": [], "closed": False}

    async def serve(reader, writer):
        target, headers = await _ws.read_request(reader)
        state["target"], state["headers"] = target, headers
        ws = await _ws.accept(reader, writer, headers)
        try:
            await model_fn(ws, state)
        except _ws.WebSocketClosed:
            pass
        state["closed"] = True

    fake = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = fake.sockets[0].getsockname()[1]
    async with MediaStreamServer(make_handler("ws://127.0.0.1:%d/model" % port), host="127.0.0.1", port=0) as server:
        ws = await dial(server)
        await ws.send(json.dumps(start))
        out = await drive(ws)
        await ws.send(json.dumps({"event": "stop", "streamSid": "MZ1", "stop": {}}))
        try:
            await asyncio.wait_for(ws.recv(), 3)
        except _ws.WebSocketClosed:
            pass
        for _ in range(50):
            if state["closed"]:
                break
            await asyncio.sleep(0.02)
    fake.close()
    await fake.wait_closed()
    return state, out


class GeminiTests(unittest.TestCase):
    def test_bridge(self):
        pcm24 = struct.pack("<6h", 300, 300, 300, -600, -600, -600)

        async def model(ws, state):
            state["messages"].append(json.loads(await ws.recv()))
            await ws.send(json.dumps({"setupComplete": {}}).encode())  # binary JSON frame
            while True:
                msg = json.loads(await ws.recv())
                state["messages"].append(msg)
                if "realtimeInput" in msg:
                    await ws.send(json.dumps({"serverContent": {"interrupted": True}}))
                    await ws.send(
                        json.dumps({"serverContent": {"modelTurn": {"parts": [{"inlineData": {"data": b64(pcm24)}}]}}})
                    )

        async def drive(ws):
            await ws.send(json.dumps(media(b"\xff" * 160)))
            return [await recv_json(ws), await recv_json(ws)]

        state, out = run(
            with_fake_model(
                model,
                lambda url: gemini_live(
                    api_key="g-key",
                    instructions="Be brief.",
                    voice="Kore",
                    greeting="안녕하세요",
                    setup={"inputAudioTranscription": {}},
                    url=url,
                    hangup=False,
                ),
                drive,
            )
        )
        self.assertEqual(state["target"], "/model?key=g-key")
        setup, greet, audio = state["messages"][:3]
        self.assertEqual(
            setup,
            {
                "setup": {
                    "model": "models/gemini-4-live",
                    "generationConfig": {
                        "responseModalities": ["AUDIO"],
                        "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Kore"}}},
                    },
                    "systemInstruction": {"parts": [{"text": "Be brief."}]},
                    "inputAudioTranscription": {},
                }
            },
        )
        self.assertTrue(greet["clientContent"]["turnComplete"])
        self.assertIn("안녕하세요", greet["clientContent"]["turns"][0]["parts"][0]["text"])
        sent = audio["realtimeInput"]["audio"]
        self.assertEqual(sent["mimeType"], "audio/pcm;rate=8000")
        self.assertEqual(base64.b64decode(sent["data"]), b"\0\0" * 160)  # mu-law silence as PCM
        self.assertEqual(out[0]["event"], "clear")
        expected = voice.pcm16_to_ulaw(struct.pack("<2h", 300, -600))  # 24 kHz to 8 kHz
        self.assertEqual(base64.b64decode(out[1]["media"]["payload"]), expected)
        self.assertTrue(state["closed"])


class ElevenLabsTests(unittest.TestCase):
    def _run(self, in_fmt, out_fmt, agent_audio):
        async def model(ws, state):
            state["messages"].append(json.loads(await ws.recv()))
            await ws.send(
                json.dumps(
                    {
                        "type": "conversation_initiation_metadata",
                        "conversation_initiation_metadata_event": {
                            "conversation_id": "c1",
                            "agent_output_audio_format": out_fmt,
                            "user_input_audio_format": in_fmt,
                        },
                    }
                )
            )
            await ws.send(json.dumps({"type": "ping", "ping_event": {"event_id": 7}}))
            while True:
                msg = json.loads(await ws.recv())
                state["messages"].append(msg)
                if "user_audio_chunk" in msg and not state.get("answered"):
                    state["answered"] = True
                    await ws.send(json.dumps({"type": "interruption", "interruption_event": {"event_id": 1}}))
                    await ws.send(json.dumps({"type": "audio", "audio_event": {"audio_base_64": b64(agent_audio), "event_id": 2}}))

        async def drive(ws):
            out = []
            for _ in range(40):  # audio sent before the metadata arrives is dropped; keep sending
                await ws.send(json.dumps(media(b"\xff" * 160)))
                try:
                    out.append(await recv_json(ws, 0.1))
                except asyncio.TimeoutError:
                    continue
                if len(out) == 2:
                    break
            return out

        return run(
            with_fake_model(
                model,
                lambda url: elevenlabs_agent(
                    agent_id="agent_1",
                    instructions="Be brief.",
                    greeting="안녕하세요",
                    init={"dynamic_variables": {"name": "kim"}},
                    url=url,
                ),
                drive,
            )
        )

    def test_ulaw_passthrough(self):
        state, out = self._run("ulaw_8000", "ulaw_8000", b"\x33" * 160)
        self.assertEqual(state["target"], "/model?agent_id=agent_1")
        self.assertEqual(
            state["messages"][0],
            {
                "type": "conversation_initiation_client_data",
                "conversation_config_override": {
                    "agent": {"prompt": {"prompt": "Be brief."}, "first_message": "안녕하세요"}
                },
                "dynamic_variables": {"name": "kim"},
            },
        )
        self.assertIn({"type": "pong", "event_id": 7}, state["messages"])
        chunks = [m for m in state["messages"] if "user_audio_chunk" in m]
        self.assertEqual(chunks[0], {"user_audio_chunk": b64(b"\xff" * 160)})
        self.assertEqual(out[0]["event"], "clear")
        self.assertEqual(out[1]["media"]["payload"], b64(b"\x33" * 160))

    def test_pcm_16000_is_converted(self):
        state, out = self._run("pcm_16000", "pcm_16000", struct.pack("<4h", 500, 500, -500, -500))
        chunks = [m for m in state["messages"] if "user_audio_chunk" in m]
        self.assertEqual(len(base64.b64decode(chunks[0]["user_audio_chunk"])), 640)  # 160 samples to 320 at 16 kHz
        expected = voice.pcm16_to_ulaw(struct.pack("<2h", 500, -500))
        self.assertEqual(base64.b64decode(out[1]["media"]["payload"]), expected)


class DeepgramTests(unittest.TestCase):
    def test_bridge(self):
        async def model(ws, state):
            await ws.send(json.dumps({"type": "Welcome", "request_id": "r1"}))
            state["messages"].append(json.loads(await ws.recv()))
            await ws.send(json.dumps({"type": "SettingsApplied"}))
            while True:
                msg = await ws.recv()
                state["messages"].append(msg)
                if isinstance(msg, bytes) and not state.get("answered"):
                    state["answered"] = True
                    await ws.send(json.dumps({"type": "UserStartedSpeaking"}))
                    await ws.send(b"\x44" * 160)

        async def drive(ws):
            out = []
            for _ in range(40):
                await ws.send(json.dumps(media(b"\x55" * 160)))
                try:
                    out.append(await recv_json(ws, 0.1))
                except asyncio.TimeoutError:
                    continue
                if len(out) == 2:
                    break
            await asyncio.sleep(0.12)  # long enough for one KeepAlive
            return out

        start = json.loads(json.dumps(START))
        start["start"]["mediaFormat"]["encoding"] = "audio/x-alaw"
        state, out = run(
            with_fake_model(
                model,
                lambda url: deepgram_agent(
                    api_key="dg-key",
                    instructions="Be brief.",
                    greeting="안녕하세요",
                    think={"type": "open_ai", "model": "gpt-4o"},
                    settings={"agent": {"listen": {"provider": {"language": "ko"}}}},
                    url=url,
                    keep_alive_seconds=0.05,
                    hangup=False,
                ),
                drive,
                start,
            )
        )
        self.assertEqual(state["headers"]["authorization"], "Token dg-key")
        self.assertEqual(
            state["messages"][0],
            {
                "type": "Settings",
                "audio": {
                    "input": {"encoding": "alaw", "sample_rate": 8000},
                    "output": {"encoding": "alaw", "sample_rate": 8000, "container": "none"},
                },
                "agent": {
                    "listen": {"provider": {"type": "deepgram", "model": "nova-3", "language": "ko"}},
                    "think": {"provider": {"type": "open_ai", "model": "gpt-4o"}, "prompt": "Be brief."},
                    "speak": {"provider": {"type": "deepgram", "model": "aura-2-thalia-en"}},
                    "greeting": "안녕하세요",
                },
            },
        )
        self.assertIn(b"\x55" * 160, state["messages"])
        self.assertIn(json.dumps({"type": "KeepAlive"}, separators=(",", ":")), state["messages"])
        self.assertEqual(out[0]["event"], "clear")
        self.assertEqual(out[1]["media"]["payload"], b64(b"\x44" * 160))


if __name__ == "__main__":
    unittest.main()
