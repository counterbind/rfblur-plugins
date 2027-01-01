"""Iridium credits: the plugin declares what a session costs (`costs`, interface 3) and the driver reports each credit as it is used, so rfblur's
cost budget (plugin_host/budgets.py) can count it. The case that matters: a text whose answer was lost in a timeout may in fact have gone out;
sending it again must not use a second credit (nor send it twice). A stand-in modem only: nothing is sent to a real one."""
import json, os, re, sys, time

import pytest

from rfblur.drivers.base import RadioError
from rfblur.plugin_host import manifest as M
import rfdrv_iridium.iridium_driver as I

HERE = os.path.dirname(os.path.abspath(__file__))


class Modem:
    """A satellite modem as the ISU command set describes it: AT+SBDWT puts a text in the out buffer, AT+SBDIX runs a session (a success moves the
    message sequence number MOMSN on), AT+SBDSX says the next MOMSN. `lose_answer`: the next session happens but the modem's answer never comes
    (the 70 s wait ends); `down`: no satellite, the session fails and costs nothing."""

    def __init__(self):
        self.out, self.sent, self.mo, self.next_momsn, self.delivered, self.sessions = b"", [], "", 7, [], 0
        self.lose_answer, self.down, self.waiting = False, False, []
        self.blank_moves = False                          # a mailbox check sends an empty message and moves the counter (the vendor's documents say so; not verified on a real modem)
        self.imei = True

    @property
    def in_waiting(self):
        return len(self.out)

    def write(self, data):
        line = data.decode().strip()
        self.sent.append(line)
        answer = "OK"
        if line.startswith("AT+SBDWT="):
            self.mo = line[9:]
        elif line == "AT+SBDIX":
            self.sessions += 1
            if self.down:
                answer = "+SBDIX: 32, %d, 2, 0, 0, 0\r\nOK" % self.next_momsn
            else:
                used = self.next_momsn
                if self.mo:
                    self.delivered.append(self.mo)
                    self.mo = ""
                    self.next_momsn += 1
                elif self.blank_moves:
                    self.next_momsn += 1
                mt = 1 if self.waiting else 0
                self.now = self.waiting.pop(0) if mt else ""
                answer = "+SBDIX: 0, %d, %d, 3, %d, %d\r\nOK" % (used, mt, len(self.now), len(self.waiting))
            if self.lose_answer:
                self.lose_answer = False
                return                                                                   # it happened, and nothing came back
        elif line == "AT+SBDSX":
            answer = "+SBDSX: 0, %d, 0, 0, 0, %d\r\nOK" % (self.next_momsn, len(self.waiting))
        elif line == "AT+SBDRT":
            answer = "+SBDRT:\r\n%s\r\nOK" % self.now
        elif line == "AT+SBDD0":
            self.mo, answer = "", "0\r\nOK"
        elif line == "AT+CGSN":
            answer = "300234010753370\r\nOK" if self.imei else "ERROR"
        elif line == "AT+CSQ":
            answer = "+CSQ:4\r\nOK"
        self.out += ("\r\n" + answer + "\r\n").encode()

    def read(self, n):
        chunk, self.out = self.out[:n], self.out[n:]
        return chunk

    def close(self):
        pass


@pytest.fixture
def rig(monkeypatch):
    events, port = [], Modem()
    d = I.IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda ev, data=None: events.append((ev, data)), {})
    d.start(port)
    real = d._cmd
    monkeypatch.setattr(d, "_cmd", lambda line, timeout=10: real(line, timeout=min(timeout, 0.3)))      # a silent modem is waited for 0.3 s, not 70
    d.events, d.port_ = events, port
    yield d
    d.stop()


def charges(d):
    """Every credit the driver reported, from the results of sends and from its spend events: [(ref, amount)]."""
    return [(e[1].get("ref"), e[1]["amount"]) for e in d.events if e[0] == "spend"]


def ledger(d, results):
    """What rfblur's budget would hold: one charge for each reference (the same reference twice is one charge), others each their own."""
    seen, total = set(), 0
    for ref, amount in charges(d) + [(c.get("ref"), c["amount"]) for r in results for c in r.get("spent", [])]:
        if ref is not None and ref in seen:
            continue
        seen.add(ref)
        total += amount
    return total


IMEI = "300234010753370"


