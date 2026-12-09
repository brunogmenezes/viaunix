#!/usr/bin/env python3
"""Motor de Threat Intelligence e Politicas de Seguranca do ViaUnix Manager.

- Baixa e normaliza bases mundiais gratuitas de dominios e IPs maliciosos:
  * malware: Abuse.ch URLhaus + HaGeZi Threat Intelligence Mini
  * adult: StevenBlack Porn-only
  * gambling: StevenBlack Gambling-only + casas de apostas BR
  * social: StevenBlack Social-only + principais redes sociais
  * malicious_ips: Spamhaus DROP + Abuse.ch Feodo Tracker (somente IPv4 publico global)
- Resolve heranca de politicas em 3 niveis: Global -> Grupo -> Estacao.
- Mantem 100% o DNS proprio da empresa (nenhuma estacao tem o DNS alterado).
"""

import datetime
import gzip
import hashlib
import ipaddress
import json
import os
import re
import urllib.error
import urllib.request
from typing import Optional

POLICY_BOOL_KEYS = (
    "block_malware",
    "block_adult",
    "block_gambling",
    "block_social",
    "block_malicious_ips",
    "chrome_safe_browsing",
    "chrome_disable_doh",
    "chrome_block_dangerous_downloads",
    "chrome_block_extensions",
)

POLICY_LIST_KEYS = (
    "custom_block_domains",
    "custom_allow_domains",
    "chrome_allowed_extensions",
)

GLOBAL_POLICY_DEFAULTS = {
    "block_malware": False,
    "block_adult": False,
    "block_gambling": False,
    "block_social": False,
    "block_malicious_ips": False,
    "chrome_safe_browsing": False,
    "chrome_disable_doh": False,
    "chrome_block_dangerous_downloads": False,
    "chrome_block_extensions": False,
    "custom_block_domains": [],
    "custom_allow_domains": [],
    "chrome_allowed_extensions": [],
}

DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
EXT_ID_RE = re.compile(r"^[a-p]{32}$")

# Dominios essenciais que nunca podem ser bloqueados acidentalmente por feeds externos
PROTECTED_DOMAINS = {
    "localhost",
    "localhost.localdomain",
    "debian.org",
    "deb.debian.org",
    "security.debian.org",
    "dl.google.com",
    "api.jupiter.com.br",
    "github.com",
    "raw.githubusercontent.com",
}

CURATED_SOCIAL_DOMAINS = [
    "facebook.com", "www.facebook.com", "m.facebook.com", "fb.com",
    "instagram.com", "www.instagram.com",
    "tiktok.com", "www.tiktok.com", "vm.tiktok.com",
    "twitter.com", "www.twitter.com", "x.com", "www.x.com",
    "threads.net", "www.threads.net",
    "snapchat.com", "www.snapchat.com",
    "pinterest.com", "www.pinterest.com", "br.pinterest.com",
    "reddit.com", "www.reddit.com", "old.reddit.com",
    "kwai.com", "www.kwai.com",
    "twitch.tv", "www.twitch.tv",
    "tumblr.com", "www.tumblr.com",
]

# Dominios corporativos preservados dentro da categoria 'Redes Sociais'
# (ainda podem ser bloqueados manualmente em 'Sites bloqueados extras' se desejado)
SOCIAL_EXEMPT_DOMAINS = {
    "whatsapp.com",
    "whatsapp.net",
    "wa.me",
    "linkedin.com",
    "licdn.com",
}

CURATED_GAMBLING_DOMAINS = [
    "bet365.com", "www.bet365.com", "bet365.bet.br",
    "betano.com", "br.betano.com", "betano.bet.br",
    "blaze.com", "blaze.bet.br", "blaze1.space",
    "pixbet.com", "pixbet.bet.br",
    "sportingbet.com", "sports.sportingbet.com", "sportingbet.bet.br",
    "superbet.com", "superbet.bet.br",
    "estrelabet.com", "estrelabet.bet.br",
    "kto.com", "kto.bet.br",
    "betnacional.com", "betnacional.bet.br",
    "esportesdasorte.com", "esportesdasorte.bet.br",
    "vaidebet.com", "novibet.bet.br", "novibet.com",
    "parimatch.com", "1xbet.com", "stake.com", "bodog.com",
    "bwin.com", "betfair.com", "betway.com", "f12.bet", "br4bet.com",
]

