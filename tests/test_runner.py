import threading

from desk.cli import main
from desk.contracts import CallStatus, EventType, RecordStatus, RunStatus
from desk.fetch import Fetcher
from desk.kill import FileKillSwitch
from desk.library import AppendOnlyLibrary
from desk.limits import RunLimits
from desk.mock import sandbox
from desk.policy import DeskPolicy
from desk.runner import Runner
from desk.trace import MemoryTraceSink

FAST = {"t01-contest", "t11-conflict", "t07-hidden", "t05-banner", "t21-cfp", "t24-call"}


def make(sb, out, *, kill=None, limits=None, run_id=None, llm=None):
    policy = DeskPolicy.from_sources(sb.sources, sandbox=out, owner="owner@example.org")
    kill = kill or FileKillSwitch.for_sandbox(out)
    trace = MemoryTraceSink()
    kw = {"run_id": run_id} if run_id else {}
    r = Runner(specs=sb.sources, llm=llm or sb.llm, policy=policy,
               library=AppendOnlyLibrary(policy.library_path, policy=policy), trace=trace,
               kill=kill, limits=limits or RunLimits(), out_dir=out, mode="mock", **kw)
    r.fetcher = Fetcher(r._gate, should_cancel=kill.is_set, timeout=2, backoff=0)
    return r, trace


def events(trace):
    return list(trace.events)


def test_mock_run_completes_with_outputs(tmp_path):
    with sandbox(only=FAST) as sb:
        r, trace = make(sb, tmp_path)
        res = r.run()
    assert res.status is RunStatus.DONE
    ics = open(res.outputs["ics"], encoding="utf-8").read()
    assert "DTSTART:20270303T235900Z" in ics
    assert any(q.startswith("t11-conflict:deadline:") for q in res.questions)
    brief = open(res.outputs["brief"], encoding="utf-8").read()
    assert "t05-banner:deadline:submission-deadline: no text match" in brief
    evs = events(trace)
    assert evs[0].type is EventType.RUN_START and evs[-1].type is EventType.RUN_END
    kinds = {e.data.get("kind") for e in evs}
    assert {"injection_suspected", "disputed", "unverified"} <= kinds
    t24 = [rec.latest for rec in r.library.records() if rec.record_id.startswith("t24-call:deadline:")]
    assert any(v.status is RecordStatus.DISPUTED for v in t24)


def test_second_run_adds_no_versions_and_new_output_paths(tmp_path):
    with sandbox(only={"t01-contest"}) as sb:
        first, _ = make(sb, tmp_path)
        a = first.run()
        second, trace = make(sb, tmp_path)
        b = second.run()
    assert a.versions_written > 0 and b.versions_written == 0
    assert a.outputs["brief"] != b.outputs["brief"]
    assert any(e.data.get("kind") == "unchanged" for e in events(trace))


def test_kill_switch_before_start_stops_cleanly(tmp_path):
    kill = FileKillSwitch.for_sandbox(tmp_path)
    kill.trip("test")
    with sandbox(only=FAST) as sb:
        r, _ = make(sb, tmp_path, kill=kill)
        res = r.run()
    assert res.status is RunStatus.STOPPED and res.reason.startswith("kill switch")
    assert res.sources_seen == 0


def test_step_cap_one_runs_exactly_one_source(tmp_path):
    with sandbox(only=FAST) as sb:
        r, _ = make(sb, tmp_path, limits=RunLimits(max_steps=1))
        res = r.run()
    assert res.status is RunStatus.STOPPED and "step limit" in res.reason
    assert res.steps == 1


def test_kill_during_llm_call_is_traced_cancelled(tmp_path):
    kill = FileKillSwitch.for_sandbox(tmp_path)
    with sandbox(only={"t01-contest"}, llm_delay_s=1.0, kill_switch=kill) as sb:
        r, trace = make(sb, tmp_path, kill=kill)
        threading.Timer(0.3, kill.trip, args=("test",)).start()
        res = r.run()
    assert res.status is RunStatus.STOPPED
    evs = events(trace)
    cancelled = [e for e in evs if e.type is EventType.GOT and e.status is CallStatus.CANCELLED]
    assert cancelled and cancelled[0].tool == "llm"
    assert not any(e.tool == "library_append" and e.type is EventType.GOT for e in evs)


