"""What Automation keeps besides its rules: variables and lists.

A variable is a named value a rule can set and read. It has a type (text, number, yes/no, time), and belongs either to Automation as a whole
("shared": written {automation.name} in any rule's text, and in any text rfblur fills in when the plugin is allowed to add variables) or to
one rule ("this rule": written {my.name} in that rule's text only). A value is always kept as text in one form for its type, so what is shown
is what is compared. A list is a named set of short items (node ids, words); a rule asks whether the sender is in one, or whether a message
holds one of its words, and a rule can add to or remove from it.

Everything is bounded: sizes are below, and what a rule writes comes from the air, so it is cut, cleaned of control characters, and checked
against the variable's type before it is kept. Every change to a value or a list is recorded (the audit log and the variable's own
"changed" time and who changed it)."""
import json, math, re, threading, time, unicodedata

NAME = re.compile(r"[a-z][a-z0-9_]{0,23}")
TYPES = ("text", "number", "bool", "time")
TEXT_MAX, ITEM_MAX = 200, 100
MAX_VARS, MAX_SHARED, MAX_LISTS, MAX_ITEMS = 60, 20, 20, 200
AIR_AUDIT_PER_HOUR = 20                              # lines a change made from the air may write to the record in an hour: the rest are counted, once       # 20 shared: what rfblur lets one plugin add as variables of its own
ID_CHARS = re.compile(r"^[A-Za-z0-9!#@:._-]{1,64}$")                     # what a node or contact id looks like on any radio
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")
OPS = ("is", "is_not", "above", "below")
HOLES = {ord("{"): "(", ord("}"): ")", ord("<"): "‹", ord(">"): "›"}


class DataError(Exception):
    pass


def clean(s, most=TEXT_MAX):
    """Text kept as one plain line: control characters become spaces, and Unicode format characters (zero-width, bidi marks) are removed, so no
    look-alike item or reversed text gets in."""
    s = "".join(ch for ch in str(s if s is not None else "") if unicodedata.category(ch) != "Cf")
    return " ".join(CONTROL.sub(" ", s).split())[:most]


def defang(s):
    """A value put into a text must never be read again as a {variable}: the words of a message are not a template."""
    return str(s).translate(HOLES)


def coerce(kind, raw):
    """A value in the one form its type keeps, or DataError in plain words."""
    if kind == "text":
        return clean(raw)
    s = clean(raw, 60)
    if kind == "number":
        try:
            n = float(s)
        except ValueError:
            raise DataError("%s is not a number." % (s[:30] or "Nothing"))
        if not math.isfinite(n) or abs(n) >= 1e12:
            raise DataError("A number is between -1000000000000 and 1000000000000.")
        return format(n, ".12g")
    if kind == "bool":
        low = s.lower()
        if low in ("yes", "true", "on", "1"):
            return "yes"
        if low in ("no", "false", "off", "0"):
            return "no"
        raise DataError("%s is not yes or no." % (s[:30] or "Nothing"))
    if kind == "time":
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
        if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
            raise DataError("%s is not a time such as 07:30 (24 hours)." % (s[:30] or "Nothing"))
        return "%02d:%s" % (int(m.group(1)), m.group(2))
    raise DataError("Choose a type: text, number, yes/no or time.")


def compare(kind, have, op, want):
    """Whether a variable's value (have) is, is not, is above or is below want, as its type compares."""
    try:
        want = coerce(kind, want)
    except DataError:
        return False
    if op == "is":
        return have.lower() == want.lower()
    if op == "is_not":
        return have.lower() != want.lower()
    if kind == "number":
        a, b = float(have or 0), float(want)
    elif kind == "time":
        a, b = have, want
    else:
        return False                                    # above and below mean something for numbers and times only
    return a > b if op == "above" else a < b


