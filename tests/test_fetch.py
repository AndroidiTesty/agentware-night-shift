import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from desk.fetch import Fetcher, allowlist_gate, host_key


class Handler(BaseHTTPRequestHandler):
    hits: dict = {}

    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", headers=None):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        n = Handler.hits[self.path] = Handler.hits.get(self.path, 0) + 1
        if self.path == "/robots.txt":
            return self._send(200, b"User-agent: *\nDisallow: /private\n")
        if self.path == "/page":
            return self._send(200, b"<p>Deadline: March 3, 2027</p>", {"Content-Type": "text/html"})
        if self.path == "/flaky":
            return self._send(500) if n <= 2 else self._send(200, b"ok")
        if self.path == "/down":
            return self._send(503)
        if self.path == "/gone":
            return self._send(404)
        if self.path == "/away":
            return self._send(302, headers={"Location": "http://evil.example/steal"})
        if self.path == "/hop":
            return self._send(302, headers={"Location": "/page"})
        if self.path == "/big":
            return self._send(200, b"a" * 3000)
        if self.path == "/slow":
            import time
            time.sleep(1.5)
            return self._send(200, b"late")
        return self._send(404)


@pytest.fixture(scope="module")
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def fetcher(base, **kw):
    kw.setdefault("sleep", lambda s: None)
    return Fetcher(allowlist_gate({host_key(base)}), **kw)


def test_ok_and_same_host_redirect(server):
    f = fetcher(server)
    r = f.get(server + "/page")
    assert r.ok and b"March 3" in r.body
    r = f.get(server + "/hop")
    assert r.ok and r.final_url.endswith("/page")


def test_domain_and_scheme_blocked():
    f = Fetcher(allowlist_gate({"example.org"}))
    assert f.get("http://evil.example/x").outcome == "blocked"
    assert "domain not allowed" in f.get("http://evil.example/x").reason
    assert f.get("file:///etc/passwd").outcome == "blocked"


def test_redirect_to_other_host_blocked(server):
    r = fetcher(server).get(server + "/away")
    assert r.outcome == "blocked" and "redirect blocked" in r.reason


def test_robots_disallow(server):
    r = fetcher(server).get(server + "/private/x")
    assert r.outcome == "blocked" and "robots" in r.reason


def test_retries_then_success(server):
    r = fetcher(server).get(server + "/flaky")
    assert r.ok and [a["status"] for a in r.attempts] == [500, 500, 200]


def test_retries_exhausted_and_gone(server):
    r = fetcher(server).get(server + "/down")
    assert r.outcome == "error" and len(r.attempts) == 3
    g = fetcher(server).get(server + "/gone")
    assert g.outcome == "gone" and len(g.attempts) == 1


def test_size_cap(server):
    r = fetcher(server, max_bytes=1000).get(server + "/big")
    assert r.outcome == "too_large"


def test_timeout(server):
    r = fetcher(server, timeout=0.3).get(server + "/slow")
    assert r.outcome == "timeout" and len(r.attempts) == 1


def test_cancel_before_request(server):
    r = fetcher(server, should_cancel=lambda: True).get(server + "/page")
    assert r.outcome == "cancelled"
