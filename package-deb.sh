#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-only
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
cd "$root"

target=${1:-}
# shellcheck source=/dev/null
. /etc/os-release
case "$target:$ID:${VERSION_ID:-}" in
    ubuntu24.04:ubuntu:24.04|debian13:debian:13) ;;
    ubuntu24.04:linuxmint:*)
        [[ ${UBUNTU_CODENAME:-} == noble ]] || { echo "Richiesta base Ubuntu 24.04." >&2; exit 2; } ;;
    *) echo "Uso: $0 ubuntu24.04|debian13 (compilare sulla distribuzione corrispondente)." >&2; exit 2 ;;
esac
arch=$(dpkg --print-architecture)
case "$arch" in amd64|arm64) ;; *) echo "Architettura non supportata: $arch" >&2; exit 2;; esac
version="0.2.0-1~$target"

./build.sh --portable
mkdir -p dist
exec 8>.build/package.lock
flock 8
stage=$(mktemp -d "$root/.build/deb.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
pkg="$stage/pkg"
app="$pkg/usr/lib/kitilix"
doc="$pkg/usr/share/doc/kitilix"
mkdir -p "$pkg/DEBIAN" "$app" "$doc" "$stage/debian"

python3 src/stage-elf.py "$(readlink -f .build/engine-portable)" "$app" --system-python
install -Dm755 /dev/stdin "$pkg/usr/bin/kitilix" <<'SH'
#!/bin/sh
export KITILIX_PROGRAM=kitilix
exec /usr/lib/kitilix/run.sh "$@"
SH
install -Dm644 packaging/kitilix.desktop "$pkg/usr/share/applications/kitilix.desktop"
install -Dm644 packaging/kitilix.png "$pkg/usr/share/icons/hicolor/128x128/apps/kitilix.png"
install -m644 LICENSE "$doc/copyright"
install -m644 packaging/LICENSE.symbols "$doc/LICENSE.symbols"
install -m644 README.md "$doc/README.md"
install -m644 ARCHITECTURE.md "$doc/ARCHITECTURE.md"

# Derive ABI-specific runtime dependencies from the actual compiled binaries,
# not a static list copied from another distribution. Also list libraries
# loaded dynamically and GTK/Python needed by the context menu.
cat > "$stage/debian/control" <<'CONTROL'
Source: kitilix
Section: x11
Priority: optional
Maintainer: vroby65 <6366632+vroby65@users.noreply.github.com>

Package: kitilix
Architecture: any
Description: Kitilix X11 terminal
CONTROL
elf_args=()
while IFS= read -r -d '' file; do
    if readelf -d "$file" 2>/dev/null | grep NEEDED >/dev/null; then
        elf_args+=("-e$file")
    fi
done < <(find "$app/engine" -type f \( -name '*.so*' -o -perm /111 \) -print0)
(( ${#elf_args[@]} > 0 ))
shlibs=$(cd "$stage"; dpkg-shlibdeps -O "${elf_args[@]}")
depends=$(printf '%s\n' "$shlibs" | sed -n 's/^shlibs:Depends=//p')
[[ -n $depends ]]
size=$(du -sk "$pkg/usr" | cut -f1)
cat > "$pkg/DEBIAN/control" <<CONTROL
Package: kitilix
Version: $version
Section: x11
Priority: optional
Architecture: $arch
Maintainer: vroby65 <6366632+vroby65@users.noreply.github.com>
Installed-Size: $size
Depends: $depends, bash, python3 (>= 3.12), python3-gi, gir1.2-gtk-3.0, libegl1, libgl1, libgl1-mesa-dri, fontconfig, fonts-dejavu-core
Homepage: https://github.com/vroby65/kitilix
Description: Terminale X11 con schede e pannelli
 Kitilix integra il motore grafico di Kitty con toolbar, schede,
 pannelli ridimensionabili, miniature e ripristino del layout.
CONTROL
output="$root/dist/kitilix_0.2.0-1.${target}_${arch}.deb"
dpkg-deb --root-owner-group -Zxz --build "$pkg" "$output"
dpkg-deb --info "$output"
printf '%s\n' "$output"
