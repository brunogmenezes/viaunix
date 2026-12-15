#!/bin/sh
# Gera os .deb de packages/* em out/debs/ e copia para config/packages.chroot/
# (para a ISO). Rodar em Linux. Requer: dpkg-dev.
set -e
cd "$(dirname "$0")/.."
. ./repo.conf

KEY=packages/viaunix-archive-keyring/usr/share/keyrings/viaunix-archive-keyring.gpg
if [ ! -s "$KEY" ]; then
    echo "ERRO: falta a chave publica do repositorio: $KEY" >&2
    echo "Rode scripts/repo-server-setup.sh no servidor e copie a chave (veja docs/atualizacoes.md)." >&2
    exit 1
fi

if [ ! -s packages/viaunix-vpn/etc/openvpn/client/viaunix.conf ]; then
    echo "AVISO: perfil OpenVPN ausente em packages/viaunix-vpn/etc/openvpn/client/viaunix.conf" >&2
    echo "Para incluir a VPN no pacote/ISO, rode antes: sh scripts/vpn-configurar.sh <arquivo.ovpn> '<senha_chave>'" >&2
fi

STAGE=build/stage
OUT=out/debs
rm -rf "$STAGE" "$OUT"
mkdir -p "$STAGE" "$OUT" config/packages.chroot
cp -a packages/. "$STAGE/"

# Substitui placeholders do repositório
sed -i "s|@REPO_URL@|$REPO_URL|g; s|@CODENAME@|$CODENAME|g" \
    "$STAGE/viaunix-archive-keyring/etc/apt/sources.list.d/viaunix.sources"

for d in "$STAGE"/*/; do
    # Remove eventuais CRLF em scripts/configs de texto (evita erro em nftables e maintainer scripts)
    find "$d" -type f ! -name '*.png' ! -name '*.jpg' ! -name '*.gpg' -exec sed -i 's/\r$//' {} +
    find "$d" -type d -exec chmod 755 {} +
    find "$d" -type f ! -path '*/DEBIAN/*' -exec chmod 644 {} +
    find "$d" -type f \( -path '*/usr/bin/*' -o -path '*/usr/sbin/*' -o -path '*/usr/libexec/*' -o -path '*/usr/local/bin/*' -o -path '*/usr/local/sbin/*' \) -exec chmod 755 {} +
    find "$d" -type f -path '*/etc/sudoers.d/*' -exec chmod 440 {} +
    for s in preinst postinst prerm postrm; do
        [ -f "$d/DEBIAN/$s" ] && chmod 755 "$d/DEBIAN/$s"
    done
    dpkg-deb --root-owner-group -Zxz --build "$d" "$OUT"
done

rm -f config/packages.chroot/viaunix-*.deb
cp "$OUT"/*.deb config/packages.chroot/

# Pacotes .deb de terceiros versionados no projeto (ex: navdesk)
if [ -d vendor/debs ]; then
    for vdeb in vendor/debs/*.deb; do
        [ -f "$vdeb" ] || continue
        vname=$(dpkg-deb -f "$vdeb" Package)
        cp "$vdeb" "$OUT/"
        rm -f "config/packages.chroot/${vname}"_*.deb
        cp "$vdeb" config/packages.chroot/
    done
fi

# ViaRadio Ramal nativo Linux (empacota automaticamente se ramal-linux.zip estiver presente, ou reutiliza cache)
if [ -f ramal-linux.zip ]; then
    CACHED_RAMAL=$(ls -t build/cache/viaradio-ramal_*.deb 2>/dev/null | head -n 1 || true)
    if [ -z "$CACHED_RAMAL" ] || [ ramal-linux.zip -nt "$CACHED_RAMAL" ]; then
        sh scripts/empacotar-ramal.sh ramal-linux.zip
    else
        cp "$CACHED_RAMAL" "$OUT/"
        rm -f config/packages.chroot/viaradio-ramal_*.deb
        cp "$CACHED_RAMAL" config/packages.chroot/
    fi
else
    CACHED_RAMAL=$(ls -t build/cache/viaradio-ramal_*.deb 2>/dev/null | head -n 1 || true)
    if [ -n "$CACHED_RAMAL" ]; then
        cp "$CACHED_RAMAL" "$OUT/"
        rm -f config/packages.chroot/viaradio-ramal_*.deb
        cp "$CACHED_RAMAL" config/packages.chroot/
    fi
fi

# Jupiter Biometria (publicado no APT para instalacao sob demanda apenas em Estacoes de Ponto)
CACHED_BIO=$(ls -t build/cache/jupiter-biometria_*.deb ./jupiter-biometria_*.deb 2>/dev/null | head -n 1 || true)
if [ -n "$CACHED_BIO" ]; then
    cp "$CACHED_BIO" "$OUT/"
fi

sh scripts/baixar-chrome.sh
ls -lh "$OUT"
