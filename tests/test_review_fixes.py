"""Regression tests for the Greptile review fixes (correctness and robustness)."""
import asyncio
import json
import os
import sys
from types import SimpleNamespace

import pytest
import requests
from bs4 import BeautifulSoup

from parentsquare_mcp import auth, server
from parentsquare_mcp.client import REQUEST_TIMEOUT, PSClient, make_session
from parentsquare_mcp.parsers import admin
from parentsquare_mcp.parsers.media import parse_photos_page
from parentsquare_mcp.private_files import open_private_append, write_private_text

# --- guardian / student create checks ----------------------------------------

_GUARDIANS = [
    {"name": "Sam Roe", "profile_path": "/schools/7/users/420"},
    {"name": "Alex Doe", "profile_path": "/schools/7/users/42/profile"},
]


def test_guardian_linked_matches_the_whole_user_id():
    assert not admin.guardian_linked(_GUARDIANS[:1], 42)  # /users/420 is not user 42
    assert admin.guardian_linked(_GUARDIANS, 42)
    assert admin.guardian_linked(_GUARDIANS, 420)


def test_guardian_present_ignores_guardians_linked_before_the_create():
    assert admin.guardian_present(_GUARDIANS, "Sam", "Roe")
    assert not admin.guardian_present(_GUARDIANS, "Sam", "Roe", exclude_user_ids={420})


def test_roster_has_student_ignores_students_that_already_existed():
    students = [SimpleNamespace(id=5, name="Roe, Sam")]
    assert admin.roster_has_student(students, "Sam", "Roe")
    assert not admin.roster_has_student(students, "Sam", "Roe", exclude_ids={5})


# --- edit forms keep untouched fields -----------------------------------------

def test_edit_form_values_are_html_unescaped():
    js = (
        '<input type="text" value="Arts &amp; Crafts" name="student[first_name]">'
        '<input type="text" name="student[last_name]" value="O&#39;Neil">'
    )
    fields = admin.extract_student_edit_fields(js)
    assert fields["first_name"] == "Arts & Crafts"
    assert fields["last_name"] == "O'Neil"


# --- media titles ---------------------------------------------------------------

def _photos_page(subject_html: str) -> BeautifulSoup:
    # A photo without a data-asset-id is named after its post's title.
    return BeautifulSoup(
        '<div class="ps-accordion"><div class="ps-accordion-group" id="feed1">'
        f'<a class="subject">{subject_html}</a>'
        '<ul class="attachments"><li class="image"><a class="thumbnail">'
        '<img class="feed-image-thumbnail" src="https://example.com/t.jpg"></a></li></ul>'
        "</div></div>",
        "html.parser",
    )


@pytest.mark.parametrize("subject_html", [
    "Weekly Files",
    '<i class="fa fa-folder"></i> Weekly Files',
    "📁 Weekly Files",
])
def test_media_titles_keep_their_first_letter(subject_html):
    [item] = parse_photos_page(_photos_page(subject_html))
    assert item.title == "Weekly Files"


# --- remove_class_staff -----------------------------------------------------------