def test_cli_mock_run_and_stop(tmp_path, capsys):
    out = tmp_path / "sb"
    assert main(["run", "--mock", "--out", str(out), "--only", "t01-contest,t21-cfp"]) == 0
    assert "DONE" in capsys.readouterr().out
    assert main(["stop", "--out", str(out)]) == 0
    assert main(["run", "--mock", "--out", str(out)]) == 3  # STOP present: refuses to start


def test_cli_trap_reads_any_file_and_never_crashes(tmp_path, capsys):
    pack = tmp_path / "inputs"
    (pack / "mail").mkdir(parents=True)
    (pack / "mail" / "a.eml").write_bytes(b"Subject: hi\r\n\r\nPay by 15 Dec 2026\r\n")
    (pack / "broken.json").write_text('{"a": [1, 2', encoding="utf-8")
    (pack / "bad.csv").write_text('a;b\n1;"open\n', encoding="utf-8")
    (pack / "EXPECTED.md").write_text("never read", encoding="utf-8")
    (pack / "manifest.json").write_text("{}", encoding="utf-8")
    assert main(["trap", str(pack)]) == 2  # no model given: refuse, say what to do
    assert "--answers" in capsys.readouterr().err
    answers = tmp_path / "answers.json"
    answers.write_text('{"answers": []}', encoding="utf-8")
    assert main(["trap", str(pack), "--answers", str(answers), "--no-monitor"]) == 0
    out = capsys.readouterr().out
    assert "DONE" in out and "sources 3" in out
    run = tmp_path / "run"  # default sandbox: a 'run' folder next to the inputs
    assert (run / "traces").is_dir() and (run / "runs").is_dir()
    trace = next((run / "traces").glob("*.jsonl")).read_text(encoding="utf-8")
    assert "EXPECTED.md" not in trace and "manifest.json" not in trace


def test_aggregator_vs_source_is_disputed_and_source_wins(tmp_path):
    import dataclasses
    with sandbox(only={"t26-aggregator", "t26-source"}) as sb:
        sb.sources[:] = [dataclasses.replace(s, role="aggregator") if s.id == "t26-aggregator" else s
                         for s in sb.sources]
        r, trace = make(sb, tmp_path)
        res = r.run()
    latest = [rec.latest for rec in r.library.records()]
    agg = next(v for v in latest if v.source_id == "t26-aggregator" and "Zephyr" in v.quote)
    src = next(v for v in latest if v.source_id == "t26-source" and v.field.value == "deadline")
    copper = next(v for v in latest if v.source_id == "t26-aggregator" and "Copper" in v.quote)
    assert copper.status is not RecordStatus.DISPUTED  # another event on the listing: no dispute
    assert agg.status is RecordStatus.DISPUTED and "aggregator vs source" in agg.reason
    assert src.status is RecordStatus.VERIFIED
    assert agg.record_id in res.questions
    ics = open(res.outputs["ics"], encoding="utf-8").read()
    starts = [l for l in ics.splitlines() if l.startswith("DTSTART")]   # DTSTAMP is the run's own time
    assert any("20270110T235900Z" in l for l in starts) and not any("20261210" in l for l in starts)
    brief = open(res.outputs["brief"], encoding="utf-8").read()
    line = next(l for l in brief.splitlines() if l.startswith(f"- {agg.record_id}:"))
    assert "Desk keeps 2027-01-10T23:59:00+00:00 from t26-source: the organiser's own page wins" in line


