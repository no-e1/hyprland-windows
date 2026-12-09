#!/usr/bin/env bash
# Applies the Windows 11 look to GTK apps on every Hyprland start
# (Plasma may overwrite these values on its own login).
conf="$HOME/.config/hypr/theme.env"
[ -f "$conf" ] && . "$conf"

g() { gsettings set org.gnome.desktop.interface "$1" "$2" 2>/dev/null; }

[ -n "${GTK_THEME_NAME:-}" ]  && g gtk-theme    "$GTK_THEME_NAME"
[ -n "${ICON_THEME_NAME:-}" ] && g icon-theme   "$ICON_THEME_NAME"
[ -n "${CURSOR_THEME:-}" ]    && g cursor-theme "$CURSOR_THEME"
[ -n "${UI_FONT:-}" ]         && g font-name    "$UI_FONT"
g color-scheme  "prefer-dark"
g cursor-size   24
gsettings set org.gnome.desktop.wm.preferences button-layout ':maximize,close' 2>/dev/null

if [ -n "${CURSOR_THEME:-}" ]; then
    hyprctl setcursor "$CURSOR_THEME" 24 >/dev/null 2>&1
fi

# Normal text size for every GTK app: the screen's scale (Hyprland) already
# makes text big enough, so the font DPI stays 96 and the text scale 1.
# Plasma writes its own scale into GTK's settings.ini as a DPI (192 at
# 200 %) – an app falling back to it (e.g. while the screens are set up
# again) showed every drop-down, entry and password field twice as big.
g text-scaling-factor 1.0
for f in "$HOME/.config/gtk-3.0/settings.ini" "$HOME/.config/gtk-4.0/settings.ini"; do
    [ -f "$f" ] && grep -q '^gtk-xft-dpi=' "$f" && sed -i 's/^gtk-xft-dpi=.*/gtk-xft-dpi=98304/' "$f"
done
# …and Plasma's source of that value, so it doesn't write it back
command -v kwriteconfig6 >/dev/null && kwriteconfig6 --file kwinrc --group Xwayland --key Scale 1
