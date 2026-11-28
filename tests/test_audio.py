from voice.audio import Player


def test_read_pads_with_silence():
    p = Player()
    p.put(b"\x01\x02")
    assert p.read(4) == b"\x01\x02\x00\x00"
    assert not p.busy()


def test_read_keeps_remainder():
    p = Player()
    p.put(b"abcdef")
    assert p.read(4) == b"abcd"
    assert p.read(4) == b"ef\x00\x00"


def test_flush_drops_pending_audio():
    p = Player()
    p.put(b"abcd")
    p.flush()
    assert p.read(2) == b"\x00\x00"