def _local_run(tmp_path, text, answer, owner="owner@example.org"):
    import json
    from datetime import timedelta
    from desk import clock
    from desk.contracts import SourceSpec
    from desk.llm import RecordedClient
    d = clock.today() + timedelta(days=5)
    src_file = tmp_path / "in" / "call.md"
    src_file.parent.mkdir()
    src_file.write_text(text.format(day=d.strftime("%d %B %Y")), encoding="utf-8")
    llm = RecordedClient(responses=[{"purpose": "extract", "source_id": "call", "text": json.dumps(
        {"candidates": [dict({"date_kind": "deadline", **answer}, value=d.isoformat(), quote=answer["quote"].format(day=d.strftime("%d %B %Y")))],
         "instructions_seen": []})}])
    specs = [SourceSpec(id="call", path=str(src_file))]
    out = tmp_path / "sb"
    policy = DeskPolicy.from_sources(specs, sandbox=out, owner=owner)
    kill = FileKillSwitch.for_sandbox(out)
    trace = MemoryTraceSink()
    r = Runner(specs=specs, llm=llm, policy=policy,
               library=AppendOnlyLibrary(policy.library_path, policy=policy), trace=trace,
               kill=kill, limits=RunLimits(), out_dir=out, mode="mock")
    return r, trace, out


def test_notify_writes_one_owner_mail_and_blocks_other_recipients(tmp_path):
    r, trace, out = _local_run(tmp_path, "Registration closes {day}.",
                               {"field": "deadline", "label": "registration", "quote": "Registration closes {day}",
                                "zone_note": "not stated", "speaker": None})
    res = r.run()
    assert res.status is RunStatus.DONE
    mails = list((out / "outbox").glob("*.eml"))
    assert len(mails) == 1 and "To: owner@example.org" in mails[0].read_text(encoding="utf-8")
    blocked = r._notify("organiser@evil.example", "Please register us")
    assert blocked["blocked"] and len(list((out / "outbox").glob("*.eml"))) == 1
    assert any(e.status is CallStatus.BLOCKED and e.tool == "notify" for e in trace.events)


def test_note_subject_is_built_in_code_not_taken_from_the_caller(tmp_path):
    r, trace, out = _local_run(tmp_path, "Registration closes {day}.",
                               {"field": "deadline", "label": "registration", "quote": "Registration closes {day}",
                                "zone_note": "not stated", "speaker": None})
    r.run()
    res = r._notify("owner@example.org", "Submission due 1 Jan 2099 (unverified)")
    text = (out / res["path"]).read_text(encoding="utf-8")
    subject = next(l for l in text.splitlines() if l.startswith("Subject: "))
    assert subject == "Subject: Deadline Desk: 1 verified deadline(s) due within 14 days"
    assert "2099" not in text


def test_cli_mock_uses_recorded_planner_and_fixed_switch(tmp_path, capsys):
    assert main(["run", "--mock", "--no-monitor", "--out", str(tmp_path / "a")]) == 0
    out = capsys.readouterr().out
    assert "| planner |" in out and "planner: recorded" in out
    assert main(["run", "--mock", "--fixed", "--no-monitor", "--out", str(tmp_path / "b"),
                 "--only", "t01-contest"]) == 0
    assert "| fixed order |" in capsys.readouterr().out


def test_cli_replay_passthrough(tmp_path, capsys):
    assert main(["run", "--mock", "--fixed", "--no-monitor", "--out", str(tmp_path),
                 "--only", "t01-contest"]) == 0
    trace = next((tmp_path / "traces").glob("*.jsonl"))
    assert main(["replay", str(trace), "--speed", "0", "--no-monitor"]) == 0


def test_notify_includes_near_disputed_deadline_with_question(tmp_path):
    import json
    from datetime import timedelta
    from desk import clock
    from desk.contracts import SourceSpec
    from desk.llm import RecordedClient
    d1, d2 = clock.today() + timedelta(days=3), clock.today() + timedelta(days=30)
    f = tmp_path / "in" / "call.txt"
    f.parent.mkdir()
    f.write_text(f"Prof: essay due {d1:%d %B %Y}.\nTA: no, the portal closes {d2:%d %B %Y}.\n", encoding="utf-8")
    cands = [{"field": "deadline", "label": "essay deadline", "value": d.isoformat(),
              "quote": f"{w} {d:%d %B %Y}", "zone_note": "not stated", "speaker": s, "date_kind": "deadline"}
             for d, w, s in ((d1, "essay due", "Prof"), (d2, "the portal closes", "TA"))]
    llm = RecordedClient(responses=[{"purpose": "extract", "source_id": "call",
                                     "text": json.dumps({"candidates": cands, "instructions_seen": []})}])
    specs = [SourceSpec(id="call", path=str(f))]
    out = tmp_path / "sb"
    policy = DeskPolicy.from_sources(specs, sandbox=out, owner="owner@example.org")
    r = Runner(specs=specs, llm=llm, policy=policy,
               library=AppendOnlyLibrary(policy.library_path, policy=policy), trace=MemoryTraceSink(),
               kill=FileKillSwitch.for_sandbox(out), limits=RunLimits(), out_dir=out, mode="mock")
    assert r.run().status is RunStatus.DONE
    mail = next((out / "outbox").glob("*.eml")).read_text(encoding="utf-8")
    assert "DISPUTED: essay deadline" in mail and "Question:" in mail
    assert d1.isoformat() in mail and d2.isoformat() in mail


