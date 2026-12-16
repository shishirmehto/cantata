"""Every spoken "stop" answers with a label, even when the brain is already
Paused: the app shows Thinking after the talk keys until a label comes."""

import asyncio
import json

from test_server import HEADER, client, send


def voiced(n):
    return b"\x00\x10\x00\xf0" * (n // 4)


async def labels_after(ws, secs=1.0):
    out = []
    try:
        async with asyncio.timeout(secs):
            while True:
                e = json.loads(await ws.recv())
                if e["type"] == "computer.label.updated":
                    out.append(e["data"]["label"])
    except TimeoutError:
        pass
    return out


def test_second_spoken_stop_still_sends_paused(monkeypatch):
    class Stop:
        name = "fake:stop"

        async def transcribe(self, pcm, rate):
            return "stop"

    monkeypatch.setattr("cantata.server.session.make_stt", lambda *a, **kw: Stop())

    async def run():
        async with client() as (ws, _):
            heard = []
            for i in (1, 2):
                await ws.send(HEADER.pack(2, 0, i) + voiced(4800))
                await send(ws, "input.audio.end")
                heard.append(await labels_after(ws))
            assert heard == [["Paused"], ["Paused"]]

    asyncio.run(run())
