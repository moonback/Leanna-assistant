import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from google.genai import types

from voice import live_session
from voice.audio import Player


class Stop(Exception):
    """Exception sentinelle pour arrêter la boucle infinie dans les tests."""


def fake_audio():
    return SimpleNamespace(mic=asyncio.Queue(), player=Player(), voice_pending=False, last_voice=0.0)


class FakeSession:
    def __init__(self, messages):
        self._messages = messages

    async def send_realtime_input(self, **_):
        pass

    async def receive(self):
        for message in self._messages:
            yield message


def fake_client(connect):
    return SimpleNamespace(aio=SimpleNamespace(live=SimpleNamespace(connect=connect)))


def test_resumes_with_handle_after_go_away():
    seen_handles = []
    first = [
        types.LiveServerMessage(
            session_resumption_update=types.LiveServerSessionResumptionUpdate(new_handle="h1", resumable=True)
        ),
        types.LiveServerMessage(go_away=types.LiveServerGoAway(time_left="5s")),
    ]

    @asynccontextmanager
    async def connect(model, config):
        seen_handles.append(config.session_resumption.handle)
        if len(seen_handles) == 2:
            raise Stop
        yield FakeSession(first)

    with pytest.raises(Stop):
        asyncio.run(live_session.run(fake_client(connect), "m", types.LiveConnectConfig(), fake_audio(), None, asyncio.Queue()))
    assert seen_handles == [None, "h1"]


def test_gives_up_after_max_retries(monkeypatch):
    calls = 0

    @asynccontextmanager
    async def connect(model, config):
        nonlocal calls
        calls += 1
        raise OSError("réseau coupé")
        yield

    async def no_sleep(_):
        pass

    monkeypatch.setattr(live_session.asyncio, "sleep", no_sleep)
    with pytest.raises(OSError):
        asyncio.run(live_session.run(fake_client(connect), "m", types.LiveConnectConfig(), fake_audio(), None, asyncio.Queue()))
    assert calls == live_session.MAX_RETRIES + 1


def test_hard_quota_stops_without_retry():
    error = RuntimeError("429 RESOURCE_EXHAUSTED: You exceeded your current quota.")
    assert live_session._is_hard_quota_exhaustion(error)


def test_per_minute_limit_is_temporary_not_hard_quota():
    error = RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded for requests per minute")
    assert live_session._is_temporary_rate_limit(error)
    assert not live_session._is_hard_quota_exhaustion(error)


def test_ambiguous_resource_exhausted_is_not_assumed_permanent():
    error = RuntimeError("429 RESOURCE_EXHAUSTED")
    assert not live_session._is_hard_quota_exhaustion(error)


def test_retry_delay_uses_server_hint():
    error = RuntimeError("Please retry in 7.5s")
    assert live_session._retry_delay(error, 1) == 7.5


def test_tool_call_is_answered_with_its_id():
    responses = []

    class ToolSession(FakeSession):
        async def send_tool_response(self, function_responses):
            responses.extend(function_responses)

        async def receive(self):
            yield types.LiveServerMessage(
                tool_call=types.LiveServerToolCall(
                    function_calls=[types.FunctionCall(id="c1", name="echo", args={"x": 1})]
                )
            )
            for _ in range(5):
                await asyncio.sleep(0)
            yield types.LiveServerMessage(go_away=types.LiveServerGoAway(time_left="1s"))

    async def dispatch(name, args):
        return {"result": f"{name}:{args['x']}"}

    asyncio.run(live_session._converse(ToolSession([]), fake_audio(), live_session._State(), dispatch, asyncio.Queue()))
    assert [(r.id, r.name, r.response) for r in responses] == [("c1", "echo", {"result": "echo:1"})]


def test_interruption_flushes_player():
    audio = fake_audio()
    audio.player.put(b"abcd")
    msg = types.LiveServerMessage(server_content=types.LiveServerContent(interrupted=True))
    assert live_session._handle_message(msg, audio, live_session._State()) is False
    assert not audio.player.busy()
