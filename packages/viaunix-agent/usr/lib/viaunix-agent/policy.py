#!/usr/bin/env python3
"""Aplicador local das Politicas de Seguranca do ViaUnix Manager na estacao.

Aplica sem alterar o DNS proprio da empresa:
1. Bloco gerenciado em /etc/hosts (# BEGIN VIAUNIX-SECURITY ... # END VIAUNIX-SECURITY)
2. Politicas gerenciadas do Google Chrome (/etc/opt/chrome/policies/managed/viaunix.json)
   e Firefox ESR (/etc/firefox-esr/policies/policies.json)
3. Tabela dedicada nftables (table inet viaunix_threat) com IPs/CIDRs maliciosos
   (Spamhaus DROP + Abuse.ch Feodo) e log direto pro Graylog.
"""

import gzip
import ipaddress
import json
import os
import re
import shutil
import subprocess
import urllib.request

HOSTS_PATH = "/etc/hosts"
HOSTS_BEGIN = "# BEGIN VIAUNIX-SECURITY"
HOSTS_END = "# END VIAUNIX-SECURITY"
CHROME_POLICY_PATH = "/etc/opt/chrome/policies/managed/viaunix.json"
FIREFOX_POLICY_PATH = "/etc/firefox-esr/policies/policies.json"
NFT_THREAT_PATH = "/etc/viaunix/threat-ips.nft"
POLICY_HASH_PATH = "/var/lib/viaunix-agent/policy.hash"

DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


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


def read_local_policy_hash(path: str = POLICY_HASH_PATH) -> str:
    try:
        return open(path, "r", encoding="utf-8").read().strip()
    except OSError:
        return ""


def write_local_policy_hash(policy_hash: str, path: str = POLICY_HASH_PATH) -> None:
    _atomic_write(path, (policy_hash or "").strip() + "\n", mode=0o600)


def apply_hosts(domains: list[str], hosts_path: str = HOSTS_PATH) -> int:
    """Atualiza apenas o bloco gerenciado do ViaUnix em /etc/hosts preservando todo o resto."""
    existing_lines: list[str] = []
    if os.path.isfile(hosts_path):
        with open(hosts_path, "r", encoding="utf-8", errors="ignore") as f:
            existing_lines = f.read().splitlines()

    kept: list[str] = []
    in_block = False
    for line in existing_lines:
        s = line.strip()
        if s == HOSTS_BEGIN:
            in_block = True
            continue
        if s == HOSTS_END:
            in_block = False
            continue
        if not in_block:
            kept.append(line)

    # Remove linhas em branco excessivas no final
    while kept and not kept[-1].strip():
        kept.pop()

    valid: list[str] = []
    for d in domains or []:
        dl = str(d).strip().lower()
        if dl and DOMAIN_RE.fullmatch(dl):
            valid.append(dl)

    if valid:
        kept.append("")
        kept.append(HOSTS_BEGIN)
        # 8 dominios por linha (IPv4 0.0.0.0 + IPv6 ::) evita bypass/timeout em redes dual-stack
        for i in range(0, len(valid), 8):
            chunk = " ".join(valid[i:i + 8])
            kept.append("0.0.0.0 " + chunk)
            kept.append(":: " + chunk)
        kept.append(HOSTS_END)

    _atomic_write(hosts_path, "\n".join(kept) + "\n", mode=0o644)
    return len(valid)


def apply_browser_policies(
    effective: dict,
    chrome_block_urls: list[str],
    allow_domains: list[str],
    chrome_path: str = CHROME_POLICY_PATH,
    firefox_path: str = FIREFOX_POLICY_PATH,
) -> None:
    """Aplica politicas gerenciadas no Google Chrome e Firefox ESR."""
    chrome_pol: dict = {}
    if effective.get("chrome_safe_browsing"):
        chrome_pol["SafeBrowsingProtectionLevel"] = 2
        chrome_pol["SafeBrowsingForTrustedSourcesEnabled"] = True
    if effective.get("chrome_disable_doh"):
        chrome_pol["DnsOverHttpsMode"] = "off"
    if effective.get("chrome_block_dangerous_downloads"):
        chrome_pol["DownloadRestrictions"] = 1
    if effective.get("chrome_block_extensions"):
        chrome_pol["ExtensionInstallBlocklist"] = ["*"]
        allowed_ext = [str(x).strip().lower() for x in (effective.get("chrome_allowed_extensions") or []) if str(x).strip()]
        if allowed_ext:
            chrome_pol["ExtensionInstallAllowlist"] = allowed_ext

    block_urls = [str(d).strip().lower() for d in (chrome_block_urls or []) if DOMAIN_RE.fullmatch(str(d).strip().lower())]
    allow_urls = [str(d).strip().lower() for d in (allow_domains or []) if DOMAIN_RE.fullmatch(str(d).strip().lower())]
    kiosk_active = os.path.isfile("/etc/opt/chrome/policies/managed/viaunix-kiosk.json")
    if not kiosk_active:
        if block_urls:
            chrome_pol["URLBlocklist"] = block_urls
        if allow_urls:
            chrome_pol["URLAllowlist"] = allow_urls

    if chrome_pol:
        _atomic_write(chrome_path, json.dumps(chrome_pol, indent=2, sort_keys=True) + "\n", mode=0o644)
    elif os.path.isfile(chrome_path):
        try:
            os.unlink(chrome_path)
        except OSError:
            pass

    # Firefox ESR (mantendo politicas leves e equivalentes)
    ff_pol: dict = {}
    if effective.get("chrome_disable_doh"):
        ff_pol["DNSOverHTTPS"] = {"Enabled": False, "Locked": True}
    if block_urls or allow_urls:
        wf: dict = {}
        if block_urls:
            wf["Block"] = [f"*://*.{d}/*" for d in block_urls[:1000]]
        if allow_urls:
            wf["Exceptions"] = [f"*://*.{d}/*" for d in allow_urls[:1000]]
        ff_pol["WebsiteFilter"] = wf

    if ff_pol:
        _atomic_write(firefox_path, json.dumps({"policies": ff_pol}, indent=2, sort_keys=True) + "\n", mode=0o644)
    elif os.path.isfile(firefox_path):
        try:
            os.unlink(firefox_path)
        except OSError:
            pass


