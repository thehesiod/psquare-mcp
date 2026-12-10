"""Pins the fetch and download guards against school-authored URLs and names.

Image/file URLs and download names come from post HTML or from the model, so
``get_raw`` must only reach ParentSquare/S3/CloudFront over https (redirect hops
included), and ``download_file`` must keep the saved file inside the download folder.
"""

from types import SimpleNamespace

import pytest

from parentsquare_mcp.client import PSClient
from parentsquare_mcp.download import download_file
from parentsquare_mcp.urls import is_fetchable_url


class RawSession:
    """Serves canned responses per URL for get_raw; records the URLs fetched."""

    def __init__(self, responses):
        self.responses = responses
        self.fetched = []
        self.headers = {}

    def get(self, url, **kw):
        self.fetched.append(url)
        return self.responses[url]


def _ok(body=b"data"):
    return SimpleNamespace(is_redirect=False, raise_for_status=lambda: None, content=body,
                           iter_content=lambda chunk_size: [body], close=lambda: None, headers={})


def _redirect(location):
    return SimpleNamespace(is_redirect=True, headers={"Location": location}, close=lambda: None)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.parentsquare.com/feeds/1/image.png",
        "https://psq-bucket.s3.amazonaws.com/uploads/flyer.pdf",
        "https://psq-bucket.s3.us-west-2.amazonaws.com/flyer.pdf",
        "https://d1abc.cloudfront.net/uploads/photo.jpg",
    ],
)
def test_fetchable_urls(url):
    assert is_fetchable_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://www.parentsquare.com/feeds/1/image.png",
        "https://169.254.169.254/latest/meta-data/",
        "https://localhost:8766/mcp",
        "https://evil.example/?x=parentsquare.com",
        "https://parentsquare.com.evil.example/a.png",
        "file:///etc/passwd",
        # Parser differentials: urlsplit sees a ParentSquare host, urllib3 connects to evil.example.
        r"https://evil.example\@www.parentsquare.com/x",
        r"https://evil.example\.parentsquare.com/x",
        "https://user:pw@www.parentsquare.com/x",
        "https://www.parentsquare.com\t.evil.example/x",
        "https://www.parentsquare.com。evil.example/x",
    ],
)
def test_unfetchable_urls(url):
    assert not is_fetchable_url(url)


def test_get_raw_refuses_foreign_host():
    session = RawSession({})
    with pytest.raises(ValueError, match="non-ParentSquare"):
        PSClient(session=session).get_raw("https://169.254.169.254/latest/meta-data/")
    assert session.fetched == []


def test_get_raw_checks_every_redirect_hop():
    start = "https://www.parentsquare.com/attachments/1/download"
    session = RawSession({start: _redirect("http://10.0.0.5/internal")})
    with pytest.raises(ValueError, match="non-ParentSquare"):
        PSClient(session=session).get_raw(start)
    assert session.fetched == [start]


def test_get_raw_follows_allowed_redirect():
    start = "https://www.parentsquare.com/attachments/1/download"
    final = "https://psq-bucket.s3.amazonaws.com/uploads/flyer.pdf"
    session = RawSession({start: _redirect(final), final: _ok(b"pdf")})
    assert PSClient(session=session).get_raw(start).content == b"pdf"
    assert session.fetched == [start, final]


class FakeClient:
    def get_raw(self, url, stream=False):
        return _ok(b"x")


@pytest.mark.parametrize("name", ["../escape.txt", r"..\escape.txt", "sub/dir/escape.txt"])
def test_download_keeps_only_the_last_name_component(tmp_path, name):
    out = tmp_path / "downloads"
    saved = download_file(FakeClient(), "https://www.parentsquare.com/f", out, name)
    assert saved == out / "escape.txt"
    assert not (tmp_path / "escape.txt").exists()


def test_download_refuses_absolute_path_outside(tmp_path):
    out = tmp_path / "downloads"
    target = tmp_path / "elsewhere" / "evil.txt"
    saved = download_file(FakeClient(), "https://www.parentsquare.com/f", out, str(target))
    assert saved.parent == out
    assert not target.exists()


@pytest.mark.parametrize("name", ["..", "."])
def test_download_rejects_dot_names(tmp_path, name):
    with pytest.raises(ValueError, match="Invalid filename"):
        download_file(FakeClient(), "https://www.parentsquare.com/f", tmp_path, name)


def test_download_numbers_conflicting_names(tmp_path):
    out = tmp_path / "downloads"
    out.mkdir()
    (out / "report.pdf").write_bytes(b"old")
    (out / "report_1.pdf").write_bytes(b"old")
    saved = download_file(FakeClient(), "https://www.parentsquare.com/f", out, "report.pdf")
    assert saved == out / "report_2.pdf"
    assert (out / "report.pdf").read_bytes() == b"old"


def test_download_never_follows_a_dangling_symlink(tmp_path):
    out = tmp_path / "downloads"
    out.mkdir()
    (out / "report.pdf").write_bytes(b"old")
    outside = tmp_path / "outside.pdf"
    try:
        (out / "report_1.pdf").symlink_to(outside)
    except OSError:
        pytest.skip("creating symlinks needs extra privileges on this OS")
    saved = download_file(FakeClient(), "https://www.parentsquare.com/f", out, "report.pdf")
    assert saved == out / "report_2.pdf"
    assert not outside.exists()
