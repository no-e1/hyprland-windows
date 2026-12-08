#!/usr/bin/env bash
# Builds the "hyprbars" title bar plugin for the installed Hyprland version
# inside a Podman container (no sudo needed), with the Windows-like
# drag-to-edge snapping patch applied.  Output, one file per Hyprland build:
#   ~/.local/share/hypr-plugins/hyprbars-<hyprland commit>.so
# hyprland.lua loads the one matching the running Hyprland, so an update
# never loads a plugin that doesn't fit (it would refuse with "Version
# mismatch") and the old one stays usable until the next login.
#
# Runs by itself after every Hyprland update (systemd/hyprbars-rebuild.path
# watches /usr/bin/Hyprland) and at login when the plugin for the running
# Hyprland is missing (hyprland.lua starts hyprbars-rebuild.service).
#   build-hyprbars.sh            build if missing
#   build-hyprbars.sh --force    build again
#   build-hyprbars.sh --notify   tell the user (notifications) – used by the service
#   build-hyprbars.sh --wait     first wait for dnf to finish and for the network
#
# Versions = the libraries bundled in the ashbuk/Hyprland-Fedora COPR package:
# read from its vendor folder, so the plugin always matches the installed
# Hyprland (a plugin built against other library versions doesn't load).
# The container is the same Fedora release as this system.
set -euo pipefail
# read the whole script before running it: an update of the repo while a
# build runs (it takes minutes) must not change it half way
{

FORCE=0 NOTIFY=0 WAIT=0
for a in "$@"; do
    case "$a" in
        --force) FORCE=1 ;;
        --notify) NOTIFY=1 ;;
        --wait) WAIT=1 ;;
    esac
done
note() {   # note <urgency> <text>
    echo "$2"
    [ "$NOTIFY" = 1 ] && command -v notify-send >/dev/null &&
        notify-send -a "Titelleisten" -u "$1" -i preferences-desktop-theme "Titelleisten" "$2" || true
}

OUT="$HOME/.local/share/hypr-plugins"
mkdir -p "$OUT"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/hyprbars-build"; mkdir -p "$CACHE"

# one build at a time (the path unit and a login may both start one)
exec 9>"$CACHE/lock"
flock 9

if [ "$WAIT" = 1 ]; then
    # /usr/bin/Hyprland changes in the middle of a dnf transaction: wait
    # until it is done, so the bundled libraries read below are the new ones
    sleep 5
    while pgrep -x dnf5 >/dev/null || pgrep -x dnf >/dev/null || pgrep -x rpm >/dev/null; do sleep 5; done
    # right after login the network may not be up yet (up to 5 minutes)
    for _ in $(seq 60); do
        git ls-remote --exit-code https://github.com/hyprwm/Hyprland HEAD >/dev/null 2>&1 && break
        sleep 5
    done
fi

# The installed Hyprland (not the running one: after an update the plugin
# is built for the version that starts at the next login).
INFO="$(/usr/bin/Hyprland --version 2>/dev/null || true)"
HL_COMMIT="$(grep -o -m1 -E 'commit [0-9a-f]{40}' <<<"$INFO" | cut -d' ' -f2 || true)"
HL_VER="$(grep -o -m1 -E '^Tag: v?[0-9][0-9.]*' <<<"$INFO" | sed -E 's/^Tag: v?/v/' || true)"
[ -n "$HL_VER" ] || HL_VER="v$(grep -o -m1 -E '^Hyprland [0-9][0-9.]*' <<<"$INFO" | cut -d' ' -f2)"
if [ -z "$HL_COMMIT" ] || [ "$HL_VER" = v ]; then
    note critical "Hyprland-Version nicht erkannt – Titelleisten nicht gebaut"
    exit 1
fi
TARGET="$OUT/hyprbars-$HL_COMMIT.so"
if [ "$FORCE" = 0 ] && [ -s "$TARGET" ]; then
    echo "Already built: $TARGET"
    exit 0
fi

