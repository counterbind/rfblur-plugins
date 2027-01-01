"""Each driver that a companion's stream can feed starts and reads its stream under the real filter of rfblur/drivers/netless.py (no socket() of any family)."""
import json, os, subprocess, sys

import pytest
from rfblur.drivers import netless

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
CORE = os.path.dirname(os.path.dirname(os.path.dirname(netless.__file__)))

CHILD = r'''
import importlib, json, socket, sys, threading, time
root, core = sys.argv[1], sys.argv[2]
sys.path[:0] = [root + "/radio-traffic/driver", root + "/radio-sensors/driver", root + "/radio-same/driver", root + "/radio-iridium/driver",
                root + "/radio-aprs/driver", root + "/radio-analog/driver", core]
# the options of a radio that also sends (a call sign, a licence): what is sent goes out over the descriptor, and no socket is made for it
CASES = (("rfdrv_traffic.traffic", "AdsbDriver", "adsb:sbs:fd:%d", {}), ("rfdrv_sensors.sensors", None, "rtl433:tcp:fd:%d", {}),
         ("rfdrv_same.same", None, "same:tcp:fd:%d", {}), ("rfdrv_iridium.iridium_driver", None, "iridium:stream:fd:%d", {}),
         ("rfdrv_aprs.aprs_driver", "AprsDriver", "aprs:kiss:fd:%d", {"call": "W1AW", "sending": True, "companion_input": True}), ("rfdrv_traffic.traffic", "AisDriver", "ais:tcp:fd:%d", {}),
         ("rfdrv_analog.analog", "AnalogDriver", "analog:stream:fd:%d", {"licensed": True, "tx_delay_ms": 0, "companion_input": True}))
out = {}
for mod, cls, conn, opts in CASES:
    a, b = socket.socketpair()
    m = importlib.import_module(mod)
    C = getattr(m, cls) if cls else next(v for k, v in vars(m).items() if isinstance(v, type) and k.endswith("Driver") and getattr(v, "protocol", None))
    ev = []
    def modem(sock=a):                                            # what a modem answers: OK to anything (the Iridium driver starts by asking AT)
        try:
            while True:
                data = sock.recv(256)
                if not data:
                    return
                sock.sendall(b"OK\r\n")
        except OSError:
            pass
    threading.Thread(target=modem, daemon=True).start()
    d = C(conn % b.detach(), lambda e, data=None, ev=ev: ev.append((e, data)), dict(opts))     # detach: the driver's socket owns the descriptor, as in rfblur's process
    try:
        d.start()
    except Exception as e:
        ev.append(("status", {"error": "%s: %s" % (type(e).__name__, e)}))
    t = time.time()
    while time.time() - t < 5 and not any(e == "status" and isinstance(x, dict) and x.get("state") == "connected" for e, x in ev):
        time.sleep(0.05)
    sent = None
    try:
        if mod.endswith("aprs_driver"):
            d.send_text("hello", peer="W1XYZ")
        elif mod.endswith("analog"):
            s = d.ptt_begin()["session"]
            d.ptt_audio("AAAA" * 100, s)
            d.ptt_end(s)
        sent = True
    except Exception as e:
        ev.append(("status", {"error": "send: %s: %s" % (type(e).__name__, e)}))
    try:
        socket.socket(socket.AF_INET)
        net = True
    except OSError:
        net = False
    out[conn.split(":fd")[0]] = {"connected": any(e == "status" and isinstance(x, dict) and x.get("state") == "connected" for e, x in ev), "net": net,
                                 "errors": [str(x)[:200] for e, x in ev if e == "status" and isinstance(x, dict) and x.get("error")]}
    try:
        d.stop()
    except Exception:
        pass
print(json.dumps(out))
'''


@pytest.mark.skipif(netless.driver_filter() is None, reason="no filter for this machine")
def test_the_seven_stream_fed_drivers_start_and_connect_under_the_real_filter():
    r = subprocess.run([sys.executable, "-I", "-c", CHILD, ROOT, CORE], preexec_fn=netless.preexec(), capture_output=True, timeout=90)
    assert r.returncode == 0, r.stderr.decode()[-800:]
    got = json.loads(r.stdout.decode().strip().splitlines()[-1])
    assert len(got) == 7 and all(v["connected"] and not v["errors"] for v in got.values()), json.dumps(got)
    assert not any(v["net"] for v in got.values()), got                      # and the filter really is on: no socket can be made
