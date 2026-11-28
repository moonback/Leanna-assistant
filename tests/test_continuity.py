import asyncio

import memory
from agents import missions as missions_mod
from agents.missions import Missions
from main import startup_context
from registry.registry import Registry


async def tool_dispatch(name, args):
    return {"result": name}


def test_missions_survive_restart(monkeypatch):
    async def fake_run(client, goal, tools, dispatch, instructions=""):
        if goal == "longue":
            await asyncio.sleep(10)
        return f"fait : {goal}"

    monkeypatch.setattr(missions_mod.worker, "run_mission", fake_run)

    async def first_run():
        inbox = asyncio.Queue()
        m = Missions(None, [], tool_dispatch, tool_dispatch, inbox)
        m.start("courte")
        await asyncio.wait_for(inbox.get(), 1)
        m.start("longue")  # le processus « meurt » pendant cette mission

    asyncio.run(first_run())

    async def second_run():
        m = Missions(None, [], tool_dispatch, tool_dispatch, asyncio.Queue())
        assert m.start("nouvelle").startswith("mission m3")  # la numérotation continue
        return m.status()

    status = asyncio.run(second_run())
    assert "m1 (terminée) : courte → fait : courte" in status
    assert "m2 (interrompue) : longue" in status


def test_startup_context_includes_memory_missions_and_creations(tmp_path):
    memory.remember("L'utilisateur s'appelle Mayss")
    memory.save_mission(1, "ranger les notes", "", "terminée", "ok")
    reg = Registry(reserved=set(), root=tmp_path)
    reg.create_agent("chercheur", "Tu cherches.", [])
    ctx = startup_context(reg)
    assert "- L'utilisateur s'appelle Mayss" in ctx
    assert "m1 (terminée) : ranger les notes" in ctx
    assert "chercheur : Tu cherches." in ctx
    assert "Outils que tu as créés" not in ctx  # section vide omise


def test_startup_context_empty_when_nothing_known(tmp_path):
    assert startup_context(Registry(reserved=set(), root=tmp_path)) == ""
