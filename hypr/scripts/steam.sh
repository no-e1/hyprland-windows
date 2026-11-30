#!/usr/bin/env bash
# Steam, sharp at 200 %: Steam only runs through XWayland. Hyprland no
# longer stretches XWayland windows (xwayland.force_zero_scaling in
# hyprland.lua), so Steam scales its UI itself – by the scale of the screen
# it starts on. Linked as ~/.local/bin/steam (install.sh), the menu entry
# applications/steam.desktop starts it.
scale=$(hyprctl monitors -j 2>/dev/null | jq -r '[.[] | select(.focused)][0].scale // 1')
scale=${scale:-1}
# the newer Steam client only listens to -forcedesktopscaling, older ones to
# the variable; GDK_SCALE for its few GTK dialogs (whole numbers only)
export STEAM_FORCE_DESKTOPUI_SCALING="$scale"
export GDK_SCALE="${scale%.*}"
exec /usr/bin/steam -forcedesktopscaling "$scale" "$@"
