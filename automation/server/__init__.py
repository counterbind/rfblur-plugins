"""The Automation plugin: things rfblur does by itself when something happens. Off by default; every rule is off until made.

  rules       when ... then ...
              when:  a message arrives (on a radio, a channel or direct, containing some words, from some node)
                     a node is heard for the first time
                     a node enters or leaves an area
                     a node's battery falls to a level
                     a node's reading (a temperature, a voltage...) goes above or below a value
                     the server raises an operational alert
                     another plugin's own kind of event (it adds it to the extension point automation.trigger)
              (enter, leave, battery and reading rules may watch one node only)
              then:  answer the sender directly, send a message to a channel or a node, raise an alert on the page,
                     send a notification outside (below), or run an action of another plugin that an administrator
                     has allowed this plugin to run (Plugin manager, "Actions this plugin may run"; ctx.run_action),
                     or another plugin's own kind of step (it adds it to the extension point automation.step)
  areas       named circles on the map (geofences) for the enter and leave rules
  outside     notifications through Apprise (github.com/caronc/apprise, BSD), which reaches e-mail, ntfy, Signal,
              Matrix, Telegram, Pushover and many more from one address each. Addresses hold secrets and are sealed.

What keeps this from becoming a nuisance on the air:
  - a rule never fires on what rfblur itself sent, on a bridged message, or on a message that is a command of another
    feature (MECP reports, bulletin board commands, game moves);
  - an answer to a message goes to its sender directly, never back onto a channel;
  - a message may only be sent to a private channel or to one node, never onto an open channel;
  - each rule rests at least a minute after it fired (longer if set); a rule about nodes or messages rests for each
    node (each sender) and fires at most 5 times within its rest in all; everything sent goes through the radio's airtime gate as automatic traffic;
  - while rfblur is dark nothing is sent and nothing is notified; an action is run only if rfblur allows it then
    (only actions that never do more than reduce what is sent; rfblur decides, not this plugin);
  - an action is checked when the rule is saved and again just before it runs: it must still exist, still be allowed to this
    plugin, and its parameters must still be valid, or the rule does nothing and says why.

A text may hold variables, {node} or <node>, from the one list every message rfblur fills in uses (the core's
services/variables.py; Help, Variables in messages): the node concerned, its message, this server and radio, the
time. What the rule itself knows goes first: {node}, {id}, {text}, {area}, {battery} (the level), {value} (the reading).

Other plugins (that list automation in their manifest's uses) may read the areas, add one, add rules made ready for
them (the Safety plugin's cabin and vehicle watch), and send a notification to one of the outside addresses:
automation.areas, automation.add_area, automation.add_rules, automation.addresses, automation.notify.

Uses only ctx (interface version 2): what it hears and does follows its grants; notifications reach outside through
connections rfblur opens and checks (ctx.routed, network:connect); addresses are sealed for this plugin alone.
"""
import asyncio, contextvars, json, math, re, secrets, threading, time

from rfblur.plugin_api import Body, HTTPException

try:
    from rfblur.plugin_api import DEPTH     # how many actions deep the running code is (carried through calls and signals)
except ImportError:                                  # a rfblur without it
    DEPTH = contextvars.ContextVar("automation_depth", default=0)
from .textmatch import MODES as MATCH_MODES, MatchError, Matcher
from .data import coerce, Data, DataError, NAME as WORD, OPS, MAX_SHARED, MAX_VARS, MAX_LISTS, MAX_ITEMS, TEXT_MAX, ITEM_MAX, TYPES as VAR_TYPES, clean as clean_text, compare, defang

WHEN = ("message", "new_node", "enter", "leave", "battery", "reading", "alert", "ext", "command")
ONE_NODE = ("enter", "leave", "battery", "reading")       # rules that may watch one node only
THEN = ("reply", "send", "alert", "notify", "action", "ext", "set", "list_add", "list_remove")
NEEDS_SENDER = ("message", "command", "new_node", "enter", "leave", "battery", "reading")     # rules whose event has a node: a list of nodes can be asked about it
COMMAND_MIN_REST_S, COMMAND_REST_S = 10, 30         # a person using a command again within this is not answered again (rfblur's own limits apply on top)
HELP_MOST, USAGE_MOST = 120, 40
VAR_WORD = re.compile(r"[{<]\s*(my|automation)\.([A-Za-z][A-Za-z0-9_]{0,23})\s*[}>]", re.I)
FIELD_KINDS = ("text", "number", "bool", "choice")      # what a step another plugin adds may ask for in the rule editor
FIELDS_MOST = 6
DEFAULTS = {"rules": [], "areas": [], "notify": []}
MAX_RULES, MAX_AREAS, MAX_NOTIFY, MIN_REST_S, READ_EVERY_S = 40, 30, 8, 60, 60
MINE_KEPT_S = 5          # this server's own radios (whose messages no rule answers) are asked for this often at most
PER_NODE = ("new_node", "enter", "leave", "battery", "reading", "command")   # rules about a node rest per node: each node's own event fires once
RULE_BURST = 5          # and a rule about every node fires at most this many times within its rest, whatever the number of nodes
BATTERY_REARM, READING_REARM, AREA_BAND = 3, 0.05, (20, 0.10)  # a value must get this far back (points; share of the value) before it counts again; an area is left only beyond the radius + max(20 m, 10 %)
NOT_OURS = re.compile(r"^(MECP/|BB( |$)|CHESS |CHECKERS |invite(_accepted|_rejected)?\b|left_game$|playAgain|[XO]:[0-8]$)", re.I)


GROUP_REFUSED = "A group cannot say who may use a command: a command comes from a radio node, and rfblur cannot tell which person's account a node belongs to. Choose everyone, a list of nodes, or our own nodes and team members."

class AutomationError(Exception):
    pass


def meters(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    h = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    return 12742017.6 * math.asin(min(1, math.sqrt(h)))


def _int(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(float(v))))
    except (TypeError, ValueError):
        return default


