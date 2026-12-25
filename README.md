# NovaNodes Tickets Manager

Discord ticket bot for NovaNodes support, with staff handover, automatic inactivity handling and an optional AI assistant (Eon).

## Installation (Ubuntu / Debian)

```bash
git clone https://github.com/gutssffofficial-byte/NovaNodes-tickets-manager.git
cd NovaNodes-tickets-manager
chmod +x install.sh
sudo ./install.sh
```

The installer asks for the main admin ID, bot token, server ID, staff role ID, ticket category ID and an optional AI API key (press Enter to skip). To change a saved value, edit `.env` and restart the bot.

Invite the bot with the `bot` and `applications.commands` scopes and turn on **Message Content Intent**. Bot permissions: `Manage Channels`, `Manage Roles`, `View Channels`, `Send Messages`, `Embed Links`, `Attach Files`, `Read Message History`.

## Commands

| Command | Who | Description |
|---|---|---|
| `/panel` | Admins | Post the ticket panel |
| `/close` | Owner · Staff | Close and delete the ticket |
| `/no_auto_close` | Owner · Staff | Stop the inactivity timer |
| `/points` | Staff | Leaderboard with average rating |
| `/add` · `/remove` | Staff | Add or remove a user |
| `/vps` | Staff | VPS status, start, stop, suspend, unsuspend (Atyro panel) |

Closed tickets are saved as transcripts in the log channel (keep it staff-only), and the owner gets a 1–5 star rating by DM.

Optional values (press Enter to skip): `LOG_CHANNEL_ID`, `PANEL_URL`, `PANEL_API_KEY`.

## Ticket categories

Purchase VPS · Account Issue · Report Bug · Technical Questions · General Support · General Question · Claim Giveaway Reward

## Buttons

| Button | Who | Action |
|---|---|---|
| Take Over Ticket | Staff | Become the ticket handler |
| Transfer Ticket | Staff | Return the ticket to the staff queue |
| Continue with AI | Staff | Hand the ticket back to Eon |
| Resume with AI Assistant | Owner | Return to Eon when staff are quiet |
| Keep Waiting & Ping Team | Owner | Ping the staff role |
| Close Ticket | Owner · Staff | Close and delete the ticket |

## Automatic actions

| When | Time | What happens |
|---|---|---|
| Eon's ticket is idle | 13 min | Reminder is sent |
| Eon's ticket is idle | 15 min | Ticket is deleted |
| Staff handler is silent | 20 min | Other staff can take over |
| Staff handler is silent | 25 min | Owner can return to Eon or ping staff |

## Managing the bot

```bash
sudo systemctl status novanodes-bot
sudo systemctl restart novanodes-bot
sudo journalctl -u novanodes-bot -f
```

- **Teach Eon:** edit `knowledge.txt` (no restart needed).
- **Update:** `git checkout install.sh && git pull && chmod +x install.sh && sudo ./install.sh`

> Never upload `.env` to GitHub. It contains your bot token.
