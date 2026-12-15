#!/usr/bin/env python3
"""Biblioteca compartilhada de 2FA (TOTP / Google Authenticator) do ViaUnix.

Compativel com o formato nativo do libpam-google-authenticator, mantendo os
segredos isolados em /var/lib/viaunix-auth/totp/<usuario> (0600 root:root)
para impedir remocao ou adulteracao pelo usuario comum.
"""

import base64
import glob
import hashlib
import hmac
import json
import os
import pwd
import re
import secrets
import socket
import struct
import subprocess
import time
import urllib.parse

CONF_PATH = "/etc/viaunix/auth.conf"
STATE_DIR = "/var/lib/viaunix-auth"
CACHE_PATH = os.path.join(STATE_DIR, "cache.json")
API_USERS_PATH = os.path.join(STATE_DIR, "api-users.json")
TOTP_DIR = os.path.join(STATE_DIR, "totp")
RUNTIME_DIR = "/run/viaunix-auth"
USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")
CODE_RE = re.compile(r"^\d{6}$")
KIOSK_USERS = {"viaunix-ponto"}

NON_LOGIN_SERVICES = {
    "sudo",
    "sudo-i",
    "su",
    "polkit-1",
    "pkexec",
    "cron",
    "chfn",
    "chsh",
    "cups",
    "ppp",
}

DEFAULTS = {
    "API_URL": "https://api.jupiter.com.br/action/Usuario/logar",
    "TIMEOUT": "10",
    "AUTO_CREATE_USER": "true",
    "USER_GROUPS": "users,audio,video,plugdev,netdev",
    "ALLOW_OFFLINE_CACHE": "true",
    "VERIFY_TLS": "true",
    "LOCAL_ONLY_USERS": "root",
    "REQUIRE_2FA": "true",
    "TWOFA_MODE": "offline_only",
    "TWOFA_ISSUER": "ViaUnix",
    "TWOFA_SKIP_UNLOCK": "true",
    "TWOFA_OFFLINE_DIRECT": "true",
    "TWOFA_FALLBACK_AFTER_FAILURES": "3",
    "TWOFA_FAILURE_WINDOW": "300",
}


def as_bool(val: str) -> bool:
    return str(val).strip().lower() in ("1", "true", "yes", "on", "sim")


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if not os.path.isfile(CONF_PATH):
        return cfg
    try:
        with open(CONF_PATH, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return cfg


def valid_username(user: str) -> bool:
    return bool(user and USER_RE.fullmatch(user) and "/" not in user and ".." not in user)


def _atomic_write(path: str, content: str, mode: int = 0o600, dir_mode: int = 0o700) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, mode=dir_mode, exist_ok=True)
    os.chmod(parent, dir_mode)
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_json_file(path: str) -> dict:
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def mark_api_user(user: str) -> None:
    if not valid_username(user):
        return
    data = load_json_file(API_USERS_PATH)
    now = int(time.time())
    entry = data.get(user) if isinstance(data.get(user), dict) else {}
    if not entry.get("first_login"):
        entry["first_login"] = now
    entry["last_login"] = now
    data[user] = entry
    try:
        _atomic_write(API_USERS_PATH, json.dumps(data, indent=2, sort_keys=True) + "\n", mode=0o600, dir_mode=0o700)
    except OSError:
        pass


