"""TASKS-501/502: shared fakes for the chat rights-and-confirmation tests.

``World`` patches the conftest frappe fake with:
- ``has_permission`` answering from a rights table per (doctype, ptype,
  name): a missing document throws "not found" and queues it, as Frappe does;
  ``doc=None`` asks the DocType level (``doctype_rights``);
- a dict-backed ``frappe.cache()``;
- ``get_doc`` / ``new_doc`` returning recording fake documents;
- ``get_roles``.
Every write (insert, submit, cancel, save, delete, set_value, db_set) is
recorded in ``world.writes`` as (action, doctype, name, kwargs).
DB-free, no network.
"""

import json
import sys
import types
from unittest.mock import MagicMock

AUTHOR = "author@example.invalid"
OTHER = "other@example.invalid"


class FakeCache:
    def __init__(self):
        self.data = {}

    def get_value(self, key, *a, **k):
        return self.data.get(key)

    def set_value(self, key, value, expires_in_sec=None, *a, **k):
        self.data[key] = value

    def delete_value(self, key, *a, **k):
        self.data.pop(key, None)

    # TASKS-511 F7: the raw redis calls of RedisWrapper (one SET NX)
    def make_key(self, key, *a, **k):
        return f"site|{key}"

    def set(self, name, value, ex=None, nx=False, *a, **k):
        if nx and name in self.data:
            return None
        self.data[name] = value
        return True


class FakeDoc:
    def __init__(self, world, doctype, name=None, **fields):
        object.__setattr__(self, "_world", world)
        object.__setattr__(self, "_fields", {"doctype": doctype, "name": name, "docstatus": 0})
        self._fields.update(fields)
        object.__setattr__(self, "_new", name is None)

    def __getattr__(self, key):
        f = object.__getattribute__(self, "_fields")
        if key in f:
            return f[key]
        if key.startswith("__"):
            raise AttributeError(key)
        return None

    def __setattr__(self, key, value):
        self._fields[key] = value

    def get(self, key, default=None):
        return self._fields.get(key, default)

    def append(self, table, row):
        self._fields.setdefault(table, []).append(types.SimpleNamespace(**row))

    def is_new(self):
        return self._new

    def _rec(self, action, kw):
        self._world.writes.append((action, self.doctype, self.name, dict(kw)))

    def insert(self, *a, **kw):
        if self._world.fail_on.get("insert"):
            raise self._world.fail_on["insert"]
        if self.name is None:
            self.name = f"NEW-{self.doctype.replace(' ', '-').upper()}-{len(self._world.writes) + 1}"
        object.__setattr__(self, "_new", False)
        self._rec("insert", kw)
        return self

    def save(self, *a, **kw):
        self._rec("save", kw)
        object.__setattr__(self, "_new", False)
        return self

    def submit(self, *a, **kw):
        self._rec("submit", kw)
        self.docstatus = 1
        return self

    def cancel(self, *a, **kw):
        self._rec("cancel", kw)
        self.docstatus = 2
        return self

    def delete(self, *a, **kw):
        self._rec("delete", kw)

    def db_set(self, *a, **kw):
        self._rec("db_set", {"args": a, **kw})

    def reload(self):
        return self


