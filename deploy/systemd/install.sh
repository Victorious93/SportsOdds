#!/bin/sh
# Victorious Framework: install the SportsOdds live-odds user timers (Linux, systemd).
# Run from the SportsOdds checkout: sh deploy/systemd/install.sh
# It never writes your Odds API key; you add that line to the env file yourself.
set -eu
repo=$(cd "$(dirname "$0")/../.." && pwd)
conf="$HOME/.config/sportsodds"
units="$HOME/.config/systemd/user"
mkdir -p "$conf" "$units"
if [ ! -f "$conf/odds.env" ]; then
  umask 077
  cat > "$conf/odds.env" <<ENV
SPORTSODDS_REPO=$repo
SPORTSODDS_DB=$conf/research.sqlite
SPORTSODDS_PACING_DB=$conf/pacing.sqlite
# Add your free Odds API key on the next line, then: systemctl --user start sportsodds-odds-window.service
SPORTSODDS_SECRET_ODDS_API_KEY=
ENV
fi
chmod 600 "$conf/odds.env"
cp "$repo"/deploy/systemd/sportsodds-*.service "$repo"/deploy/systemd/sportsodds-*.timer "$units/"
systemctl --user daemon-reload
systemctl --user enable --now sportsodds-nflverse-refresh.timer sportsodds-odds-window.timer
echo "Installed. Key file: $conf/odds.env (mode 600). Until the key is set, the window tick refuses and calls nothing."
