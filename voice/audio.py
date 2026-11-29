"""Entrée/sortie audio PCM avec VAD local, pré-roll et silence de fin de phrase."""
import asyncio
import threading
import time
from collections import deque

import numpy as np
import sounddevice as sd

IN_RATE, OUT_RATE, CHUNK = 16000, 24000, 512
VOICE_THRESHOLD = 450.0
VAD_CONTINUE_THRESHOLD = 300.0
VAD_PREROLL_CHUNKS = 6
VAD_TRAILING_CHUNKS = 20
MIC_QUEUE_MAX_CHUNKS = 64


class VoiceActivityGate:
    """VAD énergétique adaptatif sans dépendance native supplémentaire."""

    def __init__(
        self,
        start_threshold: float = VOICE_THRESHOLD,
        continue_threshold: float = VAD_CONTINUE_THRESHOLD,
        preroll_chunks: int = VAD_PREROLL_CHUNKS,
        trailing_chunks: int = VAD_TRAILING_CHUNKS,
    ) -> None:
        self.start_threshold = start_threshold
        self.continue_threshold = continue_threshold
        self.preroll = deque(maxlen=preroll_chunks)
        self.trailing = deque()
        self.trailing_chunks = trailing_chunks
        self.noise_rms = 80.0
        self.active = False

    @staticmethod
    def _rms(data: bytes) -> float:
        samples = np.frombuffer(data, dtype=np.int16).astype(np.float32)
        if not samples.size:
            return 0.0
        return float(np.sqrt(np.mean(samples * samples)))

    def reset(self) -> None:
        self.active = False
        self.preroll.clear()
        self.trailing.clear()

    def process(self, data: bytes) -> tuple[list[bytes], bool]:
        """Retourne (blocs à transmettre, ce bloc contient de la voix)."""
        level = self._rms(data)
        if self.active:
            if level >= self.continue_threshold:
                self.trailing.clear()
                return [data], True
            self.trailing.append(data)
            if len(self.trailing) >= self.trailing_chunks:
                self.trailing.clear()
                self.active = False
            # Chaque bloc de silence est envoyé une seule fois.
            return [data], False

        self.noise_rms = 0.98 * self.noise_rms + 0.02 * level
        self.preroll.append(data)
        threshold = max(self.start_threshold, self.noise_rms * 3.0)
        if level >= threshold:
            self.active = True
            result = list(self.preroll)
            self.preroll.clear()
            return result, True
        return [], False


class Player:
    """Tampon de lecture partagé entre la boucle asyncio et le thread audio."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._lock = threading.Lock()

    def put(self, data: bytes) -> None:
        with self._lock:
            self._buf.extend(data)

    def flush(self) -> None:
        with self._lock:
            self._buf.clear()

    def busy(self) -> bool:
        with self._lock:
            return bool(self._buf)

    def read(self, n: int) -> bytes:
        """Renvoie exactement n octets, complétés par du silence."""
        with self._lock:
            out = bytes(self._buf[:n])
            del self._buf[:n]
        return out + bytes(n - len(out))


class AudioIO:
    def __init__(self, loop: asyncio.AbstractEventLoop, half_duplex: bool = False) -> None:
        self.mic: asyncio.Queue[bytes] = asyncio.Queue(maxsize=MIC_QUEUE_MAX_CHUNKS)
        self.player = Player()
        self.last_voice = 0.0
        self.voice_pending = False
        self.vad = VoiceActivityGate()
        self._loop = loop
        self._half_duplex = half_duplex
        self._streams = (
            sd.RawInputStream(samplerate=IN_RATE, channels=1, dtype="int16", blocksize=CHUNK, callback=self._on_mic),
            sd.RawOutputStream(samplerate=OUT_RATE, channels=1, dtype="int16", blocksize=CHUNK, callback=self._on_out),
        )

    def _enqueue_mic(self, data: bytes) -> None:
        """Ajoute un bloc sans laisser la file accumuler plusieurs secondes de retard."""
        if self.mic.full():
            try:
                self.mic.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self.mic.put_nowait(data)
        except asyncio.QueueFull:
            pass

    def _on_mic(self, indata, frames, t, status) -> None:
        data = bytes(indata)
        if self._half_duplex and self.player.busy():
            self.vad.reset()
            return
        blocks, contains_voice = self.vad.process(data)
        if contains_voice:
            self.last_voice = time.perf_counter()
            self.voice_pending = True
        for block in blocks:
            self._loop.call_soon_threadsafe(self._enqueue_mic, block)

    def _on_out(self, outdata, frames, t, status) -> None:
        outdata[:] = self.player.read(len(outdata))

    def __enter__(self) -> "AudioIO":
        for stream in self._streams:
            stream.start()
        return self

    def __exit__(self, *exc) -> None:
        for stream in self._streams:
            stream.close()