CURATED_ADULT_DOMAINS = [
    "xvideos.com", "www.xvideos.com", "xvideos.es", "xv-videos1.com", "xvideos-cdn.com",
    "pornhub.com", "www.pornhub.com", "pt.pornhub.com", "pornhubpremium.com", "phncdn.com",
    "xnxx.com", "www.xnxx.com", "xnxx.es",
    "xhamster.com", "www.xhamster.com", "xhamsterlive.com", "xhcdn.com",
    "redtube.com", "www.redtube.com",
    "youporn.com", "www.youporn.com",
    "tube8.com", "www.tube8.com",
    "spankbang.com", "www.spankbang.com",
    "eporner.com", "www.eporner.com",
    "onlyfans.com", "www.onlyfans.com",
    "privacy.com.br", "www.privacy.com.br",
    "cameraprive.com", "www.cameraprive.com",
    "chaturbate.com", "www.chaturbate.com",
    "stripchat.com", "www.stripchat.com",
    "bongacams.com", "livejasmin.com", "cam4.com", "myfreecams.com",
    "camsoda.com", "flirt4free.com", "jerkmate.com",
    "brazzers.com", "bangbros.com", "naughtyamerica.com", "realitykings.com",
    "beeg.com", "youjizz.com", "hqporner.com", "txxx.com", "motherless.com",
    "porntrex.com", "tnaflix.com", "drtuber.com", "sunporno.com",
    "pornone.com", "anyporn.com", "pornhat.com", "thumbzilla.com",
    "sex.com", "playboy.com", "theporndude.com", "porndude.com",
    "erome.com", "redgifs.com",
    "rule34.xxx", "nhentai.net", "hanime.tv", "hentaihaven.xxx",
    "fatalmodel.com", "www.fatalmodel.com",
    "skokka.com", "br.skokka.com",
    "photoacompanhantes.com", "www.photoacompanhantes.com",
]

FEED_SPECS = {
    "malware": {
        "label": "Malware & Phishing",
        "kind": "domains",
        "max_items": 60000,
        "seed": [],
        "urls": [
            "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/tif.mini-onlydomains.txt",
            "https://phishing.army/download/phishing_army_blocklist.txt",
        ],
    },
    "adult": {
        "label": "Conteúdo Adulto / Pornografia",
        "kind": "domains",
        "max_items": 60000,
        "seed": CURATED_ADULT_DOMAINS,
        "urls": [
            "https://raw.githubusercontent.com/StevenBlack/hosts/master/alternates/porn-only/hosts",
        ],
    },
    "gambling": {
        "label": "Apostas / Jogos de Azar",
        "kind": "domains",
        "max_items": 20000,
        "seed": CURATED_GAMBLING_DOMAINS,
        "urls": [
            "https://raw.githubusercontent.com/StevenBlack/hosts/master/alternates/gambling-only/hosts",
        ],
    },
    "social": {
        "label": "Redes Sociais",
        "kind": "domains",
        "max_items": 20000,
        "seed": CURATED_SOCIAL_DOMAINS,
        "urls": [
            "https://raw.githubusercontent.com/StevenBlack/hosts/master/alternates/social-only/hosts",
        ],
    },
    "malicious_ips": {
        "label": "IPs Maliciosos (Firewall nftables)",
        "kind": "ips",
        "max_items": 25000,
        "seed": [],
        "urls": [
            "https://www.spamhaus.org/drop/drop.txt",
            "https://feodotracker.abuse.ch/downloads/ipblocklist.txt",
        ],
    },
}

CATEGORY_TO_FEED = {
    "block_malware": "malware",
    "block_adult": "adult",
    "block_gambling": "gambling",
    "block_social": "social",
}


