"""desk add: append a web page to the source list, never fetch, refuse bad or repeated addresses."""
import json
import socket

import pytest

from desk.add_source import AddError, add_source, same_page
from desk.cli import load_sources_file, main


def test_add_creates_the_list_and_keeps_the_rest_of_an_existing_one(tmp_path, monkeypatch, capsys):
    def no_network(*a, **k):
        raise AssertionError("desk add must not open a connection")
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    f = tmp_path / "sources.json"
    assert main(["add", "https://grants.example.eu/sme-call", "--label", "EU SME grant",
                 "--sources", str(f)]) == 0
    out = capsys.readouterr().out
    assert "added eu-sme-grant (https://grants.example.eu/sme-call)" in out and "Nothing was fetched" in out
    d = json.loads(f.read_text(encoding="utf-8"))
    d["owner"], d["fit"] = "me@example.org", {"max_fee": "20 EUR"}
    f.write_text(json.dumps(d), encoding="utf-8")
    assert main(["add", "https://www.example.org/contest", "--sources", str(f)]) == 0
    d = json.loads(f.read_text(encoding="utf-8"))
    assert d["owner"] == "me@example.org" and d["fit"] == {"max_fee": "20 EUR"}
    assert [s["id"] for s in d["sources"]] == ["eu-sme-grant", "example-org-contest"]
    specs, owner = load_sources_file(f)  # the list still loads for desk run
    assert owner == "me@example.org" and specs[1].url == "https://www.example.org/contest"


def test_a_page_already_on_the_list_is_refused(tmp_path, capsys):
    f = tmp_path / "s.json"
    add_source(f, "https://Example.org/call/")
    for again in ("https://example.org/call", "http://example.org/call#dates", "https://EXAMPLE.org:443/call/"):
        with pytest.raises(AddError, match="already on the list as example-org-call"):
            add_source(f, again)
    assert main(["add", "https://example.org/call", "--sources", str(f)]) == 1
    assert "not added: already on the list" in capsys.readouterr().err
    assert same_page("https://example.org/call?round=2") != same_page("https://example.org/call")


@pytest.mark.parametrize("url, why", [
    ("example.org/call", "must start with https://"),
    ("ftp://example.org/call", "must start with https://"),
    ("file:///C:/secrets.txt", "must start with https://"),
    ("https://", "no host"),
    ("https://user:pw@example.org/call", "user name or password"),
    ("https://example.org/call?api_key=abc", "looks like a key"),
    ("https://exa mple.org", "spaces"),
])
def test_bad_addresses_are_refused_with_a_reason(tmp_path, url, why):
    f = tmp_path / "s.json"
    with pytest.raises(AddError, match=why):
        add_source(f, url)
    assert not f.exists()


def test_ids_stay_unique_and_a_broken_list_is_not_touched(tmp_path):
    f = tmp_path / "s.json"
    assert add_source(f, "https://a.example.org/x", label="Call").id == "call"
    assert add_source(f, "https://b.example.org/y", label="Call").id == "call-2"
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(AddError, match="not valid JSON"):
        add_source(bad, "https://example.org/z")
    assert bad.read_text(encoding="utf-8") == "{not json"
