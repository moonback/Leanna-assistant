"""Leanna — assistante vocale. Usage : uv run python main.py   (Ctrl+C pour quitter)

Env : GEMINI_API_KEY, GEMINI_LIVE_MODEL, GEMINI_WORKER_MODEL,
      HALF_DUPLEX=1 sans casque (coupe le micro pendant que Leanna parle),
      LEANNA_ALLOW_PYTHON=1 pour autoriser l'exécution de code Python et la création d'outils
      (pas un bac à sable, voir tools/builtin.py).
"""
import asyncio
import os
import sys

from google import genai
from google.genai import types

import memory
from agents.missions import Missions
from registry.registry import Registry
from tools import builtin
from voice import live_session
from voice.audio import AudioIO

MODEL = os.environ.get("GEMINI_LIVE_MODEL") or "gemini-3.1-flash-live-preview"

SYSTEM = (
    "Tu es Leanna, une assistante vocale. Réponds en français, brièvement. "
    "Tu disposes d'outils (fichiers de l'espace de travail, mémoire, recherche web) : utilise-les quand ils aident, "
    "et mémorise les faits durables que l'utilisateur te confie. Pour toute tâche longue ou en plusieurs étapes, "
    "utilise delegate_mission, dis à l'utilisateur que tu t'en occupes et continue la conversation. "
    "Quand une notification système de mission arrive, résume-la à l'utilisateur. "
    "Tu peux faire évoluer tes capacités : faire fabriquer un outil par une mission (create_tool), définir des "
    "agents spécialisés (create_agent), et utiliser les outils créés via call_tool. Un nouvel outil exige que "
    "l'utilisateur dise oui à voix haute : décris-le-lui, demande-lui, puis appelle approve_tool."
)

WORKER_CALL_TIMEOUT_MS = 60_000


def startup_context(registry: Registry) -> str:
    """Ce que Leanna doit savoir en démarrant : faits mémorisés, dernières missions, outils et agents créés."""
    sections = [
        ("Ce que tu sais de l'utilisateur", "\n".join(f"- {f}" for f in memory.recall(limit=30))),
        ("Dernières missions", "\n".join(f"- m{m['num']} ({m['status']}) : {m['goal']}"
                                         for m in memory.load_missions(limit=5))),
        ("Outils que tu as créés", registry.list_tools()),
        ("Agents que tu as créés", registry.list_agents()),
    ]
    return "".join(f"\n\n{title} :\n{body}" for title, body in sections if body and not body.startswith("aucun"))


async def main() -> None:
    live_client = genai.Client(http_options={"api_version": "v1alpha"})  # Live indisponible en v1beta avec cette clé
    inbox: asyncio.Queue[str] = asyncio.Queue()
    registry = Registry(reserved=set(builtin.TOOLS), heard_since=live_session.heard_since)
    allow_code = builtin.ALLOW_PYTHON  # créer un outil exécute son code : même autorisation que run_python
    # shortcut: les agents n'ont pas la recherche web, faute d'avoir pu vérifier outils + Google Search
    # ensemble sur gemini-3.8-flash (quota) ; l'ajouter dès que scripts/probe_tools.py passe
    worker_decls = builtin.declarations() + registry.declarations(live=False, allow_code=allow_code)
    # sans délai max, un appel qui ne revient jamais bloque la mission indéfiniment
    worker_client = genai.Client(http_options=types.HttpOptions(timeout=WORKER_CALL_TIMEOUT_MS))
    missions = Missions(
        worker_client, worker_decls,
        worker_dispatch=registry.dispatcher(builtin.dispatch, live=False, allow_code=allow_code),
        fallback_dispatch=registry.dispatcher(builtin.dispatch, live=True, allow_code=allow_code),
        inbox=inbox, get_agent=registry.get_agent,
    )
    live_decls = builtin.declarations() + registry.declarations(live=True, allow_code=allow_code) + missions.declarations()
    config = types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        system_instruction=SYSTEM + startup_context(registry),
        tools=[types.Tool(function_declarations=live_decls), types.Tool(google_search=types.GoogleSearch())],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        # sans compression, la session Live s'arrête quand la fenêtre de contexte est pleine
        context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
    )
    with AudioIO(asyncio.get_running_loop(), half_duplex=os.environ.get("HALF_DUPLEX") == "1") as audio:
        await live_session.run(live_client, MODEL, config, audio, missions.dispatch, inbox)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nAu revoir.")
    except live_session.QuotaExceeded:
        sys.exit("Quota Gemini Live épuisé pour cette clé. Réessayez plus tard, ou vérifiez votre offre sur "
                 "https://aistudio.google.com (onglet facturation / limites).")
