from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit, urlunsplit

from urllib3.util import parse_url

# bucket.s3.amazonaws.com, s3.us-west-2.amazonaws.com, s3-us-west-2.amazonaws.com
_S3_HOST_RE = re.compile(r"(?:.+\.)?s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com")

_SIGNATURE_PARAMS = {"x-amz-signature", "signature"}


def _host(url: str) -> tuple[str, str] | None:
    """Return (scheme, host) only when every parser agrees on the host.

    urllib and urllib3 (which requests uses to connect) split URLs differently:
    ``https://evil.example\\@www.parentsquare.com/`` is www.parentsquare.com to
    urlsplit but evil.example to urllib3. So refuse backslashes, userinfo, whitespace,
    control and non-ASCII characters, and require both parsers to name the same host.
    """
    if not url.isascii() or "\\" in url or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        return None

    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        other = (parse_url(url).host or "").lower()
    except ValueError:
        return None

    if "@" in parsed.netloc or not host or host != other:
        return None

    return parsed.scheme.lower(), host


def is_attachment_href(href: str) -> bool:
    """True when *href* points at a ParentSquare file attachment.

    Matched on the parsed host rather than a substring of the whole URL: these
    hrefs come from school-authored HTML and are later fetched with the caller's
    authenticated session, so ``https://evil.example/?x=s3.amazonaws.com`` must
    not qualify.
    """
    if (parts := _host(href)) is None:
        return False

    _, host = parts
    if _S3_HOST_RE.fullmatch(host):
        return True

    # Pre-signed downloads served through a CDN keep S3's query parameters.
    qs = {key.lower() for key in parse_qs(urlsplit(href).query)}
    return "response-content-disposition" in qs and bool(qs & _SIGNATURE_PARAMS)


def is_fetchable_url(url: str) -> bool:
    """True when *url* may be fetched by get_raw: https on ParentSquare, S3 or CloudFront.

    Image and file URLs come from school-authored HTML, so anything else (an internal
    address, a cloud metadata endpoint, an arbitrary site) is refused.
    """
    if (parts := _host(url)) is None:
        return False

    scheme, host = parts
    if scheme != "https":
        return False

    return (
        host == "parentsquare.com"
        or host.endswith(".parentsquare.com")
        or host.endswith(".cloudfront.net")
        or bool(_S3_HOST_RE.fullmatch(host))
    )


def redact_url(url: str) -> str:
    """Strip the query string and any userinfo, which is where pre-signed URLs carry credentials."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        return "<unparseable url>"

    return urlunsplit((parsed.scheme, f"{host}:{port}" if port else host, parsed.path, "", ""))
