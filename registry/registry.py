"""Outils et agents fabriqués par Leanna : écrits, testés, approuvés à voix haute, puis réutilisables.

Un outil = data/registry/tools/<nom>.py (fonction run(**args)), <nom>_test.py (asserts), <nom>.json (métadonnées).
Un agent = data/registry/agents/<nom>.json (consignes + outils autorisés).
"""
import json
import os
import re
import time
from pathlib import Path

from google.genai import types

from tools.builtin import MAX_OUTPUT, run_isolated

ROOT = Path(os.environ.get("LEANNA_REGISTRY", "data/registry")).resolve()  # code généré, hors du code du projet
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
APPROVAL_WINDOW = 60  # secondes : le « oui » doit être récent
YES_RE = re.compile(r"\b(oui|ok|okay|d'accord|vas-y|valide|confirme|approuve)\b", re.I)
NO_RE = re.compile(r"\b(non|annule|refuse)\b", re.I)

# exécuté dans un processus séparé : charge l'outil, lit les arguments JSON sur stdin, écrit le résultat JSON
RUNNER = """
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("tool", sys.argv[1])
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
result = mod.run(**json.loads(sys.stdin.read() or "{}"))
print(json.dumps(result, ensure_ascii=False, default=str))
"""

REGISTRY_TOOLS = ("list_tools", "call_tool", "create_tool", "create_agent", "list_agents")


def _str(desc: str) -> dict:
    return {"type": "string", "description": desc}


