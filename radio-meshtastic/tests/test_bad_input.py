"""Bad input from the air or a broker: what rfblur must not take as it comes."""
import time

from rfdrv_meshtastic.meshtastic_driver import Seen, read_packet


def pos(lat, lon, **kw):
    return dict({"from": 0x4000BCE3, "to": 0xFFFFFFFF, "id": 7, "decoded": {"portnum": "POSITION_APP", "position": {"latitude": lat, "longitude": lon}}}, **kw)


def test_impossible_positions_are_not_kept():
    assert any(f["fact"] == "position" for f in read_packet(pos(46.8, 8.2), 1)["facts"])
    assert not any(f["fact"] == "position" for f in read_packet(pos(200.0, -210.0), 1)["facts"])


def test_the_broadcast_address_sends_nothing():
    assert read_packet(pos(46.8, 8.2, **{"from": 0xFFFFFFFF}), 1) is None and read_packet(pos(46.8, 8.2, **{"from": 0}), 1) is None


def test_a_wrong_clock_does_not_date_a_message():
    for stamp in (1000, 4000000000):
        assert abs(read_packet(pos(46.8, 8.2, rxTime=stamp), 1)["t"] - time.time()) < 5
    earlier = time.time() - 3600
    assert read_packet(pos(46.8, 8.2, rxTime=earlier), 1)["t"] == earlier       # a plausible stamp is kept


def test_the_same_packet_from_two_gateways_counts_once():
    s = Seen()
    assert not s.again(5, 0x1234567) and s.again(5, 0x1234567) and not s.again(6, 0x1234567) and not s.again(5, 0) and not s.again(5, 0)


def test_a_frame_the_radio_library_cannot_take_is_skipped_and_reading_goes_on():
    """Three frames found by fuzzing made the radio library raise in its reader (node details without a number, node
    details without an id, a text from the broadcast address): each is skipped and counted, and the next good frame is
    read. On a Bluetooth link the library's reader ended for good on the first."""
    import pytest
    pytest.importorskip("meshtastic")
    from meshtastic.mesh_interface import MeshInterface
    from meshtastic.protobuf import mesh_pb2, portnums_pb2
    from pubsub import pub
    from rfdrv_meshtastic.meshtastic_driver import guard_reader
    skipped, heard = [], []
    guard_reader(skipped.append)
    guard_reader(skipped.append)                           # asked twice: guarded once
    iface = MeshInterface(noProto=True)
    iface.myInfo, iface.nodes, iface.nodesByNum = mesh_pb2.MyNodeInfo(my_node_num=1), {}, {}
    listener = lambda packet, interface=None: heard.append(packet)
    pub.subscribe(listener, "meshtastic.receive")
    try:
        bad = [mesh_pb2.FromRadio(node_info=mesh_pb2.NodeInfo(snr=1.5))]                                    # no number
        p = mesh_pb2.MeshPacket(to=0xFFFFFFFF, id=5)
        setattr(p, "from", 0x40060EB4)
        p.decoded.portnum = portnums_pb2.NODEINFO_APP
        p.decoded.payload = mesh_pb2.User(long_name="x").SerializeToString()                                # no id
        bad.append(mesh_pb2.FromRadio(packet=p))
        p = mesh_pb2.MeshPacket(to=0xB4EAB8C5, id=6)
        setattr(p, "from", 0xFFFFFFFF)                                                                      # from everyone
        p.decoded.portnum = portnums_pb2.TEXT_MESSAGE_APP
        p.decoded.payload = b"hello"
        bad.append(mesh_pb2.FromRadio(packet=p))
        for fr in bad:
            iface._handleFromRadio(fr.SerializeToString())
        good = mesh_pb2.MeshPacket(to=0xFFFFFFFF, id=7)
        setattr(good, "from", 0x40060EB4)
        good.decoded.portnum = portnums_pb2.TEXT_MESSAGE_APP
        good.decoded.payload = b"still here"
        iface._handleFromRadio(mesh_pb2.FromRadio(packet=good).SerializeToString())
        for _ in range(100):                               # the library hands packets on from a thread of its own
            if any(h.get("id") == 7 for h in heard):
                break
            time.sleep(0.05)
    finally:
        pub.unsubscribe(listener, "meshtastic.receive")
    assert len(skipped) == len(bad)
    assert [h["decoded"]["text"] for h in heard if h.get("id") == 7] == ["still here"]
