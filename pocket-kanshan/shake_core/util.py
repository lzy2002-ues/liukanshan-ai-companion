import re
import secrets
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit


def opaque(prefix: str) -> str:
    return prefix + "_" + secrets.token_hex(16)


def timestamp(value: float) -> str:
    return (
        datetime.fromtimestamp(value, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    )


def canonical_url(value: str) -> str:
    parsed = urlsplit(value)
    host = parsed.hostname
    if host in {"zhihu.com", "www.zhihu.com"}:
        host = "www.zhihu.com"
    path = parsed.path.rstrip("/") or "/"
    answer = re.search(r"/answer/(\d+)$", path)
    if answer:
        path = "/answer/" + answer.group(1)
    return urlunsplit(("https", host or "", path, "", ""))
