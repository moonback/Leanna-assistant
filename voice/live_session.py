"""Session Gemini Live : micro → modèle → haut-parleur, avec reprise transparente (GoAway ou coupure réseau)."""
import asyncio
import time
from dataclasses import dataclass

from google.genai import errors, types
from websockets.exceptions import ConnectionClosed

from voice.audio import IN_RATE

MAX_RETRIES = 5
IDLE_SECONDS = 1.5  # silence requis (des deux côtés) avant d'annoncer un résultat de mission


HEARD: list[tuple[float, str]] = []  # (instant, fragment transcrit de ce que l'utilisateur a dit)


def heard_since(t: float) -> str:
    """Ce que l'utilisateur a dit à voix haute depuis l'instant t (sert à vérifier une approbation)."""
    return " ".join(text for ts, text in HEARD if ts >= t)


class QuotaExceeded(Exception):
    """Quota Gemini Live épuisé pour cette clé."""


@dataclass
class _State:
    handle: str | None = None  # jeton de reprise fourni par le serveur
    failures: int = 0


async def run(client, model: str, config: types.LiveConnectConfig, audio, dispatch, inbox: asyncio.Queue) -> None:
    """Converse indéfiniment ; se reconnecte en reprenant le contexte. Lève après MAX_RETRIES échecs d'affilée.

    dispatch(name, args) -> dict exécute un appel d'outil du modèle.
    inbox : textes (comptes rendus de missions) à faire annoncer par le modèle dès que la conversation est calme.
    """
    state = _State()
    while True:
        config.session_resumption = types.SessionResumptionConfig(handle=state.handle)
        try:
            async with client.aio.live.connect(model=model, config=config) as session:
                print(f"Connecté à {model}" + (" (reprise de session)" if state.handle else "") + ". Parlez !")
                await _converse(session, audio, state, dispatch, inbox)
        except (ConnectionClosed, errors.APIError, OSError) as e:
            if "quota" in str(e).lower():
                raise QuotaExceeded() from e  # réessayer ne sert à rien avant la remise à zéro du quota
            state.failures += 1
            if state.failures > MAX_RETRIES:
                raise
            if state.failures >= 2:
                state.handle = None  # le jeton est peut-être périmé : on repart d'une session neuve
            print(f"  [connexion perdue ({type(e).__name__}: {str(e)[:150]}) — tentative {state.failures}/{MAX_RETRIES}]")
            await asyncio.sleep(0.5 * state.failures)


async def _converse(session, audio, state: _State, dispatch, inbox: asyncio.Queue) -> None:
    """Pompe audio dans les deux sens. Rend la main sur GoAway (le serveur va fermer : on se reconnecte)."""
    tool_tasks: dict[str, asyncio.Task] = {}  # appels d'outils en cours, par id

    async def send() -> None:
        while True:
            data = await audio.mic.get()
            await session.send_realtime_input(audio=types.Blob(data=data, mime_type=f"audio/pcm;rate={IN_RATE}"))

    async def call_tool(fc: types.FunctionCall) -> None:
        print(f"  [outil {fc.name} {fc.args or {}}]")
        response = await dispatch(fc.name, fc.args or {})
        await session.send_tool_response(
            function_responses=[types.FunctionResponse(id=fc.id, name=fc.name, response=response)]
        )

    async def announce() -> None:
        while True:
            text = await inbox.get()
            try:
                while audio.player.busy() or time.perf_counter() - audio.last_voice < IDLE_SECONDS:
                    await asyncio.sleep(0.2)
                await session.send_realtime_input(text=text)
            except BaseException:
                inbox.put_nowait(text)  # session coupée avant l'annonce : on la fera dans la suivante
                raise

    sender = asyncio.create_task(send())
    announcer = asyncio.create_task(announce())
    try:
        while True:  # receive() s'arrête à chaque fin de tour
            got_any = False
            async for msg in session.receive():
                got_any = True
                state.failures = 0
                if msg.tool_call:  # hors de la boucle de réception : un outil lent ne coupe pas le son
                    for fc in msg.tool_call.function_calls or []:
                        task = tool_tasks[fc.id] = asyncio.create_task(call_tool(fc))
                        task.add_done_callback(lambda _, i=fc.id: tool_tasks.pop(i, None))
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
        # shortcut: un outil en cours pendant une reconnexion est perdu et Leanna peut attendre sa réponse en silence ;
        # renvoyer la réponse dans la session reprise si ça arrive en pratique
        for task in list(tool_tasks.values()):
            task.cancel()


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