def test_the_plugin_declares_what_a_session_costs_and_says_it_is_not_verified():
    m = M.load(open(os.path.join(HERE, "..", "rfblur-plugin.json")).read())
    assert m["interface"] == 3 and [c["id"] for c in m["costs"]] == ["credit"]
    c = m["costs"][0]
    assert c["unit"] == "credit" and c["gates"] == ["send", "action:check"] and c["per"] == {"bytes": 50, "option": "credit_bytes"}
    assert c["about"] == ("Texts sent and received use credits of the satellite account (RockBLOCK: one per 50 bytes); whether an empty mailbox check "
                          "costs depends on the service. This count may differ from the bill.")
    assert "not verified on a real modem" in m["about"]
    hint = next(x["hint"] for x in m["protocols"]["iridium"]["settings"] if x["key"] == "check_min")
    assert "not held back" in hint and "may use credits" in hint
    assert any(x["key"] == "credit_bytes" and x["default"] == 50 for x in m["protocols"]["iridium"]["settings"])


def test_a_text_that_goes_out_uses_one_credit_for_each_started_50_bytes_and_says_so(rig):
    got = rig.send_text("All well at camp")
    assert got["ack"] == "delivered" and rig.port_.delivered == ["All well at camp"]
    assert got["spent"] == [{"kind": "credit", "amount": 1, "note": "A text sent", "ref": IMEI + "-momsn-7"}]
    long = "x" * 120
    got = rig.send_text(long)
    assert got["spent"][0]["amount"] == 3 and got["spent"][0]["ref"] == IMEI + "-momsn-8"


def test_the_bytes_for_one_credit_is_an_option(monkeypatch):
    port = Modem()
    d = I.IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda ev, data=None: None, {"credit_bytes": 160})
    d.start(port)
    try:
        assert d.send_text("x" * 120)["spent"][0]["amount"] == 1
    finally:
        d.stop()


def test_no_satellite_costs_nothing_and_says_nothing_was_spent(rig):
    rig.port_.down = True
    with pytest.raises(RadioError) as e:
        rig.send_text("anyone there")
    assert "Nothing was charged" in str(e.value) and charges(rig) == []
    assert rig.action("check") == "No satellite answered. Nothing was charged." and charges(rig) == []


def test_an_empty_mailbox_check_is_not_counted_and_a_text_received_is(rig):
    assert rig.action("check") == "The mailbox is empty." and charges(rig) == []
    rig.port_.waiting = ["a text from the gateway that is a little longer than fifty bytes, in all of it"]
    rig.action("check")
    assert [(r, a) for r, a in charges(rig)] == [(IMEI + "-mtmsn-3", 2)]                # 82 bytes: two credits


def test_a_text_received_during_a_send_is_counted_too(rig):
    rig.port_.waiting = ["a reply"]
    got = rig.send_text("All well")
    assert got["spent"][0]["amount"] == 1 and [c[1] for c in charges(rig)] == [1]


def lose(rig, text, went=True):
    rig.port_.lose_answer = True
    if not went:
        rig.port_.down = True
    with pytest.raises(RadioError) as e:
        rig.send_text(text)
    assert "did not answer" in str(e.value)
    rig.port_.down = False
    return text


def test_a_text_whose_answer_was_lost_but_went_out_is_not_sent_or_charged_twice(rig):
    lose(rig, "Camp 2 is clear")
    assert rig.port_.delivered == ["Camp 2 is clear"]                                    # it did go
    got = rig.send_text("Camp 2 is clear")                                               # sent again, as a person would
    assert rig.port_.delivered == ["Camp 2 is clear"] and rig.port_.sessions == 1        # not sent a second time, no second session
    assert got["ack"] == "delivered" and "already gone out" in got["note"] and got["spent"] == []
    assert charges(rig) == [(IMEI + "-momsn-7", 1)]                                      # one credit in all, with a reference of its own


def test_the_earlier_try_is_found_out_before_a_mailbox_check_can_move_the_counter(rig):
    """The vendor's documents say a mailbox check sends an empty message, which moves the counter. The text never left; a ring (or the timer) then runs
    a check; the person sends again. The check must not be mistaken for the text: the counter is read before the check runs."""
    rig.port_.blank_moves = True
    lose(rig, "Camp 2 is clear", went=False)
    assert rig.port_.delivered == []
    rig.action("check")                                                                   # any session that runs first
    order = [c for c in rig.port_.sent if c in ("AT+SBDSX", "AT+SBDIX")]
    assert order[-2:] == ["AT+SBDSX", "AT+SBDIX"]                                         # asked, then ran
    got = rig.send_text("Camp 2 is clear")
    assert rig.port_.delivered == ["Camp 2 is clear"] and "note" not in got              # it was sent: it had never gone
    assert [c[1] for c in charges(rig)] == []                                             # (the empty check is not counted)


