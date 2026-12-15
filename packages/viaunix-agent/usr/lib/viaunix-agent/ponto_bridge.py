#!/usr/bin/env python3
"""Bridge local Socket.IO v4 (Engine.IO v4) em 127.0.0.1:60 para o Ponto Eletronico.

O portal https://ponto-v2.jupiter.com.br/ conecta via Socket.IO em http://localhost:60
para receber o evento 'info_servico' com {mac, motherboard_id, driver_status},
gravando o cookie 'device_mac' e identificando a estacao nas batidas de ponto facial.

- Escuta apenas em 127.0.0.1:60 (nunca exposto na rede) e somente no modo 'ponto'.
- Se a porta 60 ja estiver em uso por um driver fisico de leitor biometrico, nao interfere.
"""

import glob
import http.server
import json
import os
import queue
import secrets
import socket
import subprocess
import threading
import time
import urllib.parse

BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 60
VIRTUAL_IFACE_PREFIXES = ("lo", "tun", "tap", "wg", "docker", "br-", "veth", "virbr", "ppp", "tailscale")
GENERIC_SERIALS = {"", "none", "default string", "to be filled by o.e.m.", "not specified", "0", "n/a"}


def get_primary_mac() -> str:
    """Retorna o MAC da interface fisica principal em maiusculas (ex: 30:56:0F:0E:70:DB)."""
    def _read_iface_mac(iface: str) -> str:
        if not iface or iface.startswith(VIRTUAL_IFACE_PREFIXES):
            return ""
        p = f"/sys/class/net/{iface}/address"
        try:
            mac = open(p, "r", encoding="utf-8").read().strip().upper()
            if mac and mac != "00:00:00:00:00:00":
                return mac
        except OSError:
            pass
        return ""

    # 1. Interface da rota padrao
    try:
        out = subprocess.check_output(["/usr/sbin/ip", "route", "show", "default"], stderr=subprocess.DEVNULL, text=True, timeout=3)
        for line in out.splitlines():
            parts = line.split()
            if "dev" in parts:
                idx = parts.index("dev")
                if idx + 1 < len(parts):
                    mac = _read_iface_mac(parts[idx + 1])
                    if mac:
                        return mac
    except Exception:
        pass

    # 2. Fallback: primeira interface fisica em /sys/class/net
    for path in sorted(glob.glob("/sys/class/net/*/address")):
        iface = path.split("/")[-2]
        mac = _read_iface_mac(iface)
        if mac:
            return mac
    return ""


def get_motherboard_id() -> str:
    """Retorna serial da placa-mae (DMI) ou fallback seguro para UUID/machine-id."""
    for path in (
        "/sys/class/dmi/id/board_serial",
        "/sys/class/dmi/id/product_serial",
        "/sys/class/dmi/id/product_uuid",
        "/etc/machine-id",
    ):
        try:
            val = open(path, "r", encoding="utf-8").read().strip()
            if val and val.lower() not in GENERIC_SERIALS:
                return val[:128]
        except OSError:
            continue
    return socket.gethostname()


def get_device_info() -> dict:
    return {
        "mac": get_primary_mac(),
        "motherboard_id": get_motherboard_id(),
        "driver_status": "indisponivel",
    }


class _Session:
    def __init__(self, sid: str):
        self.sid = sid
        self.ns_sid = secrets.token_urlsafe(12)
        self.outbox: queue.Queue[str] = queue.Queue()
        self.last_seen = time.time()


class _BridgeServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, handler_cls, info_provider=get_device_info):
        super().__init__(server_address, handler_cls)
        self.info_provider = info_provider
        self.sessions: dict[str, _Session] = {}
        self.sessions_lock = threading.Lock()

    def prune_sessions(self) -> None:
        now = time.time()
        with self.sessions_lock:
            expired = [sid for sid, s in self.sessions.items() if (now - s.last_seen) > 90]
            for sid in expired:
                self.sessions.pop(sid, None)

    def create_session(self) -> _Session:
        self.prune_sessions()
        sid = secrets.token_urlsafe(15)
        sess = _Session(sid)
        with self.sessions_lock:
            self.sessions[sid] = sess
        return sess

    def get_session(self, sid: str):
        with self.sessions_lock:
            sess = self.sessions.get(sid)
            if sess:
                sess.last_seen = time.time()
            return sess