FEDORA="$(rpm -E %fedora)"
VENDOR=/usr/libexec/hyprland/vendor/lib64
ver() {   # ver <lib> <fallback>: the version of a vendored library (libfoo.so.X.Y.Z)
    local f; f=$(ls "$VENDOR/lib$1.so."*.*.* 2>/dev/null | head -n1)
    [ -n "$f" ] && echo "v${f##*.so.}" || echo "$2"
}
V_UTILS=$(ver hyprutils v0.14.3); V_LANG=$(ver hyprlang v0.6.8); V_WIRE=$(ver hyprwire v0.3.1)
V_AQ=$(ver aquamarine v0.15.1); V_GFX=$(ver hyprgraphics v0.5.1); V_CURSOR=$(ver hyprcursor v0.1.13)
note normal "Die Titelleisten werden für Hyprland $HL_VER gebaut (dauert ein paar Minuten)"
LOG="$CACHE/build.log"
trap 'note critical "Titelleisten für Hyprland $HL_VER konnten nicht gebaut werden – Log: $LOG"' ERR
exec > >(tee "$LOG") 2>&1
# hyprland-plugins has a tag per minor release only (v0.57.0 for 0.57.1 too)
PL_VER="$HL_VER"
git ls-remote --exit-code --tags https://github.com/hyprwm/hyprland-plugins "$PL_VER" >/dev/null 2>&1 \
    || PL_VER="$(echo "$HL_VER" | sed -E 's/^(v[0-9]+\.[0-9]+)\..*/\1.0/')"
# a brand new Hyprland release may not have its plugins tag yet
git ls-remote --exit-code --tags https://github.com/hyprwm/hyprland-plugins "$PL_VER" >/dev/null 2>&1 || PL_VER=main
echo "Hyprland $HL_VER (plugins $PL_VER) on Fedora $FEDORA: hyprutils $V_UTILS, hyprlang $V_LANG," \
     "hyprwire $V_WIRE, aquamarine $V_AQ, hyprgraphics $V_GFX, hyprcursor $V_CURSOR"
[ -s "$CACHE/lua-5.5.1.tar.gz" ] || curl -fsSL --retry 3 -o "$CACHE/lua-5.5.1.tar.gz" https://www.lua.org/ftp/lua-5.5.1.tar.gz

TOOLS="$(cd "$(dirname "$0")" && pwd)"

podman run --rm -v "$OUT:/out:Z" -v "$CACHE:/cache:Z" -v "$TOOLS:/tools:ro,Z" -e HL_VER="$HL_VER" -e HL_COMMIT="$HL_COMMIT" -e PL_VER="$PL_VER" \
    -e V_UTILS="$V_UTILS" -e V_LANG="$V_LANG" -e V_WIRE="$V_WIRE" -e V_AQ="$V_AQ" -e V_GFX="$V_GFX" -e V_CURSOR="$V_CURSOR" \
    "registry.fedoraproject.org/fedora:$FEDORA" bash -euxc '
dnf -y -q install gcc-c++ cmake ninja-build meson git pkgconf-pkg-config \
    wayland-devel wayland-protocols-devel pixman-devel libdrm-devel libinput-devel \
    systemd-devel libxkbcommon-devel mesa-libEGL-devel mesa-libgbm-devel libglvnd-devel \
    cairo-devel pango-devel libzip-devel librsvg2-devel tomlplusplus-devel \
    libseat-devel libdisplay-info-devel hwdata-devel pugixml-devel libffi-devel \
    libjpeg-turbo-devel libwebp-devel libpng-devel libjxl-devel file-devel \
    re2-devel lua-devel libuuid-devel muParser-devel xcb-util-wm-devel \
    xcb-util-errors-devel libXcursor-devel libxcb-devel glslang-devel libeis-devel \
    lcms2-devel libcanberra-devel glib2-devel sdbus-cpp-devel mesa-libGLES-devel \
    readline-devel cpio make curl python3 >/dev/null