def resolve_feeds_dir(configured_dir: str = "") -> str:
    candidates = [configured_dir, "/var/lib/viaunix-manager/feeds", "/tmp/viaunix-manager-feeds"]
    for d in candidates:
        if not d:
            continue
        try:
            os.makedirs(d, mode=0o755, exist_ok=True)
            test_f = os.path.join(d, ".write_test")
            with open(test_f, "w", encoding="utf-8") as f:
                f.write("ok")
            os.unlink(test_f)
            return d
        except OSError:
            continue
    return "/tmp/viaunix-manager-feeds"


def normalize_domain(raw: str) -> str:
    s = (raw or "").strip().lower()
    if not s or s.startswith("#"):
        return ""
    # Remove esquema URL, porta e path se o admin colar uma URL inteira
    s = re.sub(r"^https?://", "", s)
    s = s.split("/", 1)[0].split("?", 1)[0].split(":", 1)[0]
    s = s.lstrip("*.")
    s = s.strip(".")
    if not s or len(s) > 253 or s in PROTECTED_DOMAINS:
        return ""
    if not DOMAIN_RE.fullmatch(s):
        return ""
    return s


def normalize_domain_list(items) -> list[str]:
    if isinstance(items, str):
        raw_items = re.split(r"[\s,;]+", items)
    elif isinstance(items, list):
        raw_items = [str(x) for x in items]
    else:
        return []
    seen = set()
    out = []
    for item in raw_items:
        d = normalize_domain(item)
        if d and d not in seen:
            seen.add(d)
            out.append(d)
    return out[:1000]


def normalize_extension_list(items) -> list[str]:
    if isinstance(items, str):
        raw_items = re.split(r"[\s,;]+", items)
    elif isinstance(items, list):
        raw_items = [str(x) for x in items]
    else:
        return []
    seen = set()
    out = []
    for item in raw_items:
        e = item.strip().lower()
        if EXT_ID_RE.fullmatch(e) and e not in seen:
            seen.add(e)
            out.append(e)
    return out[:200]


def normalize_ipv4_entry(raw: str) -> str:
    s = (raw or "").strip()
    if not s or s.startswith(("#", ";")):
        return ""
    # Formato Spamhaus DROP: "1.10.16.0/20 ; SBL256894"
    s = s.split(";", 1)[0].split("#", 1)[0].strip()
    if not s:
        return ""
    tok = s.split()[0]
    try:
        net = ipaddress.ip_network(tok, strict=False)
    except ValueError:
        return ""
    if net.version != 4:
        return ""
    # Nunca bloqueia faixas privadas/corporativas, loopback, multicast ou link-local
    if (
        not net.is_global
        or net.is_private
        or net.is_loopback
        or net.is_link_local
        or net.is_multicast
        or net.is_reserved
        or net.prefixlen < 8
    ):
        return ""
    return str(net.network_address) if net.prefixlen == 32 else str(net)


def parse_domains_text(text: str, max_items: int) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        # Formato hosts ("0.0.0.0 domain.com" / "127.0.0.1 domain.com") ou lista pura ("domain.com")
        if len(parts) >= 2 and parts[0] in ("0.0.0.0", "127.0.0.1", "::", "::1"):
            candidates = parts[1:]
        elif len(parts) == 1:
            candidates = parts
        else:
            continue
        for cand in candidates:
            d = normalize_domain(cand)
            if d and d not in seen:
                seen.add(d)
                out.append(d)
                if len(out) >= max_items:
                    return out
    return out


def parse_ips_text(text: str, max_items: int) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in text.splitlines():
        entry = normalize_ipv4_entry(raw)
        if entry and entry not in seen:
            seen.add(entry)
            out.append(entry)
            if len(out) >= max_items:
                return out
    return out


def _meta_path(feeds_dir: str) -> str:
    return os.path.join(feeds_dir, "meta.json")


def _feed_file_path(feeds_dir: str, key: str) -> str:
    return os.path.join(feeds_dir, f"{key}.txt.gz")


