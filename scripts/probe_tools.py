"""Vérifie en direct que le modèle Live accepte outils + Google Search ensemble. Usage : uv run python scripts/probe_tools.py"""
import asyncio, sys
from google import genai
from google.genai import types
sys.stdout.reconfigure(encoding="utf-8")

decl = types.FunctionDeclaration(
    name="write_file", description="Écrit un fichier texte dans l'espace de travail.",
    parameters_json_schema={"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]},
)
cfg = types.LiveConnectConfig(
    response_modalities=[types.Modality.AUDIO],
    tools=[types.Tool(function_declarations=[decl]), types.Tool(google_search=types.GoogleSearch())],
    output_audio_transcription=types.AudioTranscriptionConfig(),
)

async def turn(s, prompt):
    print(">>", prompt)
    await s.send_realtime_input(text=prompt)
    audio = 0
    for _ in range(3):
        async for m in s.receive():
            if m.data: audio += len(m.data)
            if m.tool_call:
                for fc in m.tool_call.function_calls:
                    print("TOOL_CALL", fc.name, fc.args)
                    await s.send_tool_response(function_responses=[types.FunctionResponse(id=fc.id, name=fc.name, response={"result": "ok"})])
            sc = m.server_content
            if sc and sc.output_transcription and sc.output_transcription.text: print("  txt:", sc.output_transcription.text)
            if sc and sc.grounding_metadata: print("  GROUNDING", (sc.grounding_metadata.web_search_queries or []))
        if audio: break
    print("  audio bytes:", audio)

async def main():
    c = genai.Client(http_options={"api_version": "v1alpha"})
    async with c.aio.live.connect(model="gemini-3.1-flash-live-preview", config=cfg) as s:
        await turn(s, "Écris bonjour dans le fichier test.txt.")
        await turn(s, "Cherche sur le web la météo à Paris aujourd'hui, en une phrase.")

asyncio.run(asyncio.wait_for(main(), 60))
