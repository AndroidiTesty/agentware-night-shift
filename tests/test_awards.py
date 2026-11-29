"""Past awards for similar contracts (desk.awards): parsing, counts with denominators,
the offline mock path, the policy rule for the one search POST, the trace and replay."""
import json
import socket
from datetime import date

import pytest

from desk import awards
from desk.contracts import Action, EventType, RunStatus, SourceSpec
from desk.fetch import Fetcher
from desk.kill import FileKillSwitch
from desk.library import AppendOnlyLibrary
from desk.limits import RunLimits
from desk.mock import sandbox
from desk.mock_server import FIXTURES
from desk.policy import DeskPolicy
from desk.replay import awards_check
from desk.runner import Runner
from desk.trace import MemoryTraceSink, read_trace

TED = FIXTURES / "ted"
PUB = "692532-2026"


def recorded(name):
    return json.loads((TED / name).read_text(encoding="utf-8"))


# ------------------------------------------------------------------ parsing

def test_notice_id_only_for_ted_notice_urls():
    assert awards.notice_id("https://ted.europa.eu/en/notice/-/detail/692532-2026") == PUB
    assert awards.notice_id("https://ted.europa.eu/en/notice/692532-2026/pdf") == PUB
    assert awards.notice_id("https://TED.europa.eu/de/notice/-/detail/4195-2026/") == "4195-2026"
    assert awards.notice_id("https://ted.europa.eu/en/search/result?q=692532-2026") is None
    assert awards.notice_id("https://example.org/en/notice/-/detail/692532-2026") is None
    assert awards.notice_id("http://127.0.0.1:9/ted/en/notice/-/detail/1-2026", {"127.0.0.1:9"}) == "1-2026"


def test_requests_are_built_from_the_notice_and_the_window():
    assert awards.lookup_body(PUB)["query"] == f"publication-number={PUB}"
    with pytest.raises(ValueError):
        awards.lookup_body("1 OR 1=1")
    body = awards.search_body("73210000", "IRL", date(2026, 11, 29))
    assert body["query"] == ("classification-cpv IN (73210000) AND buyer-country IN (IRL) AND "
                             "notice-type IN (can-standard can-social) AND publication-date >= 20241129")
    assert body["limit"] == 250 and "winner-size" in body["fields"]
    with pytest.raises(ValueError):
        awards.search_body("7321", "IRL", date(2026, 11, 29))


def test_subject_is_the_first_cpv_code_and_the_buyer_country_of_the_recorded_record():
    assert awards.subject(recorded(f"lookup_{PUB}.json"), PUB) == ("73210000", "IRL")
    assert awards.subject({"notices": []}, PUB) == (None, None)


# ------------------------------------------------------------------ counts

def test_counts_on_the_recorded_live_response():
    resp = recorded("awards_73210000_IRL.json")
    st = awards.award_stats(resp["notices"], "IRL", exclude=PUB)
    assert resp["totalNoticeCount"] == st["notices"] == 130
    assert (st["tenders"]["stated"], st["tenders"]["median"], len(st["tenders"]["several_lots"])) == (90, 3, 6)
    assert (st["single_tender"]["count"], st["single_tender"]["of"]) == (19, 90)
    ws = st["winner_size"]
    assert (ws["sme"], ws["large"], ws["stated"]) == (63, 15, 78)
    assert ws["sme"] + ws["large"] == ws["stated"]
    assert (st["foreign_winner"]["count"], st["foreign_winner"]["of"]) == (31, 120)
    # every count names its notices, and each one is in the response
    pubs = {n["publication-number"] for n in resp["notices"]}
    assert set(st["single_tender"]["notices"]) <= pubs and len(st["single_tender"]["notices"]) == 19
    assert st["tenders"]["values"]["493763-2025"] == 1  # stated as "1.0" in the response
    assert set(st["foreign_winner"]["notices"]) <= pubs


def test_a_count_written_as_a_decimal_string_is_counted_and_a_non_whole_one_is_not():
    notices = [{"publication-number": f"{i}-2026", "received-submissions-type-code": ["tenders"],
                "received-submissions-type-val": [v]}
               for i, v in enumerate(["1.0", "3", 4, "2.5", "n/a", "-1", True], start=1)]
    st = awards.award_stats(notices, "IRL")
    assert st["tenders"]["values"] == {"1-2026": 1, "2-2026": 3, "3-2026": 4}
    assert st["single_tender"]["notices"] == ["1-2026"]