class _SocketIOHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002
        return

    def _cors_headers(self) -> None:
        origin = self.headers.get("Origin") or "*"
        self.send_header("Access-Control-Allow-Origin", origin)
        if origin != "*":
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Credentials", "true")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        req_hdrs = self.headers.get("Access-Control-Request-Headers") or "Content-Type"
        self.send_header("Access-Control-Allow-Headers", req_hdrs)
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send_text(self, status: int, body: str, content_type: str = "text/plain; charset=UTF-8") -> None:
        raw = body.encode("utf-8")
        self.send_response(status)
        self._cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self._cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/", "/health", "/info"):
            self._send_text(200, json.dumps(self.server.info_provider()), "application/json; charset=UTF-8")
            return

        if not parsed.path.startswith("/socket.io"):
            self._send_text(404, "not found")
            return

        qs = urllib.parse.parse_qs(parsed.query)
        sid = (qs.get("sid") or [""])[0]

        if not sid:
            sess = self.server.create_session()
            handshake = json.dumps({
                "sid": sess.sid,
                "upgrades": [],
                "pingInterval": 25000,
                "pingTimeout": 20000,
                "maxPayload": 1000000,
            }, separators=(",", ":"))
            self._send_text(200, "0" + handshake)
            return

        sess = self.server.get_session(sid)
        if sess is None:
            self._send_text(400, json.dumps({"code": 1, "message": "Session ID unknown"}), "application/json")
            return

        packets: list[str] = []
        try:
            first = sess.outbox.get(timeout=20.0)
            packets.append(first)
            while True:
                try:
                    packets.append(sess.outbox.get_nowait())
                except queue.Empty:
                    break
        except queue.Empty:
            # Engine.IO v4 PING para manter o polling vivo sem desconectar
            packets.append("2")

        sess.last_seen = time.time()
        self._send_text(200, "\x1e".join(packets))

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if not parsed.path.startswith("/socket.io"):
            self._send_text(404, "not found")
            return

        qs = urllib.parse.parse_qs(parsed.query)
        sid = (qs.get("sid") or [""])[0]
        sess = self.server.get_session(sid)
        if sess is None:
            self._send_text(400, json.dumps({"code": 1, "message": "Session ID unknown"}), "application/json")
            return

        length = int(self.headers.get("Content-Length") or "0")
        body = self.rfile.read(min(length, 65536)).decode("utf-8", errors="replace") if length > 0 else ""

        for pkt in body.split("\x1e"):
            if not pkt:
                continue
            if pkt.startswith("40"):
                # Socket.IO CONNECT no namespace padrao -> responde CONNECT ACK + evento info_servico
                sess.outbox.put("40" + json.dumps({"sid": sess.ns_sid}, separators=(",", ":")))
                info = self.server.info_provider()
                sess.outbox.put("42" + json.dumps(["info_servico", info], separators=(",", ":")))
            elif pkt.startswith("42"):
                try:
                    ev = json.loads(pkt[2:])
                    if isinstance(ev, list) and ev and ev[0] == "obter_biometria":
                        sess.outbox.put("42" + json.dumps([
                            "obter_biometria",
                            {"success": False, "message": "Leitor biométrico não conectado nesta estação."},
                        ], separators=(",", ":")))
                except ValueError:
                    pass
            elif pkt == "1":
                with self.server.sessions_lock:
                    self.server.sessions.pop(sid, None)

        self._send_text(200, "ok", "text/html; charset=UTF-8")


_SERVER_LOCK = threading.Lock()
_SERVER_INSTANCE: _BridgeServer | None = None
_SERVER_THREAD: threading.Thread | None = None


def start_bridge(host: str = BRIDGE_HOST, port: int = BRIDGE_PORT, info_provider=get_device_info) -> bool:
    """Inicia o bridge local em 127.0.0.1:60 (idempotente). Retorna False se a porta ja estiver ocupada."""
    global _SERVER_INSTANCE, _SERVER_THREAD
    with _SERVER_LOCK:
        if _SERVER_INSTANCE is not None:
            return True
        try:
            srv = _BridgeServer((host, port), _SocketIOHandler, info_provider=info_provider)
        except OSError as exc:
            print(f"[viaunix-agent] ponto_bridge: porta {host}:{port} indisponivel ({exc}) — mantendo servico existente.", flush=True)
            return False
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True)
        t.start()
        _SERVER_INSTANCE = srv
        _SERVER_THREAD = t
        info = info_provider()
        print(f"[viaunix-agent] ponto_bridge ativo em http://{host}:{port} (MAC={info.get('mac') or '-'})", flush=True)
        return True


def stop_bridge() -> None:
    global _SERVER_INSTANCE, _SERVER_THREAD
    with _SERVER_LOCK:
        srv = _SERVER_INSTANCE
        _SERVER_INSTANCE = None
        _SERVER_THREAD = None
    if srv is not None:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
