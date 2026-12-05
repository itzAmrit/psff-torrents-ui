#!/usr/bin/env python3
"""qBittorrent-compatible control plane for the regional torrent fleet."""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen


LISTEN_HOST = os.environ.get("TORRENT_CONTROL_LISTEN_HOST", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("TORRENT_CONTROL_LISTEN_PORT", "8091"))
USERNAME = os.environ.get("TORRENT_CONTROL_USERNAME", "amrit")
PASSWORD_FILE = os.environ.get("TORRENT_CONTROL_PASSWORD_FILE", "/run/secrets/qbittorrent.password")
SESSION_COOKIE = "tsff_control_session"
SESSION_TTL_SECONDS = 12 * 60 * 60
MAX_BODY_BYTES = 128 * 1024 * 1024


def load_nodes() -> list[dict[str, object]]:
    path = os.environ.get("TORRENT_CONTROL_NODES_FILE", "/run/secrets/torrent-control-nodes.json")
    try:
        with open(path, encoding="utf-8") as handle:
            nodes = json.load(handle)
    except (OSError, ValueError):
        nodes = [{"id": "europe", "url": "http://qbittorrent:8080/api/v2", "capacity_gib": 1000}]
    if not isinstance(nodes, list) or not nodes:
        raise RuntimeError("torrent control nodes must be a non-empty JSON list")
    normalized = []
    for node in nodes:
        if not isinstance(node, dict) or not node.get("id") or not node.get("url"):
            raise RuntimeError("each torrent control node needs id and url")
        normalized.append(
            {
                "id": str(node["id"]),
                "url": str(node["url"]).rstrip("/"),
                "capacity_gib": float(node.get("capacity_gib", 1000)),
                "reserved_gib": float(node.get("reserved_gib", 0)),
            }
        )
    return normalized


NODES = load_nodes()
NODES_BY_ID = {str(node["id"]): node for node in NODES}
NODE_CLIENTS: dict[str, "NodeClient"] = {}
NODE_CLIENTS_LOCK = threading.Lock()
TORRENT_INDEX: dict[str, str] = {}
TORRENT_INDEX_LOCK = threading.Lock()
SESSIONS: dict[str, float] = {}
SESSIONS_LOCK = threading.Lock()


