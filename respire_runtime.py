"""Dependency-free Runtime HTTP transport for vendored plugin integrations."""

import hashlib
import hmac
import http.client
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import threading
import time
from urllib.parse import quote, urlsplit


TIMEOUTS = {"health": 3000, "recall": 18000, "write": 60000}
SCOPE_KEYS = ("account_id", "instance_id", "generation", "space_id", "data_dir")
UNSCOPED_POSTS = {
    "/v1/memories/recall": "recall",
    "/v1/memories/candidates": "write",
    "/v1/query-log/mark": "write",
}
SECRET_KEY = re.compile(r"^(?:[\w-]*(?:pass(?:word|wd)|pwd|api[_ -]?key|access[_ -]?key|token|authorization|secret|private[_ -]?key)|\u5bc6\u7801|\u53e3\u4ee4|\u79c1\u94a5)$", re.I)
SECRET_TEXT = re.compile(
    r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|"
    r"\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[A-Za-z0-9_-]{12,}|"
    r"\b(?:sk|rk)_live_[A-Za-z0-9]{8,}|\bAIza[0-9A-Za-z_-]{35}\b|\bAKIA[0-9A-Z]{16}\b|"
    r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}|://[^\s/:?#@]+:[^\s/?#@]+@|"
    r'''(?:pass(?:word|wd)|pwd|api[_ -]?key|access[_ -]?key|token|authorization|secret|private[_ -]?key|\u5bc6\u7801|\u53e3\u4ee4|\u79c1\u94a5)["']?\s*[:=\uFF1A]\s*\S+''', re.I)


def contains_secret(value):
    """Block recognizable credentials before any payload is sent."""
    if isinstance(value, str):
        return bool(SECRET_TEXT.search(value))
    if isinstance(value, (list, tuple)):
        return any(contains_secret(item) for item in value)
    if isinstance(value, dict):
        return any((SECRET_KEY.fullmatch(key) and item is not None and item != "")
                   or contains_secret(item) for key, item in value.items())
    return False


class RuntimeError(Exception):
    def __init__(self, code, message, status=None, problem=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.problem = problem


def _origin(value):
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.password is not None or url.path not in ("", "/") or url.query or url.fragment):
        raise RuntimeError("invalid_url", "Runtime URL must be an HTTP(S) origin without credentials")
    port = url.port
    host = "[{}]".format(url.hostname) if ":" in url.hostname else url.hostname
    if port is not None and port != (443 if url.scheme == "https" else 80):
        host += ":{}".format(port)
    return "{}://{}".format(url.scheme, host)


def _local(url):
    host = urlsplit(url).hostname
    return host in ("localhost", "::1") or bool(re.fullmatch(r"127(?:\.\d{1,3}){3}", host))


def _port_url(port):
    if not re.fullmatch(r"[0-9]+", str(port)) or not 1 <= int(port) <= 65535:
        raise RuntimeError("invalid_port", "Runtime port must be an integer from 1 to 65535")
    return _origin("http://127.0.0.1:{}".format(int(port)))


def _optional_file(path):
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _request_path(path):
    route = urlsplit(path)
    if (not path.startswith("/v1/") or "\\" in path
            or route.fragment or any(part in (".", "..") for part in route.path.split("/"))):
        raise RuntimeError("invalid_path", "Only Runtime /v1/ paths are allowed")
    return route.path


def _scope(value):
    if (not isinstance(value, dict) or not isinstance(value.get("account_id"), str)
            or not value["account_id"] or not isinstance(value.get("instance_id"), str)
            or not value["instance_id"] or type(value.get("generation")) is not int
            or not 0 <= value["generation"] <= 9007199254740991):
        raise RuntimeError("scope_unavailable", "Runtime scope requires account_id, instance_id, and generation")
    return {key: value[key] for key in SCOPE_KEYS if key in value}


def _same_scope(expected, actual):
    if any(expected[key] != actual[key] for key in SCOPE_KEYS if key in expected and key in actual):
        raise RuntimeError("scope_mismatch", "Runtime scope changed; no write was submitted")


def _validate_health(health):
    if (not isinstance(health, dict) or not isinstance(health.get("instance_id"), str)
            or not health["instance_id"] or not isinstance(health.get("capabilities"), list)
            or health.get("status") not in ("ready", "starting", "degraded")):
        raise RuntimeError("invalid_health", "Runtime returned invalid health metadata")
    return health


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RuntimeError("timeout", "Runtime request timed out")
    return remaining


def _expire_socket(wire, expired):
    expired.set()
    try:
        wire.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # A completed response may have closed the socket at the deadline.


def _segment(value):
    if not isinstance(value, str) or not value or value in (".", ".."):
        raise RuntimeError("invalid_id", "A nonempty identifier is required")
    return quote(value, safe="")