def test_a_text_that_went_out_is_found_even_when_a_check_runs_before_the_person_tries_again(rig):
    rig.port_.blank_moves = True
    lose(rig, "Camp 2 is clear")
    rig.action("check")                                                                   # the check moves the counter, after the lost text was found
    got = rig.send_text("Camp 2 is clear")
    assert rig.port_.delivered == ["Camp 2 is clear"] and "already gone out" in got["note"]
    assert charges(rig) == [(IMEI + "-momsn-7", 1)]


def test_an_emergency_report_is_always_sent_again(rig):
    text = "MECP/0/M01 M02 T04 3pax 48.8566,2.3522 @1430 @en"
    lose(rig, text)
    got = rig.send_text(text)
    assert rig.port_.delivered == [text, text]                                           # a second credit is better than a lost report
    assert got["spent"][0]["ref"] == IMEI + "-momsn-8"
    assert sorted(r for r, _ in charges(rig)) == [IMEI + "-momsn-7"]


def test_a_routine_report_is_not_an_emergency_for_this(rig):
    lose(rig, "MECP/3/X99 lunch at noon")
    got = rig.send_text("MECP/3/X99 lunch at noon")
    assert rig.port_.delivered == ["MECP/3/X99 lunch at noon"] and "already gone out" in got["note"]


def test_a_counter_that_moved_by_more_than_one_or_went_down_or_cannot_be_read_sends_and_says_it_may_arrive_twice(rig, monkeypatch):
    lose(rig, "Camp 2 is clear")
    rig.port_.next_momsn += 2                                                            # something else moved it too
    got = rig.send_text("Camp 2 is clear")
    assert rig.port_.delivered.count("Camp 2 is clear") == 2 and "may arrive twice" in got["note"]
    lose(rig, "Camp 3 is clear")
    rig.port_.next_momsn = 1                                                             # lower: the counter began again
    got = rig.send_text("Camp 3 is clear")
    assert rig.port_.delivered.count("Camp 3 is clear") == 2 and "may arrive twice" in got["note"]
    lose(rig, "Camp 4 is clear")
    real = rig._cmd
    monkeypatch.setattr(rig, "_cmd", lambda line, timeout=10: [] if line == "AT+SBDSX" else real(line, timeout))
    got = rig.send_text("Camp 4 is clear")
    assert rig.port_.delivered.count("Camp 4 is clear") == 2 and "may arrive twice" in got["note"]


def test_another_session_between_the_lost_answer_and_the_find_makes_it_uncertain(rig):
    lose(rig, "Camp 2 is clear")
    rig._n_sessions += 1                                                                  # a session of this driver ran in between (it could have moved the counter)
    got = rig.send_text("Camp 2 is clear")
    assert rig.port_.delivered.count("Camp 2 is clear") == 2 and "may arrive twice" in got["note"]
    assert charges(rig) == []                                                             # no credit is claimed for what is not known


def test_a_different_text_after_a_lost_answer_is_sent_and_the_first_is_charged_once(rig):
    lose(rig, "Camp 2 is clear")
    got = rig.send_text("Moving to camp 3")
    assert rig.port_.delivered == ["Camp 2 is clear", "Moving to camp 3"] and "note" not in got
    assert sorted(r for r, _ in charges(rig)) == [IMEI + "-momsn-7"] and got["spent"][0]["ref"] == IMEI + "-momsn-8"


def test_a_lost_answer_for_a_text_that_never_went_is_sent_on_the_next_try_and_charged_once(rig):
    lose(rig, "Camp 2 is clear", went=False)
    got = rig.send_text("Camp 2 is clear")
    assert rig.port_.delivered == ["Camp 2 is clear"] and charges(rig) == [] and got["spent"][0]["amount"] == 1 and "note" not in got


def test_the_references_name_the_modem_and_a_modem_that_does_not_say_gets_an_id_of_its_own(monkeypatch):
    port = Modem()
    port.imei = False
    d = I.IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda ev, data=None: None, {})
    d.start(port)
    try:
        ref = d.send_text("hello")["spent"][0]["ref"]
        assert re.fullmatch(r"x[0-9a-f]{10}-momsn-7", ref) and ref.startswith(d.imei)
        assert d.imei != IMEI
    finally:
        d.stop()