class Automation:
    def __init__(self, ctx, notifier=None):
        self.ctx, self._notifier = ctx, notifier
        self._loop, self._fired, self._inside, self._known, self._battery = None, {}, {}, None, {}
        self._readings, self._read_since, self._reader, self._burst = {}, 0.0, None, {}
        self._conf_lock = threading.RLock()         # rules, areas and addresses are one stored value: changes from page requests and other plugins take turns
        self.log = []                               # the last things done: [{t, rule, what}]
        self._cmd, self._cmd_state, self._var_names = {}, {}, set()   # the bot commands held now (word -> what they were registered as), how each stands, the shared variables added to rfblur
        self.running = False
        db = self.db = ctx.db()
        db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
        self.data = Data(db, ctx.audit)
        if not db.execute("SELECT 1 FROM kv WHERE key='conf'").fetchone():
            try:
                old = db.execute("SELECT value FROM adopted WHERE name='automation'").fetchone()
            except Exception:
                old = None
            if old:
                db.execute("INSERT INTO kv (key, value) VALUES ('conf', ?)", (old[0],))
        for kind in ("message", "node", "alert", "alert_changed"):
            ctx.on(kind, lambda radio, data, kind=kind: self._on_event(radio, kind, data))
        try:                                        # the events other plugins add arrive through rfblur, already checked against the point's shape
            ctx.on_signal("trigger", self._trigger)
            ctx.on_fillers_changed("trigger", lambda point: self._want())
        except Exception:                           # a rfblur without extension points
            pass

    def start(self):
        self._loop = asyncio.get_running_loop()
        self.running = True
        self._want()
        self._sync_commands()
        self._sync_variables()
        known = set()
        for r in self._radios():
            try:
                known |= {(r["id"], n["node_id"]) for n in self.ctx.nodes(r["id"])}
            except Exception:
                pass
        self._known = known
        self._read_since = time.time() - 900                # readings of the last quarter hour count as the first ones
        if self._reader is None:
            self._reader = self._loop.create_task(self._read_loop())

    def stop(self):
        self.running = False
        if self._reader is not None:
            self._reader.cancel()
            self._reader = None

    def _radios(self):
        try:
            return self.ctx.radios()
        except Exception:
            return []

    def _mine(self):
        """The node ids of this server's own radios, asked for at most every few seconds (not once for each message heard)."""
        at, ids = self.__dict__.get("_mine_kept") or (0.0, set())
        if time.monotonic() - at > MINE_KEPT_S:
            ids = {r.get("me") for r in self._radios() if r.get("me")}
            self._mine_kept = (time.monotonic(), ids)
        return ids

    def _radio(self, rid):
        return next((r for r in self._radios() if r["id"] == rid), None)

    # ---- settings
    def conf(self):
        with self._conf_lock:
            row = self.db.execute("SELECT value FROM kv WHERE key='conf'").fetchone()
        c = dict(DEFAULTS, **(json.loads(row[0]) if row else {}))
        return {"rules": list(c["rules"]), "areas": list(c["areas"]), "notify": list(c["notify"])}

    def choices(self):
        """What the page offers to choose from: radios with their private channels, and nodes heard lately."""
        radios, nodes, since = [], {}, time.time() - 30 * 86400
        for r in self._radios():
            try:
                chans = [{"index": c["index"], "name": c.get("name") or "", "private": bool(c.get("private"))} for c in self.ctx.channels(r["id"]) if c.get("index") is not None]
            except Exception:
                chans = []
            radios.append({"id": r["id"], "label": r.get("label") or r["id"], "channels": chans})
            try:
                nodes[r["id"]] = sorted(({"id": n["node_id"], "name": n.get("nickname") or n.get("long_name") or n.get("short_name") or n["node_id"]}
                                         for n in self.ctx.nodes(r["id"]) if (n.get("last_heard") or 0) > since), key=lambda x: x["name"].lower())[:500]
            except Exception:
                nodes[r["id"]] = []
        try:
            loc = self.ctx.location()
            fix = {"lat": loc["lat"], "lon": loc["lon"]} if loc and loc.get("lat") is not None else None
        except Exception:
            fix = None
        return {"radios": radios, "nodes": nodes, "fix": fix}

    # ---- what other plugins add (the extension points trigger and step)
    @staticmethod
    def _fields(raw):
        """The fields a step asks for, as its plugin wrote them: up to six {key, label, kind[, choices]}; what does not fit is left out."""
        out = []
        for f in (raw if isinstance(raw, list) else [])[:FIELDS_MOST]:
            if not isinstance(f, dict) or not re.fullmatch(r"[a-z][a-z0-9_]{0,23}", str(f.get("key", ""))) or f.get("kind") not in FIELD_KINDS or not str(f.get("label") or "").strip():
                continue
            g = {"key": f["key"], "label": str(f["label"]).strip()[:60], "kind": f["kind"]}
            if f["kind"] == "choice":
                ch = [[str(c[0])[:60], str(c[1])[:60]] for c in f.get("choices") or [] if isinstance(c, (list, tuple)) and len(c) == 2 and c[0] != ""][:20]
                if not ch:
                    continue
                g["choices"] = ch
            out.append(g)
        return out

    def extras(self):
        """The triggers and kinds of step other plugins add now: {"triggers": [...], "steps": [...]} (each {plugin, plugin_name, id, label, about}; a step also has its fields)."""
        out = {"triggers": [], "steps": []}
        for key, point in (("triggers", "trigger"), ("steps", "step")):
            try:
                rows = self.ctx.fillers(point)
            except Exception:                       # a rfblur without extension points, or none that is asked
                rows = []
            for f in rows:
                m = f.get("meta") or {}
                row = {"plugin": f["plugin"], "plugin_name": f.get("plugin_name") or f["plugin"], "id": f["id"], "label": str(m.get("label") or f["id"])[:60], "about": str(m.get("about") or "")[:160]}
                if point == "step":
                    row["fields"] = self._fields(m.get("fields"))
                out[key].append(row)
        return out

    def _ext_rule_parts(self, w, t, when, then):
        """The parts of a rule that name another plugin's trigger or step: each must be there now, and the fields of a step fit what it asks for."""
        extras = self.extras()
        if w["type"] == "ext":
            w["plugin"], w["trigger"] = str(when.get("plugin") or "")[:32], str(when.get("trigger") or "")[:32]
            if not any(x["plugin"] == w["plugin"] and x["id"] == w["trigger"] for x in extras["triggers"]):
                raise AutomationError("That trigger is not available: the plugin that adds it is off, or does not add it.")
        if t["type"] == "ext":
            t.update(plugin=str(then.get("plugin") or "")[:32], step=str(then.get("step") or "")[:32])
            kind = next((x for x in extras["steps"] if x["plugin"] == t["plugin"] and x["id"] == t["step"]), None)
            if kind is None:
                raise AutomationError("That step is not available: the plugin that adds it is off, or does not add it.")
            given, t["fields"] = then.get("fields") if isinstance(then.get("fields"), dict) else {}, {}
            known = {f["key"]: f for f in kind["fields"]}
            if set(given) - set(known):
                raise AutomationError("That step has no field %s." % ", ".join(sorted(map(str, set(given) - set(known)))[:3]))
            for key, f in known.items():
                v = given.get(key)
                if v is None or v == "":
                    continue
                ok = (isinstance(v, str) and len(v) <= 200) if f["kind"] == "text" else (isinstance(v, (int, float)) and not isinstance(v, bool)) if f["kind"] == "number" \
                    else isinstance(v, bool) if f["kind"] == "bool" else v in [c[0] for c in f["choices"]]
                if not ok:
                    raise AutomationError("%s is not a value the field %s takes." % (str(v)[:40], f["label"]))
                t["fields"][key] = v

    def _want(self):
        """Tell rfblur which other plugins' triggers a rule waits for now, so that the others are not carried here and a plugin can see nothing is wanted."""
        try:
            ids = sorted({"%s.%s" % (r["when"].get("plugin"), r["when"].get("trigger")) for r in self.conf()["rules"] if r["on"] and r["when"]["type"] == "ext"})
            self.ctx.want_signals("trigger", ids)
        except Exception:                           # a rfblur without extension points
            pass

    def _trigger(self, plugin, tid, data):
        """A plugin's own kind of event happened (called by rfblur, from the plugin's thread): the rules that wait for it fire on the loop."""
        if self._loop is None or not self.running or not isinstance(data, dict):
            return
        depth = DEPTH.get()                         # how many actions deep the signalling code was: it goes on to the rule's step and any action
        self._loop.call_soon_threadsafe(self._trigger_now, str(plugin), str(tid), dict(data), depth)

    def _trigger_now(self, plugin, tid, data, depth=0):
        facts = {"id": "", "node": str(data.get("node") or ""), "text": str(data.get("text") or ""), "value": str(data.get("value") or ""), "area": str(data.get("area") or "")}
        try:
            for r in [r for r in self._rules("ext", None) if r["when"].get("plugin") == plugin and r["when"].get("trigger") == tid]:
                self._fire(r, "", facts, depth=depth)
        except Exception:
            pass

    async def _ext_step(self, r, text):
        t = r["then"]
        name = "%s.%s" % (t["plugin"], t["step"])
        if not any(x["plugin"] == t["plugin"] and x["id"] == t["step"] for x in self.extras()["steps"]):
            return self._note(r, "not done: step %s is not available (the plugin is off, or no longer adds it)" % name)
        out = await self.ctx.call_filler_async("step", t["plugin"], t["step"], {"text": text, "rule": r["name"], "fields": t.get("fields") or {}})
        if out.get("ok"):
            return self._note(r, "step %s: %s" % (name, str((out.get("result") or {}).get("note") or "done")[:160]))
        return self._note(r, "not done: step %s: %s" % (name, str(out.get("error") or "failed")[:140]))

    def view(self):
        c = self.conf()
        try:
            import apprise      # noqa: F401
            have = True
        except ImportError:
            have = False
        return dict({"rules": c["rules"], "areas": c["areas"], "notify": [{"id": n["id"], "name": n["name"]} for n in c["notify"]], "log": self.log[-40:][::-1], "apprise": have, "extras": self.extras(),
                     "vars": self.data.variables(), "lists": self.data.lists(), "commands": dict(self._cmd_state),
                     "limits": {"rules": MAX_RULES, "areas": MAX_AREAS, "notify": MAX_NOTIFY, "rest_s": MIN_REST_S, "command_rest_s": COMMAND_MIN_REST_S, "vars": MAX_VARS, "shared": MAX_SHARED, "lists": MAX_LISTS, "items": MAX_ITEMS, "text": TEXT_MAX, "item": ITEM_MAX}, "granted": self.ctx.granted()}, **self.choices())

    def _channel_ok(self, radio_id, index):
        ch = next((c for c in self.ctx.channels(radio_id) if c["index"] == index), None)
        if ch is None:
            raise AutomationError("That channel is not on the radio.")
        if not ch.get("private"):
            raise AutomationError("A rule may send to a private channel or to one node, never onto an open channel.")

    def _rule(self, body, areas, notify):
        when, then = body.get("when") or {}, body.get("then") or {}
        if when.get("type") not in WHEN or then.get("type") not in THEN:
            raise AutomationError("Choose what the rule waits for and what it then does.")
        name = str(body.get("name") or "").strip()[:60]
        if not name:
            raise AutomationError("Enter a rule name.")
        rid = re.sub(r"[^A-Za-z0-9_-]", "", str(body.get("id") or ""))[:24]
        w = {"type": when["type"], "radio": str(when.get("radio") or "")[:20], "who": when.get("who") if when.get("who") in ("ours", "all") else "all"}
        if w["radio"] and not self._radio(w["radio"]):
            raise AutomationError("That radio no longer exists.")
        if w["type"] == "message":
            # "Containing" in one of three modes (textmatch.py); a rule saved without one keeps the exact-text match it had
            w.update(where=when.get("where") if when.get("where") in ("any", "direct", "channel") else "any", contains=str(when.get("contains") or "").strip()[:200],
                     match=when.get("match") if when.get("match") in MATCH_MODES else "text", sender=str(when.get("sender") or "").strip()[:80])
            try:
                Matcher(w["match"], w["contains"])
            except MatchError as e:
                raise AutomationError(str(e))
            if w["where"] == "channel":
                w["channel"] = _int(when.get("channel"), 0, 255, 0)
        if w["type"] == "command":
            word = str(when.get("command") or "").strip().lstrip(getattr(self.ctx, "command_prefix", "!")).lower()
            if not WORD.fullmatch(word):
                raise AutomationError("A command is one word of lower-case letters, digits and underscores, starting with a letter. Example: tide")
            if word == "help":
                raise AutomationError("!help is rfblur's own: it lists the commands.")
            w.update(command=word, help=clean_text(when.get("help"), HELP_MOST) or "Run the command %s." % word, usage=clean_text(when.get("usage"), USAGE_MOST),
                     where=when.get("where") if when.get("where") in ("any", "direct", "channel") else "any")
            if w["where"] == "channel":
                w["channel"] = _int(when.get("channel"), 0, 255, 0)
            allow = when.get("allow") if isinstance(when.get("allow"), dict) else {}
            w["allow"] = {"mode": allow.get("mode") if allow.get("mode") in ("all", "list", "ours", "group") else "all"}
            if w["allow"]["mode"] == "list":
                w["allow"]["list"] = self._need_list(allow.get("list"))
            if w["allow"]["mode"] == "group":                    # groups are accounts; a command sender is a radio node, and rfblur cannot say which account a node belongs to
                raise AutomationError(GROUP_REFUSED)
        il = when.get("in_list")
        if isinstance(il, dict) and il.get("name"):
            if w["type"] not in NEEDS_SENDER:
                raise AutomationError("A list of nodes can be asked about a message, a command or a node's event.")
            w["in_list"] = {"name": self._need_list(il.get("name")), "mode": "not_in" if il.get("mode") == "not_in" else "in"}
        if w["type"] == "message" and str(when.get("words_list") or ""):
            w["words_list"] = self._need_list(when.get("words_list"))
        oi = when.get("only_if")
        if isinstance(oi, dict) and oi.get("var"):
            w["only_if"] = self._only_if(oi, rid)
        if w["type"] in ("enter", "leave"):
            w["area"] = str(when.get("area") or "")
            if w["area"] not in {a["id"] for a in areas}:
                raise AutomationError("Choose an area for the rule.")
        if w["type"] == "battery":
            w["below"] = _int(when.get("below"), 1, 99, 20)
        if w["type"] == "reading":
            key = str(when.get("key") or "").strip().lower()
            if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", key):
                raise AutomationError("Choose the reading the rule watches.")
            try:
                value = float(when.get("value"))
            except (TypeError, ValueError):
                raise AutomationError("Enter the value the reading is compared with.")
            w.update(key=key, op="below" if when.get("op") == "below" else "above", value=value)
        if w["type"] in ONE_NODE and str(when.get("node") or "").strip():
            w["node"] = str(when["node"]).strip()[:80]
        t = {"type": then["type"], "text": " ".join(str(then.get("text") or "").split())[:180]}
        if t["type"] in ("set", "list_add", "list_remove"):
            if t["type"] == "set":
                t["scope"], t["var"] = ("rule" if then.get("scope") == "rule" else "shared"), str(then.get("var") or "").strip().lower()
                self._need_var(t["scope"], t["var"], rid)
            else:
                t["list"] = self._need_list(then.get("list"))
            if w["type"] == "command":
                t["reply"] = clean_text(then.get("reply"), 180)
        if t["type"] == "action" and w["type"] == "command":
            raise AutomationError("A command may not run an action: its words come from the air.")
        if t["type"] == "action":
            t = {"type": "action", "text": "", "plugin": str(then.get("plugin") or "")[:32], "action": str(then.get("action") or "")[:32], "params": self._clean_params(then.get("params"))}
            why = self._action_problem(t["plugin"], t["action"], t["params"])
            if why:
                raise AutomationError(why)
        if w["type"] == "ext" or t["type"] == "ext":
            if t["type"] == "ext":
                t["text"] = " ".join(str(then.get("text") or "").split())[:180]
            self._ext_rule_parts(w, t, when, then)
        if t["type"] == "reply" and w["type"] not in ("message", "command"):
            raise AutomationError("Only a message can be answered.")
        if t["type"] in ("reply", "send", "alert", "notify", "set", "list_add", "list_remove") and not t["text"]:
            raise AutomationError("Write the text the rule sends or shows.")
        if t["type"] == "send":
            t["radio"], t["peer"] = str(then.get("radio") or ""), str(then.get("peer") or "").strip()[:80] or None
            if not self._radio(t["radio"]):
                raise AutomationError("Choose the radio to send on.")
            if not t["peer"]:
                t["channel"] = _int(then.get("channel"), 0, 255, 0)
                self._channel_ok(t["radio"], t["channel"])
        if t["type"] == "notify":
            t["to"] = str(then.get("to") or "")
            if t["to"] not in {n["id"] for n in notify}:
                raise AutomationError("Choose where the notification goes.")
        cmd = w["type"] == "command" and t["type"] in ("reply", "set", "list_add", "list_remove")     # a command that raises an alert, notifies or sends rests as long as any rule
        return {"id": rid or "r" + secrets.token_hex(6), "name": name, "on": bool(body.get("on", True)), "when": w, "then": t,
                "rest_s": _int(body.get("rest_s"), COMMAND_MIN_REST_S if cmd else MIN_REST_S, 86400, COMMAND_REST_S if cmd else 300)}

    def _need_list(self, name):
        name = str(name or "").strip().lower()
        if not self.data.one(name):
            raise AutomationError("There is no list %s. Make it under Lists first." % (name or "like that"))
        return name

    def _need_var(self, scope, name, rid):
        """A rule may use a variable that is there. A variable of "this rule" can only be there once the rule is saved, so a new rule is not held to it."""
        if scope == "rule" and not rid:
            return
        if not self.data.get("" if scope == "shared" else rid, name):
            raise AutomationError("There is no %s variable %s. Add it under Variables first." % ("shared" if scope == "shared" else "this rule's", name or "like that"))

    def _only_if(self, oi, rid):
        scope, name, op = ("rule" if oi.get("scope") == "rule" else "shared"), str(oi.get("var") or "").strip().lower(), oi.get("op")
        if op not in OPS:
            raise AutomationError("Choose how the variable is compared: is, is not, above or below.")
        self._need_var(scope, name, rid)
        v = self.data.get("" if scope == "shared" else rid, name)
        if v and op in ("above", "below") and v["type"] not in ("number", "time"):
            raise AutomationError("Above and below compare numbers and times.")
        if v:
            try:
                value = coerce(v["type"], oi.get("value"))
            except DataError as e:
                raise AutomationError(str(e))
        else:
            value = clean_text(oi.get("value"), 60)
        return {"var": name, "scope": scope, "op": op, "value": value}

    @staticmethod
    def _clean_params(p):
        """The parameters a rule keeps for an action: plain values only, texts cut."""
        if not isinstance(p, dict):
            return {}
        out = {}
        for k, v in list(p.items())[:16]:
            if isinstance(k, str) and isinstance(v, (str, int, float, bool)) and v != "":
                out[k[:24]] = v[:500] if isinstance(v, str) else v
        return out

    def _action_problem(self, plugin, action, params):
        """None when this plugin may run the action with these parameters now; else the plain reason (rfblur answers)."""
        try:
            return self.ctx.action_problem(plugin, action, params)
        except Exception as e:                           # no actions:run permission (or a rfblur without actions)
            return "Running actions is not allowed for Automation (%s)." % (str(e)[:100] or e.__class__.__name__)

    def actions_allowed(self):
        """The actions an administrator allowed Automation to run, for the rule editor: [] when none or not permitted."""
        try:
            return self.ctx.actions_allowed()
        except Exception:
            return []

    def save(self, body, by=""):
        """Take the whole of rules, areas or notification addresses, whichever are given."""
        with self._conf_lock:
            out = self._save(body, by)
        self._want()
        return out

    def _save(self, body, by=""):
        c = self.conf()
        if "areas" in body:
            areas = []
            for a in (body["areas"] or [])[:MAX_AREAS]:
                try:
                    lat, lon, r = float(a["lat"]), float(a["lon"]), float(a["radius_m"])
                except (KeyError, TypeError, ValueError):
                    raise AutomationError("An area needs a center and a radius.")
                name = str(a.get("name") or "").strip()[:40]
                if not name or abs(lat) > 90 or abs(lon) > 180 or not 20 <= r <= 500000:
                    raise AutomationError("An area needs a name, a position, and a radius from 20 m to 500 km.")
                areas.append({"id": re.sub(r"[^A-Za-z0-9_-]", "", str(a.get("id") or ""))[:24] or "a" + secrets.token_hex(6), "name": name, "lat": lat, "lon": lon, "radius_m": round(r)})
            c["areas"] = areas
            self._inside = {}
        if "notify" in body:
            old, out = {n["id"]: n for n in c["notify"]}, []
            for n in (body["notify"] or [])[:MAX_NOTIFY]:
                nid, name, url = str(n.get("id") or ""), str(n.get("name") or "").strip()[:40], str(n.get("url") or "").strip()
                if not name:
                    raise AutomationError("Enter a name for the notification address.")
                if url:
                    if not re.match(r"^[a-z][a-z0-9+]{1,20}://\S+$", url) or len(url) > 600:
                        raise AutomationError("A notification address looks like service://... (see the Apprise list of services).")
                    sealed = self.ctx.seal(url)
                elif nid in old:
                    sealed = old[nid]["url"]            # kept as it was: the page never gets an address back
                else:
                    raise AutomationError("Enter the notification address.")
                out.append({"id": re.sub(r"[^A-Za-z0-9_-]", "", nid)[:24] or "n" + secrets.token_hex(6), "name": name, "url": sealed})
            c["notify"] = out
        if "rules" in body:
            c["rules"] = [self._rule(r, c["areas"], c["notify"]) for r in (body["rules"] or [])[:MAX_RULES]]
            seen = set()
            for r in c["rules"]:                        # each rule rests by its own identifier, so no two may share one
                if r["id"] in seen:
                    r["id"] = "r" + secrets.token_hex(6)
                seen.add(r["id"])
            words = [r["when"]["command"] for r in c["rules"] if r["on"] and r["when"]["type"] == "command"]
            for word in words:
                if words.count(word) > 1:
                    raise AutomationError("Two rules answer !%s: a command has one rule." % word)
        else:                                           # an area or an address that went away takes its rules' switch with it
            areas, notes = {a["id"] for a in c["areas"]}, {n["id"] for n in c["notify"]}
            for r in c["rules"]:
                if (r["when"].get("area") and r["when"]["area"] not in areas) or (r["then"].get("to") and r["then"]["to"] not in notes):
                    r["on"] = False
        if "rules" in body:                             # a word that another plugin holds is refused now, in plain words, and nothing is saved
            before = self.conf()["rules"]
            bad = self._sync_commands(c["rules"])
            if bad:
                self._sync_commands(before)
                raise AutomationError(next(iter(bad.values())))
            self.data.drop_rules({r["id"] for r in c["rules"]}, by)
        self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))
        self._sync_variables()
        return self.view()

    # ---- what happens
    def _on_event(self, radio_id, kind, data):
        if self._loop is None or self._known is None or not isinstance(data, dict):
            return
        new = False
        if kind == "node" and radio_id and data.get("node_id"):         # kept up even while the plugin is off, so switching it on greets nobody twice
            new = (radio_id, data["node_id"]) not in self._known
            self._known.add((radio_id, data["node_id"]))
        if not self.running:
            return
        try:
            if kind == "message":
                self._message(radio_id, data)
            elif kind == "node" and radio_id:
                self._node(radio_id, data, new)
            elif kind == "alert":
                if str(data.get("key") or "").startswith("plugin|automation|"):
                    return                                  # an alert one of these rules raised is not the server's: a rule would notify of another rule's alert
                self._match("alert", data.get("radio"), {"node": "", "id": data.get("node_id") or "", "text": "%s: %s" % (data.get("title"), data.get("text"))}, alert=True)
            elif kind == "alert_changed":                   # the one alert record: a new alert rfblur lets this plugin read (its kind, and a group's only when the group may be read)
                a = data.get("alert") if data.get("what") == "raised" else None
                if not isinstance(a, dict) or a.get("plugin") == "automation":
                    return                                  # an update, a cancel or an end is not a new alert; never one of this plugin's own
                self._match("alert", None, {"node": "", "id": "", "text": "%s: %s" % (a.get("title"), a.get("text") or "")}, alert=True)
        except Exception:
            pass

    def _name(self, radio_id, node_id):
        n = next((x for x in self.ctx.nodes(radio_id) if x["node_id"] == node_id), None) if node_id else None
        return (n and (n.get("nickname") or n.get("long_name") or n.get("short_name"))) or node_id or ""

    def _message(self, radio_id, m):
        text = (m.get("text") or "").strip()
        if m.get("direction") != "rx" or m.get("emoji") or m.get("relay") or not text or NOT_OURS.match(text) or not m.get("from_id"):
            return
        if not self._rules("message", radio_id):
            return                                      # no rule for it: the server is asked nothing (on a busy mesh every question is a wait)
        if m["from_id"] in self._mine():
            return                                      # sent by another radio of this server: two radios on one mesh would answer each other
        self._match("message", radio_id, {"node": m.get("from_name") or self._name(radio_id, m["from_id"]), "id": m["from_id"], "text": text}, message=m)

    def _node(self, radio_id, n, new=False):
        key, nid = (radio_id, n.get("node_id")), n.get("node_id")
        if not nid:
            return
        facts = {"node": n.get("nickname") or n.get("long_name") or n.get("short_name") or nid, "id": nid, "text": "", "ours": bool(n.get("owned") or n.get("team"))}
        if new:
            self._match("new_node", radio_id, facts)
        b = n.get("battery")
        if b is not None:
            for r in self._rules("battery", radio_id, nid):
                k, below = (r["id"],) + key, r["when"]["below"]
                if b <= below:                          # low: said once, until the level is back a few points above (a level going 20, 21, 20... is one event)
                    if not self._battery.get(k):
                        self._battery[k] = True
                        self._fire(r, radio_id, dict(facts, battery="%d%%" % round(b)))
                elif b >= below + BATTERY_REARM:
                    self._battery[k] = False
        if n.get("lat") is not None and n.get("lon") is not None:
            for a in self.conf()["areas"]:
                d, was = meters(n["lat"], n["lon"], a["lat"], a["lon"]), self._inside.get((key, a["id"]))
                # a position wandering across the edge is not coming and going: between the radius and the band past it, nothing changes
                inside = True if d <= a["radius_m"] else False if (was is None or d > a["radius_m"] + max(AREA_BAND[0], AREA_BAND[1] * a["radius_m"])) else was
                self._inside[(key, a["id"])] = inside
                if was is None or was == inside:
                    continue                            # the first position only says where it is; a change is the event
                for r in self._rules("enter" if inside else "leave", radio_id, nid):
                    if r["when"]["area"] == a["id"]:
                        self._fire(r, radio_id, dict(facts, area=a["name"]))

    def _rules(self, kind, radio_id, node_id=None):
        return [r for r in self.conf()["rules"] if r["on"] and r["when"]["type"] == kind and (not r["when"].get("radio") or r["when"]["radio"] == radio_id)
                and (node_id is None or not r["when"].get("node") or r["when"]["node"] == node_id)]

    # ---- readings (temperature, voltage...): asked for once a minute, as they come with no event of their own
    async def _read_loop(self):
        while self.running:
            self._tick()
            await asyncio.sleep(READ_EVERY_S)

    def _tick(self):
        """What is done once a minute."""
        try:
            self.read_once()
        except Exception:
            pass
        try:
            self._sync_commands()                      # the words are asked for again each minute: one that was refused or taken may be free now, and one taken away is seen
        except Exception:
            pass

    def read_once(self, now=None):
        """Look at the readings that came in since the last look, for the reading rules; a rule fires when a node's
        reading crosses its value (the first reading heard counts as a crossing when it is already past it)."""
        rules = [r for r in self.conf()["rules"] if r["on"] and r["when"]["type"] == "reading"]
        if not rules or "metrics:read" not in " ".join(self.ctx.granted()):
            return
        since, self._read_since = self._read_since, (now or time.time())
        rows = sorted(self.ctx.metrics_latest(since=since), key=lambda x: x["t"])
        names = {}
        for row in rows:
            for r in rules:
                w = r["when"]
                if row["key"] != w["key"] or (w.get("radio") and w["radio"] != row["radio_id"]) or (w.get("node") and w["node"] != row["node_id"]):
                    continue
                m = abs(w["value"]) * READING_REARM     # back by this much before a new crossing counts (a reading going 25.1, 24.9, 25.1... is one event)
                past = (lambda v: v < w["value"]) if w["op"] == "below" else (lambda v: v > w["value"])
                back = (lambda v: v >= w["value"] + m) if w["op"] == "below" else (lambda v: v <= w["value"] - m)
                k = (r["id"], row["radio_id"], row["node_id"])
                was = self._readings.get(k)
                if back(row["value"]):
                    self._readings[k] = False
                elif past(row["value"]):
                    self._readings[k] = True
                if past(row["value"]) and not was:
                    if row["radio_id"] not in names:
                        try:
                            names[row["radio_id"]] = {n["node_id"]: n for n in self.ctx.nodes(row["radio_id"])}
                        except Exception:
                            names[row["radio_id"]] = {}
                    n = names[row["radio_id"]].get(row["node_id"]) or {}
                    facts = {"node": n.get("nickname") or n.get("long_name") or n.get("short_name") or row["node_id"], "id": row["node_id"], "text": "",
                             "ours": bool(n.get("owned") or n.get("team")), "value": ("%g" % round(row["value"], 2))}
                    self._fire(r, row["radio_id"], facts)

    # ---- services for other plugins (those that list automation in their manifest's uses)
    def areas(self):
        return self.conf()["areas"]

    def add_area(self, name, lat, lon, radius_m):
        """Add one area; returns it (with its identifier)."""
        with self._conf_lock:
            c = self.conf()
            if len(c["areas"]) >= MAX_AREAS:
                raise AutomationError("There are already %d areas, the most there may be." % MAX_AREAS)
            before = {a["id"] for a in c["areas"]}
            out = self.save({"areas": c["areas"] + [{"name": name, "lat": lat, "lon": lon, "radius_m": radius_m}]})
        return next(a for a in out["areas"] if a["id"] not in before)

    def add_rules(self, rules, by=""):
        """Add rules made ready by another plugin (each checked as one made on the page); returns their identifiers."""
        for r in (rules or [])[:10]:                       # another plugin may not make a rule that runs an action: only an administrator, on Automation's page
            if isinstance(r, dict) and isinstance(r.get("then"), dict) and r["then"].get("type") == "action":
                raise AutomationError("A rule that runs an action can only be made by an administrator on Automation's own page.")
        with self._conf_lock:
            c = self.conf()
            made = [self._rule(dict(r, id=""), c["areas"], c["notify"]) for r in (rules or [])[:10]]
            if len(c["rules"]) + len(made) > MAX_RULES:
                raise AutomationError("There may be at most %d rules, and there are already %d." % (MAX_RULES, len(c["rules"])))
            c["rules"] += made
            self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('conf', ?)", (json.dumps(c),))
        self.ctx.audit("automation rules added: " + ", ".join(r["name"] for r in made), by or None)
        return [r["id"] for r in made]

    def addresses(self):
        return [{"id": n["id"], "name": n["name"]} for n in self.conf()["notify"]]

    async def notify(self, to, title, text):
        """Send one notification outside, to an address by its identifier. True when the service took it."""
        dest = next((n for n in self.conf()["notify"] if n["id"] == to), None)
        if not dest or self.ctx.dark():
            return False
        return bool(await asyncio.get_running_loop().run_in_executor(None, self._notify, self.ctx.unseal(dest["url"]), str(title)[:80], str(text)[:500]))

    def _matcher(self, w):
        key = (w.get("match") or "text", w.get("contains") or "")
        cache = self.__dict__.setdefault("_matchers", {})
        if key not in cache:
            if len(cache) > 500:
                cache.clear()
            try:
                cache[key] = Matcher(*key)
            except MatchError:
                cache[key] = Matcher("text", key[1])       # saved before the check: matched as plain text
        return cache[key]

    def _match(self, kind, radio_id, facts, message=None, alert=False):
        for r in self._rules(kind, radio_id):
            w = r["when"]
            if message is not None:
                direct = bool(message.get("peer"))
                if (w["where"] == "direct" and not direct) or (w["where"] == "channel" and (direct or message.get("channel") != w.get("channel"))):
                    continue
                caps = self._matcher(w).match(facts["text"])
                if caps is None:
                    continue
                if caps:                                # what a pattern captured: {match}, {1}…, its named groups
                    facts = dict(facts, _caps=caps)
                if w["sender"] and w["sender"].lower() not in ("%s %s" % (facts["node"], facts["id"])).lower():
                    continue
            if alert and r["then"]["type"] == "alert":
                continue                                # an alert that raises an alert would never end
            self._fire(r, radio_id, facts, message)

    def _fire(self, r, radio_id, facts, message=None, depth=None):
        depth = DEPTH.get() if depth is None else depth
        if not self._gates(r, facts) or not self._rested(r, radio_id, facts):
            return
        self._go(r, radio_id, facts, message, depth)

    def _gates(self, r, facts):
        """The conditions of a rule besides its trigger: our own nodes only, a list the sender must be in (or not), a variable that must have a value."""
        w = r["when"]
        if w.get("who") == "ours" and w["type"] not in ("message", "command") and not facts.get("ours", True):
            return False
        il = w.get("in_list")
        if il and (not self.data.one(il["name"]) or self.data.has(il["name"], facts.get("id")) != (il["mode"] == "in")):
            return False                                # a list that is gone matches no one, whichever way the rule asks
        oi = w.get("only_if")
        if oi:
            v = self.data.get("" if oi["scope"] == "shared" else r["id"], oi["var"])
            if not v or not compare(v["type"], v["value"], oi["op"], oi["value"]):
                return False
        return True

    def _rested(self, r, radio_id, facts):
        """True, and the rule is counted as fired, when it is not resting for this sender (or at all) and has not used its burst."""
        now, rest = time.time(), max(COMMAND_MIN_REST_S if r["when"]["type"] == "command" else MIN_REST_S, r["rest_s"])
        # a rule about nodes or messages rests per node (per sender), so a second node's event inside the rest is not
        # lost while the same node cannot set it off again (two people range testing at once are both answered); on top,
        # the rule as a whole fires at most RULE_BURST times within its rest (a rule about every node cannot burst when
        # many nodes move or write at once). Alert rules rest as a whole.
        per_node = (r["when"]["type"] in PER_NODE or r["when"]["type"] == "message") and facts.get("id")
        key = (r["id"], radio_id, facts["id"]) if per_node else r["id"]
        if now - self._fired.get(key, 0) < rest:
            return False
        recent = [t for t in self._burst.get(r["id"], ()) if now - t < rest]
        if len(recent) >= (RULE_BURST if per_node else 1):
            self._burst[r["id"]] = recent
            return False
        self._fired[key], self._burst[r["id"]] = now, recent + [now]
        if len(self._fired) > 5000:                     # forget rests long over (one entry per rule and node)
            self._fired = {k: t for k, t in self._fired.items() if now - t < 86400}
        return True

    def _go(self, r, radio_id, facts, message, depth):
        words = {k: v for k, v in dict(facts, time=time.strftime("%H:%M")).items() if k not in ("ours", "_caps") and v not in (None, "")}
        template, mid = r["then"]["text"], (message or {}).get("id")
        caps = facts.get("_caps") or {}

        def caps_fill(v):
            return re.sub(r"[{<](\w+)[}>]", lambda m: defang(str(caps[m.group(1)])[:120]) if m.group(1) in caps else m.group(0), v) if caps else v
        if caps:                                        # a pattern's captures are this rule's own: put in here, before the shared list (what came from the air is never read as a variable again)
            template = re.sub(r"[{<](\w+)[}>]", lambda m: defang(str(caps[m.group(1)])[:120]) if m.group(1) in caps else m.group(0), template)
        def go():
            self._finish(r, radio_id, facts, message, words, template, mid, caps, caps_fill, depth)
        try:
            asyncio.get_running_loop()                  # on the server's loop: the variables other plugins add are asked in a worker, never here
            ctx = contextvars.copy_context()
            self._loop.run_in_executor(None, lambda: ctx.run(go))
        except RuntimeError:
            go()

    def _finish(self, r, radio_id, facts, message, words, template, mid, caps, caps_fill, depth):
        def fill(template, most=200):
            try:
                # the one list of variables every message uses (Help, Variables in messages); what the rule itself knows goes first
                return self.ctx.fill(self._vars_fill(template, r["id"]), radio=radio_id or None, node=facts.get("id") or None, message=mid if isinstance(mid, int) else None, given=words)["text"][:most]
            except Exception:
                # a rfblur without that list: the few this plugin always had
                words["radio"] = radio_id or ""
                return re.sub(r"\{(\w+)\}", lambda m: str(words.get(m.group(1), m.group(0))), template)[:most]
        text, params = fill(template), None
        if r["then"]["type"] == "action":                # variables such as {node} in the text parameters of an action
            params = {k: (fill(caps_fill(v), 500) if isinstance(v, str) else v) for k, v in r["then"].get("params", {}).items()}
        self._loop.call_soon_threadsafe(lambda: self._loop.create_task(self._deep(depth, self._do(r, radio_id, text, message, params))))

    async def _deep(self, depth, coro):
        DEPTH.set(depth)                                # this task's own copy of the context: the step and any action it starts count from here
        return await coro

    def _note(self, rule, what):
        self.log.append({"t": time.time(), "rule": rule["name"], "what": what})
        del self.log[:-200]

    async def _run_action(self, r, params):
        """Run the rule's action through rfblur, which holds the allow-list, the limits and the dark rule. Checked first:
        it must still exist, still be allowed, its parameters still valid; else the rule does nothing and says why."""
        t = r["then"]
        why = self._action_problem(t["plugin"], t["action"], params)
        if why:
            return self._note(r, "not done: " + why)
        out = await self.ctx.run_action(t["plugin"], t["action"], params, by=r["name"])
        if out.get("ok"):
            return self._note(r, "action %s.%s run" % (t["plugin"], t["action"]))
        return self._note(r, "action %s.%s failed: %s" % (t["plugin"], t["action"], str(out.get("error") or "")[:100]))

    def _apply(self, r, value, source=None):
        """A rule's step that keeps something: set a variable, add to or remove from a list. source: (the sender's id, the radio) of a change made from
        the air, named in the record. (True or False, a few words for the log.)"""
        t = r["then"]
        air = bool(source)
        by = "rule %s%s" % (r["name"], " from %s on %s" % (str(source[0])[:40], str(source[1])[:20]) if source else "")
        try:
            if t["type"] == "set":
                v = self.data.set("" if t["scope"] == "shared" else r["id"], t["var"], value, by, air)
                return True, "variable %s is now %s" % (t["var"], v[:40])
            if t["type"] == "list_add":
                return True, self.data.add(t["list"], value, by, air)
            return True, self.data.remove(t["list"], value, by, air)
        except DataError as e:
            return False, "not done: %s" % e

    # ---- variables: {my.name} (this rule's) and {automation.name} (shared), in a rule's own text and, for the shared ones, in any text rfblur fills in
    def _vars_fill(self, text, rid):
        if "." not in text:
            return text
        have = {(v["scope"], v["name"]): v["value"] for v in self.data.variables() if v["scope"] in ("", rid)}

        def one(m):
            v = have.get(("" if m.group(1).lower() == "automation" else rid, m.group(2).lower()))
            return defang(v) if v is not None else ""      # a variable that is not there is nothing, never left as written
        return VAR_WORD.sub(one, text)

    def _var_value(self, name):
        """A shared variable's value for rfblur's list of variables. What someone on the radio wrote goes out with { } < > made harmless and marked."""
        v = self.data.get("", name)
        if not v or v["value"] == "":
            return {}
        return {"value": defang(v["value"]), "air": True} if v.get("air") else {"value": v["value"]}

    def _sync_variables(self):
        """The shared variables are added to rfblur's one list of variables (core.variable), so any text can use {automation.name}; one that was deleted is withdrawn."""
        shared = {v["name"]: v for v in self.data.variables() if not v["scope"]}
        for name in sorted(self._var_names - set(shared)):
            try:
                self.ctx.unextend("core.variable", name)
            except Exception:
                pass
            self._var_names.discard(name)
        for name, v in shared.items():
            try:
                self.ctx.extend("core.variable", name, (lambda a, n=name: self._var_value(n)), about="A %s that Automation keeps: set by its rules or on its page." % {"bool": "yes or no", "time": "time"}.get(v["type"], v["type"]))
                self._var_names.add(name)
            except Exception:                               # not allowed to add variables, or a rfblur without them: the rules' own texts still fill them
                pass

    # ---- bot commands: one rule answers one !word. rfblur keeps the one list of words (so two plugins cannot answer one), the places where commands
    # are answered, the limits on each sender, each radio and all together, dark, and sends the reply as this plugin, as an automatic send.
    @staticmethod
    def _meta(r):
        return (r["when"]["help"], r["when"].get("usage", ""))

    def _sync_commands(self, rules=None):
        """Make rfblur's list of commands what the rules say now. Returns {word: why} for the words rfblur refused (another plugin holds it)."""
        rules = self.conf()["rules"] if rules is None else rules
        want = {r["when"]["command"]: r for r in rules if r["on"] and r["when"]["type"] == "command"}
        for word in list(self._cmd):
            if word not in want or self._cmd[word] != self._meta(want[word]):
                try:
                    self.ctx.unextend("core.command", word)
                except Exception:
                    pass
                self._cmd.pop(word, None)
        state, refused = {}, {}
        for word, r in want.items():
            help_, usage = self._meta(r)
            try:
                ok = self.ctx.extend("core.command", word, (lambda a, w=word: self._command(w, a)), help=help_, **({"usage": usage} if usage else {}))
                self._cmd[word] = (help_, usage)
                state[word] = "in force" if ok else "waiting: rfblur does not let Automation answer commands yet. An administrator allows it in the Plugin manager."
            except ValueError as e:
                self._cmd.pop(word, None)
                state[word] = refused[word] = str(e)[:300]
            except Exception as e:                           # no permission to add commands, or a rfblur without them
                state[word] = "not in force: %s" % (str(e)[:200] or e.__class__.__name__)
        self._cmd_state = state
        return refused

    def _may(self, r, radio_id, who):
        """Whether this sender may use the command: everyone, a list of node ids, or our own nodes and team members. (The id is what the radio says,
        not proof of who sent it.)"""
        a = r["when"].get("allow") or {"mode": "all"}
        if a["mode"] == "all":
            return True
        if a["mode"] == "group":
            return False                                     # never matches (refused at save; an old rule that kept it answers nobody)
        if a["mode"] == "list":
            return self.data.has(a.get("list"), who)
        n = next((x for x in self.ctx.nodes(radio_id) if x["node_id"] == who), None)
        return bool(n and (n.get("owned") or n.get("team")))

    def _command(self, word, args):
        """rfblur calls this when someone sends !word (in a worker thread): {"reply": text} to send back to that person alone, or {}."""
        try:
            return self._command_run(word, args if isinstance(args, dict) else {}) or {}
        except Exception:
            return {}

    def _command_run(self, word, a):
        if not self.running or self.ctx.dark():
            return {}
        r = next((x for x in self.conf()["rules"] if x["on"] and x["when"]["type"] == "command" and x["when"]["command"] == word), None)
        if r is None:
            return {}
        w, radio, who = r["when"], str(a.get("radio") or ""), str(a.get("from_id") or "")
        if not who or who in self._mine() or (w.get("radio") and w["radio"] != radio):
            return {}
        via = a.get("via")
        if (w["where"] == "direct" and via != "direct") or (w["where"] == "channel" and (via == "direct" or a.get("channel") != w.get("channel"))):
            return {}
        if not self._may(r, radio, who):
            return {}
        facts = {"node": clean_text(a.get("from_name"), 80) or self._name(radio, who), "id": who, "text": clean_text(a.get("args"), 200)}
        if not self._gates(r, facts) or not self._rested(r, radio, facts):
            return {}
        t = r["then"]
        if t["type"] not in ("reply", "set", "list_add", "list_remove"):
            self._go(r, radio, facts, None, DEPTH.get())     # a send, an alert, a notification or a step another plugin adds: as for any rule
            return {"acted": True}                           # rfblur counts it toward the same limits as a reply
        words = {k: v for k, v in dict(facts, time=time.strftime("%H:%M")).items() if v not in (None, "")}

        def fill(text):
            return self.ctx.fill(self._vars_fill(text, r["id"]), radio=radio or None, node=who, given=words)["text"][:200]
        if t["type"] == "reply":
            self._note(r, "answered !%s" % word)
            return {"reply": fill(t["text"])}
        ok, note = self._apply(r, fill(t["text"]), (who, radio))
        self._note(r, note)
        out = {"reply": fill(t["reply"])} if ok and t.get("reply") else {}
        return dict(out, acted=True) if ok and not out else out

    async def _do(self, r, radio_id, text, message, params=None):
        t = r["then"]
        try:
            if t["type"] in ("set", "list_add", "list_remove"):
                src = (message or {}).get("from_id")
                return self._note(r, self._apply(r, text, (src, radio_id) if src and r["when"]["type"] == "message" else None)[1])
            if t["type"] == "alert":
                try:                                        # the one alert record: one alert for each firing of a rule (its key is the rule and the firing), so each is listed, kept and ended on its own
                    self.ctx.alert_raise("rule", "%s-%s" % (r["id"], secrets.token_hex(4)), severity="warning", title=str(r["name"])[:80], text=str(text)[:500])
                except Exception as e:
                    return self._note(r, "alert not shown: %s" % (str(e) or "refused")[:120])
                return self._note(r, "alert shown")
            if t["type"] == "action":                    # rfblur decides about dark (only actions that never send more may run) and every limit
                return await self._run_action(r, params if params is not None else t.get("params", {}))
            if t["type"] == "ext":                       # another plugin's step may send, change data or use the network: never while dark
                if self.ctx.dark():
                    return self._note(r, "not done: rfblur is dark")
                return await self._ext_step(r, text)
            if self.ctx.dark():
                return self._note(r, "not done: rfblur is dark")
            if t["type"] == "reply":
                await self.ctx.send(radio_id, text, peer=message["from_id"])
                return self._note(r, "answered %s" % (message.get("from_name") or message["from_id"]))
            if t["type"] == "send":
                if not t.get("peer"):
                    self._channel_ok(t["radio"], t["channel"])          # the channel may have been made open since the rule was saved
                await self.ctx.send(t["radio"], text, channel=t.get("channel") or 0, peer=t.get("peer"))
                return self._note(r, "message sent")
            if t["type"] == "notify":
                dest = next((n for n in self.conf()["notify"] if n["id"] == t["to"]), None)
                if not dest:
                    return self._note(r, "not done: the notification address is gone")
                ok = await self._loop.run_in_executor(None, self._notify, self.ctx.unseal(dest["url"]), r["name"], text)
                return self._note(r, "notification sent to %s" % dest["name"] if ok else "the notification to %s was not accepted" % dest["name"])
        except Exception as e:
            self._note(r, "not done: %s" % (str(e)[:120] or e.__class__.__name__))

    def _notify(self, url, title, text):
        if self._notifier:
            return self._notifier(url, title, text)
        import apprise
        a = apprise.Apprise()
        if not a.add(url):
            return False
        with self.ctx.routed():                         # its connections are opened by rfblur, as network:connect allows
            return bool(a.notify(title="rfblur: " + title, body=text))

    async def test_notify(self, nid):
        dest = next((n for n in self.conf()["notify"] if n["id"] == nid), None)
        if not dest:
            raise AutomationError("That notification address no longer exists.")
        if self.ctx.dark():
            raise AutomationError("rfblur is dark: nothing is sent outside.")
        try:
            ok = await asyncio.get_running_loop().run_in_executor(None, self._notify, self.ctx.unseal(dest["url"]), "test", "This is a test notification from rfblur.")
        except ImportError:
            raise AutomationError("Notifications need the apprise package on the server (pip install apprise).")
        if not ok:
            raise AutomationError("The service did not accept the notification. Check the address.")
        return {"ok": True}


