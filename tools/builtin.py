"""Outils de base exposés au modèle Live, et leur répartiteur."""
import asyncio
import inspect
import os
import subprocess
import sys
from pathlib import Path

from google.genai import types

import memory

WORKSPACE = Path(os.environ.get("LEANNA_WORKSPACE", "workspace")).resolve()
MAX_OUTPUT = 4000  # au-delà, la réponse alourdit le contexte Live et la latence
PYTHON_TIMEOUT = 30
ALLOW_PYTHON = os.environ.get("LEANNA_ALLOW_PYTHON") == "1"


def _safe_path(path: str) -> Path:
    p = (WORKSPACE / path).resolve()
    if not p.is_relative_to(WORKSPACE):
        raise PermissionError(f"chemin hors de l'espace de travail : {path}")
    return p


def read_file(path: str) -> str:
    return _safe_path(path).read_text(encoding="utf-8")


def write_file(path: str, content: str) -> str:
    p = _safe_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return f"écrit : {p.relative_to(WORKSPACE)}"


def list_files() -> list[str]:
    WORKSPACE.mkdir(exist_ok=True)
    return [str(p.relative_to(WORKSPACE)) for p in WORKSPACE.rglob("*") if p.is_file()]


async def run_isolated(args: list[str], cwd: Path, stdin: bytes = b"") -> tuple[int, str]:
    """Lance `python <args>` sans l'environnement du parent et avec une durée bornée. Renvoie (code, sortie).

    ATTENTION : pas un bac à sable. Le code peut lire tout le disque ; on retire seulement l'environnement
    (dont GEMINI_API_KEY) et on borne la durée.
    """
    # shortcut: pas d'isolation réelle ; passer à un conteneur (Docker) avant d'exposer Leanna à des contenus non fiables
    cwd.mkdir(parents=True, exist_ok=True)
    env = {"SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}  # minimum pour que Python démarre sous Windows
    proc = await asyncio.create_subprocess_exec(
        sys.executable, *args, cwd=cwd, env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(stdin), PYTHON_TIMEOUT)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)  # tue aussi les enfants
        raise
    return proc.returncode, out.decode(errors="replace")


async def run_python(code: str) -> str:
    code_ret, out = await run_isolated(["-I", "-c", code], WORKSPACE)
    return f"code retour {code_ret}\n{out}"


def _str(desc: str) -> dict:
    return {"type": "string", "description": desc}


# nom → (fonction, description, propriétés des paramètres, paramètres requis)
TOOLS = {
    "read_file": (read_file, "Lit un fichier texte de l'espace de travail.", {"path": _str("chemin relatif")}, ["path"]),
    "write_file": (write_file, "Crée ou remplace un fichier texte dans l'espace de travail.",
                   {"path": _str("chemin relatif"), "content": _str("contenu complet")}, ["path", "content"]),
    "list_files": (list_files, "Liste les fichiers de l'espace de travail.", {}, []),
    "remember": (memory.remember, "Mémorise durablement un fait utile sur l'utilisateur ou ses projets.",
                 {"text": _str("le fait, en une phrase")}, ["text"]),
    "recall": (memory.recall, "Retrouve des faits mémorisés. Requête vide = les plus récents.",
               {"query": _str("mots-clés")}, []),
}
if ALLOW_PYTHON:
    TOOLS["run_python"] = (run_python, "Exécute un script Python dans l'espace de travail et renvoie sa sortie.",
                           {"code": _str("code Python complet")}, ["code"])


def declarations() -> list[types.FunctionDeclaration]:
    return [
        types.FunctionDeclaration(
            name=name, description=desc,
            parameters_json_schema={"type": "object", "properties": props, "required": req},
        )
        for name, (_, desc, props, req) in TOOLS.items()
    ]


async def dispatch(name: str, args: dict) -> dict:
    """Exécute un outil hors de la boucle d'événements. Ne lève jamais : l'erreur est renvoyée au modèle."""
    if name not in TOOLS:
        return {"error": f"outil inconnu : {name}"}
    fn = TOOLS[name][0]
    try:
        result = await fn(**args) if inspect.iscoroutinefunction(fn) else await asyncio.to_thread(fn, **args)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}
    text = result if isinstance(result, str) else repr(result)
    return {"result": text[:MAX_OUTPUT] + (" …[tronqué]" if len(text) > MAX_OUTPUT else "")}