# Lua 5.5 (Fedora ships 5.4)
tar xzf /cache/lua-5.5.1.tar.gz -C /tmp
make -s -C /tmp/lua-5.5.1 linux MYCFLAGS=-fPIC >/dev/null
make -s -C /tmp/lua-5.5.1 install INSTALL_TOP=/usr/local >/dev/null
mkdir -p /usr/local/lib/pkgconfig
printf "prefix=/usr/local\nName: lua55\nDescription: Lua\nVersion: 5.5.1\nCflags: -I/usr/local/include\nLibs: -L/usr/local/lib -llua -lm\n" > /usr/local/lib/pkgconfig/lua55.pc
export PKG_CONFIG_PATH=/usr/local/lib/pkgconfig:/usr/lib64/pkgconfig:/usr/share/pkgconfig

b() { # repo tag [cmake-args]
    git clone -q --depth 1 -b "$2" "https://github.com/hyprwm/$1" "/src/$1"
    cmake -S "/src/$1" -B "/src/$1/build" -G Ninja -DCMAKE_BUILD_TYPE=Release \
          -DCMAKE_INSTALL_PREFIX=/usr -DBUILD_TESTING=OFF "${@:3}" >/dev/null
    cmake --build "/src/$1/build" >/dev/null
    cmake --install "/src/$1/build" >/dev/null
}
b hyprwayland-scanner v0.4.5
b hyprutils          "$V_UTILS"
b hyprlang           "$V_LANG"
b hyprwire           "$V_WIRE"
b hyprland-protocols v0.8.0
b aquamarine         "$V_AQ"
b hyprgraphics       "$V_GFX"
b hyprcursor         "$V_CURSOR"

# glaze (header-only)
git clone -q --depth 1 -b v7.2.0 https://github.com/stephenberry/glaze /src/glaze
cmake -S /src/glaze -B /src/glaze/build -DCMAKE_INSTALL_PREFIX=/usr -Dglaze_DEVELOPER_MODE=OFF -Dglaze_BUILD_EXAMPLES=OFF >/dev/null
cmake --install /src/glaze/build >/dev/null

# Hyprland: configure only, then generate protocol headers and install the headers
# exactly the installed commit: Hyprland refuses a plugin built for another
# one ("Version mismatch"), even with the same version number
git clone -q --depth 1 --recursive -b "$HL_VER" https://github.com/hyprwm/Hyprland /src/Hyprland
cd /src/Hyprland
if [ "$(git rev-parse HEAD)" != "$HL_COMMIT" ]; then
    git fetch -q --depth 1 origin "$HL_COMMIT"
    git checkout -q "$HL_COMMIT"
    git submodule -q update --init --recursive --depth 1
fi
cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr -DNO_HYPRPM=ON -DBUILD_TESTING=OFF
make installheaders PREFIX=/usr
pkg-config --modversion hyprland

git clone -q --depth 1 -b "$PL_VER" https://github.com/hyprwm/hyprland-plugins /src/hp
cd /src/hp && git apply /tools/hyprbars-snap.patch
cd /src/hp/hyprbars && make CXX=g++ && cp hyprbars.so /out/hyprbars.so.new
'
# Swap in atomically: never write into a file a running Hyprland has loaded.
mv -f "$OUT/hyprbars.so.new" "$TARGET"
ln -sfn "$(basename "$TARGET")" "$OUT/hyprbars.so"         # the newest, for humans
# keep the builds for the last 3 Hyprland versions
ls -t "$OUT"/hyprbars-*.so 2>/dev/null | tail -n +4 | xargs -r rm -f
echo "Done: $TARGET"

# Is this the Hyprland that is running right now? Then load it at once
# (hyprland.lua loads it on a config reload), otherwise at the next login.
pid="$(pgrep -x Hyprland | head -n1 || true)"
if [ -n "$pid" ] && grep -q -a -m1 "$HL_COMMIT" "/proc/$pid/exe" 2>/dev/null; then
    hyprctl --instance 0 reload >/dev/null 2>&1 || hyprctl reload >/dev/null 2>&1 || true
    note normal "Titelleisten für Hyprland $HL_VER sind wieder da"
else
    note normal "Titelleisten für Hyprland $HL_VER sind bereit – sie erscheinen nach dem nächsten Neustart"
fi
exit
}
