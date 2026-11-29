import numpy as np

from voice.audio import Player, VoiceActivityGate


def pcm(value: int, samples: int = 512) -> bytes:
    return np.full(samples, value, dtype=np.int16).tobytes()


def test_read_pads_with_silence():
    p = Player()
    p.put(bytes([1, 2]))
    assert p.read(4) == bytes([1, 2, 0, 0])
    assert not p.busy()


def test_read_keeps_remainder():
    p = Player()
    p.put(b"abcdef")
    assert p.read(4) == b"abcd"
    assert p.read(4) == b"ef" + bytes([0, 0])


def test_flush_drops_pending_audio():
    p = Player()
    p.put(b"abcd")
    p.flush()
    assert p.read(2) == bytes([0, 0])


def test_vad_does_not_forward_idle_silence():
    vad = VoiceActivityGate(preroll_chunks=3, trailing_chunks=4)
    for _ in range(20):
        blocks, voice = vad.process(pcm(0))
        assert blocks == []
        assert not voice


def test_vad_keeps_preroll_and_speech():
    vad = VoiceActivityGate(preroll_chunks=3, trailing_chunks=4)
    vad.process(pcm(0))
    vad.process(pcm(0))
    blocks, voice = vad.process(pcm(1200))
    assert voice
    assert len(blocks) == 3
    assert blocks[-1] == pcm(1200)


def test_vad_sends_trailing_silence_once_then_closes_segment():
    vad = VoiceActivityGate(preroll_chunks=2, trailing_chunks=3)
    vad.process(pcm(0))
    vad.process(pcm(1000))
    for _ in range(3):
        blocks, voice = vad.process(pcm(0))
        assert len(blocks) == 1
        assert not voice
    assert not vad.active
    assert vad.process(pcm(0)) == ([], False)


def test_vad_can_detect_a_second_utterance():
    vad = VoiceActivityGate(preroll_chunks=2, trailing_chunks=2)
    vad.process(pcm(1000))
    vad.process(pcm(0))
    vad.process(pcm(0))
    blocks, voice = vad.process(pcm(1100))
    assert voice
    assert blocks[-1] == pcm(1100)
