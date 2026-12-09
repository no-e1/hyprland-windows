#!/usr/bin/env bash
# GParted (partitions) like any other window: Fedora's /usr/bin/gparted runs
# it as root through X11 (XWayland), where it comes out tiny at 200 % (X11
# apps aren't stretched, xwayland.force_zero_scaling) and without your look –
# the root session gets none of your settings. Here it runs as root directly
# on Wayland: sharp, scaled by Hyprland, with a title bar and the dark theme.
# Asks for the password like Windows' UAC (polkit, like the original).
# Linked as ~/.local/bin/gparted (install.sh), so the menu entry
# applications/gparted.desktop and "gparted" in a terminal both start this.
if pidof gpartedbin >/dev/null; then                 # already open: bring it up
    hyprctl dispatch 'hl.dsp.focus({ window = "class:^(gparted|Gparted|gpartedbin)$" })' >/dev/null 2>&1
    exit 0
fi
. "$HOME/.config/hypr/theme.env" 2>/dev/null
# root finds your theme, icons and cursor in these folders (read only)
mkdir -p "$HOME/.local/share/themes"
for t in "$HOME"/.themes/*; do
    [ -e "$t" ] && [ ! -e "$HOME/.local/share/themes/${t##*/}" ] && ln -s "$t" "$HOME/.local/share/themes/"
done
sock="${WAYLAND_DISPLAY:-wayland-0}"
[ "${sock#/}" = "$sock" ] && sock="$XDG_RUNTIME_DIR/$sock"
# not "exec": pkexec refuses to run when the process that started it is gone
# ("dead parents") – apps started from the start menu are detached, so this
# script stays as its parent until GParted is closed
pkexec env \
    GDK_BACKEND=wayland WAYLAND_DISPLAY="$sock" \
    XDG_DATA_DIRS="$HOME/.local/share:/usr/local/share:/usr/share" \
    GTK_THEME="${GTK_THEME_NAME:-Adwaita:dark}" \
    XCURSOR_THEME="${CURSOR_THEME:-Adwaita}" XCURSOR_SIZE=24 \
    XCURSOR_PATH="$HOME/.local/share/icons:/usr/share/icons" \
    NO_AT_BRIDGE=1 LANG="${LANG:-C.UTF-8}" \
    /usr/bin/gparted "$@"
