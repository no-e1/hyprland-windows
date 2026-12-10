#!/usr/bin/env bash
# Task Manager (Mission Center, Flathub) without the wait at its first start.
# It is the only app on the GNOME runtime: after booting none of that is in
# memory, and the first start read its libraries, the graphics driver (RADV
# with LLVM, ~100 MB) and its icon caches from disk – about 5 s of skeletons
# instead of ~1 s. Run once after login (hyprland.lua), at idle priority: it
# reads those files into the page cache, inside the app's sandbox (the paths
# are the runtime's), nothing else.
sleep "${1:-20}"
exec nice -n 19 ionice -c 3 flatpak run --command=sh io.missioncenter.MissionCenter -c '
    libs=$(for b in /app/bin/missioncenter /app/bin/missioncenter-magpie-glibc \
                    /usr/lib/x86_64-linux-gnu/GL/default/lib/libvulkan_radeon.so; do
               ldd "$b" 2>/dev/null
           done | awk "/=>/ { print \$3 }" | sort -u)
    cat /app/bin/* $libs \
        /usr/lib/x86_64-linux-gnu/GL/default/lib/libvulkan_radeon.so \
        /usr/lib/x86_64-linux-gnu/GL/default/lib/libVkLayer_MESA_device_select.so \
        /usr/share/icons/*/icon-theme.cache /usr/share/mime/mime.cache \
        /usr/share/glib-2.0/schemas/gschemas.compiled >/dev/null 2>&1
' >/dev/null 2>&1