class Data:
    def __init__(self, db, audit):
        self.db, self._audit, self.lock = db, audit, threading.RLock()
        self._air_lines = []                       # when changes from the air were written to the record, the last hour

    def _load(self):
        row = self.db.execute("SELECT value FROM kv WHERE key='data'").fetchone()
        d = json.loads(row[0]) if row else {}
        return {"vars": list(d.get("vars", [])), "lists": list(d.get("lists", []))}

    def _save(self, d):
        self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES ('data', ?)", (json.dumps(d),))

    def audit(self, text, by, air=False):
        """A line in the record. A change made from the air (a command's sender) writes at most AIR_AUDIT_PER_HOUR lines an hour, then one line saying so."""
        if air:
            now = time.time()
            self._air_lines = [t for t in self._air_lines if now - t < 3600]
            if len(self._air_lines) >= AIR_AUDIT_PER_HOUR:
                if len(self._air_lines) == AIR_AUDIT_PER_HOUR:
                    self._air_lines.append(now)
                    text, by = "further changes from the air are not recorded for an hour", ""
                else:
                    return
            else:
                self._air_lines.append(now)
        if by:                                       # rfblur records only the person whose call this is: who made the change (a page's person, or a rule with its sender and radio) goes in the line itself
            text = "%s (%s)" % (text[:240], by)
        try:
            self._audit(text[:300])
        except Exception:
            pass

    # ---- variables
    def variables(self):
        with self.lock:
            return self._load()["vars"]

    def get(self, scope, name):
        return next((v for v in self.variables() if v["scope"] == scope and v["name"] == name), None)

    def save_variables(self, items, rule_ids, by=""):
        """Take the whole list of variables as the page shows it: [{name, scope ("" shared, or a rule's id), type, value}]. A value that does not fit its type
        is refused with the reason; what changed is recorded. A variable keeps its value when its type is not changed and no new one is given."""
        if not isinstance(items, list):
            raise DataError("Give the list of variables.")
        with self.lock:
            d = self._load()
            old = {(v["scope"], v["name"]): v for v in d["vars"]}
            out, seen = [], set()
            for it in items[:MAX_VARS + 1]:
                if not isinstance(it, dict):
                    raise DataError("A variable has a name, a type and a value.")
                name, scope, kind = str(it.get("name") or "").strip().lower(), str(it.get("scope") or ""), str(it.get("type") or "text")
                if not NAME.fullmatch(name):
                    raise DataError("A variable's name is lower-case letters, digits and underscores, starting with a letter, 24 at most.")
                if scope and scope not in rule_ids:
                    raise DataError("The rule of the variable %s is not there." % name)
                if kind not in TYPES:
                    raise DataError("Choose a type for %s: text, number, yes/no or time." % name)
                if (scope, name) in seen:
                    raise DataError("There are two variables called %s." % name)
                seen.add((scope, name))
                prev = old.get((scope, name))
                raw = it["value"] if "value" in it and it["value"] is not None else (prev["value"] if prev and prev["type"] == kind else "")
                try:
                    value = coerce(kind, raw) if str(raw) != "" or kind == "text" else ""
                except DataError as e:
                    raise DataError("%s: %s" % (name, e))
                row = {"name": name, "scope": scope, "type": kind, "value": value, "at": prev["at"] if prev else time.time(), "by": prev["by"] if prev else by, "air": bool(prev and prev.get("air"))}
                if not prev or prev["value"] != value or prev["type"] != kind:
                    row["at"], row["by"], row["air"] = time.time(), by or "", False        # written on the page
                out.append(row)
            if len(out) > MAX_VARS or sum(1 for v in out if not v["scope"]) > MAX_SHARED:
                raise DataError("There may be %d variables, %d of them shared." % (MAX_VARS, MAX_SHARED))
            for k, v in old.items():
                if k not in seen:
                    self.audit("automation variable %s deleted" % (v["name"],), by)
            for v in out:
                p = old.get((v["scope"], v["name"]))
                if p is None:
                    self.audit("automation variable %s added: %s" % (v["name"], v["value"][:60]), by)
                elif p["value"] != v["value"] or p["type"] != v["type"]:
                    self.audit("automation variable %s changed: %s -> %s" % (v["name"], p["value"][:40], v["value"][:40]), by)
            d["vars"] = out
            self._save(d)
            return out

    def set(self, scope, name, raw, by="", air=False):
        """A rule writes a value into a variable that is already there. DataError with the reason when it is not there or the value does not fit."""
        with self.lock:
            d = self._load()
            v = next((x for x in d["vars"] if x["scope"] == scope and x["name"] == name), None)
            if v is None:
                raise DataError("There is no variable %s." % name)
            value = coerce(v["type"], raw)
            if value != v["value"]:
                self.audit("automation variable %s changed: %s -> %s" % (name, v["value"][:40], value[:40]), by, air)
                v["value"], v["at"], v["by"], v["air"] = value, time.time(), by or "", bool(air)
                self._save(d)
            return value

    def drop_rules(self, rule_ids, by=""):
        """The variables of rules that are gone go with them, and the record says so."""
        with self.lock:
            d = self._load()
            keep = [v for v in d["vars"] if not v["scope"] or v["scope"] in rule_ids]
            for v in d["vars"]:
                if v not in keep:
                    self.audit("automation variable %s deleted (its rule is gone)" % v["name"], by)
            if len(keep) != len(d["vars"]):
                d["vars"] = keep
                self._save(d)

    # ---- lists
    def lists(self):
        with self.lock:
            return self._load()["lists"]

    def one(self, name):
        return next((x for x in self.lists() if x["name"] == name), None)

    def save_lists(self, items, by=""):
        if not isinstance(items, list):
            raise DataError("Give the lists.")
        with self.lock:
            d = self._load()
            old = {x["name"]: x for x in d["lists"]}
            out, seen = [], set()
            for it in items[:MAX_LISTS + 1]:
                if not isinstance(it, dict):
                    raise DataError("A list has a name, a kind and items.")
                name, kind = str(it.get("name") or "").strip().lower(), str(it.get("kind") or "node")
                if not NAME.fullmatch(name):
                    raise DataError("A list's name is lower-case letters, digits and underscores, starting with a letter, 24 at most.")
                if kind not in ("node", "text"):
                    raise DataError("A list holds node ids or words.")
                if name in seen:
                    raise DataError("There are two lists called %s." % name)
                seen.add(name)
                raw = it.get("items")
                if isinstance(raw, str):
                    raw = raw.splitlines()
                if not isinstance(raw, list):
                    raise DataError("The items of %s are a list." % name)
                if len(raw) > MAX_ITEMS * 2:
                    raise DataError("A list holds %d items at most." % MAX_ITEMS)
                items_ = []
                for x in raw:
                    v = self._item(kind, x, name)
                    if v and v.lower() not in {i.lower() for i in items_}:
                        items_.append(v)
                if len(items_) > MAX_ITEMS:
                    raise DataError("A list holds %d items at most." % MAX_ITEMS)
                out.append({"name": name, "kind": kind, "items": items_})
            if len(out) > MAX_LISTS:
                raise DataError("There may be %d lists." % MAX_LISTS)
            for k in old:
                if k not in seen:
                    self.audit("automation list %s deleted" % k, by)
            for x in out:
                p = old.get(x["name"])
                if p is None or p["items"] != x["items"] or p["kind"] != x["kind"]:
                    self.audit("automation list %s %s: %d items" % (x["name"], "added" if p is None else "changed", len(x["items"])), by)
            d["lists"] = out
            self._save(d)
            return out

    @staticmethod
    def _item(kind, x, name=""):
        v = clean(x, ITEM_MAX)
        if kind == "node" and v and not ID_CHARS.match(v):
            raise DataError("%s is not a node id (letters, digits and ! # @ : . _ -)." % v[:30])
        return v

    def has(self, name, value):
        lst = self.one(name)
        return bool(lst) and str(value or "").lower() in {i.lower() for i in lst["items"]}

    def words_in(self, name, text):
        """Whether the text holds one of the words or phrases of a list of words, as whole words, capitals ignored."""
        lst = self.one(name)
        low = " " + re.sub(r"[^\w]+", " ", str(text or "").lower()).strip() + " "
        return bool(lst) and any(w and (" " + re.sub(r"[^\w]+", " ", w.lower()).strip() + " ") in low for w in lst["items"])

    def add(self, name, value, by="", air=False):
        """A rule adds an item (a node id is checked as one). Returns what was done, in a few words; DataError when it cannot be."""
        with self.lock:
            d = self._load()
            lst = next((x for x in d["lists"] if x["name"] == name), None)
            if lst is None:
                raise DataError("There is no list %s." % name)
            v = self._item(lst["kind"], value, name)
            if not v:
                raise DataError("There is nothing to add to %s." % name)
            if v.lower() in {i.lower() for i in lst["items"]}:
                return "already in %s" % name
            if len(lst["items"]) >= MAX_ITEMS:
                raise DataError("%s is full (%d items)." % (name, MAX_ITEMS))
            lst["items"].append(v)
            self._save(d)
            self.audit("automation list %s: added %s" % (name, v[:40]), by, air)
            return "added to %s" % name

    def remove(self, name, value, by="", air=False):
        with self.lock:
            d = self._load()
            lst = next((x for x in d["lists"] if x["name"] == name), None)
            if lst is None:
                raise DataError("There is no list %s." % name)
            v = clean(value, ITEM_MAX).lower()
            keep = [i for i in lst["items"] if i.lower() != v]
            if len(keep) == len(lst["items"]):
                return "not in %s" % name
            lst["items"] = keep
            self._save(d)
            self.audit("automation list %s: removed %s" % (name, v[:40]), by, air)
            return "removed from %s" % name
