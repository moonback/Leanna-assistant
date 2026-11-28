"""Agent de travail : mène une mission en autonomie (planifier → agir → vérifier) avec un modèle texte."""
import asyncio
import os

from google.genai import errors, types

WORKER_MODEL = os.environ.get("GEMINI_WORKER_MODEL") or "gemini-3.8-flash"
MAX_STEPS = 15
MAX_TOKENS = 200_000  # garde-fou de coût par mission
RETRY_DELAYS = (2, 4, 8)  # secondes

SYSTEM = (
    "Tu es un agent de travail autonome au service de Leanna, une assistante vocale. On te confie une mission. "
    "Fais un court plan, exécute-le avec tes outils, vérifie le résultat, puis termine par un compte rendu "
    "en français de 2 à 4 phrases, fait pour être lu à voix haute. N'invente jamais un résultat non obtenu."
)


async def _generate(client, model, contents, config, delays=RETRY_DELAYS):
    """Appel au modèle, réessayé sur les erreurs passagères (503 surcharge, 429 débit)."""
    for delay in (*delays, None):
        try:
            return await client.aio.models.generate_content(model=model, contents=contents, config=config)
        except errors.APIError as e:
            if delay is None or not (e.code == 429 or (e.code or 0) >= 500):
                raise
            print(f"  [agent] erreur {e.code}, nouvel essai dans {delay} s")
            await asyncio.sleep(delay)


async def run_mission(client, goal: str, tools: list[types.Tool], dispatch, instructions: str = "",
                      model: str = WORKER_MODEL, max_steps: int = MAX_STEPS, max_tokens: int = MAX_TOKENS) -> str:
    """Boucle modèle ↔ outils jusqu'à une réponse sans appel d'outil, ou jusqu'à épuisement du budget.

    instructions : consignes propres à l'agent choisi, ajoutées aux consignes générales.
    """
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM + (f"\n\nTon rôle :\n{instructions}" if instructions else ""),
        tools=tools,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    contents = [types.Content(role="user", parts=[types.Part(text=goal)])]
    used = 0
    for step in range(1, max_steps + 1):
        r = await _generate(client, model, contents, config)
        used += (r.usage_metadata.total_token_count or 0) if r.usage_metadata else 0
        if not r.function_calls:
            return r.text or "Mission terminée, sans compte rendu."
        if used > max_tokens:
            return f"Mission arrêtée : budget de {max_tokens} tokens dépassé."
        print(f"  [agent] étape {step} : {', '.join(fc.name for fc in r.function_calls)}")
        contents.append(r.candidates[0].content)  # garde les signatures de pensée exigées par Gemini 3
        parts = [
            types.Part(function_response=types.FunctionResponse(
                id=fc.id, name=fc.name, response=await dispatch(fc.name, fc.args or {})))
            for fc in r.function_calls
        ]
        contents.append(types.Content(role="user", parts=parts))
    return f"Mission arrêtée : {max_steps} étapes atteintes sans conclusion."
