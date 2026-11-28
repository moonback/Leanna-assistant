"""Tente une connexion Live (réponse audio) sur chaque modèle candidat et rapporte le résultat.

Usage : uv run python scripts/probe_live.py [modele ...]
"""
import asyncio
import sys
import time

from google import genai
from google.genai import types

CANDIDATES = sys.argv[1:] or [
    "gemini-3.8-flash-live",
    "gemini-3.8-flash-live-preview",
    "gemini-3.8-live",
    "gemini-3.8-flash",
    "gemini-3.5-flash-live",
    "gemini-live-2.5-flash-preview",
    "gemini-2.5-flash-native-audio-preview-09-2025",
]

CONFIG = types.LiveConnectConfig(response_modalities=[types.Modality.AUDIO])


async def probe(client: genai.Client, model: str) -> str:
    t0 = time.perf_counter()
    try:
        async with client.aio.live.connect(model=model, config=CONFIG) as session:
            await session.send_realtime_input(text="Dis bonjour en un mot.")
            async for msg in session.receive():
                if msg.data:  # premier fragment audio
                    return f"OK  premier audio en {(time.perf_counter() - t0) * 1000:.0f} ms"
            return "OK  connecté mais aucun audio reçu"
    except Exception as e:  # on veut le message d'erreur brut pour chaque candidat
        return f"ERR {type(e).__name__}: {str(e)[:160]}"


async def main() -> None:
    # les modèles Live ne sont joignables qu'en v1alpha avec cette clé (v1beta/v1 → HTTP 404)
    client = genai.Client(http_options={"api_version": "v1alpha"})
    for model in CANDIDATES:
        try:
            result = await asyncio.wait_for(probe(client, model), timeout=20)
        except asyncio.TimeoutError:
            result = "ERR timeout 20 s"
        print(f"{model:50} {result}")


asyncio.run(main())