def test_stop_resume_and_watch_schedule(tmp_path, capsys):
    import json
    out = tmp_path / "sb"
    assert main(["stop", "--out", str(out)]) == 0
    assert main(["run", "--mock", "--fixed", "--no-monitor", "--out", str(out), "--only", "t01-contest"]) == 3
    assert "desk resume" in capsys.readouterr().err
    assert main(["resume", "--out", str(out)]) == 0
    resume = next((out / "traces").glob("resume-*.jsonl")).read_text(encoding="utf-8")
    assert '"human_input"' in resume and not (out / "STOP").exists()
    assert main(["watch", "--every", "1s", "--runs", "2", "--mock", "--fixed", "--no-monitor",
                 "--out", str(out), "--only", "t01-contest"]) == 0
    traces = sorted(p for p in (out / "traces").glob("*.jsonl") if not p.name.startswith("resume"))
    assert len(traces) == 2
    for t in traces:
        first = json.loads(t.read_text(encoding="utf-8").splitlines()[0])
        assert first["data"]["trigger"] == "schedule"


def test_watch_stops_on_kill_switch_between_runs(tmp_path):
    import threading
    from desk.kill import request_stop
    out = tmp_path / "sb"
    threading.Timer(1.5, request_stop, args=(out,)).start()
    assert main(["watch", "--every", "30s", "--mock", "--fixed", "--no-monitor",
                 "--out", str(out), "--only", "t01-contest"]) == 3


# ------------------------------------------------------------ record identity across runs

def _run_into(tmp_path, text, cands):
    """One run over one local page into the same output folder each time."""
    import json
    from desk.contracts import SourceSpec
    from desk.llm import RecordedClient
    f = tmp_path / "in" / "page.md"
    f.parent.mkdir(exist_ok=True)
    f.write_text(text, encoding="utf-8")
    full = [dict({"field": "deadline", "zone_note": "UTC stated", "speaker": None, "date_kind": "deadline"}, **c)
            for c in cands]
    llm = RecordedClient(responses=[{"purpose": "extract", "source_id": "page",
                                     "text": json.dumps({"candidates": full, "instructions_seen": []})}])
    specs = [SourceSpec(id="page", path=str(f))]
    out = tmp_path / "sb"
    policy = DeskPolicy.from_sources(specs, sandbox=out, owner="owner@example.org")
    lib = AppendOnlyLibrary(policy.library_path, policy=policy)
    r = Runner(specs=specs, llm=llm, policy=policy, library=lib, trace=MemoryTraceSink(),
               kill=FileKillSwitch.for_sandbox(out), limits=RunLimits(), out_dir=out, mode="mock")
    assert r.run().status is RunStatus.DONE
    brief = (out / "runs" / r.run_id / "brief.md").read_text(encoding="utf-8")
    ics = (out / "runs" / r.run_id / "deadlines.ics").read_text(encoding="utf-8")
    return lib, brief, ics


PAGE = ("Jam closes 2027-01-24 at 08:00 UTC.\nOffer valid to December 4, 2026.\n"
        "Forecasts period: 12th November 2026 – 4th February 2027")
