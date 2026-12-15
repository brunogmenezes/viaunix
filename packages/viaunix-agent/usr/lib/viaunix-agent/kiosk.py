#!/usr/bin/env python3
"""Gerenciador local do Modo Quiosque (Estacao de Ponto) do ViaUnix Agent.

Ativa ou desativa dinamicamente o modo Estacao de Ponto conforme definido no ViaUnix Manager:
- Modo 'ponto':
  * Garante usuario local sem privilegios 'viaunix-ponto' (grupos audio,video,plugdev, senha travada)
  * Fixa a sessao exclusiva 'viaunix-ponto' via AccountsService (SystemAccount=true)
  * Habilita autologin no GDM3 para 'viaunix-ponto' (sem exigir login na API nem 2FA)
  * Bloqueia troca de TTY (Ctrl+Alt+F1..F12) e Ctrl+Alt+Backspace via Xorg conf.d
  * Aplica politica endurecida do Chrome em /etc/opt/chrome/policies/managed/viaunix-kiosk.json
    (bloqueia DevTools, downloads, dialogo de arquivos, navegacao fora de *.jupiter.com.br/localhost
    e libera camera/microfone para o site do Ponto)
  * Reinicia o GDM3 imediatamente para entrar no aplicativo de Ponto em tela cheia
- Modo '' (normal):
  * Remove politicas e bloqueios de quiosque, desliga autologin no GDM3 e reinicia o GDM3
    para voltar imediatamente a tela de login padrao da API ViaUnix.
"""

import grp
import json
import os
import pwd
import re
import subprocess
import urllib.parse

DEFAULT_PONTO_URL = "https://ponto-v2.jupiter.com.br/"
KIOSK_USER = "viaunix-ponto"
KIOSK_SESSION = "viaunix-ponto"
KIOSK_STATE_PATH = "/var/lib/viaunix-agent/kiosk.json"
KIOSK_CONF_PATH = "/etc/viaunix/kiosk.conf"
KIOSK_CHROME_POLICY_PATH = "/etc/opt/chrome/policies/managed/viaunix-kiosk.json"
KIOSK_XORG_CONF_PATH = "/etc/X11/xorg.conf.d/99-viaunix-ponto-kiosk.conf"
GDM_CONF_PATH = "/etc/gdm3/daemon.conf"
ACCOUNTS_USER_PATH = f"/var/lib/AccountsService/users/{KIOSK_USER}"
POLICY_HASH_PATH = "/var/lib/viaunix-agent/policy.hash"
JUPITER_BIOMETRIA_BINS = (
    "/usr/bin/jupiter-biometria",
    "/opt/Jupiter Biometria/jupiter-biometria",
)


def is_jupiter_biometria_installed() -> bool:
    return any(os.path.exists(p) for p in JUPITER_BIOMETRIA_BINS)


