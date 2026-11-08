"""Read public HTML/text pages without executing page code.

Connections use the IP addresses checked by the resolver, including redirects.
The timeout applies to network operations; OS DNS resolution may take longer.
"""

from collections.abc import Mapping
import http.client
import ipaddress
import math
import re
import socket
import ssl
from time import perf_counter
from urllib.parse import quote, urljoin, urlsplit, urlunsplit


class PageError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _public_address(value):
    address = ipaddress.ip_address(value)
    if address.version == 6 and address.ipv4_mapped:
        address = address.ipv4_mapped
    return (address.is_global and not address.is_multicast and not address.is_reserved
            and not address.is_unspecified and not address.is_loopback and not address.is_link_local)


def _validated_url(value):
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise PageError("INVALID_URL", "Provide an HTTP or HTTPS URL of at most 4096 characters.")
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value) or "\\" in value:
        raise PageError("INVALID_URL", "The URL contains unsupported characters.")
    try:
        parts = urlsplit(value)
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            raise ValueError
        if parts.username is not None or parts.password is not None:
            raise ValueError
        if parts.netloc.endswith(":") or parts.hostname.endswith(".."):
            raise ValueError
        host = parts.hostname.rstrip(".").encode("idna").decode("ascii")
        port = parts.port if parts.port is not None else (443 if parts.scheme.lower() == "https" else 80)
        if not host or "%" in host or port not in {80, 443}:
            raise ValueError
        netloc = f"[{host}]" if ":" in host else host
        if parts.port is not None:
            netloc += f":{port}"
        path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
        query = quote(parts.query, safe="/%?:@!$&'()*+,;=-._~")
        return urlunsplit((parts.scheme.lower(), netloc, path, query, "")), host, port
    except (ValueError, UnicodeError):
        raise PageError("INVALID_URL", "Only HTTP(S) URLs without credentials on ports 80 or 443 are supported.") from None