def read_password() -> str:
    try:
        with open(PASSWORD_FILE, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return os.environ.get("TORRENT_CONTROL_PASSWORD", "")


def parse_cookie_value(headers, name: str) -> str:
    cookie = SimpleCookie()
    if hasattr(headers, "get_all"):
        values = headers.get_all("Set-Cookie", [])
    else:
        value = headers.get("set-cookie") or headers.get("Set-Cookie") or ""
        values = value if isinstance(value, list) else [value]
    for value in values:
        cookie.load(value)
    morsel = cookie.get(name)
    return morsel.value if morsel else ""


def response_headers(headers) -> dict[str, str]:
    return {
        key: value
        for key, value in headers.items()
        if key.lower() in {"content-type", "content-disposition", "content-length", "set-cookie"}
    }


def split_hashes(value: str) -> list[str]:
    return [item for item in str(value or "").replace(",", "|").split("|") if item]


def form_body_with_hashes(body: bytes, hashes: list[str]) -> bytes:
    values = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
    values["hashes"] = ["|".join(hashes)]
    return urlencode(values, doseq=True).encode("utf-8")


class NodeClient:
    def __init__(self, node: dict[str, object]):
        self.node = node
        self.lock = threading.Lock()
        self.cookie = ""

    def _request(self, path: str, method: str = "GET", body: bytes | None = None, content_type: str = ""):
        request = Request(f"{self.node['url']}/{path.lstrip('/')}", method=method, data=body)
        request.add_header("Host", "localhost:8080")
        request.add_header("Referer", "http://localhost:8080/")
        request.add_header("Accept", "application/json, text/plain, */*")
        if content_type:
            request.add_header("Content-Type", content_type)
        if self.cookie:
            request.add_header("Cookie", self.cookie)
        try:
            with urlopen(request, timeout=30) as response:
                return response.status, response_headers(response.headers), response.read()
        except HTTPError as error:
            return error.code, response_headers(error.headers), error.read()

    def login(self) -> None:
        body = urlencode({"username": USERNAME, "password": read_password()}).encode("utf-8")
        status, headers, payload = self._request(
            "/auth/login", "POST", body, "application/x-www-form-urlencoded"
        )
        if status not in {200, 204}:
            raise RuntimeError(f"qBittorrent login failed for {self.node['id']}: HTTP {status} {payload[:120]!r}")
        cookie_name = ""
        sid = ""
        for candidate in ("QBT_SID_8080", "SID", "sid"):
            sid = parse_cookie_value(headers, candidate)
            if sid:
                cookie_name = candidate
                break
        self.cookie = f"{cookie_name}={sid}" if sid else ""
        if not self.cookie:
            raise RuntimeError(f"qBittorrent did not return a session for {self.node['id']}")

    def request(self, path: str, method: str = "GET", body: bytes | None = None, content_type: str = ""):
        with self.lock:
            status, headers, payload = self._request(path, method, body, content_type)
            if status in {401, 403}:
                self.cookie = ""
                self.login()
                status, headers, payload = self._request(path, method, body, content_type)
            return status, headers, payload


def client_for(node_id: str) -> NodeClient:
    with NODE_CLIENTS_LOCK:
        if node_id not in NODE_CLIENTS:
            NODE_CLIENTS[node_id] = NodeClient(NODES_BY_ID[node_id])
        return NODE_CLIENTS[node_id]


def request_node(node_id: str, path: str, method: str = "GET", body: bytes | None = None, content_type: str = ""):
    try:
        return client_for(node_id).request(path, method, body, content_type)
    except (OSError, URLError, RuntimeError) as error:
        return 502, {"Content-Type": "application/json"}, json.dumps({"error": str(error)}).encode()


def aggregate_info(query: str = "") -> list[dict[str, object]]:
    torrents: list[dict[str, object]] = []
    for node in NODES:
        status, _, payload = request_node(str(node["id"]), f"/torrents/info{query}")
        if status != 200:
            continue
        try:
            values = json.loads(payload.decode("utf-8"))
        except ValueError:
            continue
        if not isinstance(values, list):
            continue
        for torrent in values:
            if not isinstance(torrent, dict) or not torrent.get("hash"):
                continue
            enriched = dict(torrent)
            enriched["node_id"] = node["id"]
            torrents.append(enriched)
            with TORRENT_INDEX_LOCK:
                TORRENT_INDEX[str(torrent["hash"])] = str(node["id"])
    return torrents


def torrent_hash_node(torrent_hash: str) -> str | None:
    with TORRENT_INDEX_LOCK:
        node_id = TORRENT_INDEX.get(torrent_hash)
    if node_id:
        return node_id
    aggregate_info()
    with TORRENT_INDEX_LOCK:
        return TORRENT_INDEX.get(torrent_hash)


def aggregate_server_state() -> dict[str, object]:
    state = {"alltime_dl": 0, "alltime_ul": 0, "free_space_on_disk": 0, "dlspeed": 0, "upspeed": 0}
    for node in NODES:
        status, _, payload = request_node(str(node["id"]), "/sync/maindata")
        if status != 200:
            continue
        try:
            value = json.loads(payload.decode("utf-8")).get("server_state", {})
        except ValueError:
            continue
        for key in ("alltime_dl", "alltime_ul", "dlspeed", "upspeed"):
            state[key] += int(value.get(key) or 0)
        if value.get("free_space_on_disk") is not None:
            state["free_space_on_disk"] += int(value["free_space_on_disk"])
    return state


def choose_node() -> str:
    candidates = []
    for node in NODES:
        status, _, payload = request_node(str(node["id"]), "/sync/maindata")
        free_bytes = 0
        if status == 200:
            try:
                server_state = (json.loads(payload.decode("utf-8")) or {}).get("server_state", {})
                free_bytes = int(server_state.get("free_space_on_disk") or 0)
            except (ValueError, TypeError):
                pass
        reserved_bytes = int(float(node["reserved_gib"]) * 1024 * 1024 * 1024)
        candidates.append((max(0, free_bytes - reserved_bytes), free_bytes, str(node["id"])))
    return max(candidates)[2]


class ControlHandler(BaseHTTPRequestHandler):
    server_version = "TSFF-Control/1.0"

    def log_message(self, format: str, *args) -> None:
        print(f"{self.address_string()} {format % args}", flush=True)

    def _session(self) -> str:
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        morsel = cookie.get(SESSION_COOKIE)
        return morsel.value if morsel else ""

    def _authenticated(self) -> bool:
        token = self._session()
        with SESSIONS_LOCK:
            expires = SESSIONS.get(token, 0)
            if expires <= time.time():
                SESSIONS.pop(token, None)
                return False
        return True

    def _send(self, status: int, payload: bytes, headers: dict[str, str] | None = None, cookie: str = "") -> None:
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(payload)

    def _json(self, value: object, status: int = 200, cookie: str = "") -> None:
        self._send(status, json.dumps(value).encode("utf-8"), {"Content-Type": "application/json"}, cookie)

    def _require_auth(self) -> bool:
        if self._authenticated():
            return True
        self._json({"error": "Forbidden"}, HTTPStatus.FORBIDDEN)
        return False

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > MAX_BODY_BYTES:
            raise ValueError("request body is too large")
        return self.rfile.read(length)

    def do_GET(self) -> None:
        path = urlsplit(self.path)
        if path.path == "/api/v2/control/nodes":
            if not self._require_auth():
                return
            self._json({"nodes": [{"id": node["id"]} for node in NODES]})
            return
        if not path.path.startswith("/api/v2/") or not self._require_auth():
            return
        endpoint = path.path.removeprefix("/api/v2/")
        if endpoint == "app/version":
            self._json({"version": "tsff-control-plane-1.0"})
            return
        if endpoint == "torrents/info":
            self._json(aggregate_info(f"?{path.query}" if path.query else ""))
            return
        if endpoint == "transfer/info":
            self._json(aggregate_server_state())
            return
        if endpoint == "sync/maindata":
            values = aggregate_info()
            self._json(
                {
                    "rid": int(time.time()),
                    "full_update": True,
                    "torrents": {str(item["hash"]): item for item in values},
                    "torrents_removed": [],
                    "server_state": aggregate_server_state(),
                }
            )
            return
        if endpoint in {"torrents/files", "sync/torrentPeers"}:
            query = parse_qs(path.query, keep_blank_values=True)
            torrent_hash = (query.get("hash") or [""])[0]
            node_id = torrent_hash_node(torrent_hash)
            if not node_id:
                self._json({"error": "Torrent not found"}, HTTPStatus.NOT_FOUND)
                return
            status, headers, payload = request_node(node_id, f"/{endpoint}?{path.query}" if path.query else f"/{endpoint}")
            self._send(status, payload, headers)
            return
        self._json({"error": f"Unsupported GET endpoint: {endpoint}"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        path = urlsplit(self.path)
        if not path.path.startswith("/api/v2/"):
            self._json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            return
        endpoint = path.path.removeprefix("/api/v2/")
        body = self._read_body()
        if endpoint == "auth/login":
            values = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
            username = (values.get("username") or [""])[0]
            password = (values.get("password") or [""])[0]
            if not secrets.compare_digest(username, USERNAME) or not secrets.compare_digest(password, read_password()):
                self._send(403, b"Fails.", {"Content-Type": "text/plain; charset=utf-8"})
                return
            token = secrets.token_urlsafe(32)
            with SESSIONS_LOCK:
                SESSIONS[token] = time.time() + SESSION_TTL_SECONDS
            self._send(200, b"Ok.", {"Content-Type": "text/plain; charset=utf-8"}, f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax")
            return
        if endpoint == "auth/logout":
            token = self._session()
            with SESSIONS_LOCK:
                SESSIONS.pop(token, None)
            self._send(200, b"Ok.", {"Content-Type": "text/plain; charset=utf-8"}, f"{SESSION_COOKIE}=; Max-Age=0; Path=/; HttpOnly; SameSite=Lax")
            return
        if not self._require_auth():
            return
        content_type = self.headers.get("Content-Type", "")
        if endpoint == "torrents/add":
            status, headers, payload = request_node(choose_node(), "/torrents/add", "POST", body, content_type)
            self._send(status, payload, headers)
            return
        values = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
        hashes = split_hashes((values.get("hashes") or [""])[0])
        if endpoint.startswith("torrents/") and endpoint not in {"torrents/info", "torrents/add"}:
            if not hashes and values.get("hash"):
                hashes = split_hashes(values["hash"][0])
            node_groups: dict[str, list[str]] = {}
            for torrent_hash in hashes:
                node_id = torrent_hash_node(torrent_hash)
                if node_id:
                    node_groups.setdefault(node_id, []).append(torrent_hash)
            if not node_groups:
                self._json({"error": "Torrent not found"}, HTTPStatus.NOT_FOUND)
                return
            results = []
            final_status = 200
            final_headers = {"Content-Type": "text/plain; charset=utf-8"}
            for node_id, node_hashes in node_groups.items():
                routed_body = form_body_with_hashes(body, node_hashes) if "hashes" in values else body
                status, headers, payload = request_node(
                    node_id,
                    f"/{endpoint}",
                    "POST",
                    routed_body,
                    content_type if "hashes" not in values else "application/x-www-form-urlencoded",
                )
                final_status = max(final_status, status)
                final_headers = headers
                results.append(payload)
            self._send(final_status, b"\n".join(results), final_headers)
            return
        self._json({"error": f"Unsupported POST endpoint: {endpoint}"}, HTTPStatus.NOT_FOUND)


def main() -> None:
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), ControlHandler)
    print(f"TSFF_CONTROL_PLANE_LISTENING {LISTEN_HOST}:{LISTEN_PORT} nodes={','.join(NODES_BY_ID)}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