def load_feeds_meta(feeds_dir: str) -> dict:
    path = _meta_path(feeds_dir)
    meta = {}
    if os.path.isfile(path):
        try:
            meta = json.loads(open(path, "r", encoding="utf-8").read())
            if not isinstance(meta, dict):
                meta = {}
        except (OSError, ValueError):
            meta = {}
    out = {}
    for key, spec in FEED_SPECS.items():
        cur = meta.get(key) if isinstance(meta.get(key), dict) else {}
        seed_count = len(spec["seed"])
        out[key] = {
            "key": key,
            "label": spec["label"],
            "kind": spec["kind"],
            "count": int(cur.get("count", seed_count) or seed_count),
            "sha256": str(cur.get("sha256", "")),
            "updated_at": cur.get("updated_at"),
            "status": cur.get("status", "seed" if seed_count else "pending"),
            "error": cur.get("error", ""),
        }
    return out


def save_feeds_meta(feeds_dir: str, meta: dict) -> None:
    os.makedirs(feeds_dir, mode=0o755, exist_ok=True)
    tmp = _meta_path(feeds_dir) + f".tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, sort_keys=True)
    os.replace(tmp, _meta_path(feeds_dir))


def read_feed_items(feeds_dir: str, key: str) -> list[str]:
    path = _feed_file_path(feeds_dir, key)
    if os.path.isfile(path):
        try:
            with gzip.open(path, "rt", encoding="utf-8", errors="ignore") as f:
                return [line.strip() for line in f if line.strip()]
        except OSError:
            pass
    spec = FEED_SPECS.get(key)
    return list(spec["seed"]) if spec else []


def _download_url(url: str, timeout: float = 20.0) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "ViaUnix-Manager/1.2 (ThreatFeed)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(25 * 1024 * 1024)  # limite 25 MB por feed
        return raw.decode("utf-8", errors="ignore")


def update_all_feeds(feeds_dir: str, only_keys: Optional[list[str]] = None) -> dict:
    """Baixa e grava em disco todas as bases mundiais de Threat Intelligence."""
    os.makedirs(feeds_dir, mode=0o755, exist_ok=True)
    meta = load_feeds_meta(feeds_dir)
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    keys = [k for k in (only_keys or list(FEED_SPECS.keys())) if k in FEED_SPECS]

    for key in keys:
        spec = FEED_SPECS[key]
        kind = spec["kind"]
        max_items = spec["max_items"]
        combined_items: list[str] = []
        seen: set[str] = set()

        for seed_item in spec["seed"]:
            norm = normalize_domain(seed_item) if kind == "domains" else normalize_ipv4_entry(seed_item)
            if norm and norm not in seen:
                seen.add(norm)
                combined_items.append(norm)

        errors: list[str] = []
        downloaded_any = False
        for url in spec["urls"]:
            try:
                body = _download_url(url)
                downloaded_any = True
                parsed = parse_domains_text(body, max_items) if kind == "domains" else parse_ips_text(body, max_items)
                for item in parsed:
                    if key == "social" and _is_domain_allowed(item, SOCIAL_EXEMPT_DOMAINS):
                        continue
                    if item not in seen:
                        seen.add(item)
                        combined_items.append(item)
                        if len(combined_items) >= max_items:
                            break
            except Exception as exc:
                errors.append(f"{url.split('/')[2]}: {exc}")

        if downloaded_any or combined_items:
            payload_text = "\n".join(combined_items) + ("\n" if combined_items else "")
            digest = hashlib.sha256(payload_text.encode("utf-8")).hexdigest()[:16]
            fpath = _feed_file_path(feeds_dir, key)
            tmp = f"{fpath}.tmp.{os.getpid()}"
            with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=5) as gz:
                gz.write(payload_text)
            os.replace(tmp, fpath)
            meta[key] = {
                "key": key,
                "label": spec["label"],
                "kind": kind,
                "count": len(combined_items),
                "sha256": digest,
                "updated_at": now_iso,
                "status": "ok" if not errors else "partial",
                "error": "; ".join(errors)[:240],
            }
        else:
            meta[key]["status"] = "error"
            meta[key]["error"] = "; ".join(errors)[:240]

    save_feeds_meta(feeds_dir, meta)
    return meta


