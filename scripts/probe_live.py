
"""Teste la génération audio Gemini Live."""
import asyncio
import sys
import time

from google import genai
from google.genai import types

CONFIG = types.LiveConnectConfig(
    response_modalities=[types.Modality.AUDIO]
)


async def probe(client, model):
    start = time.perf_counter()

    try:
        async with client.aio.live.connect(
            model=model,
            config=CONFIG,
        ) as session:

            await session.send_client_content(
                turns={
                    "parts": [
                        {"text": "Dis bonjour en un mot."}
                    ]
                }
            )

            async for msg in session.receive():
                if msg.data:
                    elapsed = (time.perf_counter() - start) * 1000
                    return f"OK premier audio en {elapsed:.0f} ms"

                if msg.server_content:
                    content = msg.server_content
                    if content.model_turn:
                        for part in content.model_turn.parts or []:
                            if part.text:
                                print("TEXTE :", part.text)

            return "Connecté, mais aucun audio reçu"

    except Exception as exc:
        return f"ERR {type(exc).__name__}: {exc}"


async def main():
    model = sys.argv[1] if len(sys.argv) > 1 else (
        "gemini-2.5-flash-native-audio-preview-12-2025"
    )

    client = genai.Client(
        http_options={"api_version": "v1alpha"}
    )

    try:
        result = await asyncio.wait_for(
            probe(client, model),
            timeout=30,
        )
        print(f"\n{model}: {result}")
    finally:
        await client.aio.aclose()


if __name__ == "__main__":
    asyncio.run(main())