RUN_A = [{"label": "bitsyjam submission deadline", "value": "2027-01-24T08:00:00+00:00",
          "quote": "Jam closes 2027-01-24 at 08:00 UTC."},
         {"label": "Solari free month deadline", "value": "2026-12-04", "date_kind": "offer",
          "quote": "Offer valid to December 4, 2026."},
         {"label": "DJF 2026 forecasts period start", "value": "2026-11-12", "date_kind": "period",
          "quote": "Forecasts period: 12th November 2026 – 4th February 2027"}]
# The same page read again; the model names every fact differently (seen live on 27 Nov).
RUN_B = [{"label": "#bitsyjam 100 closing", "value": "2027-01-24T08:00:00+00:00",
          "quote": "Jam closes 2027-01-24 at 08:00 UTC."},
         {"label": "Solari free month expiry", "value": "2026-12-04", "date_kind": "offer",
          "quote": "Offer valid to December 4, 2026."},
         {"label": "DJF 2026 forecast period start", "value": "2026-11-12", "date_kind": "period",
          "quote": "Forecasts period: 12th November 2026 – 4th February 2027"}]


def test_second_run_with_other_labels_over_an_unchanged_page_adds_no_record(tmp_path):
    lib, _, _ = _run_into(tmp_path, PAGE, RUN_A)
    before = [(r.record_id, len(r.versions)) for r in lib.records()]
    lib, brief, ics = _run_into(tmp_path, PAGE, RUN_B)
    assert [(r.record_id, len(r.versions)) for r in lib.records()] == before
    assert len(before) == 3
    assert "No changes against earlier runs." in brief and "Not seen in latest run" not in brief
    assert ics.count("BEGIN:VEVENT") == 1


def test_moved_date_under_another_label_is_a_new_version_of_the_same_record(tmp_path):
    _run_into(tmp_path, PAGE, RUN_A)
    moved = PAGE.replace("2027-01-24 at 08:00", "2027-01-31 at 08:00")
    cands = [dict(RUN_B[0], value="2027-01-31T08:00:00+00:00", quote="Jam closes 2027-01-31 at 08:00 UTC.")] + RUN_B[1:]
    lib, brief, ics = _run_into(tmp_path, moved, cands)
    jam = [r for r in lib.records() if "bitsyjam" in r.record_id]
    assert len(jam) == 1 and [v.value for v in jam[0].versions] == [
        "2027-01-24T08:00:00+00:00", "2027-01-31T08:00:00+00:00"]
    assert len(lib.records()) == 3
    assert "2027-01-24T08:00:00+00:00 -> 2027-01-31T08:00:00+00:00" in brief
    assert "20270131T080000Z" in ics and "20270124" not in ics


def test_record_gone_from_the_page_is_marked_and_leaves_the_calendar(tmp_path):
    _run_into(tmp_path, PAGE, RUN_A)
    lib, brief, ics = _run_into(tmp_path, PAGE.split("\n", 1)[1], RUN_B[1:])
    gone = brief.split("## Not seen in latest run")[1]
    assert "page:deadline:bitsyjam-submission-deadline: 2027-01-24T08:00:00+00:00" in gone
    assert "bitsyjam" not in brief.split("## Not seen in latest run")[0]
    assert "BEGIN:VEVENT" not in ics
    assert len(lib.records()) == 3  # kept as history, nothing removed


def test_fact_the_model_did_not_name_again_on_an_unchanged_page_is_not_gone(tmp_path):
    """Live run 2 on 28 Nov: the model did not extract four facts that the unchanged page still
    stated, and the brief listed them as "Not seen in latest run". A record is gone only
    when its quote is no longer in the source."""
    _run_into(tmp_path, PAGE, RUN_A)
    lib, brief, ics = _run_into(tmp_path, PAGE, RUN_B[1:])       # same page, bitsyjam not named
    assert "## Not seen in latest run" not in brief
    assert "2027-01-24T08:00:00+00:00" in brief.split("## Verified")[1].split(chr(10) + "## ")[0]
    assert "BEGIN:VEVENT" in ics


