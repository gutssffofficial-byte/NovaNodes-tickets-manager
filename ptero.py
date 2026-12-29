"""/pterodactyl: installs Panel + Wings inside the user's VPS through LXC.
No IP or root password is needed, only two domains and a Cloudflare Tunnel token."""
import asyncio
import base64
import logging
import os
import re
import secrets
import shlex
import time
from typing import Optional

import discord
import requests
from discord import app_commands
from discord.ext import commands

from common import BRAND, Fail, ac_vps, card, in_vps

log = logging.getLogger("vps_ptero")

TITLE = "🔷 Pterodactyl Installer"
STEPS = ["Checking your VPS", "Docker and Cloudflare Tunnel", "Web server and database",
         "Pterodactyl panel", "Wings daemon", "Node configuration"]
DOMAIN = re.compile(r"^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$")
TOKEN = re.compile(r"eyJ[A-Za-z0-9_=-]{20,}")
SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ptero.sh")


def progress(n):
    bar = "▰" * n + "▱" * (len(STEPS) - n)
    rows = [f"🟢 {s}" if k < n else f"🟡 **{s}**" if k == n else f"⚪ {s}" for k, s in enumerate(STEPS)]
    return f"{bar}  **{round(n / len(STEPS) * 100)}%**\n\n" + "\n".join(rows)


def clean_domain(value):
    return re.sub(r"/.*$", "", re.sub(r"^https?://", "", value.strip().lower()))


class InstallModal(discord.ui.Modal, title="Pterodactyl Setup"):
    panel = discord.ui.TextInput(label="Panel domain (route: localhost:80)", placeholder="panel.yourdomain.com")
    node = discord.ui.TextInput(label="Wings domain (route: localhost:8080)", placeholder="node.yourdomain.com")
    token = discord.ui.TextInput(label="Cloudflare Tunnel token", placeholder="eyJ...", max_length=1000)

    def __init__(self, cog, vps_name):
        super().__init__()
        self.cog, self.vps_name = cog, vps_name

    async def on_submit(self, i: discord.Interaction):
        await self.cog.install(i, self.vps_name, clean_domain(self.panel.value),
                               clean_domain(self.node.value), self.token.value)


