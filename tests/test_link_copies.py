"""The small helper every radio driver carries (link.py: the wait before a link is tried again, a failure in plain words,
a figure within its bounds). Each plugin is installed by itself, so each has its own copy; the copies are one text."""
import glob, os

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COPIES = sorted(glob.glob(os.path.join(HERE, "radio-*", "driver", "rfdrv_*", "link.py")))


def test_every_copy_of_the_helper_is_the_same_text():
    assert len(COPIES) >= 10
    texts = {open(p, encoding="utf-8").read() for p in COPIES}
    assert len(texts) == 1, "link.py differs between plugins: change one, then copy it to the others"


def test_every_driver_that_waits_before_trying_again_uses_the_helper():
    for folder in sorted(glob.glob(os.path.join(HERE, "radio-*", "driver", "rfdrv_*"))):
        for path in glob.glob(os.path.join(folder, "*.py")):
            text = open(path, encoding="utf-8").read()
            if "Trying again in %d s." in text:
                assert "Backoff(" in text and os.path.exists(os.path.join(folder, "link.py")), path


def test_the_wait_grows_only_over_failures_in_a_row_is_capped_and_is_uneven():
    from rfdrv_traffic.link import Backoff
    b = Backoff(2, 60, rand=lambda: 0.0)
    assert [b.next() for _ in range(8)] == [2, 4, 8, 16, 32, 60, 60, 60]          # twice as long each time, a minute at most
    b.good()                                                                       # a link that worked: from the start again
    assert [b.next() for _ in range(2)] == [2, 4]
    for _ in range(5000):                                                          # however long it is away: no overflow, never over the cap
        assert b.next() <= 60
    low = Backoff(2, 60, rand=lambda: 1.0)
    assert [low.next() for _ in range(6)] == [1.5, 3, 6, 12, 24, 45]               # up to a quarter less, never more
    many = {round(Backoff(2, 60).next(), 6) for _ in range(50)}
    assert len(many) > 25 and all(1.5 <= w <= 2 for w in many)                     # uneven: many drivers do not all come back in one instant


def test_figures_out_of_bounds_and_failures_in_plain_words():
    from rfdrv_traffic.link import detail, num, plain
    assert num(5, 0, 10) == 5 and num(-3.5, -10, 10) == -3.5
    for bad in (11, -1, float("nan"), float("inf"), -float("inf"), 1e300, 10 ** 400, True, None, "5", [5], {}):
        assert num(bad, 0, 10) is None, bad
    said = {plain(e) for e in (ConnectionRefusedError(111, "Connection refused"), TimeoutError("timed out"), ConnectionResetError(104, "reset"), OSError(113, "No route to host"),
                               ValueError("bad"), RecursionError("deep"), KeyError("k"), RuntimeError("x" * 500), OSError(5, "Input/output error"))}
    for text in said:                                                              # a short sentence: no error number, no repr, no class name
        assert text.endswith(".") and len(text) < 60 and "Errno" not in text and "Error(" not in text and "[" not in text and "'" not in text, text
    assert len(detail(RuntimeError("x" * 500))) <= 300 and detail(KeyError("k")).startswith("KeyError: ")