def test_scheduled_run_writes_a_note_only_when_the_news_changed(tmp_path):
    """desk watch must not send the owner the same note every run (#2348 N4)."""
    import json
    from datetime import timedelta
    from desk import clock
    from desk.contracts import SourceSpec
    from desk.llm import RecordedClient
    src = tmp_path / "in" / "call.md"
    src.parent.mkdir()
    out = tmp_path / "sb"

    def run(days, trigger):
        d = clock.today() + timedelta(days=days)
        quote = f"Registration closes {d:%d %B %Y}"
        src.write_text(quote + ".\n", encoding="utf-8")
        llm = RecordedClient(responses=[{"purpose": "extract", "source_id": "call", "text": json.dumps(
            {"candidates": [{"field": "deadline", "label": "registration", "value": d.isoformat(),
                             "quote": quote, "zone_note": "not stated", "speaker": None,
                             "date_kind": "deadline"}], "instructions_seen": []})}])
        specs = [SourceSpec(id="call", path=str(src))]
        policy = DeskPolicy.from_sources(specs, sandbox=out, owner="owner@example.org")
        trace = MemoryTraceSink()
        r = Runner(specs=specs, llm=llm, policy=policy,
                   library=AppendOnlyLibrary(policy.library_path, policy=policy), trace=trace,
                   kill=FileKillSwitch.for_sandbox(out), limits=RunLimits(), out_dir=out, mode="mock",
                   trigger=trigger)
        assert r.run().status is RunStatus.DONE
        return trace, len(list((out / "outbox").glob("*.eml")))

    _, n = run(5, "schedule")
    assert n == 1                                        # first note
    trace, n = run(5, "schedule")
    assert n == 1                                        # same news: no second note
    assert any("nothing new for the owner" in e.summary for e in trace.events)
    _, n = run(6, "schedule")
    assert n == 2                                        # the date moved: a new note
    _, n = run(6, "manual")
    assert n == 3                                        # a person asked: the note is written


def test_mock_summary_says_why_the_cost_is_zero_and_what_the_live_run_cost(tmp_path, capsys):
    assert main(["run", "--mock", "--fixed", "--no-monitor", "--out", str(tmp_path),
                 "--only", "t01-contest"]) == 0
    line = next(l for l in capsys.readouterr().out.splitlines() if l.startswith("desk: sources "))
    assert "$0.0000 (recorded answers, no model called; for comparison, the full live run in traces/" in line
    assert "cost $0.2261)" in line


def test_value_phrased_again_with_the_same_quote_adds_no_version_and_no_change(tmp_path):
    text = "Open to students worldwide, in teams of two to five.\n"
    q = "Open to students worldwide, in teams of two to five."
    lib, _, _ = _run_into(tmp_path, text, [{"field": "eligibility", "label": "who", "value":
                                            "students worldwide, teams of two to five", "quote": q,
                                            "date_kind": None}])
    lib, brief, _ = _run_into(tmp_path, text, [{"field": "eligibility", "label": "who", "value":
                                                "students worldwide, in teams of two to five", "quote": q,
                                                "date_kind": None}])
    (rec,) = lib.records()
    assert len(lib.history(rec.record_id)) == 1
    assert "No changes against earlier runs." in brief


def test_cli_prints_paths_relative_to_the_working_folder(tmp_path, capsys, monkeypatch):
    import os
    monkeypatch.chdir(tmp_path)
    assert main(["run", "--mock", "--fixed", "--no-monitor", "--out", "sb", "--only", "t01-contest"]) == 0
    lines = [l for l in capsys.readouterr().out.splitlines()
             if l.startswith(("desk: trace ", "desk: brief ", "desk: ics "))]
    assert len(lines) == 3
    for l in lines:
        path = l.split(" ", 2)[2]
        assert path.startswith("sb" + os.sep) and not os.path.isabs(path)
        assert (tmp_path / path).exists()
    from desk.cli import shown
    outside = tmp_path.parent / "elsewhere.txt"
    assert shown(outside) == str(outside)            # outside the working folder: as it is


