#!/usr/bin/env bash
# Tells X11 apps (XWayland: Steam, games) the free part of the screen, the
# work area without the taskbar (_NET_WORKAREA on the X root window). Hyprland
# doesn't set it, so Steam put its notifications at the very bottom – under
# the taskbar – and they were pushed up afterwards (flicker). Called by
# hyprland.lua when a screen comes or goes and when an X11 window opens
# (XWayland only starts with the first one).
# X11 pixels per logical pixel: from the screen's height in both (1 when
# Hyprland scales X11 apps, the screen's scale with force_zero_scaling).
command -v xprop >/dev/null && command -v xrandr >/dev/null || exit 0
[ -n "${DISPLAY:-}" ] || export DISPLAY=:0
mons=$(hyprctl monitors -j 2>/dev/null) || exit 0
# per output: "name x y w h" in X11 pixels
xr=$(xrandr --listmonitors 2>/dev/null | awk 'NR>1 {split($3,g,/[x+\/]/); print $4, g[5], g[6], g[1], g[3]}')
[ -n "$xr" ] || exit 0
read -r X0 Y0 X1 Y1 < <(
    while read -r name x y w h; do
        r=$(jq -r --arg n "$name" '.[] | select(.name == $n) | "\(.reserved | join(" ")) \((if .transform % 2 == 1 then .width else .height end) / .scale)"' <<<"$mons")
        read -r rl rt rr rb lh <<<"${r:-0 0 0 0 $h}"
        awk -v x="$x" -v y="$y" -v w="$w" -v h="$h" -v l="$rl" -v t="$rt" -v r="$rr" -v b="$rb" -v lh="$lh" \
            'BEGIN { s = h / lh; printf "%d %d %d %d\n", x + l*s, y + t*s, x + w - r*s, y + h - b*s }'
    done <<<"$xr" | awk 'NR == 1 { a=$1; b=$2; c=$3; d=$4 }
        { if ($1<a) a=$1; if ($2<b) b=$2; if ($3>c) c=$3; if ($4>d) d=$4 }
        END { print a, b, c, d }')
[ -n "${X1:-}" ] || exit 0
n=$(xprop -root _NET_NUMBER_OF_DESKTOPS 2>/dev/null | grep -o '[0-9]*$'); n=${n:-1}
vals=""
for _ in $(seq "$n"); do vals+="${vals:+, }$X0, $Y0, $((X1 - X0)), $((Y1 - Y0))"; done
xprop -root -f _NET_WORKAREA 32c -set _NET_WORKAREA "$vals"