def test_remove_class_staff_refuses_an_empty_list_with_a_role(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_app", lambda ctx: SimpleNamespace(client=None))
    monkeypatch.setenv("PS_ENABLE_WRITES", "1")
    monkeypatch.setenv("PS_AUDIT_LOG", str(tmp_path / "audit.log"))
    msg = asyncio.run(server.remove_class_staff(1, user_ids=[], role="ROOM_PARENT", context="CTX"))
    assert msg.startswith("❌")


# --- audit every write exit ---------------------------------------------------------

def _audit_lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_write_without_its_own_audit_entry_is_audited(monkeypatch, tmp_path):
    log = tmp_path / "audit.log"
    monkeypatch.setenv("PS_ENABLE_WRITES", "1")
    monkeypatch.setenv("PS_AUDIT_LOG", str(log))
    monkeypatch.setattr(server, "_app", lambda ctx: SimpleNamespace(client=None))
    asyncio.run(server.remove_class_staff(1, user_ids=[], context="CTX"))
    [entry] = _audit_lines(log)
    assert entry["tool"] == "remove_class_staff" and entry["ok"] is False
    assert entry["detail"].startswith("no write recorded: ❌")


def test_write_that_raises_is_audited(monkeypatch, tmp_path):
    log = tmp_path / "audit.log"
    monkeypatch.setenv("PS_ENABLE_WRITES", "1")
    monkeypatch.setenv("PS_AUDIT_LOG", str(log))

    @server._write_gated
    async def boom(x: int, context=None):
        raise requests.ConnectionError("reset")

    with pytest.raises(requests.ConnectionError):
        asyncio.run(boom(3))
    [entry] = _audit_lines(log)
    assert entry["args"] == {"x": 3} and "ConnectionError" in entry["detail"]


def test_write_with_its_own_audit_entry_is_not_audited_twice(monkeypatch, tmp_path):
    log = tmp_path / "audit.log"
    monkeypatch.setenv("PS_ENABLE_WRITES", "1")
    monkeypatch.setenv("PS_AUDIT_LOG", str(log))

    @server._write_gated
    async def tool(context=None):
        server.audit_write("tool", {}, True)
        return "✅"

    asyncio.run(tool())
    assert len(_audit_lines(log)) == 1


# --- session files --------------------------------------------------------------------

def test_private_text_replaces_the_file(tmp_path):
    path = tmp_path / "cookies.json"
    path.write_text("old")
    write_private_text(path, "new")
    assert path.read_text() == "new"
    assert [p.name for p in tmp_path.iterdir()] == ["cookies.json"]  # no temp file left


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_private_files_are_owner_only(tmp_path):
    path = tmp_path / "cookies.json"
    path.write_text("old")
    os.chmod(path, 0o644)
    write_private_text(path, "new")
    assert path.stat().st_mode & 0o777 == 0o600
    log = tmp_path / "audit.log"
    log.write_text("")
    os.chmod(log, 0o644)
    with open_private_append(log) as fh:
        fh.write("x")
    assert log.stat().st_mode & 0o777 == 0o600


def test_loaded_cookies_keep_the_secure_flag(monkeypatch, tmp_path):
    path = tmp_path / "cookies.json"
    path.write_text(json.dumps({
        "ps_s": {"value": "a", "domain": ".parentsquare.com", "path": "/", "secure": False},
        "old": {"value": "b", "domain": ".parentsquare.com", "path": "/"},
    }))
    monkeypatch.setattr(auth, "COOKIE_FILE", path)
    session = requests.Session()
    assert auth.load_cookies(session)
    secure = {c.name: c.secure for c in session.cookies}
    assert secure == {"ps_s": False, "old": True}


# --- HTTP client ------------------------------------------------------------------------

def test_requests_get_a_default_timeout(monkeypatch):
    seen = {}

    def fake_request(self, method, url, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(requests.Session, "request", fake_request)
    make_session().get("https://www.parentsquare.com/")
    assert seen["timeout"] == REQUEST_TIMEOUT


class _RootSession:
    """Serves the root page; logged out until ``login`` flips ``signed_in``."""

    def __init__(self):
        self.signed_in = False
        self.cookies = requests.cookies.RequestsCookieJar()

    def get(self, url, **kw):
        user = "12345" if self.signed_in else "null"
        text = (f'<meta name="csrf-token" content="tok-{user}">'
                f"<script>gon.user_id={user};</script>")
        return SimpleNamespace(url="https://www.parentsquare.com/", text=text, status_code=200)


def test_csrf_fetch_logs_in_when_the_root_page_is_anonymous(monkeypatch):
    session = _RootSession()
    client = PSClient(session=session)
    monkeypatch.setattr(client, "_relogin", lambda: setattr(session, "signed_in", True))
    assert client._get_csrf_token() == "tok-12345"


class _StreamResp:
    def __init__(self, chunks, headers=None):
        self.chunks = chunks
        self.headers = headers or {}
        self.read = 0

    def iter_content(self, chunk_size):
        for chunk in self.chunks:
            self.read += 1
            yield chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_capped_fetch_stops_reading_past_the_limit(monkeypatch):
    client = PSClient(session=SimpleNamespace())
    resp = _StreamResp([b"x" * 6, b"x" * 6, b"x" * 6])
    monkeypatch.setattr(client, "get_raw", lambda url, stream=False: resp)
    assert client.get_raw_capped("https://x", 10) is None
    assert resp.read == 2


def test_capped_fetch_rejects_a_declared_oversize_body(monkeypatch):
    client = PSClient(session=SimpleNamespace())
    resp = _StreamResp([b"x"], {"content-length": "999"})
    monkeypatch.setattr(client, "get_raw", lambda url, stream=False: resp)
    assert client.get_raw_capped("https://x", 10) is None
    assert resp.read == 0


def test_capped_fetch_returns_body_and_type(monkeypatch):
    client = PSClient(session=SimpleNamespace())
    resp = _StreamResp([b"ab", b"c"], {"content-type": "image/png"})
    monkeypatch.setattr(client, "get_raw", lambda url, stream=False: resp)
    assert client.get_raw_capped("https://x", 10) == (b"abc", "image/png")


def test_failed_discovery_is_not_cached(monkeypatch):
    client = PSClient(session=SimpleNamespace())
    root = BeautifulSoup("<script>gon.user_id=7;gon.institute_id=9;</script>", "html.parser")
    pages = {"/": root}

    def get_page(path, params=None):
        if path in pages:
            return pages[path]
        raise requests.ConnectionError("feeds down")

    monkeypatch.setattr(client, "get_page", get_page)
    monkeypatch.setattr(client, "get_json", lambda *a, **k: {"data": {"attributes": {"name": "S"}}})
    with pytest.raises(requests.ConnectionError):
        client.discover_account()
    assert client.account.user_id == 0  # the next call retries discovery

    pages["/schools/9/feeds"] = BeautifulSoup("<html></html>", "html.parser")
    account = client.discover_account()
    assert account.user_id == 7 and account.schools == {9: "S"}
    assert client.account is account
