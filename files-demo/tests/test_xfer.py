"""The transfer engine, between two simulated radios: an air that loses frames, a receiver that asks again, a sender held back and continued."""
import os, random
import pytest

from conftest import plugin_module

X = plugin_module("files-demo", "xfer")


def air(sender, receiver, lose=lambda n, f: False, src="!aa"):
    """Run a transfer over a simulated air: every frame the sender gives goes to the receiver unless `lose` drops it; the receiver's answer comes back the same way.
    Returns (the file or None, frames sent, answers)."""
    n, got, answers = 0, None, []
    for _ in range(5000):
        step = sender.next()
        if step is None:
            break
        what, fr, idx = step
        n += 1
        sender.sent(what, idx)
        if lose(n, fr):
            continue
        reply, done = receiver.heard(src, fr)
        got = got or done
        if reply is not None and not lose(-n, reply):
            answers.append(sender.heard(reply))
    return got, n, answers


def test_a_file_crosses_whole_and_is_checked():
    data = os.urandom(1000)
    s, r = X.Sender(7, "map.bin", data, piece=120), X.Receiver()
    got, n, answers = air(s, r)
    assert got["data"] == data and got["name"] == "map.bin" and got["size"] == 1000 and got["from"] == "!aa"
    assert n == 1 + s.n + 1 and answers == ["done"] and s.done and not r.open


def test_lost_pieces_are_asked_for_again_and_only_those_are_sent():
    data = os.urandom(2000)
    s, r = X.Sender(9, "a.txt", data, piece=100), X.Receiver()
    dropped = set()

    def lose(n, fr):
        k = X.read(fr)
        if n > 0 and k and k[0] == b"C" and k[2][:2] in (b"\x00\x03", b"\x00\x07") and k[2][:2] not in dropped:
            dropped.add(k[2][:2])                    # the first copy of pieces 3 and 7 is lost
            return True
        return False
    got, n, answers = air(s, r, lose)
    assert got["data"] == data and answers == ["again", "done"]
    assert n == 1 + s.n + 1 + 2 + 1                  # offer, every piece, end, the two missing ones, end again


def test_a_sender_that_is_held_back_goes_on_from_where_it_stopped():
    data = os.urandom(600)
    s, r = X.Sender(3, "b", data, piece=100), X.Receiver()
    sent = 0
    while sent < 4:                                  # a rate limit stops it after four frames
        what, fr, idx = s.next()
        s.sent(what, idx)
        r.heard("!aa", fr)
        sent += 1
    assert s.offered and s.left == 3
    got, n, _ = air(s, r)
    assert got["data"] == data and n == 3 + 1        # the three pieces left, then the end; nothing is sent twice


def test_a_receiver_ignores_what_it_must_not_keep():
    r = X.Receiver(max_file=500)
    assert r.heard("!a", b"hello") == (None, None)                                      # not our frame
    big = X.Sender(1, "big", os.urandom(501)).offer()
    r.heard("!a", big)
    assert not r.open                                                                   # more than max_file: not followed
    assert r.heard("!a", X.frame(b"C", 2, b"\x00\x00xx")) == (None, None)               # a piece of an offer it never heard
    for i in range(6):
        r.heard("!a", X.Sender(10 + i, "f", b"x" * 20).offer())
    assert len(r.open) == X.PARTS                                                       # the oldest are dropped


def test_a_damaged_file_is_never_delivered():
    data = os.urandom(300)
    s, r = X.Sender(5, "c", data, piece=100), X.Receiver()
    got = None
    while (step := s.next()):
        what, fr, idx = step
        s.sent(what, idx)
        if what == "piece" and idx == 1:
            fr = fr[:-1] + bytes([fr[-1] ^ 1])                                           # one bit wrong
        reply, done = r.heard("!aa", fr)
        got = got or done
    assert got is None and not r.open


def test_the_sender_gives_up_after_too_many_rounds():
    s = X.Sender(4, "d", b"x" * 1000, piece=100)
    out = [s.heard(X.frame(b"N", 4, b"\x00\x01")) for _ in range(X.ROUNDS + 1)]
    assert out[:-1] == ["again"] * X.ROUNDS and out[-1] == "gave up"
    assert s.heard(X.frame(b"N", 99, b"\x00\x01")) is None                              # another transfer's answer


# ---- the review: what a stranger's frames can make it do is bounded

def test_ids_are_random_and_four_bytes():
    ids = {X.new_id() for _ in range(200)}
    assert len(ids) == 200 and max(ids) > 0xFFFF and all(0 <= i < 2 ** 32 for i in ids)       # not a counter from the clock
    assert X.read(X.frame(b"A", 0xDEADBEEF))[1] == 0xDEADBEEF


def test_need_frames_cannot_make_the_whole_file_go_out_again_and_again():
    s = X.Sender(5, "big", b"x" * 12000, piece=120)               # 100 pieces
    every = b"".join(i.to_bytes(2, "big") for i in range(50))
    got = [s.heard(X.frame(b"N", 5, every)) for _ in range(4)]
    assert got[:2] == ["again", "again"] and got[2] == "gave up"    # 50 + 50 = the file once more, and no more
    assert s.resent == 100


def test_a_receiver_answers_one_source_a_few_times_an_hour_and_all_sources_a_bounded_number():
    t = [0.0]
    r = X.Receiver(clock=lambda: t[0])
    offer = X.Sender(1, "a", b"x" * 500, piece=100).offer()
    r.heard("!a", offer)
    end = X.frame(b"E", 1)
    replies = [r.heard("!a", end)[0] for _ in range(X.REPLIES_PER_SOURCE + 5)]
    assert sum(x is not None for x in replies) == X.REPLIES_PER_SOURCE
    t[0] += 3601
    assert r.heard("!a", end)[0] is not None                         # the hour passes
    for k in range(200):
        r.heard("!s%d" % k, X.Sender(k, "a", b"x" * 500, piece=100).offer())
    n = sum(r.heard("!s%d" % k, X.frame(b"E", k))[0] is not None for k in range(200))
    assert n <= X.REPLIES_MOST
