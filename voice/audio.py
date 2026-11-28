"""Entrée micro et sortie haut-parleur en PCM 16 bits mono, avec vidage instantané (interruption)."""
import asyncio
import threading
import time

import numpy as np
import sounddevice as sd

IN_RATE, OUT_RATE, CHUNK = 16000, 24000, 512  # 512 échantillons = 32 ms
VOICE_THRESHOLD = 500  # shortcut: seuil d'énergie fixe, à calibrer par micro si la latence affichée est absurde


class Player:
    """Tampon de lecture partagé entre la boucle asyncio (écriture) et le thread audio (lecture)."""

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
        return bool(self._buf)

    def read(self, n: int) -> bytes:
        """Renvoie exactement n octets, complétés par du silence."""
        with self._lock:
            out = bytes(self._buf[:n])
            del self._buf[:n]
        return out + b"\x00" * (n - len(out))


class AudioIO:
    def __init__(self, loop: asyncio.AbstractEventLoop, half_duplex: bool = False) -> None:
        self.mic: asyncio.Queue[bytes] = asyncio.Queue()
        self.player = Player()
        self.last_voice = 0.0  # instant du dernier bloc micro contenant de la voix
        self.voice_pending = False  # vrai tant que la réponse à cette voix n'a pas commencé
        self._loop = loop
        self._half_duplex = half_duplex
        self._streams = (
            sd.RawInputStream(samplerate=IN_RATE, channels=1, dtype="int16", blocksize=CHUNK, callback=self._on_mic),
            sd.RawOutputStream(samplerate=OUT_RATE, channels=1, dtype="int16", callback=self._on_out),
        )

    def _on_mic(self, indata, frames, t, status) -> None:
        data = bytes(indata)
        if self._half_duplex and self.player.busy():
            data = bytes(len(data))  # anti-écho sans casque : on envoie du silence pendant que Leanna parle
        elif np.abs(np.frombuffer(data, np.int16)).mean() > VOICE_THRESHOLD:
            self.last_voice, self.voice_pending = time.perf_counter(), True
        self._loop.call_soon_threadsafe(self.mic.put_nowait, data)

    def _on_out(self, outdata, frames, t, status) -> None:
        outdata[:] = self.player.read(len(outdata))

    def __enter__(self) -> "AudioIO":
        for s in self._streams:
            s.start()
        return self

    def __exit__(self, *exc) -> None:
        for s in self._streams:
            s.close()
