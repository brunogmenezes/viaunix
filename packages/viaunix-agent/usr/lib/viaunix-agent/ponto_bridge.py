#!/usr/bin/env python3
"""Bridge local Socket.IO (EIO=3 e EIO=4) em localhost:60 para o Ponto Eletronico.

O portal https://ponto-v2.jupiter.com.br/ conecta via Socket.IO (EIO=3) em http://localhost:60
para receber o evento 'info_servico' com {mac, motherboard_id, driver_status},
gravando o cookie 'device_mac' e identificando a estacao nas batidas de ponto facial.

- Escuta apenas em loopback local (127.0.0.1:60 e ::1:60) e somente no modo 'ponto'.
- Se a porta 60 ja estiver em uso por um driver fisico de leitor biometrico, nao interfere.
"""

import glob
import http.server
import json
import queue
import secrets
import socket
import subprocess
import threading
import time
import urllib.parse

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


def encode_eio_payload(packets: list[str], eio: int) -> str:
    if eio <= 3:
        # Engine.IO v3 string framing: "<len>:<packet>"
        return "".join(f"{len(p)}:{p}" for p in packets)
    # Engine.IO v4 framing: RS (\x1e) separated
    return "\x1e".join(packets)


def decode_eio_payload(body: str, eio: int) -> list[str]:
    if not body:
        return []
    if eio > 3:
        return [p for p in body.split("\x1e") if p]
    # Engine.IO v3 string framing: "<len>:<packet><len>:<packet>..."
    packets: list[str] = []
    i = 0
    n = len(body)
    while i < n:
        colon = body.find(":", i)
        if colon < 0:
            break
        len_str = body[i:colon]
        if not len_str.isdigit():
            break
        plen = int(len_str)
        start = colon + 1
        end = start + plen
        packets.append(body[start:end])
        i = end
    return packets


class _Session:
    def __init__(self, sid: str, eio: int):
        self.sid = sid
        self.eio = eio
        self.ns_sid = secrets.token_urlsafe(12)
        self.outbox: queue.Queue[str] = queue.Queue()
        self.last_seen = time.time()


class _SessionStore:
    def __init__(self, info_provider=get_device_info):
        self.info_provider = info_provider
        self.sessions: dict[str, _Session] = {}
        self.lock = threading.Lock()

    def prune(self) -> None:
        now = time.time()
        with self.lock:
            expired = [sid for sid, s in self.sessions.items() if (now - s.last_seen) > 90]
            for sid in expired:
                self.sessions.pop(sid, None)

    def create(self, eio: int) -> _Session:
        self.prune()
        sid = secrets.token_urlsafe(15)
        sess = _Session(sid, eio=eio)
        with self.lock:
            self.sessions[sid] = sess
        return sess

    def get(self, sid: str):
        with self.lock:
            sess = self.sessions.get(sid)
            if sess:
                sess.last_seen = time.time()
            return sess

    def remove(self, sid: str) -> None:
        with self.lock:
            self.sessions.pop(sid, None)


