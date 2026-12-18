"""Scoped HTTP connections and paced request starts for the notice collectors."""

import http.client
import ssl
import time
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import islice
from threading import Event, Lock, local
from urllib.error import URLError
from urllib.parse import urlsplit


_active = ContextVar("notice_http_session", default=None)
_STALE_SOCKET = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, ssl.SSLEOFError)


def current_session():
    return _active.get()


@contextmanager
def open_request(request, *, timeout, fallback):
    session = current_session()
    if session is None:
        with fallback(request, timeout=timeout) as response:
            yield response
        return
    with session.open(request, timeout) as response:
        yield response


class _PacedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, session):
        super().__init__()
        self.session = session

    def http_open(self, request):
        with self.session.pace(request.full_url):
            return super().http_open(request)


class _PooledHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, session, connections):
        super().__init__()
        self.session = session
        self.connections = connections

    def https_open(self, request):
        # The standard opener still handles proxies, redirects and HTTP errors.
        if (request._tunnel_host or request.get_method() != "GET"
                or request.host not in self.session.hosts):
            with self.session.pace(request.full_url):
                return super().https_open(request)
        connection = self.connections.get(request.host)
        if connection is None:
            connection = http.client.HTTPSConnection(request.host, timeout=request.timeout,
                                                     context=self.session.tls)
            self.connections[request.host] = connection
        reused = connection.sock is not None
        try:
            response = self._request(connection, request)
        except (OSError, http.client.HTTPException) as exc:
            cause = exc.reason if isinstance(exc, URLError) else exc
            if not reused or not isinstance(cause, _STALE_SOCKET):
                raise
            # A server can close an idle socket between requests. Retry this
            # GET once on a fresh connection using the same host pacing.
            response = self._request(connection, request)
        if response.status == 304:
            response.close()  # 304 has no body, so the connection remains reusable.
        elif not 200 <= response.status < 300:
            # urllib may leave an error response unread. Detach this socket as
            # the standard opener does, leaving its response stream readable.
            if connection.sock is not None:
                connection.sock.close()
                connection.sock = None
            del self.connections[request.host]
        response.url = request.full_url
        response.msg = response.reason
        return response

    def _request(self, connection, request):
        connection.timeout = request.timeout
        try:
            try:
                if connection.sock is None:
                    with self.session.pace(request.full_url, connecting=True):
                        pass
                    connection.connect()
                else:
                    connection.sock.settimeout(request.timeout)
                with self.session.pace(request.full_url):
                    connection.request("GET", request.selector, headers=dict(request.header_items()))
            except OSError as exc:
                raise URLError(exc) from exc
            return connection.getresponse()
        except (OSError, http.client.HTTPException):
            connection.close()
            raise


class FetchSession:
    def __init__(self, pacing, *, hosts):
        self.pacing = pacing
        self.hosts = frozenset(hosts)
        self.tls = ssl.create_default_context()
        self.tls.set_alpn_protocols(["http/1.1"])
        self._next_request = {}
        self._gates = {}
        self._lock = Lock()
        self._local = local()
        self._connections = []

    def __enter__(self):
        self._token = _active.set(self)
        return self

    def __exit__(self, *_):
        _active.reset(self._token)
        for connections in self._connections:
            for connection in connections.values():
                connection.close()

    @contextmanager
    def pace(self, address, *, connecting=False):
        parts = urlsplit(address)
        key = (parts.hostname.removeprefix("www."), connecting)
        delay = self.pacing(parts)
        with self._lock:
            gate = self._gates.setdefault(key, Lock())
        # Hold the host gate through the send, so a thread delayed after
        # admission cannot start next to another thread on the same host.
        with gate:
            while (wait := self._next_request.get(key, 0) - time.monotonic()) > 0:
                time.sleep(wait)
            try:
                yield
            finally:
                self._next_request[key] = time.monotonic() + delay

    @contextmanager
    def open(self, request, timeout):
        if not hasattr(self._local, "opener"):
            connections = self._local.connections = {}
            with self._lock:
                self._connections.append(connections)
            self._local.opener = urllib.request.build_opener(
                _PacedHTTPHandler(self), _PooledHTTPSHandler(self, connections))
        with self._local.opener.open(request, timeout=timeout) as response:
            try:
                yield response
            except (OSError, http.client.HTTPException):
                for connection in self._local.connections.values():
                    connection.close()
                raise

    def jobs(self, function, items, *, workers=4):
        """Yield futures in input order with a bounded submission window."""
        failed = Event()

        def run(item):
            token = _active.set(self)
            try:
                return function(item)
            except BaseException:
                failed.set()
                raise
            finally:
                _active.reset(token)

        with ThreadPoolExecutor(max_workers=workers) as executor:
            remaining = iter(items)
            pending = deque()

            def submit(count):
                for item in islice(remaining, count):
                    if failed.is_set():
                        return
                    pending.append((item, executor.submit(run, item)))

            try:
                submit(workers)
                while pending:
                    yield pending.popleft()
                    submit(1)
            finally:
                for _, future in pending:
                    future.cancel()