class Registry:
    def __init__(self, reserved: set[str], heard_since=None, root: Path = ROOT) -> None:
        """reserved : noms déjà pris (outils de base). heard_since(t) -> texte dit par l'utilisateur depuis t."""
        self._reserved = reserved
        self._heard_since = heard_since
        self._tools = root / "tools"
        self._agents = root / "agents"

    # --- outils ---------------------------------------------------------------------------------------------

    def _meta_path(self, name: str) -> Path:
        if not NAME_RE.match(name):
            raise ValueError(f"nom invalide « {name} » : minuscules, chiffres et _ uniquement")
        return self._tools / f"{name}.json"

    def _meta(self, name: str) -> dict:
        path = self._meta_path(name)
        if not path.exists():
            raise KeyError(f"outil inconnu : {name}")
        return json.loads(path.read_text(encoding="utf-8"))

    def _save(self, name: str, meta: dict) -> None:
        self._meta_path(name).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    async def create_tool(self, name: str, description: str, parameters_json: str, code: str, test: str) -> str:
        meta_path = self._meta_path(name)
        if name in self._reserved or name in REGISTRY_TOOLS:
            raise ValueError(f"« {name} » est un outil de base")
        if meta_path.exists() and self._meta(name)["status"] == "approuvé":
            raise ValueError(f"l'outil {name} existe déjà et est approuvé")
        params = json.loads(parameters_json or "{}")  # ex. {"ville": {"type": "string"}}
        if not isinstance(params, dict):
            raise ValueError("parameters_json doit être un objet JSON {nom: schéma}")
        self._tools.mkdir(parents=True, exist_ok=True)
        (self._tools / f"{name}.py").write_text(code, encoding="utf-8")
        (self._tools / f"{name}_test.py").write_text(test, encoding="utf-8")
        # -E -s plutôt que -I : le test doit pouvoir importer l'outil voisin
        code_ret, out = await run_isolated(["-E", "-s", f"{name}_test.py"], self._tools)
        status = "en attente d'approbation" if code_ret == 0 else "rejeté"
        self._save(name, {"description": description, "parameters": params, "status": status,
                          "proposed_at": time.time()})
        if code_ret != 0:
            raise RuntimeError(f"test échoué, outil rejeté :\n{out[-1500:]}")
        return (f"test réussi. L'outil {name} attend l'approbation de l'utilisateur : Leanna doit lui décrire "
                f"l'outil et lui demander de dire oui à voix haute, puis appeler approve_tool.")

    def approve_tool(self, name: str) -> str:
        meta = self._meta(name)
        if meta["status"] != "en attente d'approbation":
            return f"l'outil {name} est {meta['status']}"
        heard = self._heard_since(max(meta["proposed_at"], time.time() - APPROVAL_WINDOW))
        if not YES_RE.search(heard) or NO_RE.search(heard):
            raise PermissionError("l'utilisateur n'a pas dit « oui » à voix haute pour cet outil : demande-lui")
        meta["status"] = "approuvé"
        self._save(name, meta)
        return f"outil {name} approuvé et disponible via call_tool"

    async def call_tool(self, name: str, args_json: str = "{}") -> str:
        if self._meta(name)["status"] != "approuvé":
            raise PermissionError(f"l'outil {name} n'est pas approuvé")
        code_ret, out = await run_isolated(
            ["-I", "-c", RUNNER, str(self._tools / f"{name}.py")], self._tools,
            stdin=(args_json or "{}").encode(),
        )
        if code_ret != 0:
            raise RuntimeError(out[-1500:])
        return out.strip()

    def list_tools(self) -> str:
        metas = sorted(self._tools.glob("*.json")) if self._tools.exists() else []
        lines = []
        for p in metas:
            m = json.loads(p.read_text(encoding="utf-8"))
            lines.append(f"{p.stem} ({m['status']}) : {m['description']} — paramètres {json.dumps(m['parameters'])}")
        return "\n".join(lines) or "aucun outil créé"

    # --- agents ---------------------------------------------------------------------------------------------

    def create_agent(self, name: str, instructions: str, tools: list[str]) -> str:
        if not NAME_RE.match(name):
            raise ValueError(f"nom invalide « {name} »")
        unknown = [t for t in tools if t not in self._reserved and t not in REGISTRY_TOOLS]
        if unknown:
            raise ValueError(f"outils inconnus : {unknown}. Les outils créés passent par call_tool.")
        self._agents.mkdir(parents=True, exist_ok=True)
        (self._agents / f"{name}.json").write_text(
            json.dumps({"instructions": instructions, "tools": tools}, ensure_ascii=False, indent=2), encoding="utf-8")
        return f"agent {name} enregistré"

    def get_agent(self, name: str) -> dict:
        path = self._agents / f"{name}.json"
        if not NAME_RE.match(name) or not path.exists():
            raise KeyError(f"agent inconnu : {name}")
        return json.loads(path.read_text(encoding="utf-8"))

    def list_agents(self) -> str:
        paths = sorted(self._agents.glob("*.json")) if self._agents.exists() else []
        return "\n".join(f"{p.stem} : {json.loads(p.read_text(encoding='utf-8'))['instructions'][:120]}"
                         for p in paths) or "aucun agent créé"

    # --- exposition au modèle -------------------------------------------------------------------------------

    def declarations(self, live: bool, allow_code: bool) -> list[types.FunctionDeclaration]:
        """live=True ajoute approve_tool, réservé à Leanna (jamais aux agents).
        allow_code=False retire create_tool (valider un outil exécute son code)."""
        specs = {
            "list_tools": ("Liste les outils créés (nom, statut, description, paramètres).", {}, []),
            "call_tool": ("Exécute un outil créé et approuvé.",
                          {"name": _str("nom de l'outil"), "args_json": _str('arguments en JSON, ex. {"ville": "Paris"}')},
                          ["name"]),
            "create_agent": (
                "Définit un agent spécialisé réutilisable par delegate_mission.",
                {"name": _str("nom"), "instructions": _str("rôle et consignes de l'agent"),
                 "tools": {"type": "array", "items": {"type": "string"}, "description": "outils autorisés"}},
                ["name", "instructions", "tools"]),
            "list_agents": ("Liste les agents créés.", {}, []),
        }
        if allow_code:
            specs["create_tool"] = (
                "Fabrique un nouvel outil Python réutilisable. code doit définir run(**params) qui renvoie un "
                "résultat JSON-sérialisable. test est un script autonome qui fait `from <name> import run` et "
                "vérifie le comportement par des assert. L'outil n'est utilisable qu'après approbation vocale.",
                {"name": _str("nom en minuscules_avec_tirets_bas"), "description": _str("ce que fait l'outil"),
                 "parameters_json": _str('schéma JSON des paramètres, ex. {"ville": {"type": "string"}}'),
                 "code": _str("code Python complet"), "test": _str("script de test Python")},
                ["name", "description", "parameters_json", "code", "test"])
        if live:
            specs["approve_tool"] = (
                "Approuve un outil en attente, UNIQUEMENT après que l'utilisateur a dit oui à voix haute.",
                {"name": _str("nom de l'outil")}, ["name"])
        return [types.FunctionDeclaration(name=n, description=d,
                                          parameters_json_schema={"type": "object", "properties": p, "required": r})
                for n, (d, p, r) in specs.items()]

    def dispatcher(self, fallback, live: bool, allow_code: bool):
        """Répartiteur : outils du registre, sinon fallback. Mêmes restrictions que declarations()."""
        names = {d.name for d in self.declarations(live, allow_code)}
        handlers = {n: getattr(self, n) for n in names}

        async def dispatch(name: str, args: dict) -> dict:
            if name not in handlers:
                return await fallback(name, args)
            try:
                result = handlers[name](**args)
                if hasattr(result, "__await__"):
                    result = await result
            except Exception as e:
                return {"error": f"{type(e).__name__}: {str(e)[:MAX_OUTPUT]}"}
            return {"result": result[:MAX_OUTPUT]}

        return dispatch
