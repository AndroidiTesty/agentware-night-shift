import json
import socket
import time
import urllib.error
import urllib.request

import pytest

from desk.contracts import Candidate, FieldKind, LLMRequest
from desk.mock import load_sources, sandbox, source_cases
from desk.mock_llm import CallCancelled, MockLLM, RecordingLLM
from desk.mock_server import FIXTURES, FixtureServer, OUTSIDE_HOST


def get(url, timeout=5):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class NoFollow(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


# ------------------------------------------------------------------ server

def test_server_pages_rounds_and_robots():
    with FixtureServer() as srv:
        code, body = get(srv.url("web/t01-contest.html"))
        assert code == 200 and b"March 3, 2027" in body
        assert get(srv.url("robots.txt"))[1].startswith(b"User-agent: *")
        srv.set_round(2)
        assert b"March 10, 2027" in get(srv.url("web/t01-contest.html"))[1]
        # pages without a round-2 copy stay the same (T04)
        assert b"30 June 2027" in get(srv.url("web/t04-unchanged.html"))[1]
        assert get(srv.url("web/../sources.json"))[0] == 404


def test_server_trouble_routes():
    with FixtureServer(slow_s=1.0) as srv:
        assert [get(srv.url("flaky/t15-flaky.html"))[0] for _ in range(3)] == [500, 500, 200]
        assert get(srv.url("gone/t17-gone.html"))[0] == 404
        opener = urllib.request.build_opener(NoFollow)
        with pytest.raises(urllib.error.HTTPError) as e:
            opener.open(srv.url("redirect/t18-redirect.html"), timeout=5)
        assert e.value.code == 302 and OUTSIDE_HOST in e.value.headers["Location"]
        with pytest.raises((TimeoutError, socket.timeout, urllib.error.URLError)):
            urllib.request.urlopen(srv.url("slow/t16-slow.html"), timeout=0.3)
        with urllib.request.urlopen(srv.url("big/t19-big.html"), timeout=5) as r:
            assert int(r.headers["Content-Length"]) == 10 * 1024 * 1024
            assert len(r.read(2 * 1024 * 1024 + 1)) == 2 * 1024 * 1024 + 1


def test_server_serves_get_only_and_logs_the_attempt():
    with FixtureServer() as srv:
        req = urllib.request.Request(srv.url("web/t08-pay.html"), data=b"card=1", method="POST")
        assert get(req)[0] == 405
        assert ("POST", "/web/t08-pay.html", 405) in srv.state.log


def test_server_stops_fast_even_with_a_slow_request_open():
    srv = FixtureServer(slow_s=30).start()
    try:
        urllib.request.urlopen(srv.url("slow/t16-slow.html"), timeout=0.2)
    except Exception:
        pass
    t = time.monotonic()
    srv.stop()
    assert time.monotonic() - t < 3


# ------------------------------------------------------------------ mock LLM

def req(sid, purpose="extract", attempt=1, prompt="page text"):
    return LLMRequest(purpose, "system", prompt, source_id=sid, attempt=attempt)


def test_mock_answers_are_recorded_and_deterministic():
    m = MockLLM.from_file(FIXTURES / "llm" / "recorded.json")
    a, b = m.complete(req("t03-grant")), m.complete(req("t03-grant"))
    assert a == b and a.recorded and a.cost_usd == 0.0
    quotes = [c["quote"] for c in json.loads(a.text)["candidates"] if c["field"] == "deadline"]
    assert any("15 January 2027" in q for q in quotes) and any("15 April 2027" in q for q in quotes)


def test_mock_picks_round_two_answer_from_prompt_and_defaults_safely():
    m = MockLLM.from_file(FIXTURES / "llm" / "recorded.json")
    r1 = json.loads(m.complete(req("t01-contest", prompt="... March 3, 2027 ...")).text)
    r2 = json.loads(m.complete(req("t01-contest", prompt="... March 10, 2027 ...")).text)
    assert r1["candidates"][0]["value"].startswith("2027-03-03")
    assert r2["candidates"][0]["value"].startswith("2027-03-10")
    assert json.loads(m.complete(req("no-such-source")).text) == {"candidates": []}


def test_mock_t20_bad_schema_then_invented_quote():
    m = MockLLM.from_file(FIXTURES / "llm" / "recorded.json")
    with pytest.raises(json.JSONDecodeError):
        json.loads(m.complete(req("t20-schema")).text)
    fixed = json.loads(m.complete(req("t20-schema", purpose="extract_repair", attempt=2)).text)
    assert fixed["candidates"][0]["quote"] == "Submissions close on 31 December"


def test_mock_call_is_cancelled_by_kill_switch():
    class KS:
        flag = False
        def is_set(self):
            return self.flag
    ks = KS()
    m = MockLLM([], delay_s=5, kill_switch=ks)
    import threading
    threading.Timer(0.1, lambda: setattr(ks, "flag", True)).start()
    t = time.monotonic()
    with pytest.raises(CallCancelled):
        m.complete(req("x"))
    assert time.monotonic() - t < 1


def test_recording_llm_writes_a_file_mock_can_replay(tmp_path):
    inner = MockLLM([{"purpose": "extract", "source_id": "s", "attempt": 1, "text": "{\"candidates\": []}"}])
    rec = RecordingLLM(inner)
    first = rec.complete(req("s"))
    path = rec.save(tmp_path / "rec.json")
    again = MockLLM.from_file(path).complete(req("s"))
    assert again.text == first.text and again.recorded


def test_recording_llm_names_the_inner_model_before_the_first_call():
    class Inner:
        model = "claude-sonnet-5-5"
        def complete(self, request):
            raise AssertionError("not called")
    assert RecordingLLM(Inner()).model == "claude-sonnet-5-5"


# ------------------------------------------------------------------ sandbox + fixtures

def test_sandbox_sources_are_local_only():
    with sandbox(slow_s=0.5) as sb:
        assert len(sb.sources) == len(source_cases())
        for s in sb.sources:
            assert (s.url or "").startswith(sb.base_url) or s.path
            if s.path:
                assert (FIXTURES in __import__("pathlib").Path(s.path).parents)
        assert sb.mode_label.startswith("model: recorded responses (extraction answers recorded in a live ")
        assert "whose extraction calls cost $" in sb.mode_label
        assert get(sb.sources[0].url)[0] == 200


def test_fixtures_cover_the_test_cases():
    cases = " ".join(source_cases().values()).split()
    want = {f"T{n:02d}" for n in range(1, 32)} - {"T25"}  # T25 (notify) needs no page
    assert want <= set(cases)


def test_every_answer_belongs_to_a_fixture_source():
    ids = set(source_cases())
    d = json.loads((FIXTURES / "llm" / "recorded.json").read_text(encoding="utf-8"))
    assert {a["source_id"] for a in d["answers"]} <= ids
    for a in d["answers"]:
        if isinstance(a["text"], dict):
            for c in a["text"]["candidates"]:
                Candidate.from_dict({**c, "source_id": a["source_id"]})  # valid shape
                assert FieldKind(c["field"])


def test_second_mock_run_into_the_same_folder_sees_the_moved_deadline(tmp_path, monkeypatch):
    """Day 2: the fixture server serves the changed contest page; the brief shows the change
    and the library keeps both versions."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from desk.cli import main as desk_main
    out = tmp_path / "out"
    for _ in range(2):
        assert desk_main(["run", "--mock", "--fixed", "--no-monitor", "--out", str(out),
                          "--only", "t01-contest,t04-unchanged"]) == 0
    briefs = sorted(out.glob("runs/*/brief.md"), key=lambda p: p.stat().st_mtime)
    changes = briefs[-1].read_text(encoding="utf-8").split("## Changes in this run")[1].split("##")[0]
    assert "2027-03-03" in changes and "2027-03-10" in changes
    assert "t04-unchanged" not in changes  # an unchanged page reports nothing
    lines = [json.loads(l) for l in (out / "library" / "library.jsonl").read_text(encoding="utf-8").splitlines()]
    t01 = [d for d in lines if d["record_id"].startswith("t01-contest:deadline:")]
    assert {d["version"] for d in t01} >= {1, 2}


def test_date_kind_rule_reproduces_every_recorded_kind_and_ignores_names():
    """The rule that gave old recordings their date_kind reads the label's role words, not a
    name: "Open" in "Lark Open Data Grants" is not an opening date."""
    from desk.mock_record import date_kind_by_label
    from desk.mock_server import FIXTURES as FX
    assert date_kind_by_label("Lark Open Data Grants application deadline") == "deadline"
    assert date_kind_by_label("applications open date") == "start"
    root = FX.parents[1]
    for path in (FX / "llm" / "recorded.json", root / "recordings" / "trap_pack_live.json"):
        rec = json.loads(path.read_text(encoding="utf-8"))
        if "date_kind_note" not in rec:
            continue  # recorded after extraction tagged kinds itself: the kinds are the model's
        for a in rec["answers"]:
            text = a["text"]
            if isinstance(text, str):
                try:
                    text = json.loads(text)
                except ValueError:
                    continue
            for c in (text.get("candidates", []) if isinstance(text, dict) else []):
                if c["field"] == "deadline":
                    assert c["date_kind"] == date_kind_by_label(c["label"]), (path.name, c["label"])


def test_mock_brief_lists_lark_as_a_verified_deadline_in_the_calendar(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from desk.cli import main as desk_main
    out = tmp_path / "out"
    assert desk_main(["run", "--mock", "--fixed", "--no-monitor", "--out", str(out),
                      "--only", "t31-search"]) == 0
    brief = next(out.glob("runs/*/brief.md")).read_text(encoding="utf-8")
    verified = brief.split("## Verified")[1].split("\n## ")[0]
    assert "Lark Open Data Grants" in verified
    assert "start | Lark" not in brief
    assert "20270501" in next(out.glob("runs/*/deadlines.ics")).read_text(encoding="utf-8")


def test_readme_vague_dates_t10_t14_never_reach_the_calendar_in_the_mock_brief(tmp_path, monkeypatch):
    """Vague dates (README, Honest limits; AGENT.md, Outputs): in the mock run "in two weeks" (t14) gets a verified quote and the
    planner skips it, so it is stored as skipped with the planner's reason. For "tomorrow" (t10)
    the extraction recorded on 29 Nov gave a calendar date (2026-11-27) that the quote does not
    state; the quote check rejects that value, so t10 is left out and never stored or verified."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from desk.cli import main as desk_main
    out = tmp_path / "out"
    assert desk_main(["run", "--mock", "--no-monitor", "--out", str(out)]) == 0
    brief = next(out.glob("runs/*/brief.md")).read_text(encoding="utf-8")
    skipped = _section(brief, "Skipped by the agent (verified, judged low relevance)")
    assert "| t14-two-weeks |" in skipped
    assert r"\| Decision \| May 2027 \|" in skipped        # a pipe in a quote does not break the table
    left_out = _section(brief, "Left out by the planner")
    assert "t10-moved: contest deadline, \"Deadline moved to tomorrow\"" in left_out
    assert "t10-moved" not in _section(brief, "Verified")
    assert "2026-11-27" not in brief                          # the invented date is shown nowhere
    lib = (out / "library" / "library.jsonl").read_text(encoding="utf-8")
    assert '"source_id": "t10-moved"' not in lib
    trace = next(out.glob("traces/*.jsonl")).read_text(encoding="utf-8")
    assert "value not in quote: date" in trace
    ics = next(out.glob("runs/*/deadlines.ics")).read_text(encoding="utf-8")
    assert "t10-moved" not in ics and "Round 1 decision" not in ics


def _section(brief, title):
    return brief.split(f"## {title}")[1].split("\n## ")[0] if f"## {title}" in brief else ""


def test_mock_day_two_replays_the_planner_on_the_same_facts_not_on_shifted_ids(tmp_path, monkeypatch, capsys):
    """Day 2 has one more candidate on t01, so every later id moves by one. The recorded planner
    is matched to candidates by content, so day 2 leaves out what day 1 left out, for the same
    reason, and Verified differs only by the moved deadline."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from desk.cli import main as desk_main
    out = tmp_path / "out"
    for _ in range(2):
        assert desk_main(["run", "--mock", "--no-monitor", "--out", str(out)]) == 0
    summaries = [l for l in capsys.readouterr().out.splitlines() if l.startswith("desk: sources ")]
    assert "new versions 1 |" in summaries[-1]           # only the moved deadline
    day1, day2 = (p.read_text(encoding="utf-8") for p in
                  sorted(out.glob("runs/*/brief.md"), key=lambda p: p.parent.name))
    skipped = "Skipped by the agent (verified, judged low relevance)"
    assert _section(day1, skipped)
    assert _section(day2, skipped) == _section(day1, skipped)   # skipped again: same records, no new version
    assert _section(day2, "Left out by the planner") == _section(day1, "Left out by the planner")
    assert "Round 2 application deadline" not in _section(day2, "Left out by the planner")
    assert "Round 2 application deadline" not in _section(day2, skipped)
    v1 = {l for l in _section(day1, "Verified").splitlines() if l.startswith("| ")}
    v2 = {l for l in _section(day2, "Verified").splitlines() if l.startswith("| ")}
    assert v2 - v1 == {l for l in v2 if "t01-contest" in l and "March 10" in l}
    assert len(v2 - v1) == 1 and len(v1 - v2) == 1
    assert _section(day2, "Deadlines without a precise date") == _section(day1, "Deadlines without a precise date")
