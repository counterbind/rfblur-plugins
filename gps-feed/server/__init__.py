"""GPS receiver feed (interface 3): a device of this plugin's companion is bound to its program (`workers/nmea.py`); each fix the program
reports is offered as this server's position (`location:provide`). The plugin has the place and the program both."""

from rfblur.plugin_api import HTTPException

STATE = {"fixes": 0, "last": None}


def setup(ctx):
    def heard(env):
        msg = env.get("data")
        if not isinstance(msg, dict):
            return                                   # (a {"event": "restarted"} notice has no position: the program starts again by itself)
        try:
            lat, lon = float(msg["lat"]), float(msg["lon"])
        except (KeyError, TypeError, ValueError):
            return
        alt = msg.get("alt")
        if ctx.position_offer(lat, lon, alt if isinstance(alt, (int, float)) else None):
            STATE["fixes"] += 1
            STATE["last"] = {"lat": lat, "lon": lon}

    ctx.on_feed("nmea", heard)

    @ctx.router.get("/api/p/gps-feed/status")
    def status(who=ctx.need("viewer")):
        return {"feeds": ctx.feeds(), "fixes": STATE["fixes"], "last": STATE["last"]}

    @ctx.router.get("/api/p/gps-feed/devices")
    def devices(place: str = None, who=ctx.need("admin")):
        """The devices the companion lists that can be a receiver: those that do not say what they feed, or say nmea. Nobody types a device id."""
        try:
            found = ctx.place_devices(place)
        except Exception as e:                           # a place that is not this plugin's: a plain refusal, not a server error (in its own process the error arrives as text)
            if "no place with the id" in str(e):
                raise HTTPException(400, str(e))
            raise
        return {"devices": [d for d in found if d["kinds"] is None or "nmea" in d["kinds"]]}

    @ctx.router.post("/api/p/gps-feed/add")
    def add(body: dict, who=ctx.need("admin")):
        """Bind a receiver (a device of this plugin's own companion) to the program: {"device": "...", "place": "local"}."""
        return ctx.feed_add("nmea", str(body.get("place") or "local"), str(body["device"]), str(body.get("label") or "GPS receiver"))
