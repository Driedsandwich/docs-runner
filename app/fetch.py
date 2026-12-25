import asyncio
import codecs
import ipaddress
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup, CData, NavigableString, Tag

USER_AGENT = "DocsRunner/0.1"
MAX_BYTES = 256 * 1024
DEMO_DIR = Path(__file__).resolve().parent.parent / "demo_docs"
# Elements that sit inside a line of text. Every other element starts and ends a line.
INLINE = frozenset("a abbr b bdi bdo cite code data del dfn em font i ins kbd mark q s samp small span strike strong sub sup time tt u var wbr".split())
BLOCK_STYLE = re.compile(r"display:(?!inline|contents)")
# Class names highlighters give to the wrapper of one code line, or to its number.
CODE_LINE = re.compile(r"(?:^|[-_])line$|^(?:line-?no|line-?nos|line-?numbers?)$", re.IGNORECASE)


class FetchError(Exception):
    pass


def decode_page(data: bytes, declared: str | None) -> str:
    """Decode with the charset the server declared. An unknown or non-text one falls back to UTF-8."""
    try:
        codec = codecs.lookup(declared or "utf-8")
        # Python also registers transforms and escape codecs (base64, unicode_escape, utf-7) under names a server could send.
        if codec._is_text_encoding and codec.name not in {"unicode_escape", "raw-unicode-escape", "unicode-escape", "utf-7", "idna", "punycode"}:
            return data.decode(codec.name, "replace")
    except (LookupError, UnicodeError, ValueError):
        pass
    return data.decode("utf-8", "replace")


def validate_url(url: str) -> str:
    if len(url) > 2048 or any(ord(c) < 33 for c in url) or "\\" in url:
        raise FetchError("Invalid URL")
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None or parts.password is not None:
            raise ValueError()
        if parts.port not in {None, 80, 443} or parts.query or parts.fragment:
            raise ValueError()
        host = parts.hostname.encode("idna").decode("ascii").lower().rstrip(".")
        iphost = f"[{host}]" if ":" in host else host
        netloc = iphost + (f":{parts.port}" if parts.port else "")
        return urlunsplit((parts.scheme, netloc, parts.path or "/", "", ""))
    except (ValueError, UnicodeError):
        raise FetchError("Use a public HTTP(S) URL without credentials, query, fragment or nonstandard port") from None


async def public_ips(host: str) -> list[str]:
    try:
        entries = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM), 5)
    except (OSError, TimeoutError):
        raise FetchError("DNS lookup failed") from None
    addresses = list(dict.fromkeys(entry[4][0] for entry in entries))
    if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses):
        raise FetchError("Private, loopback, link-local and reserved destinations are forbidden")
    return addresses


@dataclass
class Document:
    url: str
    domain: str
    raw: str
    body: str
    builtin: bool = False


class _LineBreak(NavigableString):
    """Marks the edge of a block. A type of its own, so text on the page cannot imitate it."""


def visible_text(root: Tag) -> str:
    """The text with a line break only where the page breaks the line.

    A tag inside a line, such as a syntax-highlighting span, must not split a command into words the page does not show."""
    for node in list(root.find_all("br")):
        node.replace_with("\n")
    for node in list(root.select("pre span, pre code")):
        # Some highlighters start each code line with CSS alone, without a newline in the text.
        if any(CODE_LINE.search(name) for name in node.get_attribute_list("class") if name) and isinstance(node.next_sibling, Tag | NavigableString):
            if not node.get_text().endswith("\n") and not str(node.next_sibling).startswith(("\n", "\r")):
                node.insert_after("\n")
    for node in list(root.find_all(True)):
        if node.name not in INLINE or BLOCK_STYLE.search((node.get("style") or "").replace(" ", "").lower()):
            node.insert_before(_LineBreak(""))
            node.insert_after(_LineBreak(""))
    blocks: list[list[str]] = [[]]
    for node in root.descendants:
        if isinstance(node, _LineBreak):
            blocks.append([])
        elif type(node) in (NavigableString, CData):
            blocks[-1].append(node)
    return "\n".join(text for block in blocks if (text := "".join(block).strip()))


