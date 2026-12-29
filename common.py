"""Small helpers shared by features.py, rewards.py and ptero.py."""
import os
import shlex

import discord

BRAND = os.getenv("BOT_NAME", "VPS Hosting")
COLOR = {"info": 0x5865F2, "ok": 0x57F287, "warn": 0xFEE75C, "error": 0xED4245}


class Fail(Exception):
    """An error whose message is safe to show in Discord."""


def card(title, text="", color="info"):
    embed = discord.Embed(title=title[:256], description=text[:4000] or None,
                          color=COLOR[color], timestamp=discord.utils.utcnow())
    embed.set_footer(text=BRAND)
    return embed


def in_vps(container, script):
    """lxc arguments that run a bash script inside a container."""
    return f"exec {container} -- bash -c {shlex.quote(script)}"


async def ac_vps(interaction, current: str):
    """Dropdown of the VPS this person may access."""
    features = interaction.client.get_cog("Features")
    uid = str(interaction.user.id)
    out = []
    for owner, vps in features.all_vps():
        if not (features.is_master(uid) or owner == uid or uid in vps.get("shared_with", [])):
            continue
        label = f"#{vps.get('id')} | {vps['container_name']} | {features.owner_name(owner)} | {features.node_name(vps)}"
        if current.lower() in label.lower():
            out.append(discord.app_commands.Choice(name=label[:100], value=vps["container_name"]))
    return out[:25]
