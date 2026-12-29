#!/bin/bash
# ============================================================
#  Svm Vps V9 — Installer
#  Sets up LXD/LXC, Python deps, systemd service for bot.py
# ============================================================

set -e

# ---------- Colors ----------
RED='\033[0;31m'; GRN='\033[0;32m'; YEL='\033[1;33m'; BLU='\033[0;34m'
MAG='\033[0;35m'; CYN='\033[0;36m'; WHT='\033[1;37m'; NC='\033[0m'

rainbow_line() {
    local text="$1"
    local colors=("$RED" "$YEL" "$GRN" "$CYN" "$BLU" "$MAG")
    local i=0
    for (( j=0; j<${#text}; j++ )); do
        c=${colors[$((i % 6))]}
        printf '%b%s%b' "$c" "${text:$j:1}" "$NC"
        i=$((i+1))
    done
    echo ""
}

ascii_banner() {
    rainbow_line ' ######  ##     ## ##     ##    ##     ## ########   ######     ##     ##  #######  '
    rainbow_line '##    ## ##     ## ###   ###    ##     ## ##     ## ##    ##    ##     ## ##     ## '
    rainbow_line '##       ##     ## #### ####    ##     ## ##     ## ##          ##     ## ##     ## '
    rainbow_line ' ######  ##     ## ## ### ##    ##     ## ########   ######     ##     ##  ######## '
    rainbow_line '      ##  ##   ##  ##     ##     ##   ##  ##              ##     ##   ##         ## '
    rainbow_line '##    ##   ## ##   ##     ##      ## ##   ##        ##    ##      ## ##   ##     ## '
    rainbow_line ' ######     ###    ##     ##       ###    ##         ######        ###     #######  '
    echo ""
    rainbow_line ' ___  ___ _____   _   __  _____   ___ ___ ___ _____ ___ ___  _  _ '
    rainbow_line '| _ )/ _ \_   _| | |  \ \/ / __| | __|   \_ _|_   _|_ _/ _ \| \| |'
    rainbow_line '| _ \ (_) || |   | |__ >  < (__  | _|| |) | |  | |  | | (_) | .` |'
    rainbow_line '|___/\___/ |_|   |____/_/\_\___| |___|___/___| |_| |___\___/|_|\_|'
    echo ""
    rainbow_line '                    ~ Made by AnkitCoder ~'
    echo ""
}

banner() {
    clear
    ascii_banner
    echo -e "${WHT}  ─────────────────────────────────────────────────────────────${NC}"
    echo -e "  ${CYN}Fully Automated LXC/LXD VPS Discord Bot Installer${NC}"
    echo -e "  ${CYN}Ubuntu & Debian supported | Fast setup${NC}"
    echo -e "  ${MAG}Made by AnkitCoder${NC}  |  ${BLU}github.com/AnkitKing7/Svm-v9bot${NC}"
    echo -e "${WHT}  ─────────────────────────────────────────────────────────────${NC}\n"
}

step()  { echo -e "${GRN}[+]${NC} $1"; }
warn()  { echo -e "${YEL}[!]${NC} $1"; }
err()   { echo -e "${RED}[x]${NC} $1"; }

need_root() {
    if [ "$EUID" -ne 0 ]; then
        err "Please run this script as root (sudo ./install.sh)"
        exit 1
    fi
}

# ---------- OS selection ----------
choose_os() {
    echo -e "${WHT}Select your OS:${NC}"
    echo -e "  ${YEL}1)${NC} Ubuntu"
    echo -e "  ${YEL}2)${NC} Debian"
    read -rp "$(echo -e "${CYN}Enter choice [1-2]: ${NC}")" OS_CHOICE
}

install_lxd_ubuntu() {
    step "Updating system (Ubuntu)..."
    apt update && apt upgrade -y

    step "Installing LXC utilities..."
    apt install lxc lxc-utils -y

    step "Installing snapd..."
    apt install snapd -y
    systemctl enable --now snapd.socket

    step "Installing LXD via snap..."
    snap install lxd

    step "Adding $SUDO_USER to lxd group..."
    usermod -aG lxd "${SUDO_USER:-$USER}" || true

    step "Initializing LXD (auto/minimal config)..."
    lxd init --auto

    step "Installing bridge/uidmap utilities..."
    apt update
    apt install lxc lxc-utils bridge-utils uidmap -y
}

install_lxd_debian() {
    step "Updating system (Debian)..."
    apt update && apt upgrade -y

    step "Installing snapd..."
    apt install snapd -y
    systemctl enable --now snapd.socket

    step "Linking snap directory..."
    ln -sf /var/lib/snapd/snap /snap

    step "Installing LXD via snap..."
    snap install lxd

    step "Adding $SUDO_USER to lxd group..."
    usermod -aG lxd "${SUDO_USER:-$USER}" || true

    step "Initializing LXD (auto/minimal config)..."
    lxd init --auto
}

install_python_stack() {
    step "Installing Python 3 / pip..."
    apt install python3-pip -y

    step "Allowing pip to break system packages (PEP 668 override)..."
    mkdir -p ~/.config/pip
    echo -e "[global]\nbreak-system-packages = true" > ~/.config/pip/pip.conf

    step "Installing Python dependencies (discord.py, requests)..."
    pip3 install -U discord.py requests
}

deploy_bot() {
    step "Deploying bot files to /root ..."
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    for file in bot.py common.py features.py rewards.py ptero.py ptero.sh; do
        if [ ! -f "$SCRIPT_DIR/$file" ]; then
            err "$file not found next to install.sh. Place all files in the same folder and re-run."
            exit 1
        fi
        [ "$SCRIPT_DIR" = "/root" ] || cp "$SCRIPT_DIR/$file" "/root/$file"
    done
}

ENV_FILE=/root/vpsbot.env

# current value from the env file, or from an older bot.service
old_value() {
    local v=""
    [ -f "$ENV_FILE" ] && v=$(sed -n "s/^$1=//p" "$ENV_FILE" | tail -n1 | tr -d '"')
    if [ -z "$v" ] && [ -f /etc/systemd/system/bot.service ]; then
        v=$(sed -n "s/^Environment=$1=//p" /etc/systemd/system/bot.service | tail -n1)
    fi
    echo "$v"
}

# ask VAR "Question" regex [default]
ask() {
    local cur val hint
    cur=$(old_value "$1"); cur=${cur:-${4:-}}
    while true; do
        hint=""
        if [ -n "$cur" ]; then
            if [ "$1" = DISCORD_TOKEN ]; then hint=" [Enter = keep current]"; else hint=" [$cur]"; fi
        fi
        read -rp "$(echo -e "${CYN}$2${hint}: ${NC}")" val
        val=${val:-$cur}
        [[ $val =~ $3 ]] && break
        warn "Invalid value, please try again."
    done
    printf -v "$1" '%s' "$val"
}

configure_env() {
    echo -e "\n${WHT}────────── Bot Configuration ──────────${NC}"
    ask DISCORD_TOKEN "Discord Bot Token" '^[^ "]+$'
    ask MAIN_ADMIN_ID "Main Admin Discord ID(s), comma separated" '^[0-9]+(,[0-9]+)*$'
    ask GUILD_ID "Discord Server ID" '^[0-9]+$'
    ask BOT_NAME "Your hosting brand name" '^[^"\\]+$' "Svm-v9"

    # keep any other settings the user added by hand
    local extra=""
    [ -f "$ENV_FILE" ] && extra=$(grep -vE '^(DISCORD_TOKEN|MAIN_ADMIN_ID|GUILD_ID|BOT_NAME)=' "$ENV_FILE" || true)
    ( umask 077
      printf 'DISCORD_TOKEN=%s\nMAIN_ADMIN_ID=%s\nGUILD_ID=%s\nBOT_NAME="%s"\n' \
          "$DISCORD_TOKEN" "$MAIN_ADMIN_ID" "$GUILD_ID" "$BOT_NAME" > "$ENV_FILE"
      [ -z "$extra" ] || printf '%s\n' "$extra" >> "$ENV_FILE" )
    chmod 600 "$ENV_FILE"
}

create_service() {
    step "Creating systemd service..."
    cat > /etc/systemd/system/bot.service <<EOF
[Unit]
Description=VPS Manager Discord Bot
After=network-online.target
Wants=network-online.target

[Service]
User=root
WorkingDirectory=/root
ExecStart=/usr/bin/python3 /root/bot.py
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1
Environment=PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin
EnvironmentFile=${ENV_FILE}

[Install]
WantedBy=multi-user.target
EOF

    step "Reloading systemd daemon..."
    systemctl daemon-reload

    step "Starting bot service..."
    systemctl restart bot

    step "Enabling bot service on boot..."
    systemctl enable bot
}

final_message() {
    echo -e "\n${WHT}────────────────────────────────────────${NC}"
    echo -e "${GRN}  Installation complete!${NC}"
    echo -e "${WHT}────────────────────────────────────────${NC}"
    echo -e "  ${CYN}Service name:${NC} bot.service"
    echo -e "  ${CYN}Status:${NC}       systemctl status bot"
    echo -e "  ${CYN}Logs:${NC}         journalctl -u bot -f"
    echo -e "  ${CYN}Restart:${NC}      systemctl restart bot"
    echo -e "${WHT}────────────────────────────────────────${NC}\n"
}

main() {
    banner
    need_root
    choose_os

    case "$OS_CHOICE" in
        1) install_lxd_ubuntu ;;
        2) install_lxd_debian ;;
        *) err "Invalid choice. Exiting."; exit 1 ;;
    esac

    install_python_stack
    deploy_bot
    configure_env
    create_service
    final_message
}

main "$@"
