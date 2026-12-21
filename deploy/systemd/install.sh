#!/bin/sh
# Victorious Framework: install the SportsOdds live-odds user timers (Linux, systemd).
# Run once from the SportsOdds checkout:  sh deploy/systemd/install.sh
# If no key is saved yet and this runs in a terminal, it asks for your free
# Odds API key without showing it, and saves it only to a mode-600 file.
# Press Enter to skip; the timers then call nothing until a key is added.
# Re-run any time to add or replace the key.
set -eu
repo=$(cd "$(dirname "$0")/../.." && pwd)
conf="$HOME/.config/sportsodds"
env="$conf/odds.env"
units="$HOME/.config/systemd/user"
mkdir -p "$conf" "$units"
umask 077
if [ ! -f "$env" ]; then
  cat > "$env" <<ENV
SPORTSODDS_REPO=$repo
SPORTSODDS_DB=$conf/research.sqlite
SPORTSODDS_PACING_DB=$conf/pacing.sqlite
SPORTSODDS_SECRET_ODDS_API_KEY=
ENV
fi
chmod 600 "$env"

if [ -t 0 ]; then
  printf 'Odds API key (hidden; press Enter to keep the current one): '
  stty -echo
  trap 'stty echo' EXIT INT TERM
  IFS= read -r key || key=""
  stty echo
  trap - EXIT INT TERM
  printf '\n'
  if [ -n "$key" ]; then
    case "$key" in
      *[!A-Za-z0-9_-]*) echo "That key has unexpected characters; nothing saved." >&2; exit 2 ;;
    esac
    tmp="$env.tmp"
    grep -v '^SPORTSODDS_SECRET_ODDS_API_KEY=' "$env" > "$tmp" || true
    printf 'SPORTSODDS_SECRET_ODDS_API_KEY=%s\n' "$key" >> "$tmp"
    chmod 600 "$tmp"
    mv "$tmp" "$env"
    echo "Key saved to $env (only you can read it)."
  fi
fi

cp "$repo"/deploy/systemd/sportsodds-*.service "$repo"/deploy/systemd/sportsodds-*.timer "$units/"
systemctl --user daemon-reload
systemctl --user enable --now sportsodds-nflverse-refresh.timer sportsodds-odds-window.timer
systemctl --user start sportsodds-nflverse-refresh.service || true
if grep -q '^SPORTSODDS_SECRET_ODDS_API_KEY=.' "$env"; then
  echo "Installed with a key. Lines are pulled for games starting within 30 minutes."
else
  echo "Installed without a key. Re-run this script to add it; until then nothing is called."
fi
