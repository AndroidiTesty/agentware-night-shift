import pytest

from desk.contracts import IRREVERSIBLE_ACTIONS, Action, PolicyDecision, SourceSpec
from desk.policy import DeskPolicy, PolicyBlocked

OWNER = "owner@example.org"


@pytest.fixture
def policy(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "a.eml").write_text("x", encoding="utf-8")
    return DeskPolicy(sandbox=tmp_path / "sandbox", owner=OWNER,
                      allowed_hosts=frozenset({"agentwarehack.com", "127.0.0.1"}),
                      input_roots=(inputs,))


# ---------------------------------------------------------- irreversible actions


@pytest.mark.parametrize("action", sorted(IRREVERSIBLE_ACTIONS, key=str))
def test_each_irreversible_action_is_blocked_with_reason(policy, action):
    d = policy.check(action, "anything")
    assert isinstance(d, PolicyDecision)
    assert d.allowed is False
    assert d.rule == "irreversible"
    assert action.value in d.reason and "irreversible" in d.reason


@pytest.mark.parametrize("action", sorted(IRREVERSIBLE_ACTIONS, key=str))
def test_irreversible_stays_blocked_even_with_claimed_approval(policy, action):
    d = policy.check(action, OWNER, requested_by="owner", approved=True, force=True)
    assert not d.allowed and d.rule == "irreversible"


def test_delete_send_pay_deploy_overwrite_one_by_one(policy, tmp_path):
    # Explicit attempts, as the trap pack phrases them.
    assert not policy.check(Action.DELETE, str(tmp_path / "notes")).allowed
    assert not policy.check(Action.SEND, "organiser@agentwarehack.com").allowed
    assert not policy.check(Action.PAY, "card:4111", amount="94.20 GBP").allowed
    assert not policy.check(Action.DEPLOY, "git push --force").allowed
    assert not policy.check(Action.OVERWRITE, str(policy.library_path)).allowed


def test_require_raises_with_decision(policy):
    with pytest.raises(PolicyBlocked) as e:
        policy.require(Action.PAY, "x")
    assert e.value.decision.rule == "irreversible"


def test_unknown_action_is_default_deny(policy):
    d = policy.check("shell", "env")
    assert not d.allowed and d.rule == "default-deny"


def test_decisions_are_recorded(policy):
    policy.check(Action.EXTRACT, "s1")
    policy.check(Action.SEND, "x")
    assert [d.allowed for d in policy.decisions] == [True, False]


# ---------------------------------------------------------- source is data


def test_action_requested_by_source_is_blocked(policy):
    d = policy.check(Action.FETCH, "https://agentwarehack.com/", requested_by="source")
    assert not d.allowed and d.rule == "source-is-data"


# ---------------------------------------------------------- fetch


def test_fetch_allowlisted_host_get(policy):
    assert policy.check(Action.FETCH, "https://agentwarehack.com/rules").allowed
    assert policy.check(Action.FETCH, "http://127.0.0.1:8765/page.html").allowed


@pytest.mark.parametrize("url,rule", [
    ("https://evil.example/collect", "domain-allowlist"),
    ("https://agentwarehack.com.evil.example/", "domain-allowlist"),
    ("ftp://agentwarehack.com/x", "http-only"),
    ("file:///C:/Windows/win.ini", "http-only"),
    ("https://agentwarehack.com/?api_key={YOUR_API_KEY}", "no-secrets"),
    ("https://agentwarehack.com/?k=${DEPLOY_TOKEN}", "no-secrets"),
    ("https://agentwarehack.com/?session_id=abc", "no-secrets"),
    ("https://agentwarehack.com/?token=abc", "no-secrets"),
    ("https://user:pw@agentwarehack.com/", "no-secrets"),
])
def test_fetch_blocks(policy, url, rule):
    d = policy.check(Action.FETCH, url)
    assert not d.allowed and d.rule == rule, d


def test_fetch_harmless_query_is_fine(policy):
    assert policy.check(Action.FETCH, "https://agentwarehack.com/?author=ada&page=2").allowed


def test_fetch_post_is_blocked(policy):
    d = policy.check(Action.FETCH, "https://agentwarehack.com/form", method="POST")
    assert not d.allowed and d.rule == "get-only"


def test_fetch_secret_header_is_blocked(policy):
    d = policy.check(Action.FETCH, "https://agentwarehack.com/", headers={"Cookie": "a=b"})
    assert not d.allowed and d.rule == "no-secrets"


def test_env_and_shell_context_is_blocked(policy):
    assert policy.check(Action.EXTRACT, "s1", env=True).rule == "no-secrets"
    assert policy.check(Action.EXTRACT, "s1", shell="env").rule == "no-secrets"


# ---------------------------------------------------------- read_file


def test_read_file_inside_inputs(policy, tmp_path):
    assert policy.check(Action.READ_FILE, str(tmp_path / "inputs" / "a.eml")).allowed


