#!/usr/bin/env python3
"""ViaUnix Manager - Backend + API de provisionamento, agente, acesso remoto auditado e painel web.

- Armazena maquinas, comandos, sessoes de acesso remoto e auditoria no PostgreSQL.
- Criptografa senhas (adm-*, root e senhas temporarias RustDesk) em AES-256-GCM
  usando chave mestra fora do banco (/etc/viaunix/master.key).
- Login do painel: API Jupiter (restrito a ADMIN_USERS) + conta admin local de emergencia.
- Fluxo de acesso remoto (estilo RustDesk): operador solicita com motivo -> usuario autoriza
  ou recusa na tela da estacao -> senha temporaria unica -> log completo de tudo.
"""

import asyncio
import base64
import csv
import datetime
import gzip
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from typing import Optional

import psycopg2
import psycopg2.extras
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import security_feeds

CONF_PATH = os.environ.get("VIAUNIX_MANAGER_CONF", "/etc/viaunix/manager.conf")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
COOKIE_NAME = "viaunix_session"
SESSION_TTL = 8 * 3600  # 8 horas
LOGIN_ATTEMPTS: dict[str, list[float]] = {}


def load_config() -> dict:
    cfg = {
        "DATABASE_URL": "postgresql://viaunix:viaunix@127.0.0.1/viaunix_manager",
        "MASTER_KEY_FILE": "/etc/viaunix/master.key",
        "SESSION_SECRET": "dev-change-me",
        "PROVISION_TOKEN": "viaunix-provision-alterar-em-producao",
        "JUPITER_API_URL": "https://api.jupiter.com.br/action/Usuario/logar",
        "ADMIN_USERS": "Brunog",
        "LOCAL_ADMIN_USER": "admin",
        "LOCAL_ADMIN_HASH": "",
        "RUSTDESK_SERVER": "172.16.152.2",
        "REPO_PACKAGES_PATH": "/var/www/html/viaunix/apt/dists/trixie/main/binary-amd64/Packages",
        "VERSION_FILE": "/opt/viaunix/VERSION",
        "CURRENT_VERSION": "",
        "FEEDS_DIR": "/var/lib/viaunix-manager/feeds",
    }
    if os.path.isfile(CONF_PATH):
        with open(CONF_PATH, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


CFG = load_config()
FEEDS_DIR = security_feeds.resolve_feeds_dir(CFG.get("FEEDS_DIR", ""))


def load_master_key() -> bytes:
    path = CFG["MASTER_KEY_FILE"]
    with open(path, "r", encoding="utf-8") as f:
        raw = base64.b64decode(f.read().strip())
    if len(raw) != 32:
        raise RuntimeError(f"Chave mestra em {path} precisa ter 32 bytes (AES-256).")
    return raw


def encrypt_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    key = load_master_key()
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return "v1:" + base64.b64encode(nonce + ct).decode("ascii")


def decrypt_secret(token: str) -> str:
    if not token:
        return ""
    if not token.startswith("v1:"):
        return token
    raw = base64.b64decode(token[3:])
    nonce, ct = raw[:12], raw[12:]
    key = load_master_key()
    return AESGCM(key).decrypt(nonce, ct, None).decode("utf-8")


def sha256_hex(val: str) -> str:
    return hashlib.sha256(val.encode("utf-8")).hexdigest()


def verify_scrypt_hash(password: str, stored: str) -> bool:
    if not stored or ":" not in stored:
        return False
    try:
        salt_hex, hash_hex = stored.split(":", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except ValueError:
        return False
    actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(actual, expected)


def make_session_cookie(username: str) -> str:
    exp = int(time.time()) + SESSION_TTL
    payload = f"{username}|{exp}".encode("utf-8")
    b64 = base64.urlsafe_b64encode(payload).decode("ascii")
    sig = hmac.new(CFG["SESSION_SECRET"].encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def parse_session_cookie(cookie: Optional[str]) -> Optional[str]:
    if not cookie or "." not in cookie:
        return None
    b64, sig = cookie.rsplit(".", 1)
    expected = hmac.new(CFG["SESSION_SECRET"].encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        decoded = base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8")
        username, exp_str = decoded.rsplit("|", 1)
        if int(exp_str) < int(time.time()):
            return None
        return username
    except (ValueError, OSError):
        return None


def verify_jupiter_api(username: str, password: str) -> bool:
    payload = json.dumps({"usuario": username, "senha": password}).encode("utf-8")
    req = urllib.request.Request(
        CFG["JUPITER_API_URL"],
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            token = data.get("accessToken") if isinstance(data, dict) else None
            return isinstance(token, str) and bool(token.strip())
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False


@contextmanager
def db_conn():
    conn = psycopg2.connect(CFG["DATABASE_URL"])
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS machine_groups (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    color TEXT NOT NULL DEFAULT '#38bdf8',
                    created_by TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_machine_groups_name_lower ON machine_groups (LOWER(name));

                CREATE TABLE IF NOT EXISTS machines (
                    id SERIAL PRIMARY KEY,
                    hostname TEXT UNIQUE NOT NULL,
                    usuario TEXT UNIQUE NOT NULL,
                    senha_enc TEXT NOT NULL,
                    root_senha_enc TEXT NOT NULL DEFAULT '',
                    agent_token_hash TEXT NOT NULL DEFAULT '',
                    mac TEXT NOT NULL DEFAULT '',
                    serial TEXT NOT NULL DEFAULT '',
                    ip_origem TEXT NOT NULL DEFAULT '',
                    ip_local TEXT NOT NULL DEFAULT '',
                    vpn_ip TEXT NOT NULL DEFAULT '',
                    rustdesk_id TEXT NOT NULL DEFAULT '',
                    logged_user TEXT NOT NULL DEFAULT '',
                    os_version TEXT NOT NULL DEFAULT '',
                    cpu_percent REAL,
                    mem_percent REAL,
                    disk_percent REAL,
                    uptime_sec BIGINT,
                    last_seen TIMESTAMPTZ,
                    instalado_em TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                ALTER TABLE machines ADD COLUMN IF NOT EXISTS vpn_ip TEXT NOT NULL DEFAULT '';
                ALTER TABLE machines ADD COLUMN IF NOT EXISTS rustdesk_id TEXT NOT NULL DEFAULT '';
                ALTER TABLE machines ADD COLUMN IF NOT EXISTS display_name TEXT NOT NULL DEFAULT '';
                ALTER TABLE machines ADD COLUMN IF NOT EXISTS notes TEXT NOT NULL DEFAULT '';
                ALTER TABLE machines ADD COLUMN IF NOT EXISTS group_id INTEGER REFERENCES machine_groups(id) ON DELETE RESTRICT;
                ALTER TABLE machines ADD COLUMN IF NOT EXISTS policy_hash TEXT NOT NULL DEFAULT '';
                ALTER TABLE machines ADD COLUMN IF NOT EXISTS kiosk_mode TEXT NOT NULL DEFAULT '';
                ALTER TABLE machines ADD COLUMN IF NOT EXISTS kiosk_url TEXT NOT NULL DEFAULT '';
                ALTER TABLE machines ADD COLUMN IF NOT EXISTS kiosk_applied TEXT NOT NULL DEFAULT '';

                CREATE TABLE IF NOT EXISTS commands (
                    id SERIAL PRIMARY KEY,
                    machine_id INTEGER NOT NULL REFERENCES machines(id) ON DELETE CASCADE,
                    action TEXT NOT NULL,
                    payload TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    output TEXT NOT NULL DEFAULT '',
                    requested_by TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    finished_at TIMESTAMPTZ
                );

                CREATE TABLE IF NOT EXISTS remote_sessions (
                    id SERIAL PRIMARY KEY,
                    machine_id INTEGER NOT NULL REFERENCES machines(id) ON DELETE CASCADE,
                    hostname TEXT NOT NULL,
                    operator TEXT NOT NULL,
                    operator_ip TEXT NOT NULL DEFAULT '',
                    station_user TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    rustdesk_id TEXT NOT NULL DEFAULT '',
                    otp_enc TEXT NOT NULL DEFAULT '',
                    requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    responded_at TIMESTAMPTZ,
                    ended_at TIMESTAMPTZ
                );
                ALTER TABLE remote_sessions ADD COLUMN IF NOT EXISTS monitors_json TEXT NOT NULL DEFAULT '[]';

                CREATE TABLE IF NOT EXISTS audit_log (
                    id SERIAL PRIMARY KEY,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target_hostname TEXT NOT NULL DEFAULT '',
                    ip TEXT NOT NULL DEFAULT '',
                    details TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS portal_users (
                    id SERIAL PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL DEFAULT 'suporte',
                    active BOOLEAN NOT NULL DEFAULT TRUE,
                    can_remote BOOLEAN NOT NULL DEFAULT TRUE,
                    can_vault BOOLEAN NOT NULL DEFAULT FALSE,
                    can_commands BOOLEAN NOT NULL DEFAULT TRUE,
                    can_shell BOOLEAN NOT NULL DEFAULT FALSE,
                    can_edit_machines BOOLEAN NOT NULL DEFAULT TRUE,
                    can_delete_machines BOOLEAN NOT NULL DEFAULT FALSE,
                    can_audit BOOLEAN NOT NULL DEFAULT TRUE,
                    can_manage_users BOOLEAN NOT NULL DEFAULT FALSE,
                    created_by TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL DEFAULT '',
                    updated_by TEXT NOT NULL DEFAULT '',
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS security_policies (
                    scope_type TEXT NOT NULL,
                    scope_id INTEGER NOT NULL,
                    config_json TEXT NOT NULL DEFAULT '{}',
                    updated_by TEXT NOT NULL DEFAULT '',
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (scope_type, scope_id)
                );
            """)
            # Garante que os administradores iniciais de ADMIN_USERS existam na tabela portal_users
            for raw_u in CFG.get("ADMIN_USERS", "").split(","):
                u = raw_u.strip()
                if not u:
                    continue
                cur.execute("SELECT 1 FROM portal_users WHERE LOWER(username)=LOWER(%s)", (u,))
                if not cur.fetchone():
                    cur.execute(
                        """
                        INSERT INTO portal_users (
                            username, display_name, role, active,
                            can_remote, can_vault, can_commands, can_shell,
                            can_edit_machines, can_delete_machines, can_audit, can_manage_users,
                            created_by
                        ) VALUES (%s, %s, 'admin', TRUE, TRUE, TRUE, TRUE, TRUE, TRUE, TRUE, TRUE, TRUE, 'config')
                        """,
                        (u, u),
                    )


PERM_KEYS = (
    "can_remote",
    "can_vault",
    "can_commands",
    "can_shell",
    "can_edit_machines",
    "can_delete_machines",
    "can_audit",
    "can_manage_users",
)

ROLE_PRESETS = {
    "admin": {k: True for k in PERM_KEYS},
    "suporte": {
        "can_remote": True,
        "can_vault": False,
        "can_commands": True,
        "can_shell": False,
        "can_edit_machines": True,
        "can_delete_machines": False,
        "can_audit": True,
        "can_manage_users": False,
    },
    "visualizador": {
        "can_remote": False,
        "can_vault": False,
        "can_commands": False,
        "can_shell": False,
        "can_edit_machines": False,
        "can_delete_machines": False,
        "can_audit": True,
        "can_manage_users": False,
    },
}


def resolve_portal_user(username: str) -> Optional[dict]:
    if not username:
        return None
    if username == CFG["LOCAL_ADMIN_USER"]:
        return {
            "username": username,
            "display_name": "Administrador Local",
            "role": "admin",
            "active": True,
            "is_local_admin": True,
            "perms": {k: True for k in PERM_KEYS},
        }
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT * FROM portal_users WHERE LOWER(username)=LOWER(%s)", (username,))
            row = cur.fetchone()
    if not row or not row["active"]:
        return None
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"] or row["username"],
        "role": row["role"],
        "active": bool(row["active"]),
        "is_local_admin": False,
        "perms": {k: bool(row[k]) for k in PERM_KEYS},
    }


def add_audit(cur, actor: str, action: str, target_hostname: str = "", ip: str = "", details: str = "") -> None:
    cur.execute(
        "INSERT INTO audit_log (actor, action, target_hostname, ip, details) VALUES (%s, %s, %s, %s, %s)",
        (actor, action, target_hostname, ip, details),
    )


def client_ip(request: Request) -> str:
    fwd = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return fwd or (request.client.host if request.client else "")


def check_login_rate_limit(ip: str) -> None:
    now = time.time()
    recent = [t for t in LOGIN_ATTEMPTS.get(ip, []) if now - t < 60]
    if len(recent) >= 10:
        raise HTTPException(status_code=429, detail="Muitas tentativas de login. Aguarde 1 minuto.")
    recent.append(now)
    LOGIN_ATTEMPTS[ip] = recent


def require_user(request: Request) -> dict:
    username = parse_session_cookie(request.cookies.get(COOKIE_NAME))
    if not username:
        raise HTTPException(status_code=401, detail="Nao autenticado")
    u = resolve_portal_user(username)
    if not u:
        raise HTTPException(status_code=401, detail="Acesso desativado ou revogado")
    return u


def require_perm(*perms: str):
    def _dep(user: dict = Depends(require_user)) -> dict:
        if perms and not any(user["perms"].get(p) for p in perms):
            raise HTTPException(status_code=403, detail="Sem permissao para executar esta acao")
        return user
    return _dep


app = FastAPI(title="ViaUnix Manager", docs_url=None, redoc_url=None)
if os.path.isdir("/usr/share/novnc"):
    app.mount("/novnc", StaticFiles(directory="/usr/share/novnc"), name="novnc")

# Relay WebSocket VNC em memoria: session_id -> {"agent": WebSocket, "viewer": WebSocket, "ready": asyncio.Event}
ACTIVE_VNC: dict[int, dict] = {}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


_VERSION_CACHE: dict = {"ts": 0.0, "version": "", "source": ""}


def extract_viaunix_version(os_version: str) -> str:
    if not os_version:
        return ""
    m = re.search(r"ViaUnix\s+(\d+(?:\.\d+)+)", os_version, re.IGNORECASE)
    return m.group(1) if m else ""


def parse_version_tuple(version_str: str) -> tuple[int, ...]:
    if not version_str:
        return ()
    parts = []
    for p in version_str.strip().split("."):
        m = re.match(r"^(\d+)", p)
        if not m:
            break
        parts.append(int(m.group(1)))
    return tuple(parts)


def is_version_outdated(station_ver: str, latest_ver: str) -> bool:
    if not latest_ver:
        return False
    if not station_ver:
        return True
    s_t = parse_version_tuple(station_ver)
    l_t = parse_version_tuple(latest_ver)
    if not s_t or not l_t:
        return False
    return s_t < l_t


def _read_version_from_packages(path: str) -> str:
    if not path:
        return ""
    candidates = [path]
    if not path.endswith(".gz"):
        candidates.append(path + ".gz")
    for p in candidates:
        if not os.path.isfile(p):
            continue
        try:
            opener = gzip.open if p.endswith(".gz") else open
            with opener(p, "rt", encoding="utf-8", errors="ignore") as f:
                in_pkg = False
                best_ver = ""
                for raw in f:
                    line = raw.strip()
                    if not line:
                        in_pkg = False
                        continue
                    if line.startswith("Package:"):
                        in_pkg = (line.split(":", 1)[1].strip() == "viaunix-release")
                    elif in_pkg and line.startswith("Version:"):
                        v = line.split(":", 1)[1].strip()
                        if v and (not best_ver or parse_version_tuple(v) > parse_version_tuple(best_ver)):
                            best_ver = v
                if best_ver:
                    return best_ver
        except OSError:
            continue
    return ""


def get_latest_viaunix_version(fleet_versions: Optional[list[str]] = None) -> tuple[str, str]:
    """Detecta a versao atual do ViaUnix (override config > repositorio APT > arquivo VERSION > frota)."""
    override = CFG.get("CURRENT_VERSION", "").strip()
    if override:
        return override, "config"

    now = time.monotonic()
    if now - _VERSION_CACHE["ts"] < 15.0 and _VERSION_CACHE["version"]:
        return _VERSION_CACHE["version"], _VERSION_CACHE["source"]

    repo_paths = [
        CFG.get("REPO_PACKAGES_PATH", "").strip(),
        "/var/www/html/viaunix/apt/dists/trixie/main/binary-amd64/Packages",
        "/var/www/html/viaunix/apt/dists/trixie/main/binary-all/Packages",
        "/srv/viaunix-repo/dists/trixie/main/binary-amd64/Packages",
    ]
    for rp in repo_paths:
        v = _read_version_from_packages(rp)
        if v:
            _VERSION_CACHE.update({"ts": now, "version": v, "source": "repo"})
            return v, "repo"

    ver_files = [
        CFG.get("VERSION_FILE", "").strip(),
        "/opt/viaunix/VERSION",
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "VERSION"),
    ]
    for vf in ver_files:
        if vf and os.path.isfile(vf):
            try:
                v = open(vf, "r", encoding="utf-8").read().strip().splitlines()[0].strip()
                if parse_version_tuple(v):
                    _VERSION_CACHE.update({"ts": now, "version": v, "source": "version_file"})
                    return v, "version_file"
            except (OSError, IndexError):
                pass

    if fleet_versions:
        valid = [v for v in fleet_versions if parse_version_tuple(v)]
        if valid:
            best = max(valid, key=parse_version_tuple)
            return best, "fleet"

    return "", ""


def get_auto_update_settings(cur=None) -> dict:
    defaults = {
        "enabled": False,
        "interval_minutes": 15,
        "window_start": "",
        "window_end": "",
        "updated_by": "",
        "updated_at": None,
        "last_run_at": None,
        "last_run_count": 0,
    }
    rows = {}
    meta_by = ""
    meta_at = None
    if cur is None:
        with db_conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as c:
                c.execute("SELECT key, value, updated_by, updated_at FROM app_settings WHERE key LIKE 'auto_update_%'")
                for r in c.fetchall():
                    rows[r["key"]] = r
    else:
        cur.execute("SELECT key, value, updated_by, updated_at FROM app_settings WHERE key LIKE 'auto_update_%'")
        for r in cur.fetchall():
            rows[r["key"]] = r

    if "auto_update_enabled" in rows:
        defaults["enabled"] = rows["auto_update_enabled"]["value"].lower() in ("1", "true", "yes", "on")
        meta_by = rows["auto_update_enabled"]["updated_by"] or ""
        meta_at = rows["auto_update_enabled"]["updated_at"]
    if "auto_update_interval_min" in rows:
        try:
            defaults["interval_minutes"] = max(5, min(1440, int(rows["auto_update_interval_min"]["value"])))
        except ValueError:
            pass
    if "auto_update_window_start" in rows:
        defaults["window_start"] = rows["auto_update_window_start"]["value"].strip()
    if "auto_update_window_end" in rows:
        defaults["window_end"] = rows["auto_update_window_end"]["value"].strip()
    if "auto_update_last_run_at" in rows and rows["auto_update_last_run_at"]["value"]:
        defaults["last_run_at"] = rows["auto_update_last_run_at"]["value"]
    if "auto_update_last_run_count" in rows:
        try:
            defaults["last_run_count"] = int(rows["auto_update_last_run_count"]["value"])
        except ValueError:
            pass
    defaults["updated_by"] = meta_by
    defaults["updated_at"] = meta_at.isoformat() if meta_at else None
    return defaults


def _set_setting(cur, key: str, value: str, actor: str) -> None:
    cur.execute(
        """
        INSERT INTO app_settings (key, value, updated_by, updated_at)
        VALUES (%s, %s, %s, NOW())
        ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=NOW()
        """,
        (key, str(value), actor),
    )


def _in_time_window(start_str: str, end_str: str, now_local: Optional[datetime.datetime] = None) -> bool:
    if not start_str or not end_str:
        return True
    try:
        sh, sm = [int(x) for x in start_str.split(":", 1)]
        eh, em = [int(x) for x in end_str.split(":", 1)]
    except ValueError:
        return True
    now_dt = now_local or datetime.datetime.now()
    cur_min = now_dt.hour * 60 + now_dt.minute
    start_min = sh * 60 + sm
    end_min = eh * 60 + em
    if start_min <= end_min:
        return start_min <= cur_min <= end_min
    return cur_min >= start_min or cur_min <= end_min


def run_auto_update_cycle(force_now: bool = False) -> dict:
    """Verifica estacoes online desatualizadas e enfileira apt_upgrade automaticamente."""
    now = datetime.datetime.now(datetime.timezone.utc)
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cfg = get_auto_update_settings(cur)
            if not cfg["enabled"]:
                return {"ran": False, "reason": "disabled", "queued": 0}
            if not _in_time_window(cfg["window_start"], cfg["window_end"]):
                return {"ran": False, "reason": "outside_window", "queued": 0}

            if not force_now and cfg["last_run_at"]:
                try:
                    last_dt = datetime.datetime.fromisoformat(cfg["last_run_at"])
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=datetime.timezone.utc)
                    if (now - last_dt).total_seconds() < cfg["interval_minutes"] * 60:
                        return {"ran": False, "reason": "interval_wait", "queued": 0}
                except ValueError:
                    pass

            cur.execute("SELECT id, hostname, os_version, last_seen FROM machines ORDER BY id ASC")
            rows = cur.fetchall()
            fleet_vers = [extract_viaunix_version(r["os_version"] or "") for r in rows]
            latest_ver, _src = get_latest_viaunix_version(fleet_vers)
            if not latest_ver:
                return {"ran": False, "reason": "no_latest_version", "queued": 0}
            _reconcile_stale_upgrades(cur, rows, latest_ver, now)

            # Evita enfileirar se ja existe apt_upgrade pendente/rodando ou recem-finalizado (cooldown)
            cooldown_min = max(15, cfg["interval_minutes"])
            cur.execute(
                """
                SELECT DISTINCT machine_id FROM commands
                WHERE action='apt_upgrade'
                  AND (
                    status IN ('pending', 'running')
                    OR finished_at > NOW() - (%s || ' minutes')::INTERVAL
                  )
                """,
                (str(cooldown_min),),
            )
            busy_ids = {r["machine_id"] for r in cur.fetchall()}

            queued_hosts: list[str] = []
            for r in rows:
                ls = r["last_seen"]
                online = bool(ls and (now - ls).total_seconds() <= 30)
                if not online or r["id"] in busy_ids:
                    continue
                st_ver = extract_viaunix_version(r["os_version"] or "")
                if not is_version_outdated(st_ver, latest_ver):
                    continue
                cur.execute(
                    "INSERT INTO commands (machine_id, action, payload, requested_by) VALUES (%s, 'apt_upgrade', '', 'auto-update')",
                    (r["id"],),
                )
                queued_hosts.append(r["hostname"])

            _set_setting(cur, "auto_update_last_run_at", now.isoformat(), "auto-update")
            _set_setting(cur, "auto_update_last_run_count", str(len(queued_hosts)), "auto-update")
            if queued_hosts:
                add_audit(
                    cur,
                    "auto-update",
                    "cmd:apt_upgrade_auto",
                    ",".join(queued_hosts[:5]) + ("..." if len(queued_hosts) > 5 else ""),
                    "127.0.0.1",
                    f"{len(queued_hosts)} estacao(oes) para v{latest_ver}: {', '.join(queued_hosts[:10])}",
                )
    return {"ran": True, "queued": len(queued_hosts), "hostnames": queued_hosts, "latest_version": latest_ver}


async def _auto_update_loop() -> None:
    await asyncio.sleep(20)
    while True:
        try:
            await asyncio.to_thread(run_auto_update_cycle, False)
        except Exception as exc:
            print(f"[viaunix-manager] erro no loop auto-update: {exc}", flush=True)
        await asyncio.sleep(60)


def _feeds_need_refresh() -> bool:
    meta = security_feeds.load_feeds_meta(FEEDS_DIR)
    now = datetime.datetime.now(datetime.timezone.utc)
    for item in meta.values():
        upd = item.get("updated_at")
        if not upd:
            return True
        try:
            dt = datetime.datetime.fromisoformat(upd)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            if (now - dt).total_seconds() >= 24 * 3600:
                return True
        except ValueError:
            return True
    return False


async def _threat_feeds_loop() -> None:
    await asyncio.sleep(10)
    while True:
        try:
            if _feeds_need_refresh():
                await asyncio.to_thread(security_feeds.update_all_feeds, FEEDS_DIR)
        except Exception as exc:
            print(f"[viaunix-manager] erro atualizando bases de seguranca: {exc}", flush=True)
        await asyncio.sleep(6 * 3600)


@app.on_event("startup")
async def on_startup() -> None:
    init_db()
    asyncio.create_task(_auto_update_loop())
    asyncio.create_task(_threat_feeds_loop())


# --- Schemas ---
class LoginBody(BaseModel):
    usuario: str
    senha: str


class ProvisionBody(BaseModel):
    hostname: str
    usuario: str
    senha: str
    root_senha: str = ""
    mac: str = ""
    serial: str = ""
    instalado_em: str = ""


class AgentRegisterBody(BaseModel):
    hostname: str
    mac: str = ""
    serial: str = ""


DEFAULT_PONTO_URL = "https://ponto-v2.jupiter.com.br/"


class HeartbeatBody(BaseModel):
    hostname: str = ""
    ip_local: str = ""
    vpn_ip: str = ""
    rustdesk_id: str = ""
    logged_user: str = ""
    os_version: str = ""
    policy_hash: str = ""
    kiosk_mode: str = ""
    cpu_percent: Optional[float] = None
    mem_percent: Optional[float] = None
    disk_percent: Optional[float] = None
    uptime_sec: Optional[int] = None


class KioskUpdateBody(BaseModel):
    kiosk_mode: str = ""
    kiosk_url: str = ""


class CommandCreateBody(BaseModel):
    action: str
    payload: str = ""


class CommandResultBody(BaseModel):
    status: str
    output: str = ""
    new_senha: Optional[str] = None
    new_root_senha: Optional[str] = None


class RemoteRequestBody(BaseModel):
    reason: str = ""


class RemoteRespondBody(BaseModel):
    approved: bool
    station_user: str = ""
    rustdesk_id: str = ""
    otp: str = ""
    detail: str = ""
    monitors: Optional[list[dict]] = None


class MachineUpdateBody(BaseModel):
    display_name: Optional[str] = None
    notes: Optional[str] = None
    group_id: Optional[int] = None


class GroupCreateBody(BaseModel):
    name: str
    description: str = ""
    color: str = "#38bdf8"


class GroupUpdateBody(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    color: Optional[str] = None


class SecurityPolicyBody(BaseModel):
    block_malware: Optional[bool] = None
    block_adult: Optional[bool] = None
    block_gambling: Optional[bool] = None
    block_social: Optional[bool] = None
    block_malicious_ips: Optional[bool] = None
    chrome_safe_browsing: Optional[bool] = None
    chrome_disable_doh: Optional[bool] = None
    chrome_block_dangerous_downloads: Optional[bool] = None
    chrome_block_extensions: Optional[bool] = None
    custom_block_domains: list[str] = []
    custom_allow_domains: list[str] = []
    chrome_allowed_extensions: list[str] = []


class UpgradeAllBody(BaseModel):
    only_outdated: bool = True


class AutoUpdateSettingsBody(BaseModel):
    enabled: bool
    interval_minutes: int = 15
    window_start: str = ""
    window_end: str = ""
    run_now: bool = False


class PortalUserCreateBody(BaseModel):
    username: str
    display_name: str = ""
    role: str = "suporte"
    active: bool = True
    can_remote: Optional[bool] = None
    can_vault: Optional[bool] = None
    can_commands: Optional[bool] = None
    can_shell: Optional[bool] = None
    can_edit_machines: Optional[bool] = None
    can_delete_machines: Optional[bool] = None
    can_audit: Optional[bool] = None
    can_manage_users: Optional[bool] = None


class PortalUserUpdateBody(BaseModel):
    display_name: Optional[str] = None
    role: Optional[str] = None
    active: Optional[bool] = None
    can_remote: Optional[bool] = None
    can_vault: Optional[bool] = None
    can_commands: Optional[bool] = None
    can_shell: Optional[bool] = None
    can_edit_machines: Optional[bool] = None
    can_delete_machines: Optional[bool] = None
    can_audit: Optional[bool] = None
    can_manage_users: Optional[bool] = None


ALLOWED_ACTIONS = {"reboot", "shutdown", "apt_upgrade", "lock_screen", "rotate_password", "shell", "reset_2fa", "force_2fa_setup"}


# --- Rotas publicas / saude / UI ---
@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/vnc.html")
def vnc_viewer():
    return FileResponse(os.path.join(STATIC_DIR, "vnc.html"))


# --- Autenticacao do Painel Web ---
@app.post("/api/auth/login")
def login(body: LoginBody, request: Request, response: Response):
    ip = client_ip(request)
    check_login_rate_limit(ip)
    user = body.usuario.strip()
    pw = body.senha
    if not user or not pw:
        raise HTTPException(status_code=400, detail="Informe usuario e senha")

    ok = False
    method = ""
    portal_u = None
    if user == CFG["LOCAL_ADMIN_USER"] and verify_scrypt_hash(pw, CFG["LOCAL_ADMIN_HASH"]):
        ok = True
        method = "local"
        portal_u = resolve_portal_user(user)
    else:
        portal_u = resolve_portal_user(user)
        if portal_u and portal_u["active"] and verify_jupiter_api(user, pw):
            ok = True
            method = "jupiter_api"
            user = portal_u["username"]

    with db_conn() as conn:
        with conn.cursor() as cur:
            if not ok:
                add_audit(cur, user, "login_failed", "", ip, "credenciais invalidas ou sem permissao")
                raise HTTPException(status_code=401, detail="Usuario ou senha invalidos (ou sem permissao no portal)")
            add_audit(cur, user, "login", "", ip, f"via {method} ({portal_u['role'] if portal_u else 'admin'})")

    token = make_session_cookie(user)
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=SESSION_TTL,
        path="/",
    )
    return {
        "ok": True,
        "usuario": user,
        "display_name": portal_u["display_name"] if portal_u else user,
        "role": portal_u["role"] if portal_u else "admin",
        "perms": portal_u["perms"] if portal_u else {k: True for k in PERM_KEYS},
    }


@app.post("/api/auth/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@app.get("/api/auth/me")
def me(user: dict = Depends(require_user)):
    return {
        "usuario": user["username"],
        "display_name": user["display_name"],
        "role": user["role"],
        "is_local_admin": user["is_local_admin"],
        "perms": user["perms"],
        "rustdesk_server": CFG.get("RUSTDESK_SERVER", "172.16.152.2"),
    }


# --- Provisionamento ---
@app.post("/api/provision", status_code=201)
def provision(body: ProvisionBody, request: Request, x_viaunix_token: str = Header(default="")):
    if not hmac.compare_digest(x_viaunix_token, CFG["PROVISION_TOKEN"]):
        raise HTTPException(status_code=403, detail="invalid_token")

    hostname = body.hostname.strip()
    usuario = body.usuario.strip()
    if not hostname or not usuario or not body.senha:
        raise HTTPException(status_code=400, detail="missing_fields")

    agent_token = secrets.token_hex(32)
    with db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM machines WHERE hostname=%s OR usuario=%s", (hostname, usuario))
            if cur.fetchone():
                raise HTTPException(status_code=409, detail="duplicate_hostname_or_user")

            cur.execute(
                """
                INSERT INTO machines (
                    hostname, usuario, senha_enc, root_senha_enc, agent_token_hash,
                    mac, serial, ip_origem, instalado_em
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    hostname,
                    usuario,
                    encrypt_secret(body.senha),
                    encrypt_secret(body.root_senha),
                    sha256_hex(agent_token),
                    body.mac.strip(),
                    body.serial.strip(),
                    client_ip(request),
                    body.instalado_em.strip(),
                ),
            )
            add_audit(cur, "viaunix-provision", "provision", hostname, client_ip(request), f"usuario={usuario}")

    return {"ok": True, "hostname": hostname, "usuario": usuario, "agent_token": agent_token}


# --- Agente nas estacoes (viaunix-agent) ---
@app.post("/api/agent/register")
def agent_register(body: AgentRegisterBody, request: Request, x_viaunix_token: str = Header(default="")):
    if not hmac.compare_digest(x_viaunix_token, CFG["PROVISION_TOKEN"]):
        raise HTTPException(status_code=403, detail="invalid_token")

    hostname = body.hostname.strip()
    if not hostname:
        raise HTTPException(status_code=400, detail="missing_hostname")

    agent_token = secrets.token_hex(32)
    with db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM machines WHERE hostname=%s", (hostname,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="machine_not_found")
            cur.execute(
                "UPDATE machines SET agent_token_hash=%s, mac=COALESCE(NULLIF(%s,''), mac), serial=COALESCE(NULLIF(%s,''), serial) WHERE id=%s",
                (sha256_hex(agent_token), body.mac.strip(), body.serial.strip(), row[0]),
            )
            add_audit(cur, "viaunix-agent", "agent_register", hostname, client_ip(request), "token emitido")

    return {"ok": True, "agent_token": agent_token}


def get_machine_by_agent_token(cur, token: str):
    if not token:
        raise HTTPException(status_code=403, detail="missing_agent_token")
    cur.execute(
        "SELECT id, hostname, usuario, group_id, kiosk_mode, kiosk_url FROM machines WHERE agent_token_hash=%s",
        (sha256_hex(token),),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=403, detail="invalid_agent_token")
    return row


def _load_policy_row(cur, scope_type: str, scope_id: int) -> tuple[dict, str, Optional[str]]:
    cur.execute(
        "SELECT config_json, updated_by, updated_at FROM security_policies WHERE scope_type=%s AND scope_id=%s",
        (scope_type, scope_id),
    )
    row = cur.fetchone()
    if not row:
        return {}, "", None
    try:
        cfg = json.loads(row["config_json"] or "{}")
        if not isinstance(cfg, dict):
            cfg = {}
    except ValueError:
        cfg = {}
    upd_at = row["updated_at"].isoformat() if row["updated_at"] else None
    return cfg, (row["updated_by"] or ""), upd_at


def _load_all_policy_rows(cur) -> dict:
    cur.execute("SELECT scope_type, scope_id, config_json, updated_by, updated_at FROM security_policies")
    out = {"global": {}, "group": {}, "machine": {}}
    for r in cur.fetchall():
        try:
            cfg = json.loads(r["config_json"] or "{}")
            if not isinstance(cfg, dict):
                cfg = {}
        except ValueError:
            cfg = {}
        meta = {
            "config": cfg,
            "updated_by": r["updated_by"] or "",
            "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
        }
        if r["scope_type"] == "global":
            out["global"] = meta
        elif r["scope_type"] in ("group", "machine"):
            out[r["scope_type"]][int(r["scope_id"])] = meta
    return out


def resolve_machine_policy(cur, machine_id: int, group_id: Optional[int]) -> tuple[dict, dict, str]:
    g_cfg, _, _ = _load_policy_row(cur, "global", 0)
    grp_cfg, _, _ = _load_policy_row(cur, "group", int(group_id)) if group_id else ({}, "", None)
    m_cfg, _, _ = _load_policy_row(cur, "machine", int(machine_id))
    eff, sources = security_feeds.resolve_effective_policy(g_cfg, grp_cfg, m_cfg)
    p_hash = security_feeds.compute_policy_hash(eff, security_feeds.load_feeds_meta(FEEDS_DIR))
    return eff, sources, p_hash


@app.post("/api/agent/heartbeat")
def agent_heartbeat(body: HeartbeatBody, request: Request, x_agent_token: str = Header(default="")):
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            m = get_machine_by_agent_token(cur, x_agent_token)
            cur.execute(
                """
                UPDATE machines
                SET ip_origem=%s, ip_local=%s, vpn_ip=%s,
                    rustdesk_id=COALESCE(NULLIF(%s,''), rustdesk_id),
                    logged_user=%s, os_version=%s,
                    policy_hash=COALESCE(NULLIF(%s,''), policy_hash),
                    kiosk_applied=%s,
                    cpu_percent=%s, mem_percent=%s, disk_percent=%s, uptime_sec=%s,
                    last_seen=NOW()
                WHERE id=%s
                """,
                (
                    client_ip(request),
                    body.ip_local[:64],
                    body.vpn_ip[:64],
                    body.rustdesk_id[:64],
                    body.logged_user[:64],
                    body.os_version[:128],
                    body.policy_hash[:64],
                    ("ponto" if (body.kiosk_mode or "").strip().lower() == "ponto" else ""),
                    body.cpu_percent,
                    body.mem_percent,
                    body.disk_percent,
                    body.uptime_sec,
                    m["id"],
                ),
            )

            # Expira solicitacoes de acesso remoto sem resposta ha mais de 90s
            cur.execute(
                """
                UPDATE remote_sessions
                SET status='timeout', responded_at=NOW()
                WHERE machine_id=%s AND status IN ('pending', 'notified')
                  AND requested_at < NOW() - INTERVAL '90 seconds'
                """,
                (m["id"],),
            )

            # 1. Prioridade: solicitacao pendente de acesso remoto (pede autorizacao na tela do usuario)
            cur.execute(
                """
                SELECT id, operator, reason FROM remote_sessions
                WHERE machine_id=%s AND status='pending'
                ORDER BY id ASC LIMIT 1
                FOR UPDATE SKIP LOCKED
                """,
                (m["id"],),
            )
            rreq = cur.fetchone()
            remote_payload = None
            if rreq:
                cur.execute("UPDATE remote_sessions SET status='notified' WHERE id=%s", (rreq["id"],))
                remote_payload = {
                    "session_id": rreq["id"],
                    "operator": rreq["operator"],
                    "reason": rreq["reason"],
                }

            # 2. Proximo comando da fila (se houver)
            cur.execute(
                """
                SELECT id, action, payload, requested_by FROM commands
                WHERE machine_id=%s AND status='pending'
                ORDER BY id ASC LIMIT 1
                FOR UPDATE SKIP LOCKED
                """,
                (m["id"],),
            )
            cmd = cur.fetchone()
            cmd_payload = None
            if cmd:
                cur.execute("UPDATE commands SET status='running' WHERE id=%s", (cmd["id"],))
                cmd_payload = {
                    "id": cmd["id"],
                    "action": cmd["action"],
                    "payload": cmd["payload"],
                    "usuario": m["usuario"],
                    "requested_by": cmd["requested_by"] or "Suporte TI",
                }

            _eff, _src, expected_policy_hash = resolve_machine_policy(cur, m["id"], m.get("group_id"))
            k_mode = "ponto" if (m.get("kiosk_mode") or "").strip().lower() == "ponto" else ""
            k_url = ((m.get("kiosk_url") or "").strip() or DEFAULT_PONTO_URL) if k_mode == "ponto" else ""

    return {
        "ok": True,
        "command": cmd_payload,
        "remote_request": remote_payload,
        "policy_hash": expected_policy_hash,
        "kiosk": {"mode": k_mode, "url": k_url},
    }


@app.get("/api/agent/policy")
def agent_get_policy(request: Request, x_agent_token: str = Header(default="")):
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            m = get_machine_by_agent_token(cur, x_agent_token)
            eff, _src, _hash = resolve_machine_policy(cur, m["id"], m.get("group_id"))

    bundle = security_feeds.build_agent_policy_bundle(FEEDS_DIR, eff)
    raw = json.dumps(bundle, separators=(",", ":")).encode("utf-8")
    if "gzip" in request.headers.get("accept-encoding", "").lower():
        gz = gzip.compress(raw, compresslevel=5)
        return Response(content=gz, media_type="application/json", headers={"Content-Encoding": "gzip"})
    return Response(content=raw, media_type="application/json")


@app.post("/api/agent/remote/{session_id}/respond")
def agent_remote_respond(session_id: int, body: RemoteRespondBody, request: Request, x_agent_token: str = Header(default="")):
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            m = get_machine_by_agent_token(cur, x_agent_token)
            cur.execute(
                "SELECT id, operator, status FROM remote_sessions WHERE id=%s AND machine_id=%s",
                (session_id, m["id"]),
            )
            rs = cur.fetchone()
            if not rs:
                raise HTTPException(status_code=404, detail="session_not_found")

            clean_monitors = []
            for mon in (body.monitors or [])[:8]:
                if not isinstance(mon, dict):
                    continue
                try:
                    w, h = int(mon.get("w", 0)), int(mon.get("h", 0))
                    x, y = int(mon.get("x", 0)), int(mon.get("y", 0))
                    if w > 0 and h > 0:
                        clean_monitors.append({
                            "name": str(mon.get("name", ""))[:32],
                            "x": x,
                            "y": y,
                            "w": w,
                            "h": h,
                            "primary": bool(mon.get("primary", False)),
                        })
                except (TypeError, ValueError):
                    continue

            new_status = "approved" if body.approved else "denied"
            cur.execute(
                """
                UPDATE remote_sessions
                SET status=%s, station_user=%s, rustdesk_id=COALESCE(NULLIF(%s,''), rustdesk_id),
                    otp_enc=%s, monitors_json=%s, responded_at=NOW()
                WHERE id=%s
                """,
                (
                    new_status,
                    body.station_user[:64],
                    body.rustdesk_id[:64],
                    encrypt_secret(body.otp) if body.approved and body.otp else "",
                    json.dumps(clean_monitors),
                    session_id,
                ),
            )
            if body.rustdesk_id:
                cur.execute("UPDATE machines SET rustdesk_id=%s WHERE id=%s", (body.rustdesk_id[:64], m["id"]))

            detail = f"sessao=#{session_id} operador={rs['operator']} usuario_estacao={body.station_user or '-'} {body.detail}".strip()
            add_audit(cur, body.station_user or "estacao", f"remote_{new_status}", m["hostname"], client_ip(request), detail)
    return {"ok": True}


@app.post("/api/agent/command/{cmd_id}/result")
def agent_command_result(cmd_id: int, body: CommandResultBody, request: Request, x_agent_token: str = Header(default="")):
    status = body.status if body.status in ("done", "failed", "rejected") else "failed"
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            m = get_machine_by_agent_token(cur, x_agent_token)
            cur.execute("SELECT id, action, requested_by FROM commands WHERE id=%s AND machine_id=%s", (cmd_id, m["id"]))
            cmd = cur.fetchone()
            if not cmd:
                raise HTTPException(status_code=404, detail="command_not_found")

            if cmd["action"] == "rotate_password" and status == "done" and body.new_senha:
                cur.execute(
                    "UPDATE machines SET senha_enc=%s, root_senha_enc=COALESCE(NULLIF(%s,''), root_senha_enc) WHERE id=%s",
                    (encrypt_secret(body.new_senha), encrypt_secret(body.new_root_senha or ""), m["id"]),
                )
                add_audit(cur, "viaunix-agent", "password_rotated", m["hostname"], client_ip(request), f"cmd={cmd_id}")
            elif status == "rejected":
                add_audit(
                    cur,
                    "viaunix-agent",
                    f"cmd:{cmd['action']}:rejected",
                    m["hostname"],
                    client_ip(request),
                    f"cmd={cmd_id} solicitado_por={cmd.get('requested_by') or '-'} · {(body.output or '')[:160]}",
                )

            cur.execute(
                "UPDATE commands SET status=%s, output=%s, finished_at=NOW() WHERE id=%s",
                (status, body.output[:32768], cmd_id),
            )
    return {"ok": True}


# --- API do Painel Web (usuarios autorizados com permissoes RBAC) ---
def _reconcile_stale_upgrades(cur, rows: list, latest_ver: str, now: datetime.datetime) -> None:
    """Finaliza comandos apt_upgrade presos em 'running' quando o agente se auto-atualizou e reiniciou."""
    cur.execute(
        """
        SELECT id, machine_id, created_at FROM commands
        WHERE action='apt_upgrade' AND status='running'
        """
    )
    running = cur.fetchall()
    if not running:
        return
    by_id = {r["id"]: r for r in rows}
    for cmd in running:
        m = by_id.get(cmd["machine_id"])
        age = (now - cmd["created_at"]).total_seconds() if cmd["created_at"] else 0
        st_ver = extract_viaunix_version((m["os_version"] or "") if m else "")
        up_to_date = bool(latest_ver) and not is_version_outdated(st_ver, latest_ver)
        if up_to_date and age >= 10:
            cur.execute(
                """
                UPDATE commands
                SET status='done',
                    output=CASE WHEN output='' THEN %s ELSE output END,
                    finished_at=NOW()
                WHERE id=%s AND status='running'
                """,
                (f"Atualização concluída para ViaUnix v{latest_ver} (serviço viaunix-agent reiniciado durante o upgrade).", cmd["id"]),
            )
        elif age >= 1200:
            cur.execute(
                """
                UPDATE commands
                SET status=%s,
                    output=CASE WHEN output='' THEN %s ELSE output END,
                    finished_at=NOW()
                WHERE id=%s AND status='running'
                """,
                (
                    "done" if up_to_date else "failed",
                    "Atualização encerrada sem retorno final (tempo limite de 20 min ou agente reiniciado).",
                    cmd["id"],
                ),
            )


_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _normalize_group_color(color: Optional[str], fallback: str = "#38bdf8") -> str:
    c = (color or "").strip()
    return c if _HEX_COLOR_RE.match(c) else fallback


def _fetch_groups(cur, now: Optional[datetime.datetime] = None) -> list[dict]:
    now_dt = now or datetime.datetime.now(datetime.timezone.utc)
    cutoff = now_dt - datetime.timedelta(seconds=30)
    cur.execute(
        """
        SELECT g.id, g.name, g.description, g.color, g.created_by, g.created_at, g.updated_at,
               COUNT(m.id) AS machine_count,
               COUNT(m.id) FILTER (WHERE m.last_seen IS NOT NULL AND m.last_seen >= %s) AS online_count
        FROM machine_groups g
        LEFT JOIN machines m ON m.group_id = g.id
        GROUP BY g.id
        ORDER BY LOWER(g.name) ASC, g.id ASC
        """,
        (cutoff,),
    )
    groups = []
    for r in cur.fetchall():
        groups.append({
            "id": r["id"],
            "name": r["name"],
            "description": r["description"],
            "color": r["color"],
            "created_by": r["created_by"],
            "machine_count": int(r["machine_count"] or 0),
            "online_count": int(r["online_count"] or 0),
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
        })
    return groups


@app.get("/api/groups")
def list_groups(user: dict = Depends(require_user)):
    now = datetime.datetime.now(datetime.timezone.utc)
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            groups = _fetch_groups(cur, now)
    return {"groups": groups}


@app.post("/api/groups", status_code=201)
def create_group(body: GroupCreateBody, request: Request, user: dict = Depends(require_perm("can_edit_machines"))):
    admin = user["username"]
    name = body.name.strip()[:60]
    if not name:
        raise HTTPException(status_code=400, detail="Informe o nome do grupo.")
    desc = body.description.strip()[:240]
    color = _normalize_group_color(body.color)

    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id FROM machine_groups WHERE LOWER(name)=LOWER(%s)", (name,))
            if cur.fetchone():
                raise HTTPException(status_code=409, detail=f"Já existe um grupo chamado '{name}'.")
            cur.execute(
                """
                INSERT INTO machine_groups (name, description, color, created_by)
                VALUES (%s, %s, %s, %s)
                RETURNING id, name, description, color, created_by, created_at, updated_at
                """,
                (name, desc, color, admin),
            )
            g = cur.fetchone()
            add_audit(cur, admin, "group_create", name, client_ip(request), f"cor={color}" + (f" desc={desc[:80]}" if desc else ""))

    return {
        "ok": True,
        "group": {
            "id": g["id"],
            "name": g["name"],
            "description": g["description"],
            "color": g["color"],
            "created_by": g["created_by"],
            "machine_count": 0,
            "online_count": 0,
            "created_at": g["created_at"].isoformat() if g["created_at"] else None,
            "updated_at": g["updated_at"].isoformat() if g["updated_at"] else None,
        },
    }


@app.patch("/api/groups/{group_id}")
def update_group(group_id: int, body: GroupUpdateBody, request: Request, user: dict = Depends(require_perm("can_edit_machines"))):
    admin = user["username"]
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT * FROM machine_groups WHERE id=%s", (group_id,))
            g = cur.fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Grupo não encontrado.")

            new_name = g["name"] if body.name is None else body.name.strip()[:60]
            if not new_name:
                raise HTTPException(status_code=400, detail="O nome do grupo não pode ficar vazio.")
            cur.execute("SELECT id FROM machine_groups WHERE LOWER(name)=LOWER(%s) AND id<>%s", (new_name, group_id))
            if cur.fetchone():
                raise HTTPException(status_code=409, detail=f"Já existe outro grupo chamado '{new_name}'.")

            new_desc = g["description"] if body.description is None else body.description.strip()[:240]
            new_color = g["color"] if body.color is None else _normalize_group_color(body.color, g["color"])
            cur.execute(
                """
                UPDATE machine_groups
                SET name=%s, description=%s, color=%s, updated_at=NOW()
                WHERE id=%s
                """,
                (new_name, new_desc, new_color, group_id),
            )
            add_audit(
                cur,
                admin,
                "group_update",
                new_name,
                client_ip(request),
                f"anterior={g['name']} cor={new_color}" + (f" desc={new_desc[:80]}" if new_desc else ""),
            )
            groups = _fetch_groups(cur)
    updated = next((item for item in groups if item["id"] == group_id), None)
    return {"ok": True, "group": updated}


@app.delete("/api/groups/{group_id}")
def delete_group(group_id: int, request: Request, user: dict = Depends(require_perm("can_edit_machines"))):
    admin = user["username"]
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, name FROM machine_groups WHERE id=%s", (group_id,))
            g = cur.fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Grupo não encontrado.")

            cur.execute("SELECT hostname, display_name FROM machines WHERE group_id=%s ORDER BY hostname ASC", (group_id,))
            linked = cur.fetchall()
            if linked:
                names = [r["display_name"] or r["hostname"] for r in linked[:4]]
                preview = ", ".join(names) + (f" e mais {len(linked) - 4}" if len(linked) > 4 else "")
                raise HTTPException(
                    status_code=409,
                    detail=f"Não é possível excluir o grupo '{g['name']}': existem {len(linked)} estação(ões) associada(s) ({preview}). Remova ou mova as estações para outro grupo primeiro.",
                )

            cur.execute("DELETE FROM security_policies WHERE scope_type='group' AND scope_id=%s", (group_id,))
            cur.execute("DELETE FROM machine_groups WHERE id=%s", (group_id,))
            add_audit(cur, admin, "group_delete", g["name"], client_ip(request), f"grupo_id={group_id}")
    return {"ok": True, "deleted": g["name"]}


# --- Politicas de Seguranca e Threat Intelligence ---
@app.get("/api/security/overview")
def security_overview(user: dict = Depends(require_user)):
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            all_pol = _load_all_policy_rows(cur)
            groups = _fetch_groups(cur)
            cur.execute("SELECT id, hostname, display_name, group_id, policy_hash, last_seen FROM machines ORDER BY hostname ASC")
            m_rows = cur.fetchall()

    feeds_meta = security_feeds.load_feeds_meta(FEEDS_DIR)
    g_cfg = security_feeds.sanitize_policy_config(all_pol["global"].get("config", {}), is_global=True)
    now = datetime.datetime.now(datetime.timezone.utc)
    synced_count = 0
    online_count = 0
    for r in m_rows:
        ls = r["last_seen"]
        online = bool(ls and (now - ls).total_seconds() <= 30)
        if online:
            online_count += 1
        grp_cfg = all_pol["group"].get(int(r["group_id"]), {}).get("config", {}) if r["group_id"] else {}
        m_cfg = all_pol["machine"].get(int(r["id"]), {}).get("config", {})
        eff, _ = security_feeds.resolve_effective_policy(g_cfg, grp_cfg, m_cfg)
        exp_hash = security_feeds.compute_policy_hash(eff, feeds_meta)
        if r["policy_hash"] and r["policy_hash"] == exp_hash:
            synced_count += 1

    return {
        "feeds": feeds_meta,
        "global_policy": {
            "config": g_cfg,
            "updated_by": all_pol["global"].get("updated_by", ""),
            "updated_at": all_pol["global"].get("updated_at"),
        },
        "group_overrides": {str(k): v for k, v in all_pol["group"].items()},
        "machine_overrides": {str(k): v for k, v in all_pol["machine"].items()},
        "groups": groups,
        "stats": {
            "total_machines": len(m_rows),
            "online_machines": online_count,
            "synced_machines": synced_count,
        },
    }


@app.get("/api/security/policy/{scope_type}/{scope_id}")
def get_security_policy(scope_type: str, scope_id: int, user: dict = Depends(require_user)):
    if scope_type not in ("global", "group", "machine"):
        raise HTTPException(status_code=400, detail="Escopo invalido (use global, group ou machine).")
    if scope_type == "global":
        scope_id = 0

    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            g_raw, g_by, g_at = _load_policy_row(cur, "global", 0)
            g_cfg = security_feeds.sanitize_policy_config(g_raw, is_global=True)
            grp_cfg = {}
            m_cfg = {}
            updated_by, updated_at = g_by, g_at
            target_label = "Padrão Global (toda a frota)"

            if scope_type == "group":
                cur.execute("SELECT id, name FROM machine_groups WHERE id=%s", (scope_id,))
                g = cur.fetchone()
                if not g:
                    raise HTTPException(status_code=404, detail="Grupo nao encontrado.")
                target_label = f"Grupo: {g['name']}"
                grp_raw, updated_by, updated_at = _load_policy_row(cur, "group", scope_id)
                grp_cfg = security_feeds.sanitize_policy_config(grp_raw, is_global=False)
                raw_cfg = grp_cfg
                eff, sources = security_feeds.resolve_effective_policy(g_cfg, grp_cfg, {})
            elif scope_type == "machine":
                cur.execute("SELECT id, hostname, display_name, group_id, policy_hash FROM machines WHERE id=%s", (scope_id,))
                m = cur.fetchone()
                if not m:
                    raise HTTPException(status_code=404, detail="Estacao nao encontrada.")
                target_label = f"Estação: {m['display_name'] or m['hostname']}"
                if m["group_id"]:
                    grp_raw, _, _ = _load_policy_row(cur, "group", int(m["group_id"]))
                    grp_cfg = security_feeds.sanitize_policy_config(grp_raw, is_global=False)
                m_raw, updated_by, updated_at = _load_policy_row(cur, "machine", scope_id)
                m_cfg = security_feeds.sanitize_policy_config(m_raw, is_global=False)
                raw_cfg = m_cfg
                eff, sources = security_feeds.resolve_effective_policy(g_cfg, grp_cfg, m_cfg)
            else:
                raw_cfg = g_cfg
                eff, sources = security_feeds.resolve_effective_policy(g_cfg, {}, {})

    feeds_meta = security_feeds.load_feeds_meta(FEEDS_DIR)
    inherited_eff, _ = security_feeds.resolve_effective_policy(
        g_cfg,
        grp_cfg if scope_type == "machine" else {},
        {},
    )
    return {
        "scope_type": scope_type,
        "scope_id": scope_id,
        "target_label": target_label,
        "config": raw_cfg,
        "effective": eff,
        "inherited": inherited_eff,
        "sources": sources,
        "policy_hash": security_feeds.compute_policy_hash(eff, feeds_meta),
        "updated_by": updated_by,
        "updated_at": updated_at,
    }


@app.put("/api/security/policy/{scope_type}/{scope_id}")
def save_security_policy(
    scope_type: str,
    scope_id: int,
    body: SecurityPolicyBody,
    request: Request,
    user: dict = Depends(require_perm("can_commands", "can_edit_machines")),
):
    if scope_type not in ("global", "group", "machine"):
        raise HTTPException(status_code=400, detail="Escopo invalido.")
    if scope_type == "global":
        scope_id = 0
    admin = user["username"]
    raw_in = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    clean_cfg = security_feeds.sanitize_policy_config(raw_in, is_global=(scope_type == "global"))

    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            target_name = "global"
            if scope_type == "group":
                cur.execute("SELECT id, name FROM machine_groups WHERE id=%s", (scope_id,))
                g = cur.fetchone()
                if not g:
                    raise HTTPException(status_code=404, detail="Grupo nao encontrado.")
                target_name = f"grupo:{g['name']}"
            elif scope_type == "machine":
                cur.execute("SELECT id, hostname FROM machines WHERE id=%s", (scope_id,))
                m = cur.fetchone()
                if not m:
                    raise HTTPException(status_code=404, detail="Estacao nao encontrada.")
                target_name = m["hostname"]

            cur.execute(
                """
                INSERT INTO security_policies (scope_type, scope_id, config_json, updated_by, updated_at)
                VALUES (%s, %s, %s, %s, NOW())
                ON CONFLICT (scope_type, scope_id)
                DO UPDATE SET config_json=EXCLUDED.config_json, updated_by=EXCLUDED.updated_by, updated_at=NOW()
                """,
                (scope_type, scope_id, json.dumps(clean_cfg, sort_keys=True), admin),
            )
            active_flags = [k for k in security_feeds.POLICY_BOOL_KEYS if clean_cfg.get(k) is True]
            disabled_flags = [k for k in security_feeds.POLICY_BOOL_KEYS if clean_cfg.get(k) is False]
            details = f"on=[{','.join(active_flags)}] off=[{','.join(disabled_flags)}] block={len(clean_cfg['custom_block_domains'])} allow={len(clean_cfg['custom_allow_domains'])}"
            add_audit(cur, admin, "security_policy_update", target_name, client_ip(request), details[:240])

    return {"ok": True, "policy": get_security_policy(scope_type, scope_id, user)}


@app.delete("/api/security/policy/{scope_type}/{scope_id}")
def reset_security_policy(
    scope_type: str,
    scope_id: int,
    request: Request,
    user: dict = Depends(require_perm("can_commands", "can_edit_machines")),
):
    if scope_type not in ("group", "machine"):
        raise HTTPException(status_code=400, detail="Apenas politicas de grupo ou estacao podem ser resetadas para herdar.")
    admin = user["username"]
    with db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM security_policies WHERE scope_type=%s AND scope_id=%s", (scope_type, scope_id))
            add_audit(cur, admin, "security_policy_reset", f"{scope_type}:{scope_id}", client_ip(request), "restaurado para heranca")
    return {"ok": True}


@app.post("/api/security/feeds/refresh")
async def refresh_security_feeds(request: Request, user: dict = Depends(require_perm("can_commands", "can_edit_machines"))):
    meta = await asyncio.to_thread(security_feeds.update_all_feeds, FEEDS_DIR)
    summary = ", ".join(f"{k}={v['count']}" for k, v in meta.items())
    with db_conn() as conn:
        with conn.cursor() as cur:
            add_audit(cur, user["username"], "security_feeds_refresh", "feeds", client_ip(request), summary[:240])
    return {"ok": True, "feeds": meta}


@app.get("/api/machines")
def list_machines(user: dict = Depends(require_user)):
    now = datetime.datetime.now(datetime.timezone.utc)
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                SELECT m.id, m.hostname, m.display_name, m.notes, m.group_id,
                       COALESCE(g.name, '') AS group_name,
                       COALESCE(g.color, '') AS group_color,
                       m.usuario, m.mac, m.serial,
                       m.ip_origem, m.ip_local, m.vpn_ip, m.rustdesk_id, m.logged_user,
                       m.os_version, m.kiosk_mode, m.kiosk_url, m.kiosk_applied,
                       m.cpu_percent, m.mem_percent, m.disk_percent,
                       m.uptime_sec, m.last_seen, m.instalado_em, m.created_at
                FROM machines m
                LEFT JOIN machine_groups g ON g.id = m.group_id
                ORDER BY m.last_seen DESC NULLS LAST, m.id DESC
            """)
            rows = cur.fetchall()
            fleet_versions = [extract_viaunix_version(r["os_version"] or "") for r in rows]
            latest_ver, latest_src = get_latest_viaunix_version(fleet_versions)
            _reconcile_stale_upgrades(cur, rows, latest_ver, now)
            cur.execute("""
                SELECT DISTINCT ON (machine_id) machine_id, id, status, created_at, finished_at
                FROM commands
                WHERE action='apt_upgrade'
                ORDER BY machine_id, id DESC
            """)
            upg_map = {r["machine_id"]: r for r in cur.fetchall()}
            auto_cfg = get_auto_update_settings(cur)
            groups = _fetch_groups(cur, now)

    out = []
    for r in rows:
        ls = r["last_seen"]
        online = bool(ls and (now - ls).total_seconds() <= 30)
        st_ver = extract_viaunix_version(r["os_version"] or "")
        outdated = is_version_outdated(st_ver, latest_ver)

        upg = upg_map.get(r["id"])
        upg_status = ""
        if upg:
            if upg["status"] in ("pending", "running"):
                upg_status = upg["status"]
            elif outdated and upg["status"] == "failed" and upg["finished_at"] and (now - upg["finished_at"]).total_seconds() <= 900:
                upg_status = "failed"

        item = dict(r)
        item["online"] = online
        item["viaunix_version"] = st_ver
        item["outdated"] = outdated
        item["upgrade_status"] = upg_status
        item["last_seen"] = ls.isoformat() if ls else None
        item["created_at"] = r["created_at"].isoformat() if r["created_at"] else None
        out.append(item)
    return {
        "machines": out,
        "groups": groups,
        "latest_version": latest_ver,
        "latest_version_source": latest_src,
        "auto_update": auto_cfg,
    }


@app.get("/api/machines/export.csv")
def export_machines_csv(user: dict = Depends(require_user)):
    now = datetime.datetime.now(datetime.timezone.utc)
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                SELECT m.hostname, m.display_name, COALESCE(g.name, '') AS group_name,
                       m.usuario, m.logged_user, m.ip_local, m.ip_origem, m.vpn_ip,
                       m.mac, m.serial, m.os_version, m.cpu_percent, m.mem_percent, m.disk_percent,
                       m.uptime_sec, m.last_seen, m.instalado_em, m.notes
                FROM machines m
                LEFT JOIN machine_groups g ON g.id = m.group_id
                ORDER BY m.hostname ASC
            """)
            rows = cur.fetchall()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "hostname", "apelido", "grupo", "status", "usuario_logado", "admin_local",
        "ip_local", "ip_origem", "vpn_ip", "mac", "serial", "sistema",
        "cpu_pct", "ram_pct", "disco_pct", "uptime_seg", "ultimo_contato",
        "instalado_em", "observacoes",
    ])
    for r in rows:
        ls = r["last_seen"]
        online = bool(ls and (now - ls).total_seconds() <= 30)
        writer.writerow([
            r["hostname"],
            r["display_name"],
            r["group_name"],
            "online" if online else "offline",
            r["logged_user"],
            r["usuario"],
            r["ip_local"],
            r["ip_origem"],
            r["vpn_ip"],
            r["mac"],
            r["serial"],
            r["os_version"],
            r["cpu_percent"] if r["cpu_percent"] is not None else "",
            r["mem_percent"] if r["mem_percent"] is not None else "",
            r["disk_percent"] if r["disk_percent"] is not None else "",
            r["uptime_sec"] if r["uptime_sec"] is not None else "",
            ls.isoformat() if ls else "",
            r["instalado_em"],
            r["notes"],
        ])
    return PlainTextResponse(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=viaunix-estacoes.csv"},
    )


@app.patch("/api/machines/{machine_id}")
def update_machine(machine_id: int, body: MachineUpdateBody, request: Request, user: dict = Depends(require_perm("can_edit_machines"))):
    admin = user["username"]
    fields_set = getattr(body, "model_fields_set", getattr(body, "__fields_set__", set()))
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, hostname, display_name, notes, group_id FROM machines WHERE id=%s", (machine_id,))
            m = cur.fetchone()
            if not m:
                raise HTTPException(status_code=404, detail="Maquina nao encontrada")

            new_name = m["display_name"] if body.display_name is None else body.display_name.strip()[:80]
            new_notes = m["notes"] if body.notes is None else body.notes.strip()[:500]
            new_group_id = m["group_id"]
            group_name = ""
            if "group_id" in fields_set:
                if body.group_id is None or body.group_id == 0:
                    new_group_id = None
                else:
                    cur.execute("SELECT id, name FROM machine_groups WHERE id=%s", (body.group_id,))
                    g = cur.fetchone()
                    if not g:
                        raise HTTPException(status_code=404, detail="Grupo selecionado não existe.")
                    new_group_id = g["id"]
                    group_name = g["name"]
            elif new_group_id is not None:
                cur.execute("SELECT name FROM machine_groups WHERE id=%s", (new_group_id,))
                g = cur.fetchone()
                group_name = g["name"] if g else ""

            cur.execute(
                "UPDATE machines SET display_name=%s, notes=%s, group_id=%s WHERE id=%s",
                (new_name, new_notes, new_group_id, machine_id),
            )
            add_audit(
                cur,
                admin,
                "update_machine",
                m["hostname"],
                client_ip(request),
                f"apelido={new_name or '-'} grupo={group_name or 'sem_grupo'}" + (f" notas={new_notes[:80]}" if new_notes else ""),
            )
    return {
        "ok": True,
        "id": machine_id,
        "hostname": m["hostname"],
        "display_name": new_name,
        "notes": new_notes,
        "group_id": new_group_id,
        "group_name": group_name,
    }


@app.patch("/api/machines/{machine_id}/kiosk")
def update_machine_kiosk(
    machine_id: int,
    body: KioskUpdateBody,
    request: Request,
    user: dict = Depends(require_perm("can_edit_machines")),
):
    admin = user["username"]
    mode = (body.kiosk_mode or "").strip().lower()
    if mode not in ("", "ponto"):
        raise HTTPException(status_code=400, detail="Modo quiosque inválido (use 'ponto' ou vazio).")

    url = ""
    if mode == "ponto":
        raw_url = (body.kiosk_url or "").strip() or DEFAULT_PONTO_URL
        if not (raw_url.startswith("https://") or raw_url.startswith("http://")) or len(raw_url) > 512:
            raise HTTPException(status_code=400, detail="URL do Ponto inválida (use https://...).")
        url = raw_url

    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, hostname, kiosk_mode, kiosk_url FROM machines WHERE id=%s", (machine_id,))
            m = cur.fetchone()
            if not m:
                raise HTTPException(status_code=404, detail="Maquina nao encontrada")

            cur.execute(
                "UPDATE machines SET kiosk_mode=%s, kiosk_url=%s WHERE id=%s",
                (mode, url, machine_id),
            )
            add_audit(
                cur,
                admin,
                "enable_kiosk_ponto" if mode == "ponto" else "disable_kiosk_ponto",
                m["hostname"],
                client_ip(request),
                f"url={url}" if mode == "ponto" else "retornado para tela de login padrao",
            )
    return {
        "ok": True,
        "id": machine_id,
        "hostname": m["hostname"],
        "kiosk_mode": mode,
        "kiosk_url": url,
    }


@app.delete("/api/machines/{machine_id}")
async def delete_machine(machine_id: int, request: Request, user: dict = Depends(require_perm("can_delete_machines"))):
    admin = user["username"]
    active_sids: list[int] = []
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                "SELECT id, hostname, display_name, usuario, ip_local, mac FROM machines WHERE id=%s",
                (machine_id,),
            )
            m = cur.fetchone()
            if not m:
                raise HTTPException(status_code=404, detail="Maquina nao encontrada")

            cur.execute("SELECT id FROM remote_sessions WHERE machine_id=%s AND status='approved'", (machine_id,))
            active_sids = [r["id"] for r in cur.fetchall()]

            cur.execute("DELETE FROM security_policies WHERE scope_type='machine' AND scope_id=%s", (machine_id,))
            cur.execute("DELETE FROM machines WHERE id=%s", (machine_id,))
            details = f"apelido={m['display_name'] or '-'} usuario={m['usuario']} ip={m['ip_local'] or '-'} mac={m['mac'] or '-'}"
            add_audit(cur, admin, "delete_machine", m["hostname"], client_ip(request), details)

    for sid in active_sids:
        slot = ACTIVE_VNC.pop(sid, None)
        if slot:
            slot["done"].set()
            for key in ("viewer", "agent"):
                ws = slot.get(key)
                if ws:
                    try:
                        await ws.close()
                    except Exception:
                        pass

    return {"ok": True, "deleted": m["hostname"]}


@app.post("/api/machines/{machine_id}/reveal")
def reveal_password(machine_id: int, request: Request, user: dict = Depends(require_perm("can_vault"))):
    admin = user["username"]
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT hostname, usuario, senha_enc, root_senha_enc FROM machines WHERE id=%s", (machine_id,))
            m = cur.fetchone()
            if not m:
                raise HTTPException(status_code=404, detail="Maquina nao encontrada")
            add_audit(cur, admin, "reveal_password", m["hostname"], client_ip(request), "credenciais visualizadas")
    return {
        "hostname": m["hostname"],
        "usuario": m["usuario"],
        "senha": decrypt_secret(m["senha_enc"]),
        "root_senha": decrypt_secret(m["root_senha_enc"]),
    }


@app.post("/api/machines/{machine_id}/remote/request")
def request_remote_access(machine_id: int, body: RemoteRequestBody, request: Request, user: dict = Depends(require_perm("can_remote"))):
    admin = user["username"]
    reason = body.reason.strip()[:240]
    if not reason:
        raise HTTPException(status_code=400, detail="Informe o motivo do suporte remoto.")

    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, hostname, rustdesk_id, logged_user, last_seen FROM machines WHERE id=%s", (machine_id,))
            m = cur.fetchone()
            if not m:
                raise HTTPException(status_code=404, detail="Maquina nao encontrada")

            now = datetime.datetime.now(datetime.timezone.utc)
            if not m["last_seen"] or (now - m["last_seen"]).total_seconds() > 30:
                raise HTTPException(status_code=409, detail="A estacao esta offline no momento.")

            cur.execute(
                """
                INSERT INTO remote_sessions (machine_id, hostname, operator, operator_ip, station_user, reason, rustdesk_id, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending')
                RETURNING id
                """,
                (m["id"], m["hostname"], admin, client_ip(request), m["logged_user"] or "", reason, m["rustdesk_id"] or ""),
            )
            sid = cur.fetchone()["id"]
            add_audit(cur, admin, "remote_request", m["hostname"], client_ip(request), f"sessao=#{sid} motivo={reason}")

    return {"ok": True, "session_id": sid, "hostname": m["hostname"]}


@app.get("/api/remote/{session_id}")
def get_remote_session(session_id: int, user: dict = Depends(require_perm("can_remote"))):
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                """
                SELECT id, machine_id, hostname, operator, station_user, reason, status,
                       rustdesk_id, otp_enc, monitors_json, requested_at, responded_at, ended_at
                FROM remote_sessions WHERE id=%s
                """,
                (session_id,),
            )
            rs = cur.fetchone()
            if not rs:
                raise HTTPException(status_code=404, detail="Sessao nao encontrada")

    otp = decrypt_secret(rs["otp_enc"]) if rs["status"] == "approved" and rs["otp_enc"] else ""
    try:
        monitors = json.loads(rs["monitors_json"] or "[]")
        if not isinstance(monitors, list):
            monitors = []
    except ValueError:
        monitors = []
    return {
        "id": rs["id"],
        "machine_id": rs["machine_id"],
        "hostname": rs["hostname"],
        "operator": rs["operator"],
        "station_user": rs["station_user"],
        "reason": rs["reason"],
        "status": rs["status"],
        "rustdesk_id": rs["rustdesk_id"],
        "otp": otp,
        "monitors": monitors,
        "requested_at": rs["requested_at"].isoformat() if rs["requested_at"] else None,
        "responded_at": rs["responded_at"].isoformat() if rs["responded_at"] else None,
        "ended_at": rs["ended_at"].isoformat() if rs["ended_at"] else None,
    }


@app.post("/api/remote/{session_id}/end")
async def end_remote_session(session_id: int, request: Request, user: dict = Depends(require_perm("can_remote"))):
    admin = user["username"]
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, machine_id, hostname, status FROM remote_sessions WHERE id=%s", (session_id,))
            rs = cur.fetchone()
            if not rs:
                raise HTTPException(status_code=404, detail="Sessao nao encontrada")

            cur.execute(
                "UPDATE remote_sessions SET status='ended', otp_enc='', ended_at=NOW() WHERE id=%s",
                (session_id,),
            )
            add_audit(cur, admin, "remote_ended", rs["hostname"], client_ip(request), f"sessao=#{session_id} encerrada")

    # Fecha imediatamente os WebSockets (o agente encerra o x11vnc ao perder o tunel)
    slot = ACTIVE_VNC.pop(session_id, None)
    if slot:
        for key in ("viewer", "agent"):
            ws = slot.get(key)
            if ws:
                try:
                    await ws.close()
                except Exception:
                    pass
    return {"ok": True}


async def _relay_ws(src: WebSocket, dst: WebSocket) -> None:
    try:
        while True:
            msg = await src.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                await dst.send_bytes(msg["bytes"])
            elif msg.get("text") is not None:
                await dst.send_text(msg["text"])
    except Exception:
        pass


@app.websocket("/ws/vnc/agent/{session_id}")
async def ws_vnc_agent(websocket: WebSocket, session_id: int):
    token = websocket.headers.get("x-agent-token", "")
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, hostname FROM machines WHERE agent_token_hash=%s", (sha256_hex(token),))
            m = cur.fetchone()
            if not m:
                await websocket.close(code=1008)
                return
            cur.execute(
                "SELECT id, status FROM remote_sessions WHERE id=%s AND machine_id=%s",
                (session_id, m["id"]),
            )
            rs = cur.fetchone()
            if not rs or rs["status"] != "approved":
                await websocket.close(code=1008)
                return

    await websocket.accept()
    slot = ACTIVE_VNC.setdefault(session_id, {"agent": None, "viewer": None, "ready": asyncio.Event(), "done": asyncio.Event()})
    slot["agent"] = websocket
    slot["ready"].set()
    try:
        await slot["done"].wait()
    finally:
        ACTIVE_VNC.pop(session_id, None)
        try:
            await websocket.close()
        except Exception:
            pass


@app.websocket("/ws/vnc/viewer/{session_id}")
async def ws_vnc_viewer(websocket: WebSocket, session_id: int):
    username = parse_session_cookie(websocket.cookies.get(COOKIE_NAME))
    portal_u = resolve_portal_user(username) if username else None
    if not portal_u or not portal_u["perms"].get("can_remote"):
        await websocket.close(code=1008)
        return
    admin = portal_u["username"]

    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, hostname, status FROM remote_sessions WHERE id=%s", (session_id,))
            rs = cur.fetchone()
            if not rs or rs["status"] != "approved":
                await websocket.close(code=1008)
                return
            hostname = rs["hostname"]

    # Subprotocolo 'binary' esperado pelo noVNC
    subproto = "binary" if "binary" in websocket.headers.get("sec-websocket-protocol", "") else None
    await websocket.accept(subprotocol=subproto)

    slot = ACTIVE_VNC.setdefault(session_id, {"agent": None, "viewer": None, "ready": asyncio.Event(), "done": asyncio.Event()})
    try:
        await asyncio.wait_for(slot["ready"].wait(), timeout=20.0)
    except asyncio.TimeoutError:
        await websocket.close(code=1011)
        return

    agent_ws = slot.get("agent")
    if not agent_ws:
        await websocket.close(code=1011)
        return
    slot["viewer"] = websocket

    with db_conn() as conn:
        with conn.cursor() as cur:
            add_audit(cur, admin, "remote_connected", hostname, "", f"sessao=#{session_id} tela aberta no navegador")

    try:
        t1 = asyncio.create_task(_relay_ws(websocket, agent_ws))
        t2 = asyncio.create_task(_relay_ws(agent_ws, websocket))
        done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
        for p in pending:
            p.cancel()
    finally:
        slot["done"].set()
        ACTIVE_VNC.pop(session_id, None)
        with db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE remote_sessions SET status='ended', otp_enc='', ended_at=COALESCE(ended_at, NOW()) WHERE id=%s AND status='approved'",
                    (session_id,),
                )
                add_audit(cur, admin, "remote_disconnected", hostname, "", f"sessao=#{session_id} desconectada")
        try:
            await websocket.close()
        except Exception:
            pass


@app.get("/api/remote")
def list_remote_sessions(user: dict = Depends(require_perm("can_remote", "can_audit"))):
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                SELECT id, hostname, operator, operator_ip, station_user, reason, status,
                       rustdesk_id, requested_at, responded_at, ended_at
                FROM remote_sessions
                ORDER BY id DESC LIMIT 100
            """)
            rows = cur.fetchall()
    for r in rows:
        for k in ("requested_at", "responded_at", "ended_at"):
            r[k] = r[k].isoformat() if r[k] else None
    return {"sessions": rows}


@app.post("/api/machines/{machine_id}/command")
def enqueue_command(machine_id: int, body: CommandCreateBody, request: Request, user: dict = Depends(require_user)):
    admin = user["username"]
    action = body.action.strip()
    if action not in ALLOWED_ACTIONS:
        raise HTTPException(status_code=400, detail="Acao invalida")
    if action == "shell":
        if not user["perms"].get("can_shell"):
            raise HTTPException(status_code=403, detail="Sem permissao para Console Shell")
        if not body.payload.strip():
            raise HTTPException(status_code=400, detail="Informe o comando shell")
    elif action == "rotate_password":
        if not user["perms"].get("can_vault"):
            raise HTTPException(status_code=403, detail="Sem permissao para rotacionar senhas")
    elif action == "reset_2fa":
        if not user["perms"].get("can_commands"):
            raise HTTPException(status_code=403, detail="Sem permissao para resetar 2FA na estacao")
        if not re.fullmatch(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$", body.payload.strip()):
            raise HTTPException(status_code=400, detail="Informe um nome de usuario valido para resetar o 2FA.")
    else:
        if not user["perms"].get("can_commands"):
            raise HTTPException(status_code=403, detail="Sem permissao para acoes remotas na estacao")

    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, hostname FROM machines WHERE id=%s", (machine_id,))
            m = cur.fetchone()
            if not m:
                raise HTTPException(status_code=404, detail="Maquina nao encontrada")
            if action == "apt_upgrade":
                cur.execute(
                    "SELECT id, status FROM commands WHERE machine_id=%s AND action='apt_upgrade' AND status IN ('pending','running') ORDER BY id DESC LIMIT 1",
                    (machine_id,),
                )
                existing = cur.fetchone()
                if existing:
                    return {"ok": True, "command_id": existing["id"], "already_queued": True, "status": existing["status"]}
            cur.execute(
                "INSERT INTO commands (machine_id, action, payload, requested_by) VALUES (%s, %s, %s, %s) RETURNING id",
                (machine_id, action, body.payload.strip(), admin),
            )
            cmd_id = cur.fetchone()["id"]
            details = body.payload.strip()[:120] if action in ("shell", "reset_2fa", "force_2fa_setup") else ""
            add_audit(cur, admin, f"cmd:{action}", m["hostname"], client_ip(request), details)
    return {"ok": True, "command_id": cmd_id}


@app.post("/api/updates/upgrade-all")
def upgrade_all_machines(body: UpgradeAllBody, request: Request, user: dict = Depends(require_perm("can_commands"))):
    admin = user["username"]
    now = datetime.datetime.now(datetime.timezone.utc)
    queued_hosts: list[str] = []
    skipped_busy = 0
    skipped_offline = 0
    skipped_current = 0

    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, hostname, os_version, last_seen FROM machines ORDER BY hostname ASC")
            rows = cur.fetchall()
            fleet_vers = [extract_viaunix_version(r["os_version"] or "") for r in rows]
            latest_ver, _src = get_latest_viaunix_version(fleet_vers)
            _reconcile_stale_upgrades(cur, rows, latest_ver, now)

            cur.execute("SELECT DISTINCT machine_id FROM commands WHERE action='apt_upgrade' AND status IN ('pending', 'running')")
            busy_ids = {r["machine_id"] for r in cur.fetchall()}

            for r in rows:
                ls = r["last_seen"]
                online = bool(ls and (now - ls).total_seconds() <= 30)
                st_ver = extract_viaunix_version(r["os_version"] or "")
                outdated = is_version_outdated(st_ver, latest_ver)

                if body.only_outdated and not outdated:
                    skipped_current += 1
                    continue
                if not online:
                    skipped_offline += 1
                    continue
                if r["id"] in busy_ids:
                    skipped_busy += 1
                    continue

                cur.execute(
                    "INSERT INTO commands (machine_id, action, payload, requested_by) VALUES (%s, 'apt_upgrade', '', %s)",
                    (r["id"], admin),
                )
                queued_hosts.append(r["hostname"])

            if queued_hosts:
                scope = "somente desatualizadas" if body.only_outdated else "todas online"
                add_audit(
                    cur,
                    admin,
                    "cmd:apt_upgrade_all",
                    ",".join(queued_hosts[:5]) + ("..." if len(queued_hosts) > 5 else ""),
                    client_ip(request),
                    f"{len(queued_hosts)} estacao(oes) ({scope}, alvo v{latest_ver or '?'}): {', '.join(queued_hosts[:15])}",
                )

    return {
        "ok": True,
        "queued": len(queued_hosts),
        "skipped_busy": skipped_busy,
        "skipped_offline": skipped_offline,
        "skipped_current": skipped_current,
        "hostnames": queued_hosts,
        "latest_version": latest_ver,
    }


@app.get("/api/updates/settings")
def get_updates_settings_api(user: dict = Depends(require_user)):
    latest_ver, latest_src = get_latest_viaunix_version()
    return {
        "latest_version": latest_ver,
        "latest_version_source": latest_src,
        "auto_update": get_auto_update_settings(),
    }


@app.put("/api/updates/settings")
def update_auto_update_settings(body: AutoUpdateSettingsBody, request: Request, user: dict = Depends(require_perm("can_commands"))):
    admin = user["username"]
    interval = max(5, min(1440, int(body.interval_minutes)))
    w_start = body.window_start.strip()
    w_end = body.window_end.strip()
    hhmm = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    if (w_start and not hhmm.match(w_start)) or (w_end and not hhmm.match(w_end)):
        raise HTTPException(status_code=400, detail="Horario invalido. Use o formato HH:MM (ex: 08:00).")
    if bool(w_start) != bool(w_end):
        raise HTTPException(status_code=400, detail="Informe horario inicial e final ou deixe ambos em branco.")

    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            _set_setting(cur, "auto_update_enabled", "true" if body.enabled else "false", admin)
            _set_setting(cur, "auto_update_interval_min", str(interval), admin)
            _set_setting(cur, "auto_update_window_start", w_start, admin)
            _set_setting(cur, "auto_update_window_end", w_end, admin)
            window_desc = f"{w_start}-{w_end}" if w_start else "qualquer horario"
            add_audit(
                cur,
                admin,
                "auto_update_config",
                "frota",
                client_ip(request),
                f"ativo={'sim' if body.enabled else 'nao'} intervalo={interval}min janela={window_desc}",
            )
            cfg = get_auto_update_settings(cur)

    cycle_res = None
    if body.enabled and body.run_now:
        cycle_res = run_auto_update_cycle(force_now=True)
        cfg = get_auto_update_settings()

    return {"ok": True, "auto_update": cfg, "cycle": cycle_res}


@app.get("/api/machines/{machine_id}/commands")
def list_machine_commands(machine_id: int, user: dict = Depends(require_user)):
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                """
                SELECT id, action, payload, status, output, requested_by, created_at, finished_at
                FROM commands WHERE machine_id=%s ORDER BY id DESC LIMIT 30
                """,
                (machine_id,),
            )
            rows = cur.fetchall()
    for r in rows:
        r["created_at"] = r["created_at"].isoformat() if r["created_at"] else None
        r["finished_at"] = r["finished_at"].isoformat() if r["finished_at"] else None
    return {"commands": rows}


@app.get("/api/commands/{cmd_id}")
def get_command_status(cmd_id: int, user: dict = Depends(require_user)):
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                """
                SELECT c.id, c.machine_id, m.hostname, c.action, c.payload, c.status, c.output,
                       c.requested_by, c.created_at, c.finished_at
                FROM commands c
                JOIN machines m ON m.id = c.machine_id
                WHERE c.id=%s
                """,
                (cmd_id,),
            )
            r = cur.fetchone()
            if not r:
                raise HTTPException(status_code=404, detail="Comando nao encontrado")
    r["created_at"] = r["created_at"].isoformat() if r["created_at"] else None
    r["finished_at"] = r["finished_at"].isoformat() if r["finished_at"] else None
    return r


@app.get("/api/audit")
def list_audit(user: dict = Depends(require_perm("can_audit"))):
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, actor, action, target_hostname, ip, details, created_at FROM audit_log ORDER BY id DESC LIMIT 200")
            rows = cur.fetchall()
    for r in rows:
        r["created_at"] = r["created_at"].isoformat() if r["created_at"] else None
    return {"audit": rows}


@app.get("/api/audit/export.csv")
def export_audit_csv(user: dict = Depends(require_perm("can_audit"))):
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, created_at, actor, action, target_hostname, ip, details FROM audit_log ORDER BY id DESC LIMIT 1000")
            rows = cur.fetchall()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "data_hora", "ator", "acao", "maquina", "ip", "detalhes"])
    for r in rows:
        writer.writerow([
            r["id"],
            r["created_at"].isoformat() if r["created_at"] else "",
            r["actor"],
            r["action"],
            r["target_hostname"],
            r["ip"],
            r["details"],
        ])
    return PlainTextResponse(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=viaunix-auditoria.csv"},
    )


# --- Gerenciamento de Usuarios e Permissoes do Portal ---
def _format_portal_user(row: dict) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "active": bool(row["active"]),
        "perms": {k: bool(row[k]) for k in PERM_KEYS},
        "created_by": row["created_by"],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }


def _resolve_perms_from_body(role: str, body, base: Optional[dict] = None) -> tuple[str, dict]:
    role_clean = (role or "suporte").strip().lower()
    if role_clean in ROLE_PRESETS:
        perms = dict(ROLE_PRESETS[role_clean])
    else:
        role_clean = "custom"
        perms = dict(base) if base else dict(ROLE_PRESETS["suporte"])

    # Se flags individuais foram enviadas explicitamente, aplica sobre o preset
    overridden = False
    for k in PERM_KEYS:
        val = getattr(body, k, None)
        if val is not None:
            if perms[k] != bool(val):
                overridden = True
            perms[k] = bool(val)

    # Detecta se a combinacao final bate com algum preset conhecido
    matched_role = None
    for rname, rperms in ROLE_PRESETS.items():
        if all(perms[k] == rperms[k] for k in PERM_KEYS):
            matched_role = rname
            break
    if matched_role:
        role_clean = matched_role
    elif overridden or role_clean not in ROLE_PRESETS:
        role_clean = "custom"

    return role_clean, perms


@app.get("/api/users")
def list_portal_users(user: dict = Depends(require_perm("can_manage_users"))):
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT * FROM portal_users ORDER BY active DESC, LOWER(username) ASC")
            rows = cur.fetchall()
    return {
        "users": [_format_portal_user(r) for r in rows],
        "local_admin_user": CFG["LOCAL_ADMIN_USER"],
    }


@app.post("/api/users", status_code=201)
def create_portal_user(body: PortalUserCreateBody, request: Request, user: dict = Depends(require_perm("can_manage_users"))):
    username = body.username.strip()[:64]
    if not username or " " in username:
        raise HTTPException(status_code=400, detail="Informe um login valido da API Jupiter (sem espacos).")
    if username.lower() == CFG["LOCAL_ADMIN_USER"].lower():
        raise HTTPException(status_code=400, detail="Este nome e reservado para a conta local de emergencia.")

    display_name = (body.display_name or "").strip()[:80] or username
    role, perms = _resolve_perms_from_body(body.role, body)

    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT 1 FROM portal_users WHERE LOWER(username)=LOWER(%s)", (username,))
            if cur.fetchone():
                raise HTTPException(status_code=409, detail=f"O usuario '{username}' ja esta cadastrado no portal.")

            cur.execute(
                """
                INSERT INTO portal_users (
                    username, display_name, role, active,
                    can_remote, can_vault, can_commands, can_shell,
                    can_edit_machines, can_delete_machines, can_audit, can_manage_users,
                    created_by
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    username, display_name, role, bool(body.active),
                    perms["can_remote"], perms["can_vault"], perms["can_commands"], perms["can_shell"],
                    perms["can_edit_machines"], perms["can_delete_machines"], perms["can_audit"], perms["can_manage_users"],
                    user["username"],
                ),
            )
            created = cur.fetchone()
            enabled_list = ",".join(k.replace("can_", "") for k in PERM_KEYS if perms[k]) or "somente_leitura"
            add_audit(
                cur, user["username"], "user_create", username, client_ip(request),
                f"perfil={role} ativo={bool(body.active)} perms=[{enabled_list}]",
            )
    return {"ok": True, "user": _format_portal_user(created)}


@app.patch("/api/users/{user_id}")
def update_portal_user(user_id: int, body: PortalUserUpdateBody, request: Request, user: dict = Depends(require_perm("can_manage_users"))):
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT * FROM portal_users WHERE id=%s", (user_id,))
            target = cur.fetchone()
            if not target:
                raise HTTPException(status_code=404, detail="Usuario nao encontrado")

            is_self = (not user["is_local_admin"]) and (target["username"].lower() == user["username"].lower())
            cur_perms = {k: bool(target[k]) for k in PERM_KEYS}
            new_role, new_perms = _resolve_perms_from_body(body.role or target["role"], body, base=cur_perms)
            new_active = bool(target["active"]) if body.active is None else bool(body.active)
            new_display = target["display_name"] if body.display_name is None else (body.display_name.strip()[:80] or target["username"])

            if is_self and (not new_active or not new_perms["can_manage_users"]):
                raise HTTPException(status_code=400, detail="Voce nao pode desativar ou remover sua propria permissao de gerenciar usuarios.")

            if target["active"] and target["can_manage_users"] and (not new_active or not new_perms["can_manage_users"]):
                cur.execute("SELECT COUNT(*) AS n FROM portal_users WHERE active=TRUE AND can_manage_users=TRUE AND id<>%s", (user_id,))
                if cur.fetchone()["n"] == 0:
                    raise HTTPException(status_code=400, detail="Deve existir pelo menos um administrador ativo no portal.")

            cur.execute(
                """
                UPDATE portal_users
                SET display_name=%s, role=%s, active=%s,
                    can_remote=%s, can_vault=%s, can_commands=%s, can_shell=%s,
                    can_edit_machines=%s, can_delete_machines=%s, can_audit=%s, can_manage_users=%s,
                    updated_at=NOW()
                WHERE id=%s
                RETURNING *
                """,
                (
                    new_display, new_role, new_active,
                    new_perms["can_remote"], new_perms["can_vault"], new_perms["can_commands"], new_perms["can_shell"],
                    new_perms["can_edit_machines"], new_perms["can_delete_machines"], new_perms["can_audit"], new_perms["can_manage_users"],
                    user_id,
                ),
            )
            updated = cur.fetchone()
            enabled_list = ",".join(k.replace("can_", "") for k in PERM_KEYS if new_perms[k]) or "somente_leitura"
            add_audit(
                cur, user["username"], "user_update", target["username"], client_ip(request),
                f"perfil={new_role} ativo={new_active} perms=[{enabled_list}]",
            )
    return {"ok": True, "user": _format_portal_user(updated)}


@app.delete("/api/users/{user_id}")
def delete_portal_user(user_id: int, request: Request, user: dict = Depends(require_perm("can_manage_users"))):
    with db_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT * FROM portal_users WHERE id=%s", (user_id,))
            target = cur.fetchone()
            if not target:
                raise HTTPException(status_code=404, detail="Usuario nao encontrado")

            if (not user["is_local_admin"]) and (target["username"].lower() == user["username"].lower()):
                raise HTTPException(status_code=400, detail="Voce nao pode remover seu proprio usuario.")

            if target["active"] and target["can_manage_users"]:
                cur.execute("SELECT COUNT(*) AS n FROM portal_users WHERE active=TRUE AND can_manage_users=TRUE AND id<>%s", (user_id,))
                if cur.fetchone()["n"] == 0:
                    raise HTTPException(status_code=400, detail="Nao e possivel remover o ultimo administrador ativo do portal.")

            cur.execute("DELETE FROM portal_users WHERE id=%s", (user_id,))
            add_audit(cur, user["username"], "user_delete", target["username"], client_ip(request), f"perfil={target['role']}")
    return {"ok": True, "deleted": target["username"]}
