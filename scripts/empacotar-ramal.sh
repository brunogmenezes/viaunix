#!/bin/sh
# Empacota o aplicativo oficial nativo Linux ViaRadio Ramal (ramal-linux.zip ou
# ramal-electron-<ver>.tar.gz) em um pacote Debian .deb pronto para o repositorio
# APT do ViaUnix e para a ISO.
#
# Uso:
#   sh scripts/empacotar-ramal.sh [ramal-linux.zip | ramal-electron-1.5.3.tar.gz]
set -e
umask 022
cd "$(dirname "$0")/.."

INPUT="${1:-ramal-linux.zip}"
DEB_REV="${DEB_REV:-2}"

if [ ! -f "$INPUT" ]; then
    echo "ERRO: arquivo de entrada nao encontrado: $INPUT" >&2
    exit 1
fi

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

case "$INPUT" in
    *.zip)
        TAR_ENTRY=$(unzip -Z1 "$INPUT" | grep -E 'ramal-electron-.*\.tar\.gz$' | head -n 1 || true)
        if [ -z "$TAR_ENTRY" ]; then
            echo "ERRO: nenhum ramal-electron-*.tar.gz encontrado dentro de $INPUT" >&2
            exit 1
        fi
        echo "Extraindo $TAR_ENTRY de $INPUT ..."
        unzip -q -o "$INPUT" "$TAR_ENTRY" -d "$WORK"
        TARBALL="$WORK/$TAR_ENTRY"
        ;;
    *.tar.gz|*.tgz)
        TARBALL="$INPUT"
        ;;
    *)
        echo "ERRO: formato nao suportado ($INPUT). Use .zip ou .tar.gz." >&2
        exit 1
        ;;
esac

BASE=$(basename "$TARBALL")
UPSTREAM_VER=$(printf '%s' "$BASE" | sed -E 's/^ramal-electron-([0-9][0-9A-Za-z.+~-]*)\.tar\.gz$/\1/')
if [ -z "$UPSTREAM_VER" ] || [ "$UPSTREAM_VER" = "$BASE" ]; then
    UPSTREAM_VER="1.5.3"
fi
PKG_VER="${UPSTREAM_VER}-${DEB_REV}"

echo "Preparando pacote viaradio-ramal ${PKG_VER} (amd64)..."
EXTRACT="$WORK/src"
PKG="$WORK/pkg"
mkdir -p "$EXTRACT" "$PKG/DEBIAN" "$PKG/opt/viaradio-ramal" \
    "$PKG/usr/bin" \
    "$PKG/usr/share/applications" \
    "$PKG/usr/share/icons/hicolor/256x256/apps"
chmod 755 "$PKG" "$PKG/DEBIAN"

tar -xzf "$TARBALL" -C "$EXTRACT"
SRC_DIR=$(find "$EXTRACT" -mindepth 1 -maxdepth 1 -type d | head -n 1)
if [ -z "$SRC_DIR" ] || [ ! -f "$SRC_DIR/ramal-electron" ]; then
    echo "ERRO: binario ramal-electron nao encontrado apos extrair $TARBALL" >&2
    exit 1
fi

cp -a "$SRC_DIR/." "$PKG/opt/viaradio-ramal/"
chmod 755 "$PKG/opt/viaradio-ramal/ramal-electron"
[ -f "$PKG/opt/viaradio-ramal/chrome_crashpad_handler" ] && chmod 755 "$PKG/opt/viaradio-ramal/chrome_crashpad_handler"
[ -f "$PKG/opt/viaradio-ramal/chrome-sandbox" ] && chmod 4755 "$PKG/opt/viaradio-ramal/chrome-sandbox"

cat > "$PKG/usr/bin/viaradio-ramal" <<'EOF'
#!/bin/sh
exec /opt/viaradio-ramal/ramal-electron "$@"
EOF
chmod 755 "$PKG/usr/bin/viaradio-ramal"

cat > "$PKG/usr/share/applications/viaradio-ramal.desktop" <<'EOF'
[Desktop Entry]
Name=ViaRádio Ramal
Comment=Telefone VoIP Desktop ViaRádio
Exec=/usr/bin/viaradio-ramal %U
Icon=viaradio-ramal
Terminal=false
Type=Application
Categories=Network;Telephony;AudioVideo;
StartupWMClass=ramal-electron
EOF
chmod 644 "$PKG/usr/share/applications/viaradio-ramal.desktop"

ICON_SRC="assets/viaradio-ramal.png"
if [ -f "$ICON_SRC" ]; then
    cp "$ICON_SRC" "$PKG/usr/share/icons/hicolor/256x256/apps/viaradio-ramal.png"
    chmod 644 "$PKG/usr/share/icons/hicolor/256x256/apps/viaradio-ramal.png"
fi

INSTALLED_KB=$(du -sk "$PKG/opt" "$PKG/usr" | awk '{s+=$1} END {print s}')

cat > "$PKG/DEBIAN/control" <<EOF
Package: viaradio-ramal
Version: ${PKG_VER}
Architecture: amd64
Maintainer: brunogmenezes <brunogmenezes@hotmail.com>
Installed-Size: ${INSTALLED_KB}
Section: net
Priority: optional
Depends: libgtk-3-0t64 | libgtk-3-0, libnotify4, libnss3, libxss1, libxtst6, xdg-utils, libatspi2.0-0t64 | libatspi2.0-0, libdrm2, libgbm1, libasound2t64 | libasound2
Description: ViaRadio Ramal - Telefone VoIP Desktop (nativo Linux)
 Aplicativo oficial ViaRadio Ramal ${UPSTREAM_VER} (build nativo Linux Electron)
 empacotado para Debian 13 / ViaUnix, com suporte nativo a audio WebRTC/SIP.
EOF

cat > "$PKG/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = configure ]; then
    if [ -f /opt/viaradio-ramal/chrome-sandbox ]; then
        chown root:root /opt/viaradio-ramal/chrome-sandbox 2>/dev/null || true
        chmod 4755 /opt/viaradio-ramal/chrome-sandbox 2>/dev/null || true
    fi
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q /usr/share/applications || true
    command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0
EOF
chmod 755 "$PKG/DEBIAN/postinst"

CACHE=build/cache
OUT=out/debs
mkdir -p "$CACHE" "$OUT" config/packages.chroot
DEB_NAME="viaradio-ramal_${PKG_VER}_amd64.deb"

rm -f "$CACHE"/viaradio-ramal_*.deb "$OUT"/viaradio-ramal_*.deb config/packages.chroot/viaradio-ramal_*.deb
dpkg-deb --root-owner-group -Zxz --build "$PKG" "$CACHE/$DEB_NAME"
cp "$CACHE/$DEB_NAME" "$OUT/$DEB_NAME"
cp "$CACHE/$DEB_NAME" "config/packages.chroot/$DEB_NAME"
ls -lh "$OUT/$DEB_NAME"