class _BridgeHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, handler_cls, store: _SessionStore, ipv6: bool = False):
        self.address_family = socket.AF_INET6 if ipv6 else socket.AF_INET
        self.store = store
        super().__init__(server_address, handler_cls)

    def server_bind(self):
        if self.address_family == socket.AF_INET6:
            try:
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            except OSError:
                pass
        super().server_bind()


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
        try:
            self.send_response(status)
            self._cors_headers()
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def do_OPTIONS(self) -> None:  # noqa: N802
        try:
            self.send_response(204)
            self._cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/", "/health", "/info"):
            self._send_text(200, json.dumps(self.server.store.info_provider()), "application/json; charset=UTF-8")
            return

        if not parsed.path.startswith("/socket.io"):
            self._send_text(404, "not found")
            return

        qs = urllib.parse.parse_qs(parsed.query)
        sid = (qs.get("sid") or [""])[0]
        eio_raw = (qs.get("EIO") or ["4"])[0]
        eio = 3 if eio_raw == "3" else 4

        if not sid:
            sess = self.server.store.create(eio=eio)
            hs_obj = {
                "sid": sess.sid,
                "upgrades": [],
                "pingInterval": 25000,
                "pingTimeout": 20000,
            }
            if eio > 3:
                hs_obj["maxPayload"] = 1000000
            handshake = "0" + json.dumps(hs_obj, separators=(",", ":"), ensure_ascii=True)
            if eio <= 3:
                # Padrao oficial Socket.IO v2 (EIO=3):
                # 1o GET retorna apenas 0{handshake}; 2o GET (?sid=...) entrega 40 + info_servico
                info = self.server.store.info_provider()
                ev_pkt = "42" + json.dumps(["info_servico", info], separators=(",", ":"), ensure_ascii=True)
                sess.outbox.put("40")
                sess.outbox.put(ev_pkt)
                self._send_text(200, encode_eio_payload([handshake], eio=3))
            else:
                self._send_text(200, encode_eio_payload([handshake], eio=4))
            return

        sess = self.server.store.get(sid)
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
            # EIO=3 usa NOOP (6) quando ocioso (cliente envia ping); EIO=4 servidor envia PING (2)
            packets.append("6" if sess.eio <= 3 else "2")

        sess.last_seen = time.time()
        if any(p.startswith('42["info_servico"') for p in packets):
            info = self.server.store.info_provider()
            print(
                f"[viaunix-agent] ponto_bridge: info_servico entregue (eio={sess.eio}, MAC={info.get('mac') or '-'})",
                flush=True,
            )
        self._send_text(200, encode_eio_payload(packets, eio=sess.eio))

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if not parsed.path.startswith("/socket.io"):
            self._send_text(404, "not found")
            return

        qs = urllib.parse.parse_qs(parsed.query)
        sid = (qs.get("sid") or [""])[0]
        sess = self.server.store.get(sid)
        if sess is None:
            self._send_text(400, json.dumps({"code": 1, "message": "Session ID unknown"}), "application/json")
            return

        length = int(self.headers.get("Content-Length") or "0")
        body = self.rfile.read(min(length, 65536)).decode("utf-8", errors="replace") if length > 0 else ""

        for pkt in decode_eio_payload(body, eio=sess.eio):
            if pkt == "2" and sess.eio <= 3:
                # EIO=3 cliente mandou PING -> responde PONG (3)
                sess.outbox.put("3")
            elif pkt.startswith("40"):
                # EIO=4 cliente pediu CONNECT -> responde CONNECT ACK + info_servico
                if sess.eio > 3:
                    sess.outbox.put("40" + json.dumps({"sid": sess.ns_sid}, separators=(",", ":"), ensure_ascii=True))
                else:
                    sess.outbox.put("40")
                info = self.server.store.info_provider()
                sess.outbox.put("42" + json.dumps(["info_servico", info], separators=(",", ":"), ensure_ascii=True))
            elif pkt.startswith("42"):
                try:
                    ev = json.loads(pkt[2:])
                    if isinstance(ev, list) and ev and ev[0] == "obter_biometria":
                        sess.outbox.put("42" + json.dumps([
                            "obter_biometria",
                            {"success": False, "message": "Leitor biometrico nao conectado nesta estacao."},
                        ], separators=(",", ":"), ensure_ascii=True))
                except ValueError:
                    pass
            elif pkt == "1":
                self.server.store.remove(sid)

        self._send_text(200, "ok", "text/html; charset=UTF-8")


_SERVER_LOCK = threading.Lock()
_SERVERS: list[_BridgeHTTPServer] = []


def start_bridge(port: int = BRIDGE_PORT, info_provider=get_device_info) -> bool:
    """Inicia o bridge local em 127.0.0.1:<port> e ::1:<port> (idempotente)."""
    global _SERVERS
    with _SERVER_LOCK:
        if _SERVERS:
            return True
        store = _SessionStore(info_provider=info_provider)
        started: list[_BridgeHTTPServer] = []

        # 1. IPv4 loopback (obrigatorio)
        try:
            srv4 = _BridgeHTTPServer(("127.0.0.1", port), _SocketIOHandler, store=store, ipv6=False)
            started.append(srv4)
            bound_port = srv4.server_address[1]
        except OSError as exc:
            print(f"[viaunix-agent] ponto_bridge: porta 127.0.0.1:{port} indisponivel ({exc}) — mantendo servico existente.", flush=True)
            return False

        # 2. IPv6 loopback ::1 (melhor esforco para evitar ERR_CONNECTION_REFUSED no Chrome quando localhost resolve ::1)
        try:
            srv6 = _BridgeHTTPServer(("::1", bound_port), _SocketIOHandler, store=store, ipv6=True)
            started.append(srv6)
        except OSError:
            pass

        for srv in started:
            threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True).start()
        _SERVERS = started
        info = info_provider()
        addrs = ", ".join(f"{s.server_address[0]}:{s.server_address[1]}" for s in started)
        print(f"[viaunix-agent] ponto_bridge ativo em {addrs} (MAC={info.get('mac') or '-'})", flush=True)
        return True


def stop_bridge() -> None:
    global _SERVERS
    with _SERVER_LOCK:
        srvs = list(_SERVERS)
        _SERVERS = []
    for srv in srvs:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