class World:
    def __init__(self, monkeypatch, existing=None, rights=None, doctype_rights=None, roles=None, docs=None):
        import frappe

        self.frappe = frappe
        self.existing = set(existing or [])  # (doctype, name)
        self.rights = set(rights or [])  # (doctype, ptype, name)
        self.doctype_rights = set(doctype_rights or [])  # (doctype, ptype)
        self.roles = list(roles if roles is not None else ["AI Agent User"])
        self.docs = dict(docs or {})  # (doctype, name) -> fields
        self.writes = []
        self.loaded = []
        self.checks = []
        self.fail_on = {}
        self.cache = FakeCache()
        self.local = types.SimpleNamespace(message_log=[], site="site.invalid", flags=types.SimpleNamespace())
        m = monkeypatch
        m.setattr(frappe, "local", self.local, raising=False)
        m.setattr(frappe, "has_permission", MagicMock(side_effect=self._has_permission), raising=False)
        m.setattr(frappe, "cache", MagicMock(return_value=self.cache), raising=False)
        m.setattr(frappe, "get_doc", MagicMock(side_effect=self._get_doc), raising=False)
        m.setattr(frappe, "new_doc", MagicMock(side_effect=lambda dt, *a, **k: FakeDoc(self, dt)), raising=False)
        m.setattr(frappe, "get_roles", MagicMock(side_effect=lambda *a, **k: list(self.roles)), raising=False)
        m.setattr(frappe, "msgprint", MagicMock(side_effect=self._msgprint), raising=False)
        m.setattr(frappe, "logger", MagicMock(return_value=MagicMock()), raising=False)
        db = MagicMock(name="db")
        db.exists = MagicMock(side_effect=self._exists)
        db.get_value = MagicMock(side_effect=self._get_value)
        db.set_value = MagicMock(side_effect=lambda *a, **k: self.writes.append(("set_value", a[0] if a else None, a[1] if len(a) > 1 else None, k)))
        db.sql = MagicMock(return_value=[])
        db.commit = MagicMock()
        db.rollback = MagicMock()
        db.count = MagicMock(return_value=0)
        db.get_single_value = MagicMock(return_value=None)
        m.setattr(frappe, "db", db, raising=False)
        m.setattr(frappe, "get_all", MagicMock(return_value=[]), raising=False)
        m.setattr(frappe, "get_list", MagicMock(return_value=[]), raising=False)
        m.setattr(frappe.session, "user", AUTHOR, raising=False)
        self.db = db

    # -- frappe fakes --
    def _msgprint(self, msg, *a, **k):
        self.local.message_log.append(json.dumps({"message": msg}))

    def _has_permission(self, doctype=None, ptype="read", doc=None, user=None, **kw):
        name = getattr(doc, "name", doc)
        self.checks.append((doctype, ptype, name, user))
        if doc is None:
            return (doctype, ptype) in self.doctype_rights
        if isinstance(doc, str) and (doctype, doc) not in self.existing:
            self._msgprint(f"{doctype} {doc} not found")
            raise self.frappe.DoesNotExistError(f"{doctype} {doc} not found")
        return (doctype, ptype, name) in self.rights

    def _exists(self, doctype, name=None, *a, **k):
        if isinstance(name, str):
            return name if (doctype, name) in self.existing else None
        return None

    def _get_value(self, doctype, name=None, fieldname=None, *a, **k):
        if isinstance(name, str) and (doctype, name) in self.docs:
            fields = self.docs[(doctype, name)]
            if isinstance(fieldname, (list, tuple)):
                d = {f: fields.get(f) for f in fieldname}
                return types.SimpleNamespace(**d) if k.get("as_dict") else tuple(d.values())
            return fields.get(fieldname)
        return None

    def _get_doc(self, *args, **kw):
        if args and isinstance(args[0], dict):
            d = dict(args[0])
            return FakeDoc(self, d.pop("doctype"), None, **d)
        doctype, name = args[0], args[1] if len(args) > 1 else None
        self.loaded.append((doctype, name))
        if (doctype, name) not in self.existing:
            raise self.frappe.DoesNotExistError(f"{doctype} {name} not found")
        fields = dict(self.docs.get((doctype, name), {}))
        return FakeDoc(self, doctype, name, **fields)

    # -- helpers --
    def allow(self, doctype, ptype, name=None):
        if name is None:
            self.doctype_rights.add((doctype, ptype))
        else:
            self.existing.add((doctype, name))
            self.rights.add((doctype, ptype, name))

    def add(self, doctype, name, **fields):
        self.existing.add((doctype, name))
        self.docs[(doctype, name)] = fields


def fake_module(monkeypatch, dotted, **attrs):
    """Install a fake module (and its parents) in sys.modules."""
    parts = dotted.split(".")
    for i in range(1, len(parts) + 1):
        name = ".".join(parts[:i])
        if name not in sys.modules or i == len(parts):
            mod = types.ModuleType(name)
            monkeypatch.setitem(sys.modules, name, mod)
    mod = sys.modules[dotted]
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


# ------------------------------------------------ V1 chat entry harness ----

class V1Chat:
    """Drives ``api.agent.handle_raven_message_internal`` (the Raven Message
    hook) end to end for the author, with the settings, role and V2 switch
    stubbed and the replies recorded (TASKS-501 F3/F4/F11)."""

    def __init__(self, world, monkeypatch, v2=False):
        from raven_ai_agent.api import agent as agent_mod
        from raven_ai_agent.api import agent_role, ai_settings, pipeline_v2

        self.agent_mod = agent_mod
        self.sent = []
        self.count = 0  # TASKS-501 H2: every message gets its own name
        m = monkeypatch
        m.setattr(ai_settings, "is_enabled", lambda *a, **k: True)
        m.setattr(ai_settings, "load_settings", lambda *a, **k: None)
        m.setattr(agent_role, "user_may_chat", lambda *a, **k: True)
        m.setattr(pipeline_v2, "is_enabled", lambda *a, **k: v2)
        self.dispatched = []
        m.setattr(pipeline_v2, "dispatch", lambda **kw: self.dispatched.append(kw))
        bot = MagicMock(name="bot")
        bot.send_message.side_effect = lambda **kw: self.sent.append(kw.get("text"))
        m.setattr(agent_mod, "_answering_bot", lambda *a, **k: bot)

    def say(self, text, channel="CH-1", owner=AUTHOR):
        doc = MagicMock()
        self.count += 1
        doc.name = f"MSG-{self.count}"
        doc.text = f"<p>{text}</p>"
        doc.is_bot_message = 0
        doc.channel_id = channel
        doc.owner = owner
        before = len(self.sent)
        self.agent_mod.handle_raven_message_internal(doc, "after_insert")
        return self.sent[-1] if len(self.sent) > before else None