class Ptero(commands.Cog):
    def __init__(self, bot, core):
        self.bot, self.core = bot, core

    @property
    def features(self):
        return self.bot.get_cog("Features")

    def check_access(self, user_id, name):
        uid, vps = self.features.find(name)
        if uid != str(user_id) and not self.features.is_master(user_id):
            raise Fail("Only the VPS owner or an admin can install Pterodactyl.")
        if vps.get("suspended"):
            raise Fail("This VPS is suspended.")
        return vps

    # ---------------- guide and VPS picker ----------------
    @app_commands.command(name="pterodactyl", description="Install Pterodactyl Panel + Wings on your VPS")
    @app_commands.describe(vps="Leave empty to choose after the guide")
    @app_commands.autocomplete(vps=ac_vps)
    async def pterodactyl(self, i: discord.Interaction, vps: Optional[str] = None):
        embed = card(TITLE, "Set up a Cloudflare Tunnel first (one time). Your domain must be on Cloudflare.")
        embed.add_field(name="🔹 Step 1: Create the tunnel", inline=False, value=(
            "Cloudflare dashboard → **Networking → Tunnels → Create Tunnel**.\nCopy the token from the "
            "`cloudflared service install` command (it starts with `eyJ`). Do not run that command yourself."))
        embed.add_field(name="🔹 Step 2: Add two routes", inline=False, value=(
            "**Panel domain** (e.g. `panel.yourdomain.com`) → `http://localhost:80`\n"
            "**Wings domain** (e.g. `node.yourdomain.com`) → `http://localhost:8080`\n"
            "Use **http**, not https. Use only one level before your domain."))
        embed.add_field(name="🔹 Step 3: Install", inline=False, value=(
            "Keep ready: panel domain, wings domain, tunnel token.\nThe VPS needs a fresh **Ubuntu 24.04** and must be running."))
        view = discord.ui.View(timeout=600)
        button = discord.ui.Button(label="Install Now", emoji="🔷", style=discord.ButtonStyle.success)

        async def clicked(inter):
            await self.choose(inter, vps)
        button.callback = clicked
        view.add_item(button)
        await i.response.send_message(embed=embed, view=view, ephemeral=True)

    async def choose(self, i, name=None):
        if name:
            return await self.ask(i, name)
        own = self.core.vps_data.get(str(i.user.id), [])
        if not own:
            return await i.response.send_message(embed=card(TITLE, "You don't have a VPS.", "error"), ephemeral=True)
        if len(own) == 1:
            return await self.ask(i, own[0]["container_name"])
        view = discord.ui.View(timeout=300)
        select = discord.ui.Select(placeholder="Choose your VPS", options=[
            discord.SelectOption(label=f"VPS {n + 1} ({v.get('os_version')})"[:100], value=v["container_name"],
                                 description=v.get("config", "")[:100]) for n, v in enumerate(own[:25])])

        async def picked(inter):
            await self.ask(inter, select.values[0])
        select.callback = picked
        view.add_item(select)
        await i.response.send_message(embed=card(TITLE, "Which VPS?"), view=view, ephemeral=True)

    async def ask(self, i, name):
        try:
            self.check_access(i.user.id, name)
        except Fail as e:
            return await i.response.send_message(embed=card(TITLE, str(e), "error"), ephemeral=True)
        await i.response.send_modal(InstallModal(self, name))

    # ---------------- running commands in the VPS ----------------
    async def sh(self, name, node_id, script):
        out = await self.core.execute_lxc(name, in_vps(name, script), node_id=node_id)
        return out if isinstance(out, str) else ""

    async def push(self, name, node_id, path, content):
        """Write a file in the VPS without putting secrets into logs or error messages."""
        node = self.core.get_node(node_id)
        if node["is_local"]:
            proc = await asyncio.create_subprocess_exec(
                "lxc", "exec", name, "--", "bash", "-c", f"umask 077; cat > {path}",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            await asyncio.wait_for(proc.communicate(content.encode()), 60)
            if proc.returncode:
                raise Fail("Could not copy the installer. Is the VPS running?")
            return
        b64 = base64.b64encode(content.encode()).decode()
        command = f"lxc exec {name} -- bash -c {shlex.quote(f'umask 077; echo {b64} | base64 -d > {path}')}"
        try:
            r = await asyncio.to_thread(requests.post, f"{node['url']}/api/execute", json={"command": command},
                                        params={"api_key": node["api_key"]}, timeout=60)
            ok = r.ok and r.json().get("returncode", 1) == 0
        except (requests.RequestException, ValueError):
            ok = False
        if not ok:
            raise Fail("Could not copy the installer to the remote node.")

    # ---------------- install ----------------
    async def install(self, i, name, panel, node, raw_token):
        await i.response.defer(ephemeral=True, thinking=True)

        async def show(text, color="info"):
            try:
                await i.edit_original_response(embed=card(TITLE, text, color))
            except discord.HTTPException:
                pass  # the 15 minute reply window has passed; the result goes by DM

        async def fail(text):
            message = f"🔴 **Installation failed**\n\n{text}\n\nIf you need help, please contact staff."
            await show(message, "error")
            await self.features.dm(i.user.id, card(TITLE, message, "error"))

        # these values go into a shell file, so each one is checked strictly
        token = TOKEN.search(raw_token)
        if not DOMAIN.match(panel) or not DOMAIN.match(node) or panel == node:
            return await fail("Enter two different domains, like `panel.yourdomain.com` and `node.yourdomain.com`.")
        if not token:
            return await fail("The tunnel token is not valid. It starts with `eyJ`.")
        try:
            vps = self.check_access(i.user.id, name)
        except Fail as e:
            return await fail(str(e))
        busy = self.features.busy
        if name in busy or len(busy) >= 2:
            return await fail("Another installation is running. Please try again in a few minutes.")

        busy.add(name)  # also pauses auto stop for this VPS
        node_id = vps["node_id"]
        try:
            await show(progress(0))
            try:
                check = await self.sh(name, node_id, '. /etc/os-release; echo "$ID $VERSION_ID"; '
                                                     '[ -e /var/www/pterodactyl/.env ] && echo INSTALLED || true')
            except Exception:
                return await fail("Could not reach your VPS. Start it first with `!manage`.")
            if "ubuntu 24.04" not in check:
                return await fail("Pterodactyl needs **Ubuntu 24.04**. Use Reinstall in `!manage` and pick it.")
            if "INSTALLED" in check:
                return await fail("Pterodactyl files already exist on this VPS. For a new install, reinstall the VPS first.")

            email = f"admin@{'.'.join(panel.split('.')[-2:])}"
            password = f"{secrets.token_hex(9)}Aa1"
            with open(SCRIPT, encoding="utf-8") as f:
                await self.push(name, node_id, "/root/.ptero.sh", f.read())
            await self.push(name, node_id, "/root/.ptero.env",
                            f"ADMIN_EMAIL={email}\nADMIN_PASS={password}\nPANEL_DOMAIN={panel}\n"
                            f"NODE_DOMAIN={node}\nTUNNEL_TOKEN={token.group(0)}\n")
            # runs in the background inside the VPS, so long installs and remote nodes do not time out
            await self.sh(name, node_id, "set -a; . /root/.ptero.env; set +a; rm -f /root/.ptero.env; "
                                         "setsid nohup bash -c 'bash /root/.ptero.sh; echo EXIT $?' "
                                         "> /root/.ptero.log 2>&1 < /dev/null &")

            deadline, shown, output, end = time.monotonic() + 25 * 60, 0, "", None
            while not end and time.monotonic() < deadline:
                await asyncio.sleep(8)
                try:
                    output = await self.sh(name, node_id, "grep -E '^(STEP|ERROR|EXIT) ' /root/.ptero.log || true")
                except Exception:
                    continue
                steps = re.findall(r"^STEP (\d)/5", output, re.M)
                if steps and int(steps[-1]) != shown:
                    shown = int(steps[-1])
                    await show(progress(shown))
                end = re.search(r"^EXIT (\d+)", output, re.M)

            if not end:
                return await fail("The installer took more than 25 minutes. Staff can check `/root/.ptero.log` on the VPS.")
            if end.group(1) != "0":
                error = re.search(r"^ERROR (.+)", output, re.M)
                log.error("Ptero install %s failed:\n%s", name, await self.sh(name, node_id, "tail -n 25 /root/.ptero.log || true"))
                return await fail(error.group(1) if error else
                                  f"The installer stopped at step {shown}/5. Reinstall the VPS and try again.")
            await self.deliver(i, name, panel, node, email, password, show)
        except Exception as e:
            log.exception("Ptero %s", name)
            await fail(str(e) if isinstance(e, Fail) else "Something went wrong.")
        finally:
            busy.discard(name)

    async def deliver(self, i, name, panel, node, email, password, show):
        url = f"https://{panel}/"
        done = card("🎉 Your Pterodactyl Panel is Ready!", "Panel + Wings installation completed successfully.", "ok")
        done.add_field(name="🔗 Panel URL", value=url, inline=False)
        done.add_field(name="📧 Admin Email", value=f"`{email}`", inline=False)
        done.add_field(name="🔑 Admin Password", value=f"||`{password}`||", inline=False)
        done.add_field(name="🌐 Wings FQDN", value=f"`{node}`", inline=False)
        done.add_field(name="⚠️ Next Steps", inline=False, value=(
            "1. Log in and change the password.\n"
            f"2. Check the tunnel routes:\n`{panel}` → `http://localhost:80`\n`{node}` → `http://localhost:8080`\n"
            "3. The Wings node connects within about 2 minutes.\n"
            f"4. Game ports (25565-25575) are not carried by the tunnel. Use `{self.core.PREFIX}ports add`."))
        done.set_footer(text=f"{BRAND} Panel • Pterodactyl Auto-Deploy")
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Open Panel", url=url))
        try:
            await i.user.send(embed=done, view=view)
            await show("🟢 **Installation complete.**\n\nYour login details were sent by direct message.", "ok")
        except discord.HTTPException:
            done.add_field(name="Delivery", value="We could not send you a direct message. Save these details now.", inline=False)
            await i.followup.send(embed=done, view=view, ephemeral=True)
        await self.features.rewards.publish(card("🔷 Pterodactyl Installed", f"{i.user.mention} set up Pterodactyl on `{name}`.", "ok"))