def _sanitize_public_ipv4(entries: list[str]) -> list[str]:
    clean: list[str] = []
    seen: set[str] = set()
    for raw in entries or []:
        s = str(raw).strip()
        try:
            net = ipaddress.ip_network(s, strict=False)
        except ValueError:
            continue
        if (
            net.version != 4
            or not net.is_global
            or net.is_private
            or net.is_loopback
            or net.is_link_local
            or net.is_multicast
            or net.is_reserved
            or net.prefixlen < 8
        ):
            continue
        val = str(net.network_address) if net.prefixlen == 32 else str(net)
        if val not in seen:
            seen.add(val)
            clean.append(val)
    return clean


def render_nft_threat_table(ips: list[str]) -> str:
    clean = _sanitize_public_ipv4(ips)
    if not clean:
        return ""
    elems = ",\n        ".join(clean)
    return (
        "# ViaUnix - Bloqueio automatico de IPs maliciosos (Spamhaus DROP + Abuse.ch Feodo)\n"
        "table inet viaunix_threat\n"
        "delete table inet viaunix_threat\n"
        "table inet viaunix_threat {\n"
        "    set block_v4 {\n"
        "        type ipv4_addr\n"
        "        flags interval\n"
        "        auto-merge\n"
        "        elements = {\n"
        f"        {elems}\n"
        "        }\n"
        "    }\n"
        "    chain input {\n"
        "        type filter hook input priority -5; policy accept;\n"
        '        ip saddr @block_v4 limit rate 10/minute log prefix "[viaunix-fw threat-in] " drop\n'
        "        ip saddr @block_v4 drop\n"
        "    }\n"
        "    chain output {\n"
        "        type filter hook output priority -5; policy accept;\n"
        '        ip daddr @block_v4 limit rate 10/minute log prefix "[viaunix-fw threat-out] " drop\n'
        "        ip daddr @block_v4 drop\n"
        "    }\n"
        "}\n"
    )


def apply_nft_threats(ips: list[str], nft_path: str = NFT_THREAT_PATH, run_nft: bool = True) -> int:
    nft_bin = shutil.which("nft") or "/usr/sbin/nft"
    clean = _sanitize_public_ipv4(ips)
    if not clean:
        if os.path.isfile(nft_path):
            try:
                os.unlink(nft_path)
            except OSError:
                pass
        if run_nft and os.path.isfile(nft_bin):
            subprocess.run([nft_bin, "delete", "table", "inet", "viaunix_threat"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        return 0

    script = render_nft_threat_table(clean)
    _atomic_write(nft_path, script, mode=0o600)
    if run_nft and os.path.isfile(nft_bin):
        subprocess.run([nft_bin, "-f", nft_path], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=20, check=True)
    return len(clean)


def reload_saved_nft_threats(nft_path: str = NFT_THREAT_PATH) -> None:
    nft_bin = shutil.which("nft") or "/usr/sbin/nft"
    if os.path.isfile(nft_path) and os.path.isfile(nft_bin):
        subprocess.run([nft_bin, "-f", nft_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)


def fetch_policy_bundle(base_url: str, token: str, timeout: float = 30.0) -> dict:
    url = base_url.rstrip("/") + "/api/agent/policy"
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "X-Agent-Token": token,
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding", "").lower() == "gzip":
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8", errors="replace"))


def apply_bundle(bundle: dict) -> dict:
    effective = bundle.get("effective") or {}
    n_hosts = apply_hosts(bundle.get("hosts_domains") or [])
    apply_browser_policies(
        effective,
        bundle.get("chrome_block_urls") or [],
        bundle.get("allow_domains") or [],
    )
    n_ips = apply_nft_threats(bundle.get("malicious_ips") or [])
    p_hash = str(bundle.get("policy_hash") or "").strip()
    if p_hash:
        write_local_policy_hash(p_hash)
    return {"policy_hash": p_hash, "hosts": n_hosts, "ips": n_ips}
