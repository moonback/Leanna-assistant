import asyncio
from types import SimpleNamespace

from google.genai import types

from agents import missions as missions_mod
from agents import worker
from agents.missions import Missions
from voice import live_session
from voice.audio import Player


def reply(text=None, calls=None, tokens=10):
    """Fausse GenerateContentResponse."""
    return SimpleNamespace(
        text=text, function_calls=calls, usage_metadata=SimpleNamespace(total_token_count=tokens),
        candidates=[SimpleNamespace(content=types.Content(role="model", parts=[types.Part(text="…")]))],
    )


def fake_client(replies):
    seen = []

    async def generate_content(model, contents, config):
        seen.append(list(contents))
        return replies.pop(0)

    return SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))), seen


def test_worker_runs_tools_until_final_answer():
    client, seen = fake_client([
        reply(calls=[types.FunctionCall(id="c1", name="list_files", args={})]),
        reply(text="J'ai trouvé deux fichiers."),
    ])
    calls = []

    async def dispatch(name, args):
        calls.append(name)
        return {"result": "a.txt, b.txt"}

    out = asyncio.run(worker.run_mission(client, "liste", [], dispatch))
    assert out == "J'ai trouvé deux fichiers." and calls == ["list_files"]
    fr = seen[1][-1].parts[0].function_response  # la réponse d'outil est renvoyée au modèle, avec son id
    assert (fr.id, fr.name, fr.response) == ("c1", "list_files", {"result": "a.txt, b.txt"})


def test_worker_stops_at_step_limit():
    loop_call = [types.FunctionCall(id="c", name="list_files", args={})]
    client, _ = fake_client([reply(calls=loop_call) for _ in range(3)])

    async def dispatch(name, args):
        return {"result": ""}

    out = asyncio.run(worker.run_mission(client, "boucle", [], dispatch, max_steps=3))
    assert "3 étapes" in out


def test_worker_stops_at_token_budget():
    client, _ = fake_client([reply(calls=[types.FunctionCall(id="c", name="x", args={})], tokens=999)])

    async def dispatch(name, args):
        return {"result": ""}

    assert "budget" in asyncio.run(worker.run_mission(client, "cher", [], dispatch, max_tokens=500))


def test_transient_errors_are_retried_then_raised(monkeypatch):
    from google.genai import errors

    attempts = []

    async def generate_content(model, contents, config):
        attempts.append(1)
        if len(attempts) < 3:
            raise errors.ServerError(503, {"error": {"message": "high demand"}})
        return "ok"

    client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    assert asyncio.run(worker._generate(client, "m", [], None, delays=(0, 0, 0))) == "ok" and len(attempts) == 3

    async def bad_request(model, contents, config):
        attempts.append(1)
        raise errors.ClientError(400, {"error": {"message": "bad"}})

    attempts.clear()
    client.aio.models.generate_content = bad_request
    try:
        asyncio.run(worker._generate(client, "m", [], None, delays=(0, 0, 0)))
    except errors.ClientError:
        pass
    assert len(attempts) == 1  # une erreur 400 n'est pas réessayée


def run_missions(scenario, monkeypatch, fake_run):
    monkeypatch.setattr(missions_mod.worker, "run_mission", fake_run)

    async def tool_dispatch(name, args):
        return {"result": f"base:{name}"}

    async def main():
        inbox = asyncio.Queue()
        return await scenario(Missions(None, [], tool_dispatch, tool_dispatch, inbox), inbox)

    return asyncio.run(main())


def test_mission_completes_and_is_announced(monkeypatch):
    async def fake_run(client, goal, tools, dispatch, instructions=""):
        return f"fait : {goal}"

    async def scenario(m, inbox):
        assert await m.dispatch("delegate_mission", {"goal": "ranger"}) == {"result": "mission m1 démarrée"}
        note = await asyncio.wait_for(inbox.get(), 1)
        return note, m.status()

    note, status = run_missions(scenario, monkeypatch, fake_run)
    assert "m1" in note and "fait : ranger" in note and "Notification système" in note
    assert status == "m1 (terminée) : ranger → fait : ranger"


def test_cancelled_mission_is_not_announced(monkeypatch):
    async def fake_run(client, goal, tools, dispatch, instructions=""):
        await asyncio.sleep(10)

    async def scenario(m, inbox):
        m.start("long")
        await asyncio.sleep(0)
        assert m.cancel("m1") == "mission m1 en cours d'annulation"
        await asyncio.sleep(0.01)
        return inbox.empty(), m.status()

    empty, status = run_missions(scenario, monkeypatch, fake_run)
    assert empty and "annulée" in status


def test_failure_is_reported_and_limits_apply(monkeypatch):
    async def fake_run(client, goal, tools, dispatch, instructions=""):
        if goal == "casse":
            raise ValueError("boum")
        await asyncio.sleep(10)

    async def scenario(m, inbox):
        m.start("casse")
        note = await asyncio.wait_for(inbox.get(), 1)
        for g in ["a", "b", "c"]:
            m.start(g)
        too_many = await m.dispatch("delegate_mission", {"goal": "d"})
        unknown = await m.dispatch("cancel_mission", {"mission_id": "m99"})
        base = await m.dispatch("list_files", {})
        for mid in ["m2", "m3", "m4"]:
            m.cancel(mid)
        return note, too_many, unknown, base

    note, too_many, unknown, base = run_missions(scenario, monkeypatch, fake_run)
    assert "échouée" in note and "boum" in note
    assert "3 missions en cours" in too_many["error"]
    assert unknown["error"].startswith("KeyError")
    assert base == {"result": "base:list_files"}


def test_announcement_waits_for_silence_then_is_sent(monkeypatch):
    monkeypatch.setattr(live_session, "IDLE_SECONDS", 0.05)
    sent = []

    class Session:
        async def send_realtime_input(self, text=None, audio=None):
            if text:
                sent.append(text)

        async def receive(self):
            await asyncio.sleep(0.4)  # laisse le temps d'annoncer
            yield types.LiveServerMessage(go_away=types.LiveServerGoAway(time_left="1s"))

    audio = SimpleNamespace(mic=asyncio.Queue(), player=Player(), voice_pending=False, last_voice=0.0)
    audio.player.put(b"x" * 10)  # Leanna parle encore

    async def main():
        inbox = asyncio.Queue()
        inbox.put_nowait("compte rendu")

        async def finish_speaking():
            await asyncio.sleep(0.15)
            assert sent == []  # rien d'envoyé tant qu'elle parle
            audio.player.flush()

        t = asyncio.create_task(finish_speaking())
        await live_session._converse(Session(), audio, live_session._State(), None, inbox)
        await t

    asyncio.run(main())
    assert sent == ["compte rendu"]
