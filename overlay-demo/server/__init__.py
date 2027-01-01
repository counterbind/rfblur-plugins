"""Overlay network demo: the plugin half of a network companion. The networks themselves are listed, switched and kept dark by rfblur (Settings,
Networks); this half only shows how a plugin reads them (`network:read`): the network the stand-in program reports, as rfblur sees it."""
from rfblur.plugin_api import HTTPException


def setup(ctx):
    viewer = ctx.need("viewer")

    @ctx.router.get("/api/overlay-demo/network")
    def network(who=viewer):
        """The demo network as rfblur knows it (name, mark, addresses, whether it is kept while dark), and what the stand-in says of it."""
        try:
            info = ctx.network_info()
        except Exception as e:
            raise HTTPException(403, str(e))
        mine = [i for i in info if i["source"] == "companion" or i["kind"] == "tunnel"]
        try:
            status, said = ctx.companion("GET", "/api/networks")
        except Exception as e:
            status, said = 0, {"detail": str(e)[:200]}
        return {"networks": mine, "companion": {"status": status, "answer": said}}