def _resolve_public(host, port, resolver):
    try:
        rows = resolver(host, port, type=socket.SOCK_STREAM)
    except (OSError, ValueError, UnicodeError):
        raise PageError("DNS_ERROR", "The page hostname could not be resolved.") from None
    try:
        addresses = list(dict.fromkeys(row[4][0] for row in rows))
        if not addresses or any(not _public_address(address) for address in addresses):
            raise PageError("BLOCKED_URL", "Only public internet addresses are allowed.")
        return addresses[0]
    except (ValueError, TypeError, IndexError):
        raise PageError("DNS_ERROR", "The hostname returned an invalid address.") from None


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port, address, timeout):
        super().__init__(host, port, timeout=timeout)
        self.address = address

    def connect(self):
        self.sock = socket.create_connection((self.address, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, address, timeout):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        raw = socket.create_connection((self.address, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def _request(url, address, timeout, max_bytes):
    parts = urlsplit(url)
    port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    connection_type = _PinnedHTTPSConnection if parts.scheme == "https" else _PinnedHTTPConnection
    connection = connection_type(parts.hostname, port, address, timeout)
    try:
        target = urlunsplit(("", "", parts.path or "/", parts.query, ""))
        connection.request("GET", target, headers={
            "User-Agent": "MAIE5221-Agent2/0.2",
            "Accept": "text/html,application/xhtml+xml,text/plain",
            "Accept-Encoding": "identity",
        })
        response = connection.getresponse()
        headers = {name.lower(): value for name, value in response.getheaders()}
        # Redirect/error bodies are unnecessary and may be very large.
        body = response.read(max_bytes + 1) if 200 <= response.status < 300 else b""
        return response.status, headers, body
    finally:
        connection.close()


def _clean_text(body, content_type):
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type not in {"text/html", "application/xhtml+xml", "text/plain"}:
        raise PageError("UNSUPPORTED_CONTENT", "The response is not an HTML or plain-text page.")
    if not body:
        return "", ""
    charset_match = re.search(r"charset\s*=\s*[\"']?([^\s;\"']+)", content_type, flags=re.I)
    charset = charset_match.group(1) if charset_match else None
    if media_type == "text/plain":
        try:
            text = body.decode(charset or "utf-8", errors="replace")
        except LookupError:
            text = body.decode("utf-8", errors="replace")
        title = ""
    else:
        try:
            from bs4 import BeautifulSoup
        except ImportError:
            raise PageError("DEPENDENCY_MISSING", "Install beautifulsoup4 to read HTML pages.") from None
        soup = BeautifulSoup(body, "html.parser", from_encoding=charset)
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        for element in soup.select("script, style, noscript, nav, footer, header, aside, form, iframe, svg, template, head"):
            element.decompose()
        for element in soup.select('[hidden], [aria-hidden="true"]'):
            element.decompose()
        section = soup.find("main") or soup.find("article") or soup.body or soup
        text = section.get_text("\n", strip=True)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return " ".join(title.split())[:500], "\n".join(line for line in lines if line)


class PageFetcher:
    """Fetch one public page, with injectable transport/resolver for offline tests.

    ``transport(url, address, timeout, max_bytes)`` returns status, headers, bytes.
    ``resolver`` has the same call signature as ``socket.getaddrinfo``.
    No proxy, browser cookies, JavaScript, or authenticated session is used.
    """

    def __init__(self, timeout=10, max_chars=4000, max_bytes=1_000_000, max_redirects=3, *, transport=None, resolver=None):
        self.timeout = timeout
        self.max_chars = max_chars
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.transport = transport or _request
        self.resolver = resolver or socket.getaddrinfo

    def fetch(self, url, *, deadline=None):
        result = {"url": url if isinstance(url, str) else "", "final_url": "", "status": "error",
                  "title": "", "text": "", "truncated": False, "error": None}
        try:
            if (type(self.timeout) not in {int, float} or not math.isfinite(self.timeout)
                    or not 0 < self.timeout <= 60
                    or type(self.max_chars) is not int or not 1 <= self.max_chars <= 100_000
                    or type(self.max_bytes) is not int or not 1 <= self.max_bytes <= 5_000_000
                    or type(self.max_redirects) is not int or not 0 <= self.max_redirects <= 5):
                raise PageError("INVALID_CONFIG", "Invalid timeout, text limit, byte limit, or redirect limit.")
            if deadline is not None and (type(deadline) not in (int, float) or not math.isfinite(deadline)):
                raise PageError("INVALID_CONFIG", "The deadline must be a finite monotonic timestamp.")
            current = url
            visited = set()
            for redirect_count in range(self.max_redirects + 1):
                current, host, port = _validated_url(current)
                if current in visited:
                    raise PageError("REDIRECT_LOOP", "The page redirected in a loop.")
                visited.add(current)
                if deadline is not None and perf_counter() >= deadline:
                    raise PageError("BUDGET_EXHAUSTED", "The retrieval time budget was exhausted.")
                address = _resolve_public(host, port, self.resolver)
                remaining = self.timeout if deadline is None else min(self.timeout, deadline - perf_counter())
                if remaining <= 0:
                    raise PageError("BUDGET_EXHAUSTED", "The retrieval time budget was exhausted.")
                result["final_url"] = current
                status, headers, body = self.transport(current, address, remaining, self.max_bytes)
                if type(status) is not int or not isinstance(headers, Mapping) or not isinstance(body, bytes):
                    raise PageError("INVALID_RESPONSE", "The page transport returned an invalid response.")
                headers = {str(key).lower(): str(value) for key, value in headers.items()}
                if status in {301, 302, 303, 307, 308}:
                    if not headers.get("location"):
                        raise PageError("INVALID_REDIRECT", "The redirect has no destination.")
                    if redirect_count >= self.max_redirects:
                        raise PageError("TOO_MANY_REDIRECTS", "The page exceeded the redirect limit.")
                    current = urljoin(current, headers["location"])
                    continue
                if status in {500, 502, 503, 504}:
                    raise PageError("HTTP_TRANSIENT_ERROR", "The page returned a temporary server error.")
                if not 200 <= status < 300:
                    raise PageError("HTTP_ERROR", f"The page returned HTTP {status}.")
                if len(body) > self.max_bytes:
                    raise PageError("PAGE_TOO_LARGE", "The page exceeds the response byte limit.")
                if headers.get("content-encoding", "identity").strip().lower() not in {"", "identity"}:
                    raise PageError("UNSUPPORTED_ENCODING", "The server returned unsupported compressed content.")
                title, text = _clean_text(body, headers.get("content-type", ""))
                if not text:
                    raise PageError("EMPTY_PAGE", "The page contains no readable text.")
                result.update(status="success", title=title, text=text[:self.max_chars],
                              truncated=len(text) > self.max_chars)
                break
        except PageError as error:
            result["error"] = {"code": error.code, "message": error.message}
        except (TimeoutError, socket.timeout):
            result["error"] = {"code": "TIMEOUT", "message": "The page request timed out."}
        except ssl.SSLError:
            result["error"] = {"code": "TLS_ERROR", "message": "The secure connection could not be verified."}
        except Exception:
            result["error"] = {"code": "FETCH_ERROR", "message": "The page could not be fetched."}
        return result


def fetch_page(url, max_chars=4000, timeout=10):
    """Convenience wrapper returning the same structured result as PageFetcher."""
    return PageFetcher(timeout=timeout, max_chars=max_chars).fetch(url)
