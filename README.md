# NovaNodes-tickets-managerNovaNodes Ticket Bot

A Discord ticket bot with staff handover and an optional AI assistant, Eon.

Features

• Ticket panel with 7 categories and a private channel per ticket (one open ticket per user)
• Eon AI replies using the facts in knowledge.txt (works without AI too)
• A staff message takes over the ticket and pauses the AI
• After 20 minutes of staff silence, other staff can take over; at 25 minutes the user can return to the AI
• AI tickets warn after 13 minutes of inactivity and are deleted after 15

Discord setup

1. Create a bot in the Discord Developer Portal and copy its token.
2. Turn on Message Content Intent.
3. Invite it with the bot and applications.commands scopes and these permissions: Manage Channels, Manage Roles, View Channels, Send Messages, Embed Links, Attach Files, Read Message History.
4. Create a staff role and a ticket category.
5. In Discord, turn on Settings → Advanced → Developer Mode so you can copy IDs.

Install (Ubuntu / Debian)

sudo apt update && sudo apt install -y git
git clone https://github.com/gutssffofficial-byte/NovaNodes-tickets-manager.git
cd NovaNodes-tickets-manager
chmod +x install.sh
sudo ./install.sh

The installer asks for:

Value 	What it is
MAIN_ADMIN_ID 	Your Discord user ID
DISCORD_TOKEN 	Bot token (hidden while typing)
GUILD_ID 	Server ID
STAFF_ROLE_ID 	Staff role ID
TICKET_CATEGORY_ID 	Category where tickets are created
AI_API_KEY 	Optional. Press Enter to skip. A key can be made at console.groq.com

Then run /panel in the channel where users should open tickets.

Commands

Command 	Who 	Action
/panel 	Admins 	Posts the ticket panel
/close 	Ticket owner, staff 	Closes the ticket
/no_auto_close 	Ticket owner, staff 	Stops the inactivity timer

Managing the bot

sudo systemctl status novanodes-bot
sudo systemctl restart novanodes-bot
sudo journalctl -u novanodes-bot -f
• Change a setting: nano .env, then restart.
• Teach Eon: edit knowledge.txt. No restart needed.
• Update: git checkout install.sh && git pull && chmod +x install.sh && sudo ./install.sh

Troubleshooting

• Bot does not start: check the logs, the token and Message Content Intent.
• No slash commands: check GUILD_ID and the applications.commands scope.
• Ticket is not created: check the bot's permissions and TICKET_CATEGORY_ID.

Never upload .env to GitHub. It contains your bot token.
