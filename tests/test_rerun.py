"""``desk replay --rerun``: the current code runs again on what a trace recorded."""
import json
import shutil
from pathlib import Path

from desk.cli import main as desk_main
from desk.replay import main as replay_main
from desk.rerun import rerun
from desk.trace import read_trace

ROOT = Path(__file__).resolve().parents[1]
TRAP_RUN = ROOT / "tests" / "trap_pack" / "run_live3"
STOPPED = ROOT / "examples" / "live_stop" / "traces" / "20261128T082622Z-e338.jsonl"


def _trap_trace(folder: Path) -> Path:
    return next((folder / "traces").glob("*.jsonl"))


def test_rerun_of_the_committed_live_trap_run_matches(capsys):
    t = _trap_trace(TRAP_RUN)
    rep = rerun(t, read_trace(t))
    assert rep.possible and rep.ok and rep.compared == rep.matched > 0, rep.lines()
    assert replay_main([str(t), "--no-monitor", "--rerun"]) == 0
    out = capsys.readouterr().out
    assert f"rerun check: {rep.compared} of {rep.compared} records match" in out


def test_rerun_of_a_fresh_mock_run_day_one_and_day_two(tmp_path):
    out = tmp_path / "sb"
    for _ in range(2):
        assert desk_main(["run", "--mock", "--no-monitor", "--out", str(out)]) == 0
    traces = sorted((out / "traces").glob("*.jsonl"))
    assert len(traces) == 2
    for t in traces:  # day two starts on day one's library: rerun rebuilds that state first
        rep = rerun(t, read_trace(t))
        assert rep.possible and rep.ok and rep.compared > 0, rep.lines()


def test_rerun_finds_a_tampered_model_answer(tmp_path):
    """Change one recorded extraction answer: the trace and library still agree (replay
    check passes), but the code no longer reaches the stored records."""
    sb = tmp_path / "run"
    shutil.copytree(TRAP_RUN, sb)
    t = _trap_trace(sb)
    lines = t.read_text(encoding="utf-8").splitlines()
    hit = False
    for i, line in enumerate(lines):
        e = json.loads(line)
        if e["type"] == "got" and e.get("tool") == "llm" and e["data"]["request"].get("purpose") != "plan" \
                and "confirm numbers with the venue by Friday" in e["data"]["response"]["text"]:
            e["data"]["response"]["text"] = e["data"]["response"]["text"].replace(
                "confirm numbers with the venue by Friday", "confirm numbers with the venue by Monday")
            lines[i] = json.dumps(e, ensure_ascii=False)
            hit = True
    assert hit, "fixture changed: pick another answer to tamper with"
    t.write_text("\n".join(lines) + "\n", encoding="utf-8")
    rep = rerun(t, read_trace(t))
    assert rep.possible and not rep.ok
    assert any("rsvp" in m for m in rep.mismatches), rep.mismatches
    assert replay_main([str(t), "--no-monitor", "--rerun"]) == 1


def test_rerun_says_why_not_for_a_stopped_run_and_an_older_trace(tmp_path, capsys):
    rep = rerun(STOPPED, read_trace(STOPPED))
    assert not rep.possible and rep.ok
    assert rep.lines()[0].startswith("rerun not possible: the run ended STOPPED")
    # a trace without the model's answers (as older formats wrote them)
    t = tmp_path / "traces" / "old.jsonl"
    t.parent.mkdir()
    src = _trap_trace(TRAP_RUN).read_text(encoding="utf-8").splitlines()
    keep = [x for x in src if not (json.loads(x)["type"] == "got" and json.loads(x).get("tool") == "llm")]
    t.write_text("\n".join(keep) + "\n", encoding="utf-8")
    rep = rerun(t, read_trace(t))
    assert not rep.possible and "no model answers" in rep.why_not