def sanitize_policy_config(raw: dict, is_global: bool = False) -> dict:
    """Valida e limpa um dicionario de politica (Global: bool; Grupo/Estacao: bool ou None=herdar)."""
    out: dict = {}
    for k in POLICY_BOOL_KEYS:
        val = raw.get(k)
        if val is None:
            if is_global:
                out[k] = bool(GLOBAL_POLICY_DEFAULTS[k])
            else:
                out[k] = None
        else:
            out[k] = bool(val)
    out["custom_block_domains"] = normalize_domain_list(raw.get("custom_block_domains", []))
    out["custom_allow_domains"] = normalize_domain_list(raw.get("custom_allow_domains", []))
    out["chrome_allowed_extensions"] = normalize_extension_list(raw.get("chrome_allowed_extensions", []))
    return out


def resolve_effective_policy(global_cfg: Optional[dict], group_cfg: Optional[dict], machine_cfg: Optional[dict]) -> tuple[dict, dict]:
    """Resolve heranca Global -> Grupo -> Estacao. Retorna (effective, source_map)."""
    eff = dict(GLOBAL_POLICY_DEFAULTS)
    eff["custom_block_domains"] = []
    eff["custom_allow_domains"] = []
    eff["chrome_allowed_extensions"] = []
    sources = {k: "default" for k in POLICY_BOOL_KEYS}

    layers = [("global", global_cfg or {}), ("group", group_cfg or {}), ("machine", machine_cfg or {})]
    block_seen: set[str] = set()
    allow_seen: set[str] = set()
    ext_seen: set[str] = set()

    for layer_name, cfg in layers:
        if not isinstance(cfg, dict):
            continue
        for k in POLICY_BOOL_KEYS:
            if k in cfg and cfg[k] is not None:
                eff[k] = bool(cfg[k])
                sources[k] = layer_name
        for d in normalize_domain_list(cfg.get("custom_block_domains", [])):
            if d not in block_seen:
                block_seen.add(d)
                eff["custom_block_domains"].append(d)
        for d in normalize_domain_list(cfg.get("custom_allow_domains", [])):
            if d not in allow_seen:
                allow_seen.add(d)
                eff["custom_allow_domains"].append(d)
        for e in normalize_extension_list(cfg.get("chrome_allowed_extensions", [])):
            if e not in ext_seen:
                ext_seen.add(e)
                eff["chrome_allowed_extensions"].append(e)

    # Excecoes (allowlist) sempre vencem custom_block_domains
    allow_set = set(eff["custom_allow_domains"])
    eff["custom_block_domains"] = [d for d in eff["custom_block_domains"] if d not in allow_set]
    return eff, sources


