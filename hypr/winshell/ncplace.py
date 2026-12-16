#!/usr/bin/env python3
"""Where the notification center (swaync) sits: right above the calendar,
like Windows 11, and from there up to the top of the screen. The calendar
can be folded up (its arrow), then the notification center gets its room.

swaync is started with a copy of swaync/config.json (scripts/swaync.sh)
that has the right height and margin; winshell writes a new copy whenever the
calendar folds and tells swaync to reload it.
"""
import json
import os
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import displays  # noqa: E402

SRC = os.path.expanduser("~/.config/swaync/config.json")
DST = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "winshell-swaync.json")
STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")),
                     "winshell", "calendar.json")
GAP = 12                    # between the panels and to the taskbar
TASKBAR = 48                # px, winshell's taskbar at the bottom
_SYNC = threading.Lock()
MIN_HEIGHT = 200            # of the notification center, on a very low screen


def load():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


_SAVE = threading.Lock()


def save(**kw):
    """Update the state file – atomically, so a reader never sees half of it
    (that read as "no state" and placed the panel for a default height)."""
    with _SAVE:
        st = load()
        st.update(kw)
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        tmp = STATE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f)
        os.replace(tmp, STATE)
        return st


def output_name(mons=None):
    """The screen the notifications show on: where the calendar was opened
    last (state "output"), else the main display."""
    mons = displays.monitors() if mons is None else mons
    want = load().get("output")
    if want in [m["name"] for m in mons]:
        return want
    return displays.primary_name(mons)


def screen_height():
    """Usable height of that screen (without the taskbar), logical px."""
    try:
        mons = displays.monitors()
        name = output_name(mons)
        m = next((m for m in mons if m["name"] == name), mons[0])
        # the taskbar may not be up yet (winshell starting, login): then
        # Hyprland reserves nothing and the panel landed 48 px too low – in
        # the calendar. Always count the taskbar's height.
        top, bottom = m["reserved"][1], max(m["reserved"][3], TASKBAR)
        return int(m["height"] / m["scale"]) - top - bottom
    except (OSError, ValueError, LookupError, subprocess.SubprocessError):
        return 0


def write(calendar_height=None):
    """Write swaync's config for a calendar that is `calendar_height` px tall:
    the notification center fills the rest of the screen's height."""
    st = load()
    if calendar_height is None:
        calendar_height = st.get("height", 399)
    if not isinstance(calendar_height, (int, float)) or calendar_height < 40:
        calendar_height = 399               # bogus value: assume the unfolded calendar
    with open(SRC) as f:
        cfg = json.load(f)
    out = output_name()
    if out:                                 # several screens: the main one / the calendar's
        cfg["control-center-preferred-output"] = out
        cfg["notification-window-preferred-output"] = out
    # Anchored at the top (then new notifications are listed at the top,
    # like Windows), as tall as there is room above the calendar.
    free = screen_height()
    if free:
        cfg["control-center-positionY"] = "top"
        cfg["control-center-margin-top"] = GAP
        cfg["control-center-height"] = max(MIN_HEIGHT, free - int(calendar_height) - 3 * GAP)
        cfg["control-center-margin-bottom"] = 0
    else:
        cfg["control-center-positionY"] = "bottom"
        cfg["control-center-margin-bottom"] = GAP + int(calendar_height) + GAP
    tmp = DST + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=4)
    os.replace(tmp, DST)
    return DST


def read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def sync(only_changed=False):
    """Write the config for the *current* state and make swaync reload it.
    One at a time, each reading the newest state: when the calendar is
    folded and unfolded quickly (or a notification arrives meanwhile), the
    last state always wins – the panels can never end up overlapping.
    only_changed: no reload if the config stays the same."""
    with _SYNC:
        old = read(DST)
        write()
        if only_changed and read(DST) == old:
            return
        try:
            subprocess.run(["swaync-client", "-R"], capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass


if __name__ == "__main__":
    print(write())