def extract_body(raw: str, content_type: str) -> str:
    if "html" not in content_type:
        return raw
    soup = BeautifulSoup(raw, "html.parser")
    for node in list(soup.find_all(["script", "style", "nav", "footer", "header"])):
        node.decompose()
    for node in list(soup.select('[hidden], [aria-hidden="true"]')):
        node.decompose()
    for node in list(soup.find_all(style=True)):
        # Decomposing a hidden parent clears the attrs of descendants that are
        # already in this list; Tag.get() on such a node raises AttributeError.
        if node.attrs is None:
            continue
        if any(x in (node.get("style") or "").replace(" ", "").lower() for x in ("display:none", "visibility:hidden")):
            node.decompose()
    return visible_text(soup.find("main") or soup.find("article") or soup)


class Fetcher:
    def __init__(self, public_origin: str):
        self.public_origin = public_origin.rstrip("/")

    async def request(self, url: str):
        """Pin the validated IP for the actual socket; retain HTTP Host and TLS SNI."""
        parts = urlsplit(url)
        ips = await public_ips(parts.hostname)
        ip = ips[0]
        host = f"[{ip}]" if ":" in ip else ip
        pinned = urlunsplit((parts.scheme, host + (f":{parts.port}" if parts.port else ""), parts.path, "", ""))
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=10) as client:
            async with client.stream("GET", pinned, headers={"Host": parts.netloc, "User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
                                     extensions={"sni_hostname": parts.hostname}) as response:
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise FetchError("Compressed responses are unsupported")
                data = bytearray()
                async for chunk in response.aiter_bytes(65536):
                    data.extend(chunk)
                    if len(data) > MAX_BYTES:
                        raise FetchError("Page exceeds 256 KiB")
                return response.status_code, dict(response.headers), decode_page(bytes(data), response.charset_encoding)

    async def robots(self, url: str):
        parts = urlsplit(url)
        origin = urlunsplit((parts.scheme, parts.netloc, "/robots.txt", "", ""))
        target = origin
        for _ in range(4):
            status, headers, raw = await self.request(target)
            if status in {301, 302, 303, 307, 308}:
                target = validate_url(urljoin(target, headers.get("location", "")))
                continue
            if status == 404:
                return
            if status != 200:
                raise FetchError("robots.txt unavailable or access denied")
            robot = RobotFileParser(origin)
            robot.parse(raw.splitlines())
            if not robot.can_fetch(USER_AGENT, url):
                raise FetchError("robots.txt disallows DocsRunner")
            return
        raise FetchError("Too many robots.txt redirects")

    async def fetch(self, url: str) -> Document:
        # Bundled demo URLs use the same robots, DNS, HTTP and redirect checks.
        current = validate_url(url)
        async with asyncio.timeout(40):
            for _ in range(5):
                await self.robots(current)
                status, headers, raw = await self.request(current)
                if status in {301, 302, 303, 307, 308}:
                    current = validate_url(urljoin(current, headers.get("location", "")))
                    continue
                if status != 200:
                    raise FetchError(f"Public page unavailable (HTTP {status})")
                kind = headers.get("content-type", "").lower()
                if not any(t in kind for t in ("text/html", "text/plain", "text/markdown")):
                    raise FetchError("Only HTML, plain text and Markdown pages are supported")
                if "html" in kind:
                    soup = BeautifulSoup(raw, "html.parser")
                    if soup.select_one('input[type="password"]'):
                        raise FetchError("Login pages are unsupported")
                body = extract_body(raw, kind)
                if not body.strip():
                    raise FetchError("Public page has no readable content")
                return Document(current, urlsplit(current).hostname, raw, body)
        raise FetchError("Too many redirects")
