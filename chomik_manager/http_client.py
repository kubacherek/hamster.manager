"""Lekki klient HTTP oparty na bibliotece standardowej Pythona (zero zaleznosci)."""

from dataclasses import dataclass
import gzip
import http.cookiejar
import io
import socket
import time
import urllib.error
import urllib.request

from .errors import ChomikError


@dataclass
class HttpResponse:
    """Ujednolicona odpowiedz HTTP."""

    status_code: int
    headers: dict
    content: bytes
    url: str = ""

    @property
    def ok(self):
        return 200 <= self.status_code < 400

    @property
    def text(self):
        return self.content.decode("utf-8", errors="replace")

    def header(self, name, default=""):
        target = name.lower()
        for key, value in self.headers.items():
            if key.lower() == target:
                return value
        return default


def _is_timeout(exc):
    msg = str(exc).lower()
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return True
    reason = getattr(exc, "reason", None)
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return True
    return "timed out" in msg or "timeout" in msg


def _decompress(raw_bytes, headers):
    encoding = ""
    for key, value in headers.items():
        if key.lower() == "content-encoding":
            encoding = str(value).lower()
            break
    if "gzip" in encoding and raw_bytes:
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw_bytes)) as gz:
                return gz.read()
        except OSError:
            return raw_bytes
    return raw_bytes


class StdlibHttpClient:
    """Klient HTTP z obsluga ciasteczek, gzip i ponawianiem przy timeoutach."""

    def __init__(self, timeout=20, retry_attempts=3, retry_backoff=1.0, use_cookies=True):
        self.timeout = timeout
        self.retry_attempts = retry_attempts
        self.retry_backoff = retry_backoff
        self.cookie_jar = http.cookiejar.CookieJar() if use_cookies else None
        handlers = []
        if self.cookie_jar is not None:
            handlers.append(urllib.request.HTTPCookieProcessor(self.cookie_jar))
        self.opener = urllib.request.build_opener(*handlers)

    def request(self, method, url, headers=None, data=None, retry_on_timeout=True):
        req_headers = dict(headers or {})
        if isinstance(data, str):
            payload = data.encode("utf-8")
        else:
            payload = data

        attempts = self.retry_attempts if retry_on_timeout else 1
        last_exc = None
        for attempt in range(1, attempts + 1):
            req = urllib.request.Request(url, data=payload, headers=req_headers, method=method.upper())
            try:
                with self.opener.open(req, timeout=self.timeout) as resp:
                    raw = _decompress(resp.read(), dict(resp.headers.items()))
                    return HttpResponse(
                        status_code=resp.status,
                        headers=dict(resp.headers.items()),
                        content=raw,
                        url=resp.geturl(),
                    )
            except urllib.error.HTTPError as err:
                raw = _decompress(err.read(), dict(err.headers.items()) if err.headers else {})
                return HttpResponse(
                    status_code=err.code,
                    headers=dict(err.headers.items()) if err.headers else {},
                    content=raw,
                    url=err.geturl() or url,
                )
            except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
                last_exc = exc
                if _is_timeout(exc) and attempt < attempts:
                    time.sleep(self.retry_backoff * attempt)
                    continue
                raise ChomikError(f"Blad polaczenia HTTP ({method} {url}): {exc}") from exc

        raise ChomikError(f"Przekroczono limit prob HTTP ({method} {url}): {last_exc}")