def _has_locked_shadow_password(user: str) -> bool:
    """Contas criadas pelo viaunix-auth possuem senha travada ('!' ou '*') no /etc/shadow."""
    try:
        with open("/etc/shadow", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith(user + ":"):
                    parts = line.split(":")
                    if len(parts) >= 2:
                        pw_hash = parts[1].strip()
                        return pw_hash in ("!", "*", "!*", "!!") or pw_hash.startswith("!")
    except OSError:
        pass
    return False


def is_api_managed_user(cfg: dict, user: str) -> bool:
    """Retorna True se o usuario e gerenciado via API Jupiter (nunca root/adm-*/quiosque/contas locais)."""
    if not valid_username(user):
        return False
    local_only = {u.strip() for u in cfg.get("LOCAL_ONLY_USERS", "root").split(",") if u.strip()}
    if user in local_only or user in KIOSK_USERS or user.startswith("adm-"):
        return False
    try:
        pw = pwd.getpwnam(user)
        if pw.pw_uid < 1000 or pw.pw_uid == 65534:
            return False
    except KeyError:
        return False

    api_users = load_json_file(API_USERS_PATH)
    if user in api_users:
        return True
    cache = load_json_file(CACHE_PATH)
    if user in cache:
        return True
    return _has_locked_shadow_password(user)


def totp_path(user: str) -> str:
    if not valid_username(user):
        raise ValueError("usuario invalido")
    return os.path.join(TOTP_DIR, user)


def has_totp_configured(user: str) -> bool:
    if not valid_username(user):
        return False
    path = totp_path(user)
    try:
        return os.path.isfile(path) and os.path.getsize(path) >= 16
    except OSError:
        return False


def generate_secret() -> str:
    """Gera segredo Base32 de 160 bits (32 caracteres A-Z2-7, padrao Google Authenticator)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def compute_totp(secret_b32: str, time_step: int, digits: int = 6) -> str:
    clean = re.sub(r"\s+", "", secret_b32).upper()
    pad = "=" * ((8 - len(clean) % 8) % 8)
    key = base64.b32decode(clean + pad, casefold=True)
    msg = struct.pack(">Q", time_step)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10 ** digits)).zfill(digits)


def verify_totp_secret(secret_b32: str, code: str, window: int = 3, now: float | None = None, used_steps: set[int] | None = None) -> int | None:
    """Valida codigo TOTP de 6 digitos. Retorna o time_step aceito ou None."""
    clean_code = re.sub(r"[\s-]+", "", code or "")
    if not CODE_RE.fullmatch(clean_code):
        return None
    ts = time.time() if now is None else now
    current_step = int(ts // 30)
    half = max(0, (window - 1) // 2)
    blocked = used_steps or set()
    for delta in range(-half, half + 1):
        step = current_step + delta
        if step < 0 or step in blocked:
            continue
        try:
            expected = compute_totp(secret_b32, step)
        except Exception:
            return None
        if hmac.compare_digest(expected, clean_code):
            return step
    return None


def write_totp_file(user: str, secret_b32: str, used_step: int | None = None) -> str:
    """Grava arquivo no formato nativo do libpam-google-authenticator em /var/lib/viaunix-auth/totp/<user>."""
    path = totp_path(user)
    reuse_line = f'" DISALLOW_REUSE {used_step}' if used_step is not None else '" DISALLOW_REUSE'
    content = "\n".join([
        secret_b32.strip().upper(),
        '" RATE_LIMIT 5 30',
        '" WINDOW_SIZE 3',
        reuse_line,
        '" TOTP_AUTH',
        "",
    ])
    _atomic_write(path, content, mode=0o600, dir_mode=0o700)
    return path


def verify_totp_file(user: str, code: str, now: float | None = None) -> bool:
    """Valida codigo de 6 digitos contra o arquivo TOTP do usuario (com protecao contra reuso)."""
    if not has_totp_configured(user):
        return False
    path = totp_path(user)
    try:
        lines = open(path, "r", encoding="utf-8").read().splitlines()
    except OSError:
        return False
    if not lines:
        return False

    secret_b32 = lines[0].strip()
    window = 3
    disallow_reuse = False
    used_steps: set[int] = set()
    reuse_idx = -1

    for idx, raw in enumerate(lines[1:], start=1):
        line = raw.strip()
        if line.startswith('" WINDOW_SIZE'):
            parts = line.split()
            if len(parts) >= 3 and parts[2].isdigit():
                window = max(1, min(17, int(parts[2])))
        elif line.startswith('" DISALLOW_REUSE'):
            disallow_reuse = True
            reuse_idx = idx
            for tok in line.split()[2:]:
                if tok.isdigit():
                    used_steps.add(int(tok))

    matched_step = verify_totp_secret(secret_b32, code, window=window, now=now, used_steps=used_steps if disallow_reuse else None)
    if matched_step is None:
        return False

    if disallow_reuse:
        updated = sorted(used_steps | {matched_step})[-10:]
        new_reuse = '" DISALLOW_REUSE ' + " ".join(str(s) for s in updated)
        if reuse_idx >= 0:
            lines[reuse_idx] = new_reuse
        else:
            lines.append(new_reuse)
        try:
            _atomic_write(path, "\n".join(lines) + "\n", mode=0o600, dir_mode=0o700)
        except OSError:
            pass
    return True


def build_otpauth_uri(user: str, secret_b32: str, issuer: str = "ViaUnix") -> str:
    host = socket.gethostname()
    full_issuer = f"{issuer} ({host})" if host else issuer
    label = urllib.parse.quote(f"{full_issuer}:{user}")
    qs = urllib.parse.urlencode({
        "secret": secret_b32,
        "issuer": full_issuer,
        "algorithm": "SHA1",
        "digits": "6",
        "period": "30",
    })
    return f"otpauth://totp/{label}?{qs}"


def render_qr_png(uri: str) -> bytes:
    """Renderiza PNG do QR Code via qrencode (ou python3-qrcode como fallback)."""
    for qbin in ("/usr/bin/qrencode", "qrencode"):
        try:
            res = subprocess.run(
                [qbin, "-t", "PNG", "-s", "7", "-m", "2", "-l", "M", "-o", "-", uri],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=True,
            )
            if res.stdout:
                return res.stdout
        except Exception:
            continue
    return b""


def _passed_token_path(user: str) -> str:
    return os.path.join(RUNTIME_DIR, f"totp-passed-{user}")


def mark_totp_passed(user: str, service: str = "") -> None:
    """Registra token efemero (15s, uso unico) quando 2FA ja foi validado no 1o fator (login offline)."""
    if not valid_username(user):
        return
    payload = json.dumps({"ts": time.time(), "service": service})
    try:
        _atomic_write(_passed_token_path(user), payload, mode=0o600, dir_mode=0o700)
    except OSError:
        pass


def consume_totp_passed(user: str, service: str = "", max_age: float = 20.0) -> bool:
    """Consome atomicamente o token de TOTP ja validado no login offline."""
    if not valid_username(user):
        return False
    path = _passed_token_path(user)
    if not os.path.isfile(path):
        return False
    try:
        data = json.loads(open(path, "r", encoding="utf-8").read())
    except (OSError, ValueError):
        data = {}
    try:
        os.unlink(path)
    except OSError:
        pass
    ts = float(data.get("ts", 0) or 0)
    saved_svc = str(data.get("service", ""))
    if (time.time() - ts) > max_age or (time.time() - ts) < -5:
        return False
    if saved_svc and service and saved_svc != service:
        return False
    return True


def has_active_graphical_session(user: str, sessions_dir: str = "/run/systemd/sessions") -> bool:
    """Detecta se o usuario ja possui sessao grafica ativa/bloqueada (desbloqueio de tela Super+L)."""
    if not valid_username(user):
        return False
    if os.path.isdir(sessions_dir):
        for path in glob.glob(os.path.join(sessions_dir, "*")):
            if path.endswith(".ref") or not os.path.isfile(path):
                continue
            info = {}
            try:
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    for raw in f:
                        line = raw.strip()
                        if "=" in line and not line.startswith("#"):
                            k, v = line.split("=", 1)
                            info[k] = v
            except OSError:
                continue
            if (
                info.get("USER") == user
                and info.get("CLASS") == "user"
                and info.get("TYPE") in ("x11", "wayland")
                and info.get("STATE") in ("active", "online")
            ):
                return True
    return False


def _require_token_path(user: str) -> str:
    return os.path.join(RUNTIME_DIR, f"require-2fa-{user}")


def mark_require_2fa(user: str, service: str = "") -> None:
    """Sinaliza ao PAM (viaunix-2fa-skip) para exigir codigo 2FA nesta tentativa (falha na API)."""
    if not valid_username(user):
        return
    payload = json.dumps({"ts": time.time(), "service": service})
    try:
        _atomic_write(_require_token_path(user), payload, mode=0o600, dir_mode=0o700)
    except OSError:
        pass


def consume_require_2fa(user: str, service: str = "", max_age: float = 20.0) -> bool:
    """Consome atomicamente o sinalizador de exigencia de 2FA por falha na API."""
    if not valid_username(user):
        return False
    path = _require_token_path(user)
    if not os.path.isfile(path):
        return False
    try:
        data = json.loads(open(path, "r", encoding="utf-8").read())
    except (OSError, ValueError):
        data = {}
    try:
        os.unlink(path)
    except OSError:
        pass
    ts = float(data.get("ts", 0) or 0)
    saved_svc = str(data.get("service", ""))
    if (time.time() - ts) > max_age or (time.time() - ts) < -5:
        return False
    if saved_svc and service and saved_svc != service:
        return False
    return True


def _failures_path(user: str) -> str:
    return os.path.join(RUNTIME_DIR, f"auth-fail-{user}")


def record_auth_failure(user: str, window_seconds: float = 300.0, now: float | None = None) -> int:
    """Registra uma falha de senha recente dentro da janela (padrao 5 min) e retorna o total."""
    if not valid_username(user):
        return 0
    ts = time.time() if now is None else float(now)
    path = _failures_path(user)
    prev = []
    if os.path.isfile(path):
        try:
            data = json.loads(open(path, "r", encoding="utf-8").read())
            if isinstance(data, list):
                prev = [float(x) for x in data if isinstance(x, (int, float))]
        except (OSError, ValueError):
            prev = []
    cutoff = ts - max(10.0, float(window_seconds))
    recent = [t for t in prev if cutoff <= t <= ts + 5.0]
    recent.append(ts)
    recent = recent[-20:]
    try:
        _atomic_write(path, json.dumps(recent), mode=0o600, dir_mode=0o700)
    except OSError:
        pass
    return len(recent)


def clear_auth_failures(user: str) -> None:
    """Limpa o contador de falhas recentes de senha do usuario."""
    if not valid_username(user):
        return
    path = _failures_path(user)
    if os.path.isfile(path):
        try:
            os.unlink(path)
        except OSError:
            pass


def reset_user_2fa(user: str) -> bool:
    """Remove o segredo TOTP do usuario (no proximo login exigira novo QR Code obrigatorio)."""
    if not valid_username(user):
        return False
    removed = False
    for p in (totp_path(user), _passed_token_path(user), _require_token_path(user), _failures_path(user)):
        if os.path.isfile(p):
            os.unlink(p)
            removed = True
    return removed
