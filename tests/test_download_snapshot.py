"""The hosted app fetches the real listings from a private store; a bad fetch never replaces good data."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from steppy.listings import download_snapshot

GOOD = {"built_at": "2026-12-06", "listings": [{"id": "housing:1", "source": "housing", "source_url": "https://x/1",
                                               "rent": 25000, "bhk": 2, "locality": "HSR Layout"}]}
PAGES = {"/good": (200, json.dumps(GOOD).encode()), "/bad": (200, b"<html>not json</html>"),
         "/empty": (200, json.dumps({"listings": []}).encode()), "/missing": (404, b"no")}
SEEN = {}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        SEEN["auth"] = self.headers.get("Authorization")
        code, body = PAGES.get(self.path, (404, b""))
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def base():
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_good_download_replaces_the_snapshot_and_sends_the_token(base, tmp_path):
    dest = tmp_path / "snapshot.json"
    assert download_snapshot(base + "/good", dest, token="t0k")
    assert json.loads(dest.read_text(encoding="utf-8"))["listings"][0]["id"] == "housing:1"
    assert SEEN["auth"] == "Bearer t0k"


@pytest.mark.parametrize("page", ["/bad", "/empty", "/missing"])
def test_bad_download_keeps_what_was_there(base, tmp_path, page):
    dest = tmp_path / "snapshot.json"
    dest.write_text("previous", encoding="utf-8")
    assert not download_snapshot(base + page, dest)
    assert dest.read_text(encoding="utf-8") == "previous"


def test_unreachable_store_is_not_fatal(tmp_path):
    assert not download_snapshot("http://127.0.0.1:9/none", tmp_path / "s.json", timeout=2)
    assert not (tmp_path / "s.json").exists()