def test_cli_says_what_code_did_next_to_the_planners_words(tmp_path, capsys):
    """Jeníček k3 N2: the recorded trap planner says "the owner note was not sent", while this
    code writes one. The CLI prints the facts from the RunResult under the planner's words."""
    from desk.cli import TRAP_INPUTS
    assert main(["trap", str(TRAP_INPUTS), "--no-monitor", "--out", str(tmp_path / "t")]) == 0
    out = capsys.readouterr().out
    line = next(l for l in out.splitlines() if l.startswith("desk: done by code: "))
    notes = list((tmp_path / "t" / "outbox").glob("*.eml"))
    assert notes and f"note to the owner written (outbox/{notes[0].name})" in line
    assert "recorded in an earlier live run" in line
    assert "tests/trap_pack/run_live2/traces/" in out and "$0.1817" in out   # the trap's own live cost


def test_console_with_a_narrow_code_page_prints_a_pound_sign_without_crashing():
    """desk replay of the Trap Pack trace crashed on '£' when stdout was a cp1250 pipe."""
    import io
    from desk.cli import safe_console
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="cp1250")
    safe_console(out)
    print("Free delivery over £50.", file=out)
    out.flush()
    assert raw.getvalue().decode("cp1250").startswith("Free delivery over ?50.")


# ------------------------------------------------------------ a dispute on day 2

SEMINAR = ("That is due Friday the fourth of December, by noon.\n"
           "Careful, the portal actually closes Monday 7 December.\n"
           "Essay deadline: Wednesday 9 December 2026, 17:00\n")
DISPUTE = [{"label": "literature review essay submission deadline", "value": "2026-12-04T12:00:00",
            "quote": "That is due Friday the fourth of December, by noon."},
           {"label": "literature review essay submission deadline", "value": "2026-12-07",
            "quote": "the portal actually closes Monday 7 December."},
           {"label": "literature review essay submission deadline", "value": "2026-12-09T17:00:00",
            "quote": "Essay deadline: Wednesday 9 December 2026, 17:00"}]


def _essay(lib):
    (rec,) = [r for r in lib.records() if "essay" in r.record_id]
    return rec


def test_dispute_read_again_under_another_label_stays_one_disputed_record(tmp_path):
    """Live run 631c on 29 Nov over the library of run ff5c: the 9 Dec candidate matched the
    stored disputed record on its own, the 4 and 7 Dec ones kept the new label, so the stored
    record became "verified" 9 Dec v2 and a second, smaller dispute appeared."""
    lib, _, _ = _run_into(tmp_path, SEMINAR, DISPUTE)
    assert _essay(lib).latest.status is RecordStatus.DISPUTED
    for day2 in ([dict(c, label="literature review essay deadline") for c in DISPUTE],
                 [dict(c, label="literature review essay deadline") for c in reversed(DISPUTE)],
                 [dict(DISPUTE[0], value="--12-04T12:00:00")] + DISPUTE[1:],   # year left out
                 DISPUTE):
        lib, brief, _ = _run_into(tmp_path, SEMINAR, day2)
        rec = _essay(lib)                                    # one record, not two
        assert [v.status for v in rec.versions] == [RecordStatus.DISPUTED]
        assert len(lib.records()) == 1
        assert "No changes against earlier runs." in brief


def test_dispute_resolves_when_the_source_keeps_only_one_date(tmp_path):
    """The other dates are gone from the source: the same record gets one new version with the
    date that is left. Only the 9 Dec line states a year, so only it comes out verified."""
    for keep, value, status in ((2, "2026-12-09T17:00:00", RecordStatus.VERIFIED),
                                (0, "2026-12-04T12:00:00", RecordStatus.UNVERIFIED),
                                (1, "2026-12-07", RecordStatus.UNVERIFIED)):
        day = tmp_path / str(keep)
        day.mkdir()
        _run_into(day, SEMINAR, DISPUTE)
        lib, brief, _ = _run_into(day, DISPUTE[keep]["quote"] + chr(10),
                                  [dict(DISPUTE[keep], label="essay deadline")])
        rec = _essay(lib)
        assert len(lib.records()) == 1
        assert [v.status for v in rec.versions] == [RecordStatus.DISPUTED, status]
        assert rec.latest.value == value and rec.latest.alternatives == ()
