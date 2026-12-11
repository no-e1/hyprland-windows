#!/usr/bin/env bash
# The system's default web browser (xdg-settings / Settings → Default apps),
# not a fixed one:
#   browser.sh          start it (Win + B)
#   browser.sh pinned   bring its window up / minimize it, or start it (Win + 2)
# Falls back to xdg-open when no default browser is set.
id=$(xdg-settings get default-web-browser 2>/dev/null)
file=""
if [ -n "$id" ]; then
    IFS=: read -ra dirs <<<"${XDG_DATA_HOME:-$HOME/.local/share}:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
    for d in "${dirs[@]}"; do
        [ -f "$d/applications/$id" ] && { file="$d/applications/$id"; break; }
    done
fi

launch() {
    if [ -n "$file" ]; then
        exec gio launch "$file"
    fi
    exec xdg-open "https://"
}

if [ "${1:-}" = "pinned" ] && [ -n "$file" ]; then
    # its window class: StartupWMClass, else the desktop id without .desktop
    cls=$(sed -n 's/^StartupWMClass=//p' "$file" | head -n1)
    [ -n "$cls" ] || cls="${id%.desktop}"
    short="${cls##*.}"                      # org.mozilla.firefox → also "firefox"
    esc() { printf '%s' "$1" | sed 's/[.[\*^$()+?{|]/\\&/g'; }
    exec "$(dirname "$0")/pinned.sh" open "^($(esc "$cls")|$(esc "$short"))$" "$0"
fi
launch
