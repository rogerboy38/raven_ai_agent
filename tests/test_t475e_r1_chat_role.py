"""TASKS-475e ruling 1: chat needs the role.

In ``api.agent.handle_raven_message_internal`` (the Raven Message
``after_insert`` hook), right after the Enabled gate: a message addressed to
the agent (``@ai``, ``@iot``, a named bot handle) whose author
(``doc.owner``) holds neither AI Agent User nor System Manager gets ONE short
bilingual "no access" reply in its channel, and nothing else: nothing routed
(no agent, no V2 dispatch, no SkillRouter), no settings load beyond the
switch, no provider, no job, no Error Log row. A System Manager passes.
Roles that cannot be read are no access. A message not addressed to the
agent reads no role and gets no reply; the switch off reads no role either.

DB-free (tests/conftest.py mocks frappe); every agent, router and provider
is a stub and no test opens a socket.
"""

from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import pytest

CHAT_REFUSAL = (
    "You do not have access to the AI agent (role AI Agent User needed). / "
    "No tiene acceso al agente de IA (se necesita el rol AI Agent User)."
)

AGENTS = {
    "followup": "raven_ai_agent.agents.SalesOrderFollowupAgent",
    "rnd": "raven_ai_agent.agents.RnDAgent",
    "executive": "raven_ai_agent.agents.executive_agent.ExecutiveAgent",
    "iot": "raven_ai_agent.agents.iot_agent.IoTAgent",
    "mfg": "raven_ai_agent.agents.manufacturing_agent.ManufacturingAgent",
    "payment": "raven_ai_agent.agents.payment_agent.PaymentAgent",
    "workflow": "raven_ai_agent.agents.workflow_orchestrator.WorkflowOrchestrator",
    "v1": "raven_ai_agent.api.agent.RaymondLucyAgent",
    "router": "raven_ai_agent.skills.router.SkillRouter",
    "v2_dispatch": "raven_ai_agent.api.pipeline_v2.dispatch",
    "provider": "raven_ai_agent.api.agent.get_provider",
    "scanner": "raven_ai_agent.skills.data_quality_scanner.skill.DataQualityScannerSkill",
    "validator": "raven_ai_agent.agents.task_validator.TaskValidator",
}


class _SettingsDoc:
    fields = {"default_provider": "MiniMax", "max_tokens": 2000}

    def get(self, fieldname, default=None):
        return self.fields.get(fieldname, default)

    def get_password(self, fieldname, raise_exception=True):
        raise AssertionError("no secret is stored in this fake")


class _Bot:
    def __init__(self, name):
        self.name = name
        self.sent = []

    def send_message(self, **kw):
        self.sent.append(kw)
        return f"MSG-REPLY-{len(self.sent)}"


@pytest.fixture()
def fm(monkeypatch):
    import frappe

    state = {"enabled": 1, "v2": 0, "roles": ["Guest"], "role_reads": []}
    bots = {
        "sales_order_bot": _Bot("sales_order_bot"),
        "iot_sensor_bot": _Bot("iot_sensor_bot"),
    }
    inserted = []

    def gsv(doctype, field, *a, **kw):
        if state["enabled"] == "raise" and field == "enabled":
            raise RuntimeError("switch unreadable")
        return {
            "enabled": state["enabled"],
            "agent_pipeline_v2_enabled": state["v2"],
            "pipeline_ack_enabled": 0,
        }.get(field)

    def get_roles(user=None, *a, **kw):
        state["role_reads"].append(user)
        roles = state["roles"]
        if isinstance(roles, Exception):
            raise roles
        if callable(roles):
            return roles(user)
        return roles

    def get_doc(*args, **kw):
        if args and args[0] == "Raven Bot":
            return bots[args[1]]
        if args and isinstance(args[0], dict):
            d = MagicMock()
            d.payload = args[0]
            d.insert = MagicMock(side_effect=lambda *a, **k: inserted.append(args[0]))
            return d
        return MagicMock()

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(
        frappe, "get_doc", MagicMock(side_effect=get_doc), raising=False
    )
    monkeypatch.setattr(
        frappe, "get_single", MagicMock(return_value=_SettingsDoc()), raising=False
    )
    monkeypatch.setattr(frappe, "enqueue", MagicMock(name="enqueue"), raising=False)
    monkeypatch.setattr(
        frappe, "get_roles", MagicMock(side_effect=get_roles), raising=False
    )
    monkeypatch.setattr(frappe, "flags", MagicMock(), raising=False)
    monkeypatch.setattr(
        frappe.session, "user", "session-user-not-the-author", raising=False
    )
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    monkeypatch.setattr(frappe.db, "commit", MagicMock())
    monkeypatch.setattr(frappe.db, "exists", MagicMock(return_value=True))
    frappe._r1 = {"state": state, "bots": bots, "inserted": inserted}
    return frappe


