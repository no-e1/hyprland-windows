#!/usr/bin/env bash
# Steam, sharp at 200 %: Steam only runs through XWayland. Hyprland no
# longer stretches XWayland windows (xwayland.force_zero_scaling in
# hyprland.lua), so Steam scales its UI itself – by the scale it gets at its
# start: the scale of the screen you are on. Linked as ~/.local/bin/steam
# (install.sh); the menu entry applications/steam.desktop and the games'
# menu entries (steam steam://rungameid/…) start it.
#
# Steam picks its scale only once. Started in the background by a game on
# one screen, its window later opened on another one (1.25 external screen
# vs. 2 on the laptop) and was far too small or too big. So the scale and
# screen it was started for go to $XDG_RUNTIME_DIR/steam-scale, and
# hyprland.lua (SteamFitScale) moves its main window to a screen with that
# scale.

# Steam already running: only hand over the args (its scale is fixed)
for p in $(pgrep -x steam); do
    if [[ $(tr '\0' ' ' <"/proc/$p/cmdline" 2>/dev/null) == */steamrt64/steam* ]]; then
        exec /usr/bin/steam "$@"
    fi
done

read -r scale screen < <(hyprctl monitors -j 2>/dev/null |
    jq -r '[.[] | select(.focused)][0] | "\(.scale // 1) \(.name // "")"')
scale=${scale:-1}
echo "$scale $screen" >"${XDG_RUNTIME_DIR:-/tmp}/steam-scale"
# the newer Steam client only listens to -forcedesktopscaling, older ones to
# the variable; GDK_SCALE for its few GTK dialogs (whole numbers only)
export STEAM_FORCE_DESKTOPUI_SCALING="$scale"
export GDK_SCALE="${scale%.*}"
exec /usr/bin/steam -forcedesktopscaling "$scale" "$@"
