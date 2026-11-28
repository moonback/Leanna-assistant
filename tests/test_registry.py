import asyncio
import json
import time

import pytest

from agents import missions as missions_mod
from agents.missions import Missions
from registry.registry import Registry

CODE = "def run(a, b):\n    return a + b\n"
TEST_OK = "from addition import run\nassert run(2, 3) == 5\n"
TEST_KO = "from addition import run\nassert run(2, 3) == 6\n"


def make(tmp_path, said=""):
    return Registry(reserved={"read_file"}, heard_since=lambda t: said, root=tmp_path)


def create(r, test=TEST_OK, name="addition"):
    return asyncio.run(r.create_tool(name, "additionne", json.dumps({"a": {"type": "number"}}), CODE, test))


def test_full_lifecycle_create_approve_call(tmp_path):
    r = make(tmp_path, said="oui vas-y")
    assert "attend l'approbation" in create(r)
    with pytest.raises(PermissionError):  # pas encore approuvé
        asyncio.run(r.call_tool("addition", '{"a": 1, "b": 2}'))
    assert "approuvé" in r.approve_tool("addition")
    assert asyncio.run(r.call_tool("addition", '{"a": 1, "b": 2}')) == "3"
    assert "addition (approuvé)" in r.list_tools()


def test_failing_test_rejects_tool(tmp_path):
    r = make(tmp_path, said="oui")
    with pytest.raises(RuntimeError, match="test échoué"):
        create(r, test=TEST_KO)
    assert r.approve_tool("addition") == "l'outil addition est rejeté"


@pytest.mark.parametrize("said", ["", "je ne sais pas", "non, oui enfin non", "annule"])
def test_approval_requires_spoken_yes(tmp_path, said):
    r = make(tmp_path, said=said)
    create(r)
    with pytest.raises(PermissionError, match="oui"):
        r.approve_tool("addition")


def test_approval_only_listens_after_proposal(tmp_path):
    seen = []
    r = Registry(reserved=set(), heard_since=lambda t: seen.append(t) or "oui", root=tmp_path)
    before = time.time()
    create(r)
    r.approve_tool("addition")
    assert seen[0] >= before  # on ne compte pas un « oui » prononcé avant la proposition


@pytest.mark.parametrize("name", ["read_file", "call_tool", "Mauvais-Nom", "../evil", "a"])
def test_bad_or_reserved_names_are_refused(tmp_path, name):
    with pytest.raises(ValueError):
        create(make(tmp_path), name=name)


def test_tool_crash_is_reported(tmp_path):
    r = make(tmp_path, said="oui")
    create(r)
    r.approve_tool("addition")
    with pytest.raises(RuntimeError, match="TypeError"):
        asyncio.run(r.call_tool("addition", '{"a": 1}'))


def test_agents_are_saved_and_validated(tmp_path):
    r = make(tmp_path)
    assert r.create_agent("chercheur", "Tu cherches.", ["read_file", "call_tool"]) == "agent chercheur enregistré"
    assert r.get_agent("chercheur") == {"instructions": "Tu cherches.", "tools": ["read_file", "call_tool"]}
    assert "chercheur" in r.list_agents()
    with pytest.raises(ValueError, match="inconnus"):
        r.create_agent("x_agent", "…", ["rm_rf"])
    with pytest.raises(KeyError):
        r.get_agent("absent")


def test_workers_cannot_approve_and_code_is_gated(tmp_path):
    r = make(tmp_path, said="oui")

    async def fallback(name, args):
        return {"error": f"outil inconnu : {name}"}

    worker = r.dispatcher(fallback, live=False, allow_code=True)
    assert asyncio.run(worker("approve_tool", {"name": "addition"})) == {"error": "outil inconnu : approve_tool"}
    no_code = r.dispatcher(fallback, live=True, allow_code=False)
    assert "inconnu" in asyncio.run(no_code("create_tool", {}))["error"]
    assert "create_tool" not in {d.name for d in r.declarations(live=True, allow_code=False)}
    assert "approve_tool" not in {d.name for d in r.declarations(live=False, allow_code=True)}


def test_mission_with_agent_gets_its_instructions_and_tools_only(tmp_path, monkeypatch):
    from google.genai import types

    r = make(tmp_path)
    r.create_agent("lecteur", "Tu lis des fichiers.", ["read_file"])
    seen = {}

    async def fake_run(client, goal, tools, dispatch, instructions=""):
        seen["tools"] = [d.name for t in tools for d in t.function_declarations]
        seen["instructions"] = instructions
        seen["refused"] = await dispatch("write_file", {})
        return "ok"

    monkeypatch.setattr(missions_mod.worker, "run_mission", fake_run)
    decls = [types.FunctionDeclaration(name=n) for n in ["read_file", "write_file"]]

    async def tool_dispatch(name, args):
        return {"result": name}

    async def main():
        inbox = asyncio.Queue()
        m = Missions(None, decls, tool_dispatch, tool_dispatch, inbox, get_agent=r.get_agent)
        assert m.start("lis", agent="lecteur") == "mission m1 démarrée avec l'agent lecteur"
        await asyncio.wait_for(inbox.get(), 1)
        assert "KeyError" in (await m.dispatch("delegate_mission", {"goal": "x", "agent": "absent"}))["error"]

    asyncio.run(main())
    assert seen == {"tools": ["read_file"], "instructions": "Tu lis des fichiers.",
                    "refused": {"error": "outil write_file non autorisé pour cet agent"}}
