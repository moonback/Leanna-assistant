"""Session Gemini Live : streaming bidirectionnel, reprise et erreurs de quota explicites."""
import asyncio
import re
import time
from dataclasses import dataclass

from google.genai import errors, types
from websockets.exceptions import ConnectionClosed

from voice.audio import IN_RATE

MAX_RETRIES = 5
IDLE_SECONDS = 1.5
MAX_BACKOFF_SECONDS = 30.0

HEARD: list[tuple[float, str]] = []


def heard_since(t: float) -> str:
    """Ce que l'utilisateur a dit à voix haute depuis l'instant t."""
    return " ".join(text for ts, text in HEARD if ts >= t)


class QuotaExceeded(Exception):
    """Quota Gemini Live réellement épuisé (et non simple limite de débit)."""


@dataclass
class _State:
    handle: str | None = None
    failures: int = 0


def _error_status(error: Exception) -> int | None:
    """Récupère le code HTTP des différentes versions du SDK google-genai."""
    for name in ("code", "status_code", "status"):
        value = getattr(error, name, None)
        try:
            if value is not None:
                return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _error_text(error: Exception) -> str:
    parts = [str(error)]
    for name in ("message", "details"):
        value = getattr(error, name, None)
        if value:
            parts.append(str(value))
    return " ".join(parts).lower()


def _is_temporary_rate_limit(error: Exception) -> bool:
    text = _error_text(error)
    return any(marker in text for marker in (
        "per minute", "per second", "rate limit", "requests/min",
        "tokens/min", "retry in", "retry_delay", "retry-after",
    ))


def _is_hard_quota_exhaustion(error: Exception) -> bool:
    """Ne pas confondre un 429 temporaire avec une enveloppe de quota épuisée."""
    text = _error_text(error)
    if _is_temporary_rate_limit(error):
        return False
    return any(marker in text for marker in (
        "exceeded your current quota",
        "daily quota",
        "quota for the day",
        "billing account",
        "billing is disabled",
        "limit: 0",
        "free_tier",
        "free tier quota",
    ))


def _retry_delay(error: Exception, attempt: int) -> float:
    """Respecte un délai Retry-After/Retry in Xs quand il est présent."""
    text = _error_text(error)
    match = re.search(r"retry\s+in\s+([0-9]+(?:\.[0-9]+)?)\s*s", text)
    if match:
        return min(float(match.group(1)), MAX_BACKOFF_SECONDS)
    retry_after = getattr(error, "retry_after", None)
    try:
        if retry_after is not None:
            return min(max(float(retry_after), 0.5), MAX_BACKOFF_SECONDS)
    except (TypeError, ValueError):
        pass
    return min(2.0 ** max(attempt - 1, 0), MAX_BACKOFF_SECONDS)


async def run(client, model: str, config: types.LiveConnectConfig, audio, dispatch, inbox: asyncio.Queue) -> None:
    """Converse indéfiniment ; reprend la session ou retente les erreurs temporaires."""
    state = _State()
    while True:
        config.session_resumption = types.SessionResumptionConfig(handle=state.handle)
        try:
            async with client.aio.live.connect(model=model, config=config) as session:
                print(f"Connecté à {model}" + (" (reprise de session)" if state.handle else "") + ". Parlez !")
                await _converse(session, audio, state, dispatch, inbox)
        except (ConnectionClosed, errors.APIError, OSError) as exc:
            status = _error_status(exc)
            if _is_hard_quota_exhaustion(exc):
                raise QuotaExceeded(str(exc)) from exc

            state.failures += 1
            if state.failures > MAX_RETRIES:
                raise
            if state.failures >= 2:
                state.handle = None

            delay = _retry_delay(exc, state.failures) if status == 429 else min(0.5 * state.failures, 5.0)
            kind = "limite temporaire (429)" if status == 429 else "connexion/API"
            print(
                f"  [{kind} : {type(exc).__name__}: {str(exc)[:180]} "
                f"— nouvelle tentative dans {delay:.1f} s "
                f"({state.failures}/{MAX_RETRIES})]"
            )
            await asyncio.sleep(delay)


async def _converse(session, audio, state: _State, dispatch, inbox: asyncio.Queue) -> None:
    """Pompe l'audio dans les deux sens et traite les outils sans bloquer la réception."""
    tool_tasks: dict[str, asyncio.Task] = {}

    async def send() -> None:
        while True:
            data = await audio.mic.get()
            await session.send_realtime_input(
                audio=types.Blob(data=data, mime_type=f"audio/pcm;rate={IN_RATE}")
            )

    async def call_tool(fc: types.FunctionCall) -> None:
        print(f"  [outil {fc.name} {fc.args or {}}]")
        response = await dispatch(fc.name, fc.args or {})
        await session.send_tool_response(
            function_responses=[types.FunctionResponse(id=fc.id, name=fc.name, response=response)]
        )

    async def announce() -> None:
        while True:
            message = await inbox.get()
            try:
                while audio.player.busy() or time.perf_counter() - audio.last_voice < IDLE_SECONDS:
                    await asyncio.sleep(0.2)
                await session.send_realtime_input(text=message)
            except asyncio.CancelledError:
                inbox.put_nowait(message)
                raise
            except Exception:
                inbox.put_nowait(message)
                raise

    sender = asyncio.create_task(send())
    announcer = asyncio.create_task(announce())
    try:
        while True:
            got_any = False
            async for msg in session.receive():
                got_any = True
                state.failures = 0
                if msg.tool_call:
                    for fc in msg.tool_call.function_calls or []:
                        task = tool_tasks[fc.id] = asyncio.create_task(call_tool(fc))
                        task.add_done_callback(lambda _, call_id=fc.id: tool_tasks.pop(call_id, None))
                if msg.tool_call_cancellation:
                    for call_id in msg.tool_call_cancellation.ids or []:
                        if call_id in tool_tasks:
                            tool_tasks[call_id].cancel()
                if _handle_message(msg, audio, state):
                    return
            if not got_any:
                raise ConnectionError("flux Live fermé par le serveur")
    finally:
        sender.cancel()
        announcer.cancel()
        pending_tools = list(tool_tasks.values())
        for task in pending_tools:
            task.cancel()
        await asyncio.gather(sender, announcer, *pending_tools, return_exceptions=True)


def _handle_message(msg: types.LiveServerMessage, audio, state: _State) -> bool:
    """Traite un message serveur. Renvoie True s'il faut se reconnecter."""
    upd = msg.session_resumption_update
    if upd and upd.resumable and upd.new_handle:
        state.handle = upd.new_handle
    if msg.go_away:
        print(f"  [le serveur ferme bientôt la session ({msg.go_away.time_left}) — reprise]")
        return True
    if msg.data:
        if audio.voice_pending:
            print(f"  [latence ≈ {(time.perf_counter() - audio.last_voice) * 1000:.0f} ms]")
            audio.voice_pending = False
        audio.player.put(msg.data)
    sc = msg.server_content
    if sc:
        if sc.interrupted:
            audio.player.flush()
            print("  [interrompue]")
        if sc.input_transcription and sc.input_transcription.text:
            print("Vous   :", sc.input_transcription.text)
            HEARD.append((time.time(), sc.input_transcription.text))
            del HEARD[:-200]
        if sc.output_transcription and sc.output_transcription.text:
            print("Leanna :", sc.output_transcription.text)
    return False