def test_missing_fields_shrink_the_denominator_and_are_never_filled_in():
    notices = [
        {"publication-number": "1-2026", "received-submissions-type-code": ["tenders", "t-sme"],
         "received-submissions-type-val": ["1", "1"], "winner-size": ["small"], "winner-country": ["IRL"]},
        {"publication-number": "2-2026", "received-submissions-type-code": ["t-esubm"],
         "received-submissions-type-val": ["4"]},  # no "tenders" count, no winner fields
        {"publication-number": "3-2026", "received-submissions-type-code": ["tenders", "tenders"],
         "received-submissions-type-val": ["2", "5"], "winner-size": ["large", "sme"],
         "winner-country": ["IRL", "FRA"]},  # two lots, winners of two sizes
        {"publication-number": "4-2026", "received-submissions-type-code": ["tenders"],
         "received-submissions-type-val": []},  # codes and values do not pair
        {"publication-number": "5-2026", "received-submissions-type-code": ["tenders"],
         "received-submissions-type-val": ["6"], "winner-size": ["large", "large"],
         "winner-country": ["DEU"]},
        {"publication-number": "6-2026"},  # the source notice itself
    ]
    st = awards.award_stats(notices, "IRL", exclude="6-2026")
    assert st["notices"] == 5
    assert st["tenders"] == {"stated": 2, "of": 5, "median": 3.5, "values": {"1-2026": 1, "5-2026": 6},
                             "several_lots": ["3-2026"]}
    assert st["single_tender"] == {"count": 1, "of": 2, "notices": ["1-2026"]}
    assert (st["winner_size"]["stated"], st["winner_size"]["sme"], st["winner_size"]["large"]) == (2, 1, 1)
    assert st["winner_size"]["several_sizes"] == ["3-2026"]
    assert st["foreign_winner"] == {"count": 2, "of": 3, "notices": ["3-2026", "5-2026"]}
    text = "\n".join(awards.block_lines({
        "source_id": "s", "notice": "6-2026", "cpv": "73210000", "country": "IRL",
        "window": ["2024-11-29", "2026-11-29"], "total": 5, "counts": st, "file": "runs/x/awards_s.json",
        "fetched_on": "2026-11-29", "seq": 7}))
    assert "median 3.5, in the 2 of 5 notices that state one count" in text
    assert "A single tender: 1 of the 2 notices" in text
    assert "SME (micro, small, medium or \"sme\") 1, large 1, in the 2 of 5 notices" in text
    assert "another country than IRL: 2 of the 3 notices" in text
    assert "Small sample: 5 notices" in text
    assert "chance" not in text.lower().replace("not a chance", "")
    assert "%" not in text  # counts with their denominators, no percentages


def test_no_counts_at_all_says_so():
    st = awards.award_stats([], "IRL")
    assert st["tenders"]["median"] is None and st["single_tender"]["of"] == 0


# ------------------------------------------------------------------ policy

def test_search_post_is_allowed_only_to_a_configured_endpoint_and_only_as_a_search(tmp_path):
    ted = SourceSpec(id="ted", url=f"https://ted.europa.eu/en/notice/-/detail/{PUB}")
    p = DeskPolicy.from_sources([ted], sandbox=tmp_path, owner="o@example.org")
    ok = p.check(Action.FETCH, awards.TED_SEARCH_URL, method="POST", purpose="search")
    assert ok.allowed and ok.rule == "read-only-search"
    assert not p.check(Action.FETCH, awards.TED_SEARCH_URL, method="POST").allowed  # not marked a search
    other = p.check(Action.FETCH, "https://api.ted.europa.eu/v3/notices/submit", method="POST", purpose="search")
    assert not other.allowed and other.rule == "read-only-search"
    assert not p.check(Action.FETCH, awards.TED_SEARCH_URL, method="POST", purpose="search",
                       requested_by="source").allowed
    # without a TED notice on the list there is no search endpoint at all
    plain = DeskPolicy.from_sources([SourceSpec(id="x", url="https://example.org/call")],
                                    sandbox=tmp_path, owner="o@example.org")
    assert not plain.check(Action.FETCH, awards.TED_SEARCH_URL, method="POST", purpose="search").allowed
    # other POSTs stay blocked by get-only
    assert p.check(Action.FETCH, "https://ted.europa.eu/form", method="POST").rule == "get-only"


# ------------------------------------------------------------------ the run, offline

def _runner(sb, out, *, endpoints=None, today=date(2026, 11, 29)):
    eps = [sb.ted_api] if endpoints is None else endpoints
    policy = DeskPolicy.from_sources(sb.sources, sandbox=out, owner="owner@example.org", search_endpoints=eps)
    kill = FileKillSwitch.for_sandbox(out)
    trace = MemoryTraceSink()
    r = Runner(specs=sb.sources, llm=sb.llm, policy=policy,
               library=AppendOnlyLibrary(policy.library_path, policy=policy), trace=trace, kill=kill,
               limits=RunLimits(), out_dir=out, mode="mock", ted_hosts=sb.ted_hosts, ted_api=sb.ted_api,
               awards_today=today)
    r.fetcher = Fetcher(r._gate, should_cancel=kill.is_set, timeout=2, backoff=0)
    return r, trace