def _msg(text, owner="author-one", is_bot=0):
    doc = MagicMock()
    doc.name = "MSG-1"
    doc.text = f"<p>{text}</p>"
    doc.is_bot_message = is_bot
    doc.channel_id = "chan-1"
    doc.owner = owner
    return doc


def _run(fm, text, **kw):
    """Run the hook with every agent stubbed; return the stubs reached."""
    from raven_ai_agent.api import agent as agent_mod

    with ExitStack() as stack:
        mocks = {n: stack.enter_context(patch(t)) for n, t in AGENTS.items()}
        for n in ("followup", "rnd", "executive", "mfg", "payment", "workflow"):
            mocks[n].return_value.process_command.return_value = "stub answer"
        mocks["iot"].return_value.process_command.return_value = {
            "success": True,
            "response": "stub answer",
        }
        mocks["router"].return_value.route.return_value = {
            "handled": True,
            "response": "stub answer",
            "skill": "stub",
        }
        mocks["v1"].return_value.process_query.return_value = {
            "success": True,
            "response": "stub answer",
        }
        mocks["scanner"].return_value.handle.return_value = None
        mocks["validator"].return_value.handle.return_value = {
            "response": "stub answer"
        }
        agent_mod.handle_raven_message_internal(_msg(text, **kw), "after_insert")
    return {n for n, m in mocks.items() if m.called}


def _replies(fm):
    """Every text the hook posted: through a bot, or as a raw insert."""
    out = []
    for bot in fm._r1["bots"].values():
        out += [(bot.name, s["channel_id"], s["text"]) for s in bot.sent]
    out += [("raw", d.get("channel_id"), d.get("text")) for d in fm._r1["inserted"]]
    return out


ADDRESSED = [
    "@ai what are my open orders",
    "@AI, list my orders",
    "@ai payment ACC-PAY-0001",
    "@iot status",
    "please ask @iot what a DHT22 measures",
    "@iot_sensor_bot status",
    "@sales_order_bot status",
    "@sales_order_follow_up SO-00123",
    "@rnd_bot formula 0302",
    "summary for @executive please",
    "@manufacturing status",
    "@mfg status",
    "@payment ACC-PAY-0001",
    "@workflow run",
    "@orchestrator status",
    "@pipeline status",
    "@ai scan SO-00123",
    "@ai validate coa-12-345",
    "@ai diagnose SAL-QTN-0001",
]


class TestNoRoleNoAccess:
    @pytest.mark.parametrize("text", ADDRESSED)
    def test_one_bilingual_reply_and_nothing_else(self, fm, text):
        reached = _run(fm, text)
        assert reached == set(), reached
        # TASKS-493 A7: from the addressed bot (@ai and @iot: iot_sensor_bot);
        # a bot this site lacks falls back to today's order (sales_order_bot).
        from raven_ai_agent.api import agent

        bot = agent.addressed_bot_name(text)
        expected = bot if bot in ("sales_order_bot", "iot_sensor_bot") else "sales_order_bot"
        assert _replies(fm) == [(expected, "chan-1", CHAT_REFUSAL)]
        fm.get_single.assert_not_called()  # no settings load beyond the switch
        fm.enqueue.assert_not_called()
        fm.log_error.assert_not_called()

    @pytest.mark.parametrize("v2", [0, 1])
    def test_pipeline_v2_is_behind_the_same_check(self, fm, v2):
        fm._r1["state"]["v2"] = v2
        reached = _run(fm, "@ai what are my open orders")
        assert "v2_dispatch" not in reached
        assert reached == set()
        assert len(_replies(fm)) == 1
        fm.enqueue.assert_not_called()

    def test_the_reply_is_english_and_spanish(self):
        from raven_ai_agent.api import agent_role

        assert agent_role.CHAT_REFUSAL == CHAT_REFUSAL
        en, es = CHAT_REFUSAL.split(" / ")
        assert "access" in en and "AI Agent User" in en
        assert "acceso" in es and "AI Agent User" in es

    def test_the_roles_read_are_the_authors(self, fm):
        _run(fm, "@ai hello", owner="author-two")
        assert fm._r1["state"]["role_reads"] == ["author-two"]

    def test_the_session_users_roles_do_not_let_the_author_in(self, fm):
        fm._r1["state"]["roles"] = lambda u: (
            ["System Manager"] if u == "session-user-not-the-author" else []
        )
        reached = _run(fm, "@ai hello")
        assert reached == set()
        assert len(_replies(fm)) == 1

    @pytest.mark.parametrize(
        "roles",
        [[], ["Guest"], ["All", "Desk User"], ["Accounts Manager"], ["ai agent user"]],
    )
    def test_other_roles_do_not_pass(self, fm, roles):
        fm._r1["state"]["roles"] = roles
        assert _run(fm, "@iot status") == set()
        assert len(_replies(fm)) == 1

    @pytest.mark.parametrize(
        "roles", [RuntimeError("roles unreadable"), None, "AI Agent User", 7]
    )
    def test_roles_unreadable_is_no_access(self, fm, roles):
        fm._r1["state"]["roles"] = roles
        assert _run(fm, "@ai hello") == set()
        assert [r[2] for r in _replies(fm)] == [CHAT_REFUSAL]
        fm.log_error.assert_not_called()

    @pytest.mark.parametrize("owner", [None, "", 0])
    def test_no_author_is_no_access(self, fm, owner):
        fm._r1["state"]["roles"] = ["System Manager"]
        assert _run(fm, "@ai hello", owner=owner) == set()
        assert [r[2] for r in _replies(fm)] == [CHAT_REFUSAL]

    def test_a_reply_that_cannot_be_posted_writes_no_row(self, fm):
        attempts = []

        def get_doc(*args, **kw):
            attempts.append(args[0] if args else None)
            if args and args[0] == "Raven Bot":
                raise RuntimeError("no bot")
            return MagicMock(insert=MagicMock(side_effect=RuntimeError("down")))

        fm.get_doc.side_effect = get_doc
        assert _run(fm, "@ai hello") == set()
        # the raw insert was tried (and failed), and still no row
        assert any(isinstance(a, dict) for a in attempts)
        fm.log_error.assert_not_called()
        fm.enqueue.assert_not_called()


