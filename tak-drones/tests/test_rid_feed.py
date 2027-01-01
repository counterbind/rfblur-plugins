"""The Remote ID receiver feed's program (workers/rid.py): JSON reports in over a stream, each report out to the plugin.
Tested on its own (a socketpair stands in for the receiver's stream, a fake host for the plugin). The plugin's ingest
of the reports themselves is covered by test_tak_drones.py."""
import json, os, socket, sys, threading

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from workers import rid                                                               # noqa: E402


class FakeHost:
    def __init__(self):
        self.said = []

    def say(self, msg):
        self.said.append(msg)


def drive(chunks):
    a, b = socket.socketpair()
    host = FakeHost()
    t = threading.Thread(target=rid.run, args=(b, host))
    t.start()
    for c in chunks:
        a.sendall(c if isinstance(c, bytes) else c.encode())
    a.close()
    t.join(5)
    assert not t.is_alive()
    return host.said


R1 = {"source": "AA:BB", "id": "OPERATOR-1", "lat": 44.1, "lon": -73.2, "alt": 120.0}
R2 = {"source": "CC:DD", "raw": "0d0102"}


def test_one_report_a_line_is_forwarded():
    said = drive([json.dumps(R1) + "\n"])
    assert said == [R1]


def test_a_line_split_across_reads_still_arrives_whole():
    line = (json.dumps(R1) + "\n").encode()
    said = drive([line[:10], line[10:]])
    assert said == [R1]


def test_a_batch_and_a_bare_list_are_spread_into_single_reports():
    said = drive([json.dumps({"reports": [R1, R2]}) + "\n", json.dumps([R2, R1]) + "\n"])
    assert said == [R1, R2, R2, R1]


def test_garbage_and_non_objects_are_skipped_and_the_stream_goes_on():
    said = drive(["not json\n", "123\n", json.dumps("a string") + "\n", json.dumps(R1) + "\n"])
    assert said == [R1]


def test_a_list_longer_than_the_cap_is_trimmed():
    said = drive([json.dumps([R1] * 80) + "\n"])
    assert len(said) == rid.MOST_IN_A_LIST