@pytest.fixture
def local_only(monkeypatch):
    """Any connection to a host other than 127.0.0.1 fails the test."""
    real = socket.getaddrinfo

    def guarded(host, *a, **k):
        assert host in ("127.0.0.1", "localhost"), f"network outside the machine: {host}"
        return real(host, *a, **k)
    monkeypatch.setattr(socket, "getaddrinfo", guarded)


def test_mock_run_shows_the_block_without_network_and_stores_the_raw_response(tmp_path, local_only):
    with sandbox(only={"t33-ted", "t01-contest"}) as sb:
        r, trace = _runner(sb, tmp_path)
        res = r.run()
        posts = [(m, p) for m, p, _ in sb.server.state.log if m == "POST"]
    assert res.status is RunStatus.DONE
    assert posts == [("POST", "/ted-api/v3/notices/search")] * 2  # lookup + one search, nothing else
    brief = open(res.outputs["brief"], encoding="utf-8").read()
    block = brief.split("## Past awards for similar contracts")[1].split("\n## ")[0]
    assert "CPV 73210000 (or a narrower code) and buyer country IRL, published 2024-11-29 to 2026-11-29" in block
    assert "recorded TED response of 2026-11-29" in block
    assert "median 3, in the 90 of 130 notices" in block and "19 of the 90" in block
    assert "31 of the 120 notices" in block and "https://ted.europa.eu/en/notice/-/detail/" in block
    stored = json.loads(open(res.outputs["awards t33-ted"], encoding="utf-8").read())
    assert stored["search"]["response"] == recorded("awards_73210000_IRL.json")  # as received, links too
    assert stored["counts"]["notices"] == 130
    # traced like other reads: called/got pairs with the request, the response and the counts
    got = [e for e in trace.events if e.type == EventType.GOT and e.tool == "ted_search"]
    assert [e.data["kind"] for e in got] == ["lookup", "awards"]
    assert got[1].data["counts"] == stored["counts"]
    assert "links" not in got[1].data["response"]["notices"][0]
    assert f"trace line {got[1].seq}" in block


def test_replay_recomputes_the_counts_offline_and_catches_a_change(tmp_path):
    from desk.cli import main as desk_main
    out = tmp_path / "out"
    assert desk_main(["run", "--mock", "--fixed", "--no-monitor", "--out", str(out), "--only", "t33-ted"]) == 0
    path = next((out / "traces").glob("*.jsonl"))
    assert desk_main(["replay", str(path), "--no-monitor"]) == 0
    events = read_trace(path)
    ok, lines = awards_check(events)
    assert ok and lines[0].startswith("awards check: 1 of 1")
    for e in events:
        if e.tool == "ted_search" and "counts" in e.data:
            e.data["counts"]["single_tender"]["count"] += 1
    assert awards_check(events)[0] is False


def test_second_run_on_the_same_day_reads_the_stored_answer_not_the_api(tmp_path, local_only):
    for _ in range(2):
        with sandbox(only={"t33-ted"}) as sb:
            r, trace = _runner(sb, tmp_path)
            assert r.run().status is RunStatus.DONE
            posts = [p for m, p, _ in sb.server.state.log if m == "POST"]
    assert len(posts) == 1  # only the lookup; the search came from the first run's file
    cached = [e for e in trace.events if e.tool == "ted_search" and e.type == EventType.GOT
              and e.data.get("cached_from")]
    assert len(cached) == 1 and cached[0].data["counts"]["notices"] == 130


def test_blocked_search_is_traced_and_the_brief_says_why(tmp_path):
    with sandbox(only={"t33-ted"}) as sb:
        r, trace = _runner(sb, tmp_path, endpoints=[])
        res = r.run()
        assert not any(m == "POST" for m, _, _ in sb.server.state.log)
    blocked = [e for e in trace.events if e.type == EventType.DECIDED and e.tool == "fetch"
               and e.data.get("decision", {}).get("rule") == "read-only-search"]
    assert blocked and not blocked[0].data["decision"]["allowed"]
    brief = open(res.outputs["brief"], encoding="utf-8").read()
    assert "No past awards shown: the TED notice could not be looked up (blocked:" in brief


def test_sources_that_are_not_ted_notices_search_nothing(tmp_path):
    with sandbox(only={"t01-contest"}) as sb:
        r, trace = _runner(sb, tmp_path)
        res = r.run()
    assert not any(e.tool == "ted_search" for e in trace.events)
    assert "Past awards" not in open(res.outputs["brief"], encoding="utf-8").read()