class TestRoleHoldersAreRouted:
    @pytest.mark.parametrize(
        "roles", [["AI Agent User"], ["System Manager"], ["Guest", "AI Agent User"]]
    )
    @pytest.mark.parametrize(
        "text,stub",
        [
            ("@ai what are my open orders", "router"),
            ("@iot status", "iot"),
            ("summary for @executive please", "executive"),
            ("@payment ACC-PAY-0001", "payment"),
        ],
    )
    def test_routed_without_the_refusal(self, fm, roles, text, stub):
        fm._r1["state"]["roles"] = roles
        reached = _run(fm, text)
        assert stub in reached
        assert CHAT_REFUSAL not in [r[2] for r in _replies(fm)]
        fm.get_single.assert_called()  # the settings load runs after the check

    def test_v2_dispatch_for_a_role_holder(self, fm):
        fm._r1["state"]["roles"] = ["AI Agent User"]
        fm._r1["state"]["v2"] = 1
        assert "v2_dispatch" in _run(fm, "@ai what are my open orders")
        assert _replies(fm) == []


class TestNoRoleReadWhereNoCheckBelongs:
    @pytest.mark.parametrize(
        "text", ["hello team", "the iot sensor is hot", "mail x@ai.com", "patriot"]
    )
    def test_a_message_not_addressed_reads_no_role_and_gets_nothing(self, fm, text):
        assert _run(fm, text) == set()
        assert fm._r1["state"]["role_reads"] == []
        assert _replies(fm) == []

    def test_switch_off_reads_no_role_and_posts_nothing(self, fm):
        fm._r1["state"]["enabled"] = 0
        assert _run(fm, "@ai hello") == set()
        assert fm._r1["state"]["role_reads"] == []
        assert _replies(fm) == []

    def test_switch_unreadable_is_the_settings_reply_not_the_role_reply(self, fm):
        fm._r1["state"]["enabled"] = "raise"
        assert _run(fm, "@ai hello") == set()
        assert fm._r1["state"]["role_reads"] == []
        texts = [r[2] for r in _replies(fm)]
        assert len(texts) == 1 and CHAT_REFUSAL not in texts
        assert fm.log_error.call_count == 1

    def test_bot_messages_are_skipped_first(self, fm):
        assert _run(fm, "@ai hello", is_bot=1) == set()
        assert fm._r1["state"]["role_reads"] == []
        assert _replies(fm) == []
        fm.db.get_single_value.assert_not_called()


class TestHelper:
    @pytest.mark.parametrize(
        "roles,ok",
        [
            (["AI Agent User"], True),
            (["System Manager"], True),
            (("System Manager",), True),
            ([], False),
            (["Accounts Manager"], False),
            (None, False),
            ("System Manager", False),
        ],
    )
    def test_user_may_chat(self, monkeypatch, roles, ok):
        import frappe

        seen = []
        monkeypatch.setattr(
            frappe, "get_roles", lambda u=None: seen.append(u) or roles, raising=False
        )
        from raven_ai_agent.api import agent_role

        assert agent_role.user_may_chat("author-one") is ok
        assert seen == ["author-one"]

    def test_user_may_chat_unreadable(self, monkeypatch):
        import frappe

        def boom(u=None):
            raise RuntimeError("no roles")

        monkeypatch.setattr(frappe, "get_roles", boom, raising=False)
        from raven_ai_agent.api import agent_role

        assert agent_role.user_may_chat("author-one") is False
