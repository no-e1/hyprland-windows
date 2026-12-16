#!/usr/bin/env bash
# The Settings app (Win + I, start menu): SettingsWindow in winshell.py
#   settings.sh [displays|sound|bluetooth|mouse|wifi|background|taskbar]
exec "$HOME/.config/hypr/winshell/winshell-ctl" settings "$@"