def compute_policy_hash(effective: dict, feeds_meta: dict) -> str:
    """Hash deterministico da politica efetiva + versao das bases ativas (usado no heartbeat)."""
    active_feeds = {}
    for bool_key, feed_key in CATEGORY_TO_FEED.items():
        if effective.get(bool_key):
            fm = feeds_meta.get(feed_key, {})
            active_feeds[feed_key] = f"{fm.get('sha256', '')}:{fm.get('count', 0)}"
    if effective.get("block_malicious_ips"):
        fm = feeds_meta.get("malicious_ips", {})
        active_feeds["malicious_ips"] = f"{fm.get('sha256', '')}:{fm.get('count', 0)}"
    payload = json.dumps({"v": 3, "eff": effective, "feeds": active_feeds}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _is_domain_allowed(domain: str, allow_set: set[str]) -> bool:
    if not allow_set:
        return False
    if domain in allow_set:
        return True
    parts = domain.split(".")
    for i in range(1, len(parts) - 1):
        parent = ".".join(parts[i:])
        if parent in allow_set:
            return True
    return False


def build_agent_policy_bundle(feeds_dir: str, effective: dict) -> dict:
    """Monta o pacote completo que o viaunix-agent aplica na estacao (hosts + Chrome/Firefox + nftables)."""
    feeds_meta = load_feeds_meta(feeds_dir)
    policy_hash = compute_policy_hash(effective, feeds_meta)
    allow_domains = list(effective.get("custom_allow_domains", []))
    allow_set = set(allow_domains)

    # 1. Dominios bloqueados em /etc/hosts (todas as categorias ativas + custom_block_domains)
    hosts_domains: list[str] = []
    hosts_seen: set[str] = set()
    max_total_hosts = 100000

    # Prioridade 1: dominios personalizados do admin (+ www.)
    for d in effective.get("custom_block_domains", []):
        for variant in (d, f"www.{d}") if not d.startswith("www.") else (d,):
            if variant not in hosts_seen and not _is_domain_allowed(variant, allow_set):
                hosts_seen.add(variant)
                hosts_domains.append(variant)

    # Prioridade 2: listas curadas das categorias ativas (garante os principais dominios mesmo antes de rebaixar feeds)
    active_feeds = [feed_key for bool_key, feed_key in CATEGORY_TO_FEED.items() if effective.get(bool_key)]
    for feed_key in active_feeds:
        for seed_item in FEED_SPECS[feed_key]["seed"]:
            d = normalize_domain(seed_item)
            if not d:
                continue
            if feed_key == "social" and _is_domain_allowed(d, SOCIAL_EXEMPT_DOMAINS):
                continue
            if d not in hosts_seen and not _is_domain_allowed(d, allow_set):
                hosts_seen.add(d)
                hosts_domains.append(d)

    # Prioridade 3: feeds mundiais com cota justa por categoria ativa (evita 1 categoria esgotar o limite das demais)
    if active_feeds and len(hosts_domains) < max_total_hosts:
        feed_lists: list[tuple[str, list[str]]] = [(fk, read_feed_items(feeds_dir, fk)) for fk in active_feeds]
        remaining = max_total_hosts - len(hosts_domains)
        fair_quota = max(5000, remaining // len(feed_lists))
        leftovers: list[tuple[str, list[str]]] = []

        for feed_key, items in feed_lists:
            added = 0
            idx = 0
            for idx, d in enumerate(items):
                if added >= fair_quota or len(hosts_domains) >= max_total_hosts:
                    leftovers.append((feed_key, items[idx:]))
                    break
                if feed_key == "social" and _is_domain_allowed(d, SOCIAL_EXEMPT_DOMAINS):
                    continue
                if d not in hosts_seen and not _is_domain_allowed(d, allow_set):
                    hosts_seen.add(d)
                    hosts_domains.append(d)
                    added += 1

        # Preenche eventual folga restante com dominios excedentes das listas maiores
        for feed_key, items in leftovers:
            if len(hosts_domains) >= max_total_hosts:
                break
            for d in items:
                if len(hosts_domains) >= max_total_hosts:
                    break
                if feed_key == "social" and _is_domain_allowed(d, SOCIAL_EXEMPT_DOMAINS):
                    continue
                if d not in hosts_seen and not _is_domain_allowed(d, allow_set):
                    hosts_seen.add(d)
                    hosts_domains.append(d)

    # 2. Lista enxuta para Chrome URLBlocklist / Firefox WebsiteFilter (bloqueia *.dominio instantaneamente)
    chrome_block_urls: list[str] = list(effective.get("custom_block_domains", []))
    curated_chrome_groups = (
        ("block_adult", CURATED_ADULT_DOMAINS),
        ("block_social", CURATED_SOCIAL_DOMAINS),
        ("block_gambling", CURATED_GAMBLING_DOMAINS),
    )
    for bool_key, curated_list in curated_chrome_groups:
        if not effective.get(bool_key):
            continue
        for d in curated_list:
            root = d[4:] if d.startswith("www.") else d
            if root not in chrome_block_urls and not _is_domain_allowed(root, allow_set):
                chrome_block_urls.append(root)

    # 3. IPs maliciosos para nftables (Spamhaus DROP + Abuse.ch Feodo)
    malicious_ips: list[str] = []
    if effective.get("block_malicious_ips"):
        malicious_ips = read_feed_items(feeds_dir, "malicious_ips")

    return {
        "policy_hash": policy_hash,
        "effective": effective,
        "hosts_domains": hosts_domains,
        "chrome_block_urls": chrome_block_urls[:1000],
        "allow_domains": allow_domains,
        "malicious_ips": malicious_ips,
    }
