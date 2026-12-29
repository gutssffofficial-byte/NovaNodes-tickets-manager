#!/usr/bin/env bash
# Update an EXISTING install without touching LXD or the database: sudo bash update.sh
set -e
cd "$(dirname "$(readlink -f "$0")")"
[[ $EUID -eq 0 ]] || { echo "Please run: sudo bash update.sh"; exit 1; }
[[ -f /etc/systemd/system/bot.service ]] || { echo "No existing install found. Run install.sh first."; exit 1; }

[[ -f /root/bot.py ]] && cp /root/bot.py /root/bot.py.bak
[[ -f /root/vps.db ]] && python3 -c "import sqlite3; s=sqlite3.connect('/root/vps.db'); d=sqlite3.connect('/root/vps.db.before-update'); s.backup(d)"
cp bot.py common.py features.py rewards.py ptero.py ptero.sh /root/

if ! grep -rqs 'GUILD_ID=' /etc/systemd/system/bot.service /etc/systemd/system/bot.service.d /root/vpsbot.env; then
  read -rp "Discord server ID (for slash commands and invite tracking): " gid
  [[ $gid =~ ^[0-9]+$ ]] || { echo "Server ID must be a number"; exit 1; }
  mkdir -p /etc/systemd/system/bot.service.d
  printf '[Service]\nEnvironment=GUILD_ID=%s\n' "$gid" > /etc/systemd/system/bot.service.d/guild.conf
fi

systemctl daemon-reload
systemctl restart bot
sleep 5
systemctl is-active --quiet bot && echo "Update complete." || { journalctl -u bot -n 30 --no-pager; exit 1; }