def ensure_jupiter_biometria_installed() -> bool:
    """Instala jupiter-biometria via APT sob demanda (apenas em estacoes de ponto)."""
    if is_jupiter_biometria_installed():
        # Garante que regras de sistema (porta 60, udev Futronic, product_uuid) estejam aplicadas
        sys_script = "/opt/Jupiter Biometria/resources/app/sistema/instalar-sistema.sh"
        if os.path.isfile(sys_script) and not os.path.isfile("/etc/sysctl.d/60-jupiter-biometria-porta.conf"):
            subprocess.run(["/bin/sh", sys_script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        return True

    env = dict(os.environ)
    env["DEBIAN_FRONTEND"] = "noninteractive"
    env["PATH"] = "/usr/sbin:/sbin:/usr/bin:/bin"
    try:
        subprocess.run(
            ["/usr/bin/dpkg", "--configure", "-a", "--force-confnew"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=120,
            env=env,
        )
        subprocess.run(
            ["/usr/bin/apt-get", "update", "-qq"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=120,
            env=env,
        )
        res = subprocess.run(
            ["/usr/bin/apt-get", "install", "-y", "-o", "Dpkg::Options::=--force-confnew", "jupiter-biometria"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=300,
            env=env,
        )
        if res.returncode == 0 and is_jupiter_biometria_installed():
            print("[viaunix-agent] jupiter-biometria instalado automaticamente para Estacao de Ponto.", flush=True)
            return True
        tail = (res.stdout or "").strip()[-300:]
        print(f"[viaunix-agent] aviso: nao foi possivel instalar jupiter-biometria via APT ({tail})", flush=True)
        return False
    except Exception as exc:
        print(f"[viaunix-agent] aviso: erro ao instalar jupiter-biometria: {exc}", flush=True)
        return False


def _atomic_write(path: str, content: str, mode: int = 0o644) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, mode=0o755, exist_ok=True)
    tmp = f"{path}.viaunix.tmp.{os.getpid()}"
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


def sanitize_kiosk_mode(mode: str) -> str:
    m = (mode or "").strip().lower()
    return "ponto" if m == "ponto" else ""


def sanitize_kiosk_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return DEFAULT_PONTO_URL
    parsed = urllib.parse.urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return DEFAULT_PONTO_URL
    return u[:512]


def read_local_kiosk_state(path: str = KIOSK_STATE_PATH) -> dict:
    if os.path.isfile(path):
        try:
            data = json.loads(open(path, "r", encoding="utf-8").read())
            if isinstance(data, dict):
                mode = sanitize_kiosk_mode(data.get("mode", ""))
                url = sanitize_kiosk_url(data.get("url", "")) if mode == "ponto" else ""
                return {"mode": mode, "url": url}
        except (OSError, ValueError):
            pass
    return {"mode": "", "url": ""}


def is_kiosk_active(path: str = KIOSK_STATE_PATH) -> bool:
    return read_local_kiosk_state(path).get("mode") == "ponto"


def _ensure_kiosk_user() -> None:
    groups = []
    for g in ("audio", "video", "plugdev"):
        try:
            grp.getgrnam(g)
            groups.append(g)
        except KeyError:
            pass
    try:
        pwd.getpwnam(KIOSK_USER)
        if groups:
            subprocess.run(
                ["/usr/sbin/usermod", "-aG", ",".join(groups), KIOSK_USER],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
    except KeyError:
        cmd = ["/usr/sbin/useradd", "-m", "-s", "/bin/bash", "-c", "ViaUnix Ponto (Quiosque)"]
        if groups:
            cmd += ["-G", ",".join(groups)]
        cmd.append(KIOSK_USER)
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=15)
        subprocess.run(["/usr/bin/passwd", "-l", KIOSK_USER], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)

    # Garante que AccountsService fixa a sessao quiosque e oculta o usuario da tela de login normal
    accounts_content = (
        "[User]\n"
        f"Session={KIOSK_SESSION}\n"
        f"XSession={KIOSK_SESSION}\n"
        "SystemAccount=true\n"
    )
    _atomic_write(ACCOUNTS_USER_PATH, accounts_content, mode=0o644)


def render_gdm_daemon_conf(existing: str, enable_kiosk: bool, user: str = KIOSK_USER) -> str:
    """Atualiza somente as diretivas de autologin e WaylandEnable dentro de [daemon]."""
    lines = existing.splitlines() if existing else []
    out: list[str] = []
    in_daemon = False
    found_daemon = False

    def emit_daemon_settings() -> None:
        out.append("WaylandEnable=false")
        if enable_kiosk:
            out.append("AutomaticLoginEnable=True")
            out.append(f"AutomaticLogin={user}")
        else:
            out.append("AutomaticLoginEnable=False")

    managed_re = re.compile(r"^\s*#?\s*(WaylandEnable|AutomaticLoginEnable|AutomaticLogin)\s*=")
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_daemon:
                in_daemon = False
            out.append(line)
            if stripped.lower() == "[daemon]":
                in_daemon = True
                found_daemon = True
                emit_daemon_settings()
            continue
        if in_daemon and managed_re.match(line):
            continue
        out.append(line)

    if not found_daemon:
        if out and out[-1].strip():
            out.append("")
        out.append("[daemon]")
        emit_daemon_settings()

    return "\n".join(out) + "\n"


def build_kiosk_chrome_policy(url: str) -> dict:
    clean_url = sanitize_kiosk_url(url)
    parsed = urllib.parse.urlparse(clean_url)
    host = (parsed.hostname or "ponto-v2.jupiter.com.br").lower()
    origin = f"{parsed.scheme}://{parsed.netloc}"

    allowlist = [host, "*.jupiter.com.br", "localhost", "127.0.0.1"]
    dedup_allow = []
    for item in allowlist:
        if item and item not in dedup_allow:
            dedup_allow.append(item)

    return {
        "AllowFileSelectionDialogs": False,
        "AudioCaptureAllowedUrls": [origin],
        "BookmarkBarEnabled": False,
        "BrowserAddPersonEnabled": False,
        "BrowserGuestModeEnabled": False,
        "BrowserSignin": 0,
        "DefaultNotificationsSetting": 2,
        "DeveloperToolsAvailability": 2,
        "DnsOverHttpsMode": "off",
        "DownloadRestrictions": 3,
        "ExtensionInstallBlocklist": ["*"],
        "IncognitoModeAvailability": 1,
        "PasswordManagerEnabled": False,
        "PrintingEnabled": False,
        "ShowHomeButton": False,
        "URLAllowlist": dedup_allow,
        "URLBlocklist": ["*"],
        "VideoCaptureAllowedUrls": [origin],
    }


def _update_gdm_conf(enable_kiosk: bool, gdm_path: str = GDM_CONF_PATH) -> None:
    existing = ""
    if os.path.isfile(gdm_path):
        with open(gdm_path, "r", encoding="utf-8", errors="ignore") as f:
            existing = f.read()
    updated = render_gdm_daemon_conf(existing, enable_kiosk=enable_kiosk)
    _atomic_write(gdm_path, updated, mode=0o644)


def _unlink_if_exists(path: str) -> None:
    if os.path.isfile(path):
        try:
            os.unlink(path)
        except OSError:
            pass


def apply_kiosk_state(
    mode: str,
    url: str = DEFAULT_PONTO_URL,
    *,
    state_path: str = KIOSK_STATE_PATH,
    conf_path: str = KIOSK_CONF_PATH,
    chrome_policy_path: str = KIOSK_CHROME_POLICY_PATH,
    xorg_conf_path: str = KIOSK_XORG_CONF_PATH,
    gdm_conf_path: str = GDM_CONF_PATH,
    manage_system: bool = True,
) -> dict:
    """Aplica o modo quiosque desejado ('ponto' ou ''). Retorna {'changed': bool, 'mode': str, 'url': str}."""
    target_mode = sanitize_kiosk_mode(mode)
    target_url = sanitize_kiosk_url(url) if target_mode == "ponto" else ""
    current = read_local_kiosk_state(state_path)

    if current["mode"] == target_mode and current["url"] == target_url:
        return {"changed": False, "mode": target_mode, "url": target_url}

    if target_mode == "ponto":
        if manage_system:
            _ensure_kiosk_user()
            ensure_jupiter_biometria_installed()
        _atomic_write(conf_path, f"MODE=ponto\nURL={target_url}\n", mode=0o644)
        _atomic_write(
            xorg_conf_path,
            'Section "ServerFlags"\n'
            '    Option "DontVTSwitch" "true"\n'
            '    Option "DontZap" "true"\n'
            "EndSection\n",
            mode=0o644,
        )
        _atomic_write(
            chrome_policy_path,
            json.dumps(build_kiosk_chrome_policy(target_url), indent=2, sort_keys=True) + "\n",
            mode=0o644,
        )
        _update_gdm_conf(enable_kiosk=True, gdm_path=gdm_conf_path)
        _atomic_write(state_path, json.dumps({"mode": "ponto", "url": target_url}, indent=2) + "\n", mode=0o600)
        if manage_system and os.path.isdir("/run/systemd/system"):
            subprocess.run(["/usr/bin/systemctl", "restart", "--no-block", "gdm3.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    else:
        _unlink_if_exists(conf_path)
        _unlink_if_exists(xorg_conf_path)
        _unlink_if_exists(chrome_policy_path)
        _update_gdm_conf(enable_kiosk=False, gdm_path=gdm_conf_path)
        _atomic_write(state_path, json.dumps({"mode": "", "url": ""}, indent=2) + "\n", mode=0o600)
        # Forca resincronizacao da politica normal de seguranca no proximo heartbeat (5s)
        if manage_system:
            _unlink_if_exists(POLICY_HASH_PATH)
            subprocess.run(["/usr/bin/loginctl", "terminate-user", KIOSK_USER], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
            if os.path.isdir("/run/systemd/system"):
                subprocess.run(["/usr/bin/systemctl", "restart", "--no-block", "gdm3.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)

    return {"changed": True, "mode": target_mode, "url": target_url}
