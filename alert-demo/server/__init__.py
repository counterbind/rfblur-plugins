"""Alert demo (interface 3): the smallest plugin that raises and reads the one alert record (ctx.alert_raise, alert_cancel, alert_list, alerts).

`raise` makes (or updates) an alert of kind `demo` under a key of the administrator's choosing, for everyone, `group:<id>` or an account number. `cancel` ends it. `list` gives what this
plugin raised and what it may read of kind `demo`. Nothing leaves this machine; whether the alert is pushed to people's phones is for each person to choose (Settings, Phones and notifications).
"""
from rfblur.plugin_api import HTTPException

from rfblur.plugin_api import PermissionDenied, RateLimited


def setup(ctx):
    @ctx.router.post("/api/p/alert-demo/raise")
    def raise_(body: dict, who=ctx.need("admin")):
        """Raise or update an alert: {key, title, text?, severity?: info|warning|urgent, to?: everyone|group:<id>|account number, expires_in?: seconds}."""
        import time
        try:
            exp = body.get("expires_in")
            return ctx.alert_raise("demo", str(body.get("key") or "demo"), severity=body.get("severity", "info"), title=body.get("title", ""), text=body.get("text", ""), to=body.get("to", "everyone"),
                                   expires=(time.time() + float(exp)) if exp else None)
        except PermissionDenied as e:
            raise HTTPException(403, str(e))
        except RateLimited as e:
            raise HTTPException(429, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))

    @ctx.router.post("/api/p/alert-demo/cancel")
    def cancel(body: dict, who=ctx.need("admin")):
        """End this plugin's alert with this key: {key}. Only its own can be found."""
        return {"cancelled": ctx.alert_cancel(str(body.get("key") or "demo"))}

    @ctx.router.get("/api/p/alert-demo/list")
    def listing(who=ctx.need("admin")):
        """What this plugin raised, and the alerts of kind demo it may read (those for everyone, and for groups it may read)."""
        return {"mine": ctx.alert_list(), "readable": ctx.alerts("demo", plugin="alert-demo")}
