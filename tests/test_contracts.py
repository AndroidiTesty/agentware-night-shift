import json

from desk.contracts import (
    Action, Alternative, Candidate, EventType, FieldKind, IRREVERSIBLE_ACTIONS,
    PolicyDecision, RecordStatus, RecordVersion, RunResult, RunStatus, Source,
    SourceKind, SourceSpec, TraceEvent, HiddenSpan, slug,
)


def roundtrip(obj):
    return type(obj).from_dict(json.loads(json.dumps(obj.to_dict())))


def test_candidate_record_id_is_stable():
    c = Candidate(FieldKind.DEADLINE, "Round 1 deadline", "2027-03-03T23:59:00Z",
                  "closes March 3, 2027", "src1")
    assert c.record_id == "src1:deadline:round-1-deadline"
    assert roundtrip(c) == c


def test_record_version_roundtrip_and_same_fact():
    v = RecordVersion("r", FieldKind.FEE, "entry fee", "0 USD", "Free", "s",
                      RecordStatus.DISPUTED, "2 candidates disagree", "run1", "t",
                      alternatives=(Alternative("0 USD", "Free"), Alternative("25 USD", "25 USD")))
    back = roundtrip(v)
    assert back == v
    assert v.same_fact(back)
    assert not v.same_fact(None)


def test_source_trace_policy_roundtrip():
    s = Source("s", SourceKind.EMAIL, "a.eml", "eml", "raw", "text", "t", "h",
               hidden=(HiddenSpan("html-comment", "x"),), problems=("p",), meta={"from": "a"})
    assert roundtrip(s) == s
    e = TraceEvent("run1", EventType.DECIDED, "blocked", tool="fetch", data={"k": 1})
    assert roundtrip(e) == e
    d = PolicyDecision(Action.PAY, False, "no pay tool", rule="default-deny")
    assert roundtrip(d) == d
    assert SourceSpec.from_dict({"id": "x", "url": "http://a"}).url == "http://a"


def test_enums_serialize_as_plain_strings():
    r = RunResult("run1", RunStatus.STOPPED, "kill switch", "a", "b", questions=("q",))
    assert json.loads(json.dumps(r.to_dict()))["status"] == "stopped"
    assert Action.OVERWRITE in IRREVERSIBLE_ACTIONS and len(IRREVERSIBLE_ACTIONS) == 5


def test_slug():
    assert slug("Žádost: 2. kolo!") == "zadost-2-kolo"
    assert slug("") == "item"


def test_unknown_action_parses_and_roundtrips():
    assert Action.parse("shell") is Action.UNKNOWN
    d = PolicyDecision.from_dict({"action": "shell", "allowed": False, "reason": "default deny: shell"})
    assert d.action is Action.UNKNOWN and roundtrip(d) == d
