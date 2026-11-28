"""Missions déléguées par Leanna à des agents de travail en arrière-plan."""
import asyncio

from google.genai import types

import memory
from agents import worker

MAX_RUNNING = 3  # garde-fou de coût : missions simultanées


class Missions:
    def __init__(self, client, worker_decls: list[types.FunctionDeclaration], worker_dispatch,
                 fallback_dispatch, inbox: asyncio.Queue, get_agent=None) -> None:
        """worker_decls / worker_dispatch : outils des agents. fallback_dispatch : autres outils de Leanna.
        inbox reçoit le texte à annoncer quand une mission se termine. get_agent(nom) -> {instructions, tools}."""
        self._client = client
        self._worker_decls = worker_decls
        self._worker_dispatch = worker_dispatch
        self._fallback_dispatch = fallback_dispatch
        self._inbox = inbox
        self._get_agent = get_agent
        memory.interrupt_running_missions()
        past = memory.load_missions()
        self._missions: dict[str, dict] = {
            f"m{p['num']}": {"goal": p["goal"], "agent": p["agent"], "status": p["status"], "result": p["result"]}
            for p in past
        }
        self._next = (past[-1]["num"] + 1) if past else 1

    def start(self, goal: str, agent: str = "") -> str:
        running = sum(m["status"] == "en cours" for m in self._missions.values())
        if running >= MAX_RUNNING:
            raise RuntimeError(f"déjà {running} missions en cours, attends qu'une se termine")
        spec = self._get_agent(agent) if agent else None  # lève si l'agent n'existe pas
        mid = f"m{self._next}"
        self._next += 1
        self._missions[mid] = {"goal": goal, "agent": agent, "status": "en cours", "result": None}
        self._save(mid)
        self._missions[mid]["task"] = asyncio.create_task(self._run(mid, goal, spec))
        return f"mission {mid} démarrée" + (f" avec l'agent {agent}" if agent else "")

    def _save(self, mid: str) -> None:
        # écriture SQLite synchrone : quelques millisecondes, deux fois par mission
        m = self._missions[mid]
        memory.save_mission(int(mid[1:]), m["goal"], m["agent"], m["status"], m["result"])

    def _tools_for(self, spec: dict | None):
        """Outils de l'agent : tous par défaut, sinon seulement ceux qu'il autorise."""
        if not spec:
            return self._worker_decls, self._worker_dispatch
        allowed = set(spec["tools"])

        async def dispatch(name: str, args: dict) -> dict:
            if name not in allowed:
                return {"error": f"outil {name} non autorisé pour cet agent"}
            return await self._worker_dispatch(name, args)

        return [d for d in self._worker_decls if d.name in allowed], dispatch

    async def _run(self, mid: str, goal: str, spec: dict | None) -> None:
        m = self._missions[mid]
        decls, dispatch = self._tools_for(spec)
        try:
            m["result"] = await worker.run_mission(
                self._client, goal, [types.Tool(function_declarations=decls)] if decls else [], dispatch,
                instructions=spec["instructions"] if spec else "",
            )
            m["status"] = "terminée"
        except asyncio.CancelledError:
            # annulée par l'utilisateur, ou coupée par l'arrêt de Leanna
            m["status"] = "annulée" if m.get("cancel_requested") else "interrompue"
            self._save(mid)
            raise
        except Exception as e:  # l'échec d'une mission ne doit pas faire tomber Leanna
            m["result"], m["status"] = f"{type(e).__name__}: {str(e)[:200]}", "échouée"
        self._save(mid)
        self._inbox.put_nowait(
            f"[Notification système, pas un message de l'utilisateur] La mission {mid} « {goal} » est {m['status']}. "
            f"Compte rendu : {m['result']}\nAnnonce-le brièvement à l'utilisateur."
        )

    def status(self) -> str:
        if not self._missions:
            return "aucune mission"
        return "\n".join(f"{mid} ({m['status']}) : {m['goal']}" + (f" → {m['result']}" if m["result"] else "")
                         for mid, m in list(self._missions.items())[-10:])  # les 10 dernières

    def cancel(self, mission_id: str) -> str:
        m = self._missions.get(mission_id)
        if not m:
            raise KeyError(f"mission inconnue : {mission_id}")
        if m["status"] != "en cours":
            return f"mission {mission_id} déjà {m['status']}"
        m["cancel_requested"] = True
        m["task"].cancel()
        return f"mission {mission_id} en cours d'annulation"

    def declarations(self) -> list[types.FunctionDeclaration]:
        return [
            types.FunctionDeclaration(
                name="delegate_mission",
                description="Confie une tâche longue ou en plusieurs étapes à un agent autonome en arrière-plan. "
                            "Réponds tout de suite à l'utilisateur ; le compte rendu arrivera plus tard.",
                parameters_json_schema={"type": "object", "required": ["goal"], "properties": {
                    "goal": {"type": "string", "description": "objectif complet et autonome de la mission"},
                    "agent": {"type": "string", "description": "agent spécialisé à utiliser (voir list_agents), "
                                                               "vide pour l'agent généraliste"}}},
            ),
            types.FunctionDeclaration(name="mission_status", description="État de toutes les missions.",
                                      parameters_json_schema={"type": "object", "properties": {}}),
            types.FunctionDeclaration(
                name="cancel_mission", description="Annule une mission en cours.",
                parameters_json_schema={"type": "object", "required": ["mission_id"], "properties": {
                    "mission_id": {"type": "string", "description": "identifiant, ex. m1"}}},
            ),
        ]

    async def dispatch(self, name: str, args: dict) -> dict:
        """Répartiteur complet pour Leanna : outils de mission, sinon outils de base."""
        handlers = {"delegate_mission": self.start, "mission_status": self.status, "cancel_mission": self.cancel}
        if name not in handlers:
            return await self._fallback_dispatch(name, args)
        try:
            return {"result": handlers[name](**args)}
        except Exception as e:
            return {"error": f"{type(e).__name__}: {e}"}
