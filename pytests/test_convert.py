"""The converter must read the trainer's file as the engine will, and refuse what does not fit."""

import numpy as np
import pytest

from lab.convert import KNOWN, Net, from_fen, scale_like


def trained(width: int, seed: int) -> bytes:
    r = np.random.default_rng(seed)
    shapes = [(90, (8 * 768, width)), (200, width), (127, (8, 2 * width)), (9000, 8)]
    data = b"".join(r.integers(-m, m + 1, s, dtype="<i2").tobytes() for m, s in shapes)
    return data + (b"bullet" * 20)[: -len(data) % 64]


def test_a_network_survives_writing_and_reading():
    net = Net.trained(trained(256, 1), 256)
    net.scale = 333
    again = Net.read(net.write())
    assert (again.areas, again.scale) == (8, 333)
    assert not net.problems()
    for fen in KNOWN.values():
        assert net.score(*from_fen(fen)) == again.score(*from_fen(fen))


def test_colours_and_sides_are_the_same():
    net = Net.trained(trained(256, 2), 256)
    a = net.score(*from_fen("4k3/8/3q4/8/8/2N5/PP6/4K3 w - - 0 1"))
    assert a == net.score(*from_fen("4k3/pp6/2n5/8/8/3Q4/8/4K3 b - - 0 1"))
    assert a == net.score(*from_fen("3k4/8/4q3/8/8/5N2/6PP/3K4 w - - 0 1"))


def test_wrong_width_is_refused():
    with pytest.raises(ValueError, match="do not fit"):
        Net.trained(trained(256, 1), 512)


def test_the_scale_makes_both_equally_large():
    old, new = Net.trained(trained(256, 3), 256), Net.trained(trained(256, 3), 256)
    old.scale, new.scale = 40, 80
    assert abs(scale_like(new, old, list(KNOWN.values())) - 40) <= 1
