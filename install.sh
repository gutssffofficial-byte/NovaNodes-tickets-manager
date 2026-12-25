#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
[ "$(id -u)" -eq 0 ] || { echo "Run: sudo ./install.sh"; exit 1; }
RUN_USER="${SUDO_USER:-root}"

(umask 077; touch .env)

ask() {  # $1 = key, $2 = "-s" for hidden input; already saved keys are skipped
  grep -q "^$1=." .env && return 0
  local v=""
  while :; do
    read -r ${2:-} -p "$1: " v
    [ -z "${2:-}" ] || echo
    if [[ $1 == *_ID && ! $v =~ ^[0-9]{17,20}$ ]]; then
      echo "Discord ID 17-20 digit ka number hota hai"
      continue
    fi
    [ -n "$v" ] && break
  done
  echo "$1=$v" >> .env
}

ask MAIN_ADMIN_ID
ask DISCORD_TOKEN -s
ask GUILD_ID
ask STAFF_ROLE_ID
ask TICKET_CATEGORY_ID
if ! grep -q "^AI_API_KEY=." .env; then
  read -rsp "AI_API_KEY (nahi hai to Enter dabao): " key; echo
  sed -i '/^AI_API_KEY=/d' .env
  echo "AI_API_KEY=$key" >> .env
fi
opt() {  # optional value, Enter to skip
  grep -q "^$1=." .env && return 0
  local v
  read -r ${2:-} -p "$1 (Enter = skip): " v
  [ -z "${2:-}" ] || echo
  sed -i "/^$1=/d" .env
  echo "$1=$v" >> .env
}
opt LOG_CHANNEL_ID
opt PANEL_URL
opt PANEL_API_KEY -s
grep -q "^AI_BASE_URL=" .env || echo "AI_BASE_URL=https://api.groq.com/openai/v1" >> .env
grep -q "^AI_MODEL=" .env || echo "AI_MODEL=openai/gpt-oss-120b" >> .env

apt-get update -y
apt-get install -y python3 python3-venv python3-pip
python3 -m venv venv
./venv/bin/pip install -r requirements.txt

chown -R "$RUN_USER" .

if [ ! -d /run/systemd/system ]; then
  echo "systemd nahi mila. Bot aise chalao: ./venv/bin/python bot.py"
  exit 0
fi

cat > /etc/systemd/system/novanodes-bot.service <<UNIT
[Unit]
Description=NovaNodes Ticket Bot
After=network-online.target
Wants=network-online.target

[Service]
User=$RUN_USER
WorkingDirectory=$PWD
ExecStart=$PWD/venv/bin/python bot.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable novanodes-bot
systemctl restart novanodes-bot
echo "Done. Logs: sudo journalctl -u novanodes-bot -f"