def setup(ctx):
    admin = ctx.need("admin")
    a = Automation(ctx)
    ctx.automation = a                                # for tests
    ctx.on_start(a.start)
    ctx.on_stop(a.stop)
    ctx.offer("areas", lambda: a.areas())
    ctx.offer("add_area", lambda name, lat, lon, radius_m: a.add_area(name, lat, lon, radius_m))
    ctx.offer("add_rules", lambda rules, by="": a.add_rules(rules, by))
    ctx.offer("addresses", lambda: a.addresses())
    ctx.offer("notify", lambda to, title, text: a.notify(to, title, text))

    @ctx.router.get("/api/automation")
    def view(who=admin):
        """Rules, areas, notification addresses (names only), the last things done, and what the page may choose from."""
        return a.view()

    @ctx.router.get("/api/automation/actions")
    def actions(who=admin):
        """The actions of other plugins that an administrator allowed Automation to run: what a rule's "Run an action" offers."""
        return a.actions_allowed()

    @ctx.router.put("/api/automation")
    def change(body: dict = Body(...), who=admin):
        """Replace the rules, the areas or the notification addresses, whichever are given."""
        try:
            out = a.save(body, who.get("name") or "")
        except AutomationError as e:
            raise HTTPException(400, str(e))
        ctx.audit("automation changed: " + ", ".join(k for k in ("rules", "areas", "notify") if k in body), who.get("name"))
        return out

    @ctx.router.put("/api/automation/variables")
    def change_vars(body: dict = Body(...), who=admin):
        """Replace the variables: {vars: [{name, scope ("" for shared, or a rule's id), type text|number|bool|time, value}]}. Every change is recorded."""
        try:
            a.data.save_variables(body.get("vars"), {r["id"] for r in a.conf()["rules"]}, who.get("name") or "")
        except DataError as e:
            raise HTTPException(400, str(e))
        a._sync_variables()
        return a.view()

    @ctx.router.put("/api/automation/lists")
    def change_lists(body: dict = Body(...), who=admin):
        """Replace the lists: {lists: [{name, kind node|text, items: [...]}]}. Every change is recorded."""
        try:
            a.data.save_lists(body.get("lists"), who.get("name") or "")
        except DataError as e:
            raise HTTPException(400, str(e))
        return a.view()

    @ctx.router.post("/api/automation/match-test")
    def match_test(body: dict = Body(...), who=admin):
        """Try "Containing" on a sample message: {match: text|words|regex, contains, text} -> {matched, captures} or {error}."""
        try:
            caps = Matcher(body.get("match") if body.get("match") in MATCH_MODES else "text", str(body.get("contains") or "")[:200]).match(str(body.get("text") or "")[:2000])
        except MatchError as e:
            return {"error": str(e)}
        return {"matched": caps is not None, "captures": caps or {}}

    @ctx.router.post("/api/automation/notify/{nid}/test")
    async def test(nid: str, who=admin):
        """Send a test notification to one address."""
        try:
            return await a.test_notify(nid)
        except AutomationError as e:
            raise HTTPException(400, str(e))