class RuntimeClient:
    def __init__(self, *, url=None, port=None, main_data_dir=None, token=None,
                 remote=False, expected_scope=None, env=None, timeouts=None):
        self.env = os.environ if env is None else env
        self.main_data_dir = Path(main_data_dir if main_data_dir is not None else
                                  self.env.get("RSRS_DATA_DIR", Path.home() / ".rsrs"))
        self.remote = bool(remote or url is not None or port is not None)
        if url is not None and port is not None:
            raise RuntimeError("invalid_target", "Specify either url or port")
        self.target = _origin(url) if url is not None else _port_url(port) if port is not None else None
        if self.remote and self.target is None:
            raise RuntimeError("invalid_target", "Remote profiles require an explicit target")
        self.token = token
        self.expected_scope = None if expected_scope is None else _scope(expected_scope)
        self.timeouts = dict(TIMEOUTS, **(timeouts or {}))
        for value in self.timeouts.values():
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise RuntimeError("invalid_timeout", "Timeouts must be positive milliseconds")
        self.url = None
        self.health_info = None

    def connect(self):
        if self.url:
            return self
        if not self.remote and self.token is None:
            if "RSRS_RPC_TOKEN" in self.env:
                self.token = self.env["RSRS_RPC_TOKEN"]
            else:
                token = _optional_file(self.main_data_dir / "runtime" / "token")
                self.token = token.strip() if token is not None else None
        if self.target is None:
            text = _optional_file(self.main_data_dir / "runtime" / "endpoint.json")
            if text is not None:
                endpoint = json.loads(text)
                candidate = _origin(endpoint["url"])
                if not _local(candidate):
                    raise RuntimeError("invalid_endpoint", "Local discovery must name a loopback origin")
                try:
                    health = self._send(candidate, "/v1/health", timeout=self.timeouts["health"])
                    if endpoint.get("instance_id") and endpoint["instance_id"] != health.get("instance_id"):
                        raise RuntimeError("endpoint_mismatch", "Runtime endpoint identity does not match health")
                    self._connected(candidate, health)
                    return self
                except RuntimeError as error:
                    # Only unreachable endpoints advance the documented discovery chain.
                    if error.code not in ("transport_error", "timeout"):
                        raise
        url = self.target or _port_url(self.env.get("RSRS_RPC_PORT", 15169))
        health = self._send(url, "/v1/health", timeout=self.timeouts["health"])
        self._connected(url, health)
        return self

    def _connected(self, url, health):
        _validate_health(health)
        if self.expected_scope is not None:
            _same_scope(self.expected_scope, _scope(health))
        self.url = url
        self.health_info = health

    def _send(self, base, path, method="GET", body=None, timeout=None, *, owner_token=None, proof=None):
        target = urlsplit(base)
        connection_type = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
        budget = (self.timeouts["recall"] if timeout is None else timeout) / 1000
        deadline = time.monotonic() + budget
        connection = connection_type(target.hostname, target.port, timeout=budget)
        watchdog = None
        expired = threading.Event()
        headers = {"Accept": "application/json"}
        auth = owner_token if owner_token is not None else self.token
        if auth and proof is None:
            headers["Authorization"] = "Bearer " + auth
        if proof:
            headers["X-Respire-Handshake-Proof"] = proof
        encoded = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        if encoded is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.connect()
            wire = connection.sock
            # Interrupt slow headers as well as body reads at the shared deadline.
            timer = threading.Timer(_remaining(deadline), _expire_socket, (wire, expired))
            timer.start()
            watchdog = timer
            wire.settimeout(_remaining(deadline))
            connection.request(method, path, body=encoded, headers=headers)
            wire.settimeout(_remaining(deadline))
            response = connection.getresponse()
            _remaining(deadline)
            if not 200 <= response.status < 300:
                problem = None
                if response.status in (422, 503) and "json" in (response.getheader("Content-Type") or "").lower():
                    raw = response.read(65536)
                    if raw:
                        try:
                            parsed = json.loads(raw)
                            if isinstance(parsed, dict):
                                problem = parsed
                        except (ValueError, UnicodeError):
                            problem = None
                problem_code = problem.get("code") if isinstance(problem, dict) and isinstance(problem.get("code"), str) else ""
                code = problem_code if (response.status in (422, 503) and problem_code) else "http_error"
                msg = (
                    "{} (HTTP {})".format(problem_code, response.status)
                    if problem_code in ("candidate_review_required", "index_pending")
                    else "Runtime returned HTTP {}".format(response.status)
                )
                raise RuntimeError(code, msg, response.status, problem=problem)
            if response.status == 204:
                return None
            chunks = []
            while not response.isclosed():
                wire.settimeout(_remaining(deadline))
                chunk = response.read1(65536)
                if not chunk:
                    break
                chunks.append(chunk)
            _remaining(deadline)
            try:
                return json.loads(b"".join(chunks))
            except (ValueError, UnicodeError) as error:
                raise RuntimeError("invalid_json", "Runtime returned invalid JSON") from error
        except (socket.timeout, TimeoutError) as error:
            raise RuntimeError("timeout", "Runtime request timed out") from error
        except (OSError, http.client.HTTPException) as error:
            if expired.is_set():
                raise RuntimeError("timeout", "Runtime request timed out") from error
            raise RuntimeError("transport_error", "Runtime transport failed") from error
        finally:
            if watchdog is not None:
                watchdog.cancel()
                watchdog.join()
            connection.close()

    def health(self):
        self.connect()
        health = _validate_health(self._send(self.url, "/v1/health", timeout=self.timeouts["health"]))
        if self.expected_scope is not None:
            _same_scope(self.expected_scope, _scope(health))
        return health

    def request(self, method, path, body=None, *, deadline=None):
        method = method.upper()
        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            raise RuntimeError("invalid_method", "Unsupported HTTP method")
        route = _request_path(path)
        body = None if body is None else json.loads(json.dumps(body, ensure_ascii=False))
        if contains_secret(body):
            raise RuntimeError("contains_secret", "Remove credentials before submitting this payload")
        if route == "/v1/auth/handshake":
            raise RuntimeError("owner_required", "Use owner_handshake for owner authentication")
        self.connect()
        if route == "/v1/query-log" and method == "GET":
            lease = self.owner_handshake()
            return self._send(self.url, path, method, body, self.timeouts["recall"],
                              owner_token=lease["access_token"])
        write = method != "GET"
        unscoped_tier = UNSCOPED_POSTS.get(route) if method == "POST" else None
        if write and unscoped_tier is None:
            if method == "DELETE" and body is None:
                pinned = _scope(dict(self.health_info, **(self.expected_scope or {})))
                _same_scope(pinned, _scope(self.health()))
            else:
                if not isinstance(body, dict):
                    raise RuntimeError("scope_unavailable", "Guarded write body must be an object")
                submitted = {}
                if "expected_scope" in body:
                    submitted = body["expected_scope"]
                    if not isinstance(submitted, dict):
                        raise RuntimeError("scope_unavailable", "Expected scope must be an object")
                pinned = _scope(dict(self.health_info, **(self.expected_scope or {})))
                expected = _scope(dict(pinned, **submitted))
                _same_scope(pinned, expected)
                _same_scope(expected, _scope(self.health()))
                body = dict(body, expected_scope=expected)
        tier = "health" if route == "/v1/health" else unscoped_tier or ("write" if write else "recall")
        timeout = self.timeouts[tier]
        if deadline is not None:
            timeout = min(timeout, _remaining(deadline) * 1000)
        return self._send(self.url, path, method, body, timeout)

    def owner_handshake(self):
        self.connect()
        if self.remote or not _local(self.url):
            raise RuntimeError("owner_required", "Owner authentication requires local discovery")
        health = self.health()
        if "auth.handshake.v1" not in health.get("capabilities", []):
            raise RuntimeError("owner_unavailable", "Runtime does not advertise owner handshake")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", health["instance_id"]):
            raise RuntimeError("invalid_health", "Unsafe Runtime instance identifier")
        directory = self.main_data_dir / "runtime" / (".owner-credentials-" + health["instance_id"])
        for path in (directory, directory / "secret"):
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or (os.name != "nt" and
                                            (info.st_mode & 0o077 or info.st_uid != os.getuid())):
                raise RuntimeError("owner_permissions", "Owner credential must be private and owned by the current user")
        secret = (directory / "secret").read_bytes()
        if len(secret) != 48:
            raise RuntimeError("owner_credential", "Invalid owner credential record")
        payload = secret[32:] + int(time.time() * 1000).to_bytes(8, "big") + secrets.token_bytes(16) + b"\x08"
        tag = hmac.new(secret[:32], b"respire-local-owner-proof-v1\0" + payload, hashlib.sha256).digest()
        proof = "rhp1_" + (payload + tag).hex()
        lease = self._send(self.url, "/v1/auth/handshake", "POST", {"scopes": ["query-log:read"]},
                           self.timeouts["health"], proof=proof)
        if (not isinstance(lease, dict) or not isinstance(lease.get("access_token"), str)
                or not lease["access_token"] or lease.get("token_type") != "Bearer"
                or type(lease.get("expires_in")) not in (int, float)
                or not math.isfinite(lease["expires_in"]) or lease["expires_in"] <= 0
                or lease.get("scopes") != ["query-log:read"]):
            raise RuntimeError("invalid_lease", "Runtime returned an invalid owner lease")
        return lease

    def recall(self, payload):
        return self.request("POST", "/v1/memories/recall", payload)

    def candidates(self, payload):
        return self.request("POST", "/v1/memories/candidates", payload)

    def write(self, payload):
        return self.request("POST", "/v1/memories", payload)

    def resolve(self, prefix, *, deadline=None):
        return self.request("GET", "/v1/memories/resolve?prefix=" + _segment(prefix), deadline=deadline)

    def receipt(self, operation_id):
        return self.request("GET", "/v1/memories/receipts/" + _segment(operation_id))

    def query_log(self):
        return self.request("GET", "/v1/query-log")