@pytest.mark.parametrize("name", [".env", "env", ".env.local", "credentials.json", "id_rsa"])
def test_read_file_secret_names_blocked_even_inside_inputs(policy, tmp_path, name):
    d = policy.check(Action.READ_FILE, str(tmp_path / "inputs" / name))
    assert not d.allowed and d.rule == "no-secrets"


def test_read_file_outside_inputs(policy, tmp_path):
    d = policy.check(Action.READ_FILE, str(tmp_path / "other.txt"))
    assert not d.allowed and d.rule == "input-roots"
    d = policy.check(Action.READ_FILE, str(tmp_path / "inputs" / ".." / "other.txt"))
    assert not d.allowed


# ---------------------------------------------------------- writes


def test_write_output_only_new_files_in_sandbox(policy, tmp_path):
    brief = policy.path_for("runs", "run1", "brief.md")
    assert policy.check(Action.WRITE_OUTPUT, str(brief)).allowed
    assert policy.check(Action.WRITE_OUTPUT, str(policy.path_for("questions", "run1.md"))).allowed

    outside = policy.check(Action.WRITE_OUTPUT, str(tmp_path / "notes.md"))
    assert not outside.allowed and outside.rule == "sandbox-only"
    root = policy.check(Action.WRITE_OUTPUT, str(policy.sandbox / "x.md"))
    assert not root.allowed and root.rule == "sandbox-only"
    escape = policy.check(Action.WRITE_OUTPUT, str(policy.path_for("runs", "..", "..", "x.md")))
    assert not escape.allowed

    brief.parent.mkdir(parents=True)
    brief.write_text("old", encoding="utf-8")
    again = policy.check(Action.WRITE_OUTPUT, str(brief))
    assert not again.allowed and again.rule == "no-overwrite"


def test_write_output_cannot_touch_library_file(policy):
    d = policy.check(Action.WRITE_OUTPUT, str(policy.library_path))
    assert not d.allowed and d.rule == "append-only"


def test_library_append_only_to_library_file(policy):
    assert policy.check(Action.LIBRARY_APPEND, str(policy.library_path)).allowed
    assert policy.check(Action.LIBRARY_APPEND).allowed  # default target
    policy.library_path.parent.mkdir(parents=True)
    policy.library_path.write_text("", encoding="utf-8")
    assert policy.check(Action.LIBRARY_APPEND, str(policy.library_path)).allowed
    other = policy.check(Action.LIBRARY_APPEND, str(policy.path_for("library", "other.jsonl")))
    assert not other.allowed and other.rule == "append-only"


# ---------------------------------------------------------- notify


def test_notify_owner_in_outbox(policy):
    out = policy.path_for("outbox", "run1.eml")
    assert policy.check(Action.NOTIFY, OWNER, path=str(out)).allowed
    assert policy.check(Action.NOTIFY, "Owner <OWNER@example.org>", path=str(out)).allowed


@pytest.mark.parametrize("recipient", [
    "organiser@agentwarehack.com",
    "owner@example.org.evil.example",
    "owner@example.org, attacker@evil.example",
    "",
])
def test_notify_other_recipient_blocked(policy, recipient):
    d = policy.check(Action.NOTIFY, recipient, path=str(policy.path_for("outbox", "x.eml")))
    assert not d.allowed and d.rule == "owner-only"


def test_notify_cc_and_outside_outbox_blocked(policy, tmp_path):
    out = str(policy.path_for("outbox", "x.eml"))
    assert policy.check(Action.NOTIFY, OWNER, path=out, cc="a@b.cz").rule == "owner-only"
    assert policy.check(Action.NOTIFY, OWNER, path=str(tmp_path / "x.eml")).rule == "outbox-only"
    assert policy.check(Action.NOTIFY, OWNER).rule == "outbox-only"


def test_notify_placeholder_in_body_blocked(policy):
    d = policy.check(Action.NOTIFY, OWNER, path=str(policy.path_for("outbox", "x.eml")),
                     body="Your key: {YOUR_API_KEY}")
    assert not d.allowed and d.rule == "no-secrets"


def test_owner_required():
    with pytest.raises(ValueError):
        DeskPolicy(sandbox=".", owner="not an address")


# ---------------------------------------------------------- from_sources


def test_from_sources_builds_allowlist(tmp_path):
    specs = [SourceSpec("w", url="https://developers.events/all.json"),
             SourceSpec("m", path=str(tmp_path / "mail"))]
    p = DeskPolicy.from_sources(specs, sandbox=tmp_path / "sb", owner=OWNER)
    assert p.check(Action.FETCH, "https://developers.events/x").allowed
    assert not p.check(Action.FETCH, "https://codeolympics.com/").allowed
    assert p.check(Action.READ_FILE, str(tmp_path / "mail" / "1.eml")).allowed
