"""/vps, /admin, /sshx, rewards commands and automatic protection for the LXC VPS bot."""
import asyncio
import copy
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Optional

import discord
import requests
from discord import app_commands
from discord.ext import commands, tasks

from common import Fail, ac_vps, card, in_vps
from rewards import Rewards

log = logging.getLogger("vps_features")

SSHX_URL = re.compile(r"https://sshx\.io/s/[\w-]+#[\w,-]+")
VPS_ADMIN_COMMANDS = {"create", "templates"}  # what /admin add people may use

TITLES = {
    "list": "Server List", "usage": "Resource Monitor", "templates": "OS Templates", "nodes": "Node Status",
    "create": "VPS Deployed", "suspend": "VPS Suspended", "unsuspend": "VPS Restored", "relocate": "VPS Relocated",
    "delete": "VPS Deleted", "stopall": "Stop All", "stopidle": "Idle Servers", "startall": "Start All",
    "suspendall": "Maintenance Suspend", "unsuspendall": "Maintenance Restore", "limits": "Resource Limits",
    "exempt": "Exempt List", "announce": "Announcement Sent", "setchannel": "Activity Channel",
    "livestatus": "Live Status", "happyhour": "Happy Hour", "createcode": "Redeem Code Created",
    "codedrop": "Code Drop", "deletecode": "Redeem Code Deleted",
}

STATE_DEFAULTS = {
    "vps_admins": [], "exempt": [], "stopped": [], "suspended": [], "expiry": {}, "limits": {},
    "invites": {}, "codes": {}, "joined": [], "happy": None, "activity": None, "status": None,
}


class Store:
    """Extra state, kept as JSON in the bot's existing settings table."""

    def __init__(self, core):
        self.core = core
        self.data = copy.deepcopy(STATE_DEFAULTS)
        self.data.update(json.loads(core.get_setting("feature_state", "{}")))

    def save(self):
        self.core.set_setting("feature_state", json.dumps(self.data))


async def ac_node(interaction, current: str):
    core = interaction.client.core
    return [app_commands.Choice(
        name=f"{n['name']} ({core.get_current_vps_count(n['id'])}/{n['total_vps']} used)"[:100], value=n["id"])
        for n in core.get_nodes() if current.lower() in n["name"].lower()][:25]


async def ac_os(interaction, current: str):
    return [app_commands.Choice(name=o["label"], value=o["value"])
            for o in interaction.client.core.OS_OPTIONS if current.lower() in o["label"].lower()][:25]


def net_bytes(info):
    networks = (info.get("state") or {}).get("network") or {}
    return sum(n["counters"]["bytes_received"] + n["counters"]["bytes_sent"]
               for name, n in networks.items() if name != "lo")


def cpu_ns(info):
    return ((info.get("state") or {}).get("cpu") or {}).get("usage", 0)


def uptime_seconds(info):
    try:
        started = datetime.strptime(info["last_used_at"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - started).total_seconds()
    except (KeyError, ValueError):
        return 0


def cores_of(vps):
    return int(vps.get("cpu") or 1) or 1


def names(rows):
    return ", ".join(f"#{v['id']} {v['container_name']}" for _, v, *_ in rows) or "none"


class Features(commands.Cog):
    vps = app_commands.Group(name="vps", description="VPS management", guild_only=True)
    admin = app_commands.Group(name="admin", description="Manage VPS admins (main admin only)", guild_only=True)

    def __init__(self, bot, core):
        self.bot, self.core = bot, core
        self.store = Store(core)
        self.rewards = Rewards(self)
        self.readings = {}  # container -> latest monitor reading
        self.busy = set()  # containers with a running Pterodactyl install
        self.idle_preview = None
        self.last_run, self.last_error = 0, ""
        saved, env = self.store.data["limits"], os.getenv
        self.cpu_limit = int(saved.get("cpu", env("CPU_LIMIT", 40)))  # percent, 0 = off
        self.ram_limit = int(saved.get("ram", env("RAM_LIMIT", 40)))
        self.limit_minutes = int(saved.get("minutes", env("LIMIT_MINUTES", 7)))
        self.miner_cpu = int(env("MINER_CPU", 90))
        self.miner_minutes = int(env("MINER_MINUTES", 3))
        self.alert_only = env("LIMIT_ACTION") == "alert"
        self.env_exempt = {s.strip() for s in env("EXEMPT_IDS", "").split(",") if s.strip()}

    async def cog_load(self):
        self.monitor.start()
        self.status_board.start()

    async def cog_unload(self):
        self.monitor.cancel()
        self.status_board.cancel()

    # ---------------- permissions and lookups ----------------
    def is_main(self, uid):
        return str(uid) in self.core.main_admin_ids

    def is_master(self, uid):
        return self.is_main(uid) or str(uid) in self.core.admin_data.get("admins", [])

    def can_use(self, uid, sub):
        return self.is_master(uid) or (str(uid) in self.store.data["vps_admins"] and sub in VPS_ADMIN_COMMANDS)

    def all_vps(self):
        return [(uid, v) for uid, lst in self.core.vps_data.items() for v in lst]

    def find(self, name):
        for uid, v in self.all_vps():
            if v["container_name"] == name:
                return uid, v
        raise Fail("VPS not found. Pick it from the dropdown list.")

    def owner_name(self, uid):
        user = self.bot.get_user(int(uid))
        return user.name if user else uid

    def node_name(self, vps):
        node = self.core.get_node(vps.get("node_id", 1))
        return node["name"] if node else "?"

    def forget(self, name):
        """Drop saved state of a deleted or reused container name."""
        d = self.store.data
        d["exempt"] = [x for x in d["exempt"] if x != name]
        d["stopped"] = [x for x in d["stopped"] if x != name]
        d["suspended"] = [x for x in d["suspended"] if x["name"] != name]
        d["expiry"].pop(name, None)
        self.readings.pop(name, None)
        self.store.save()

    def protected(self, vps):
        name = vps["container_name"]
        return bool(name in self.busy or vps.get("whitelisted") or name in self.store.data["exempt"]
                    or name in self.env_exempt or str(vps.get("id")) in self.env_exempt)

    def describe_limits(self):
        cpu = f"> {self.cpu_limit}%" if self.cpu_limit else "off"
        ram = f"> {self.ram_limit}%" if self.ram_limit else "off"
        return f"CPU {cpu} or RAM {ram} for {self.limit_minutes} min"

    def policy(self):
        text = "Cryptocurrency mining is strictly prohibited."
        if (self.cpu_limit or self.ram_limit) and not self.alert_only:
            text += f" Servers with {self.describe_limits()} are stopped automatically."
        return text

    # ---------------- LXC helpers ----------------
    async def states(self):
        """Live data of every container on every node, read from the host side."""
        out, errors = {}, []
        for node in self.core.get_nodes():
            try:
                raw = await self.core.execute_lxc("", "list --format json", node_id=node["id"], timeout=60)
                for item in json.loads(raw) if isinstance(raw, str) else []:
                    out[item["name"]] = item
            except Exception as e:
                errors.append(f"{node['name']}: {str(e)[:150]}")
        return out, errors

    async def ram_inside(self, vps, fallback):
        """The host figure can include file cache, so confirm a high reading with `free`."""
        name = vps["container_name"]
        try:
            out = await self.core.execute_lxc(name, f"exec {name} -- free -b", node_id=vps["node_id"], timeout=20)
            total, used = out.splitlines()[1].split()[1:3]
            return round(int(used) / int(total) * 100)
        except Exception:
            return fallback

    async def stop_vps(self, vps):
        name, node = vps["container_name"], vps["node_id"]
        try:
            await self.core.execute_lxc(name, f"stop {name} --timeout 30", node_id=node, timeout=60)
        except Exception:
            try:
                await self.core.execute_lxc(name, f"stop {name} --force", node_id=node)
            except Exception as e:
                if "already stopped" not in str(e).lower():
                    raise
        vps["status"] = "stopped"
        self.core.save_vps_data()

    async def start_vps(self, vps):
        await self.core.safe_start_container(vps["container_name"], vps["node_id"])
        vps["status"] = "running"
        self.core.save_vps_data()

    async def suspend_vps(self, vps, reason, by):
        await self.stop_vps(vps)
        vps["suspended"] = True
        vps.setdefault("suspension_history", []).append(
            {"time": datetime.now().isoformat(), "reason": reason, "by": by})
        self.core.save_vps_data()

    async def dm(self, uid, embed):
        try:
            user = self.bot.get_user(int(uid)) or await self.bot.fetch_user(int(uid))
            await user.send(embed=embed)
            return True
        except Exception as e:
            log.warning("DM to %s failed: %s", uid, e)
            return False

    async def notify_admins(self, embed):
        await self.rewards.publish(embed)
        for uid in list(self.core.main_admin_ids):
            await self.dm(uid, embed)

    async def deploy(self, member, node_id, os_image, ram, cpu, disk, days=None):
        core = self.core
        node = core.get_node(node_id)
        if not node:
            raise Fail("Node not found.")
        if os_image not in [o["value"] for o in core.OS_OPTIONS]:
            raise Fail("Pick an OS from the list.")
        if core.get_current_vps_count(node_id) >= node["total_vps"]:
            raise Fail("This node is full.")
        uid = str(member.id)
        name = core.next_container_name(uid)
        core.pending_names.add(name)
        created = False
        try:
            self.forget(name)
            await core.execute_lxc(name, f"init {os_image} {name} -s {core.DEFAULT_STORAGE_POOL}",
                                   node_id=node_id, timeout=600)
            created = True
            for config in (f"config set {name} limits.memory {ram * 1024}MB",
                           f"config set {name} limits.cpu {cpu}",
                           f"config device set {name} root size={disk}GB"):
                await core.execute_lxc(name, config, node_id=node_id)
            await core.apply_lxc_config(name, node_id)
            await core.safe_start_container(name, node_id)
            await core.apply_internal_permissions(name, node_id)
            password = await core.setup_ssh_access(name, node_id)
            address = await core.establish_pinggy_tunnel(name, node_id)
        except Exception:
            if created:
                try:
                    await core.execute_lxc(name, f"delete {name} --force", node_id=node_id)
                except Exception as cleanup:
                    log.error("Cleanup of %s failed: %s", name, cleanup)
            raise
        finally:
            core.pending_names.discard(name)
        vps = {
            "container_name": name, "node_id": node_id, "ram": f"{ram}GB", "cpu": str(cpu), "storage": f"{disk}GB",
            "config": f"{ram}GB RAM / {cpu} CPU / {disk}GB Disk", "os_version": os_image, "status": "running",
            "suspended": False, "whitelisted": False, "suspension_history": [],
            "created_at": datetime.now().isoformat(), "shared_with": [], "root_password": password,
            "pinggy_address": address, "id": None,
        }
        core.vps_data.setdefault(uid, []).append(vps)
        core.save_vps_data()
        if days:
            self.store.data["expiry"][name] = time.time() + days * 86400
            self.store.save()
        guild = getattr(member, "guild", None)
        if guild:
            try:
                role = await core.get_or_create_vps_role(guild)
                if role:
                    await member.add_roles(role, reason="VPS ownership granted")
            except discord.HTTPException as e:
                log.warning("VPS role not assigned: %s", e)
        return vps

    async def send_details(self, member, vps):
        """DM the login. Returns (note, embeds the caller must show privately if the DM failed)."""
        dm = card("Your server is ready", f"Hello {member.name}, your VPS has been deployed successfully.", "ok")
        dm.add_field(name="Server", value=f"`{vps['container_name']}`", inline=False)
        dm.add_field(name="Plan", value=f"{vps['cpu']} vCPU · {vps['ram']} RAM · {vps['storage']} disk · {vps['os_version']}", inline=False)
        if vps.get("pinggy_address"):
            host, port = vps["pinggy_address"].split(":")
            dm.add_field(name="SSH", value=f"`ssh root@{host} -p {port}`", inline=False)
        else:
            dm.add_field(name="SSH", value="Tunnel not ready. Use `/sshx` or the Reconnect Tunnel button.", inline=False)
        dm.add_field(name="Password", value=f"||`{vps['root_password']}`||", inline=False)
        expires = self.store.data["expiry"].get(vps["container_name"])
        if expires:
            dm.add_field(name="Valid until", value=f"<t:{int(expires)}:f>", inline=False)
        dm.add_field(name="Manage", value=f"`{self.core.PREFIX}manage` · `/sshx` · `/pterodactyl`", inline=False)
        dm.add_field(name="Security", value="Change your password after the first login and never share it.", inline=False)
        dm.add_field(name="Acceptable Use", value=self.policy(), inline=False)
        try:
            await member.send(embed=dm)
            return "Login details were sent to the user by direct message.", []
        except discord.HTTPException:
            return "The user could not be messaged. Forward the details below securely.", [dm]

    # ---------------- command runner ----------------
    async def run(self, i, sub, action, *, ephemeral=False):
        if not self.can_use(i.user.id, sub):
            return await i.response.send_message(
                embed=card("Access Denied", "You are not authorized to use this command.", "error"), ephemeral=True)
        await i.response.defer(ephemeral=ephemeral, thinking=True)
        log.info("%s used /vps %s", i.user, sub)
        try:
            out = await action()
            text, extra = (out, []) if isinstance(out, str) else out
            color = "warn" if sub in ("suspend", "delete") else "ok"
            try:
                await i.followup.send(embed=card(TITLES[sub], text, color), ephemeral=ephemeral)
                for embed in extra:
                    await i.followup.send(embed=embed, ephemeral=True)
            except discord.HTTPException:  # the 15 minute reply window has passed
                for embed in [card(TITLES[sub], text, color), *extra]:
                    await self.dm(i.user.id, embed)
        except Exception as e:
            if isinstance(e, Fail):
                log.info("/vps %s refused: %s", sub, e)
            else:
                log.exception("/vps %s failed", sub)
            error = card("Request Failed", str(e)[:1500] or type(e).__name__, "error")
            try:
                if not ephemeral:
                    await i.delete_original_response()
                await i.followup.send(embed=error, ephemeral=True)
            except discord.HTTPException:
                await self.dm(i.user.id, error)

    async def bulk(self, rows, action):
        done, failed = [], []
        for row in rows:
            try:
                await action(row)
                done.append(row)
            except Exception as e:
                failed.append(f"#{row[1]['id']}: {str(e)[:100]}")
        return done, failed

    @staticmethod
    def report(verb, done, failed):
        return f"{verb}: **{len(done)}**" + (f"\nFailed: {' | '.join(failed)}" if failed else "")

    async def running(self):
        """Running servers that bulk actions may touch."""
        states, errors = await self.states()
        rows = [(uid, v, states[v["container_name"]]) for uid, v in self.all_vps()
                if states.get(v["container_name"], {}).get("status") == "Running"
                and not v.get("suspended") and not self.protected(v)]
        return rows, errors

    async def stop_rows(self, rows):
        async def stop(row):
            await self.stop_vps(row[1])
            self.store.data["stopped"] = sorted({*self.store.data["stopped"], row[1]["container_name"]})
            self.store.save()
        return self.report("Stopped", *await self.bulk(rows, stop))

    # ---------------- overview ----------------
    @vps.command(name="list", description="List all VPS")
    async def c_list(self, i: discord.Interaction, search: Optional[str] = None):
        async def go():
            states, errors = await self.states()
            rows = []
            for uid, v in self.all_vps():
                owner = self.owner_name(uid)
                if search and search.lower() not in f"{v['container_name']} {owner}".lower():
                    continue
                live = states.get(v["container_name"], {}).get("status")
                icon = "⛔" if v.get("suspended") else "🟢" if live == "Running" else "🔴"
                rows.append(f"{icon} **#{v['id']}** `{v['container_name']}` · {self.node_name(v)} · {owner}")
            return "\n".join(rows + [f"⚠️ {e}" for e in errors]) or "No VPS found."
        await self.run(i, "list", go)

    @vps.command(name="usage", description="Show what the monitor sees")
    async def c_usage(self, i: discord.Interaction):
        async def go():
            head = (f"Mode: **{'alert only' if self.alert_only else 'auto stop'}** · {self.describe_limits()}\n"
                    f"Last check: {f'<t:{int(self.last_run)}:R>' if self.last_run else 'not finished yet'}\n")
            if self.last_error:
                head += f"⚠️ {self.last_error}\n"
            rows = []
            for _, v in self.all_vps():
                hit = self.readings.get(v["container_name"])
                if self.protected(v):
                    state = "exempt"
                elif v.get("suspended"):
                    state = "suspended"
                elif not hit or hit["cpu"] is None:
                    state = "no reading yet / stopped"
                else:
                    state = f"CPU {hit['cpu']}% · RAM {hit['ram']}%"
                    since = hit["high"] or hit["miner"]
                    if since:
                        state += f" · over limit {int((time.monotonic() - since) // 60)} min"
                rows.append(f"**#{v['id']}** `{v['container_name']}` · {state}")
            return head + ("\n".join(rows) or "No VPS found.")
        await self.run(i, "usage", go)

    @vps.command(name="templates", description="List the OS templates")
    async def c_templates(self, i: discord.Interaction):
        async def go():
            return "\n".join(f"• **{o['label']}** (`{o['value']}`)" for o in self.core.OS_OPTIONS)
        await self.run(i, "templates", go)

    async def node_list(self):
        out = []
        for node in self.core.get_nodes():
            online = bool(node["is_local"])
            if not online:
                try:
                    r = await asyncio.to_thread(requests.get, f"{node['url']}/api/ping",
                                                params={"api_key": node["api_key"]}, timeout=5)
                    online = r.status_code == 200
                except requests.RequestException:
                    pass
            out.append((node, online))
        return out

    @vps.command(name="nodes", description="Show node status")
    async def c_nodes(self, i: discord.Interaction):
        async def go():
            return "\n".join(
                f"{'🟢' if up else '🔴'} **{n['name']}** · {'online' if up else 'offline'} · "
                f"{self.core.get_current_vps_count(n['id'])}/{n['total_vps']} VPS" for n, up in await self.node_list())
        await self.run(i, "nodes", go)

    # ---------------- single server ----------------
    @vps.command(name="create", description="Create a VPS for a member")
    @app_commands.describe(ram="RAM in GB", cpu="CPU cores", disk="Disk in GB", days="Validity in days (empty = no expiry)")
    @app_commands.rename(os_image="os")
    @app_commands.autocomplete(node=ac_node, os_image=ac_os)
    async def c_create(self, i: discord.Interaction, member: discord.Member, node: int, os_image: str,
                       ram: app_commands.Range[int, 1, 1024], cpu: app_commands.Range[int, 1, 256],
                       disk: app_commands.Range[int, 1, 10000],
                       days: Optional[app_commands.Range[int, 1, 3650]] = None):
        async def go():
            v = await self.deploy(member, node, os_image, ram, cpu, disk, days)
            note, extra = await self.send_details(member, v)
            return f"`{v['container_name']}` is now online for {member.mention}.\n{note}", extra
        await self.run(i, "create", go)

    @vps.command(name="suspend", description="Suspend a VPS")
    @app_commands.autocomplete(vps=ac_vps)
    async def c_suspend(self, i: discord.Interaction, vps: str, reason: str = "Administrative suspension"):
        async def go():
            uid, v = self.find(vps)
            await self.suspend_vps(v, reason, f"{i.user.name} ({i.user.id})")
            await self.dm(uid, card("🚨 VPS Suspended", f"Your VPS `{vps}` has been suspended.\n**Reason:** {reason}", "warn"))
            return f"`{vps}` has been suspended.\n**Reason:** {reason}"
        await self.run(i, "suspend", go)

    @vps.command(name="unsuspend", description="Unsuspend and start a VPS")
    @app_commands.autocomplete(vps=ac_vps)
    async def c_unsuspend(self, i: discord.Interaction, vps: str):
        async def go():
            uid, v = self.find(vps)
            if not v.get("suspended"):
                raise Fail("This VPS is not suspended.")
            await self.start_vps(v)
            v["suspended"] = False
            self.core.save_vps_data()
            note = ""
            if self.store.data["expiry"].get(vps, float("inf")) < time.time():
                del self.store.data["expiry"][vps]
                self.store.save()
                note = "\nThe old expiry date was removed."
            await self.dm(uid, card("🟢 VPS Unsuspended", f"Your VPS `{vps}` is active again.", "ok"))
            return f"`{vps}` has been unsuspended and started.{note}"
        await self.run(i, "unsuspend", go)

    @vps.command(name="relocate", description="Redeploy on another node (data is NOT copied)")
    @app_commands.autocomplete(vps=ac_vps, node=ac_node)
    async def c_relocate(self, i: discord.Interaction, vps: str, node: int):
        async def go():
            uid, old = self.find(vps)
            if old.get("suspended"):
                raise Fail("Unsuspend this VPS before relocating it.")
            if node == old["node_id"]:
                raise Fail("This VPS is already on that node.")
            member = i.guild.get_member(int(uid))
            if not member:
                raise Fail("The owner is not in this server.")
            new = await self.deploy(member, node, old.get("os_version", "ubuntu:22.04"),
                                    int(old["ram"].replace("GB", "")), int(old["cpu"]),
                                    int(old["storage"].replace("GB", "")))
            expires = self.store.data["expiry"].get(vps)
            if expires:
                self.store.data["expiry"][new["container_name"]] = expires
                self.store.save()
            note, extra = await self.send_details(member, new)
            return (f"New VPS `{new['container_name']}` deployed on **{self.node_name(new)}**.\n{note}\n"
                    f"Copy the data, verify it, then run `/vps delete` on `{vps}`."), extra
        await self.run(i, "relocate", go)

    @vps.command(name="delete", description="Permanently delete a VPS")
    @app_commands.describe(confirm_id="Type the VPS number (shown after # in the list)")
    @app_commands.autocomplete(vps=ac_vps)
    async def c_delete(self, i: discord.Interaction, vps: str, confirm_id: int):
        async def go():
            uid, v = self.find(vps)
            if v.get("id") != confirm_id:
                raise Fail("The number does not match. Nothing was deleted.")
            try:
                await self.core.execute_lxc(vps, f"delete {vps} --force", node_id=v["node_id"])
            except Exception as e:
                if not any(x in str(e).lower() for x in ("not found", "does not exist")):
                    raise
            conn = self.core.get_db()
            conn.execute("DELETE FROM vps WHERE container_name = ?", (vps,))
            conn.execute("DELETE FROM port_forwards WHERE vps_container = ?", (vps,))
            conn.commit()
            conn.close()
            self.core.vps_data[uid].remove(v)
            if not self.core.vps_data[uid]:
                del self.core.vps_data[uid]
                member = i.guild.get_member(int(uid))
                role = member and await self.core.get_or_create_vps_role(i.guild)
                if role and role in member.roles:
                    try:
                        await member.remove_roles(role, reason="No VPS ownership")
                    except discord.HTTPException:
                        pass
            self.forget(vps)
            return f"`{vps}` (#{confirm_id}) has been permanently deleted."
        await self.run(i, "delete", go)

    # ---------------- bulk ----------------
    @vps.command(name="stopall", description="Stop all running VPS")
    @app_commands.describe(confirm="True to run, empty to preview")
    async def c_stopall(self, i: discord.Interaction, confirm: bool = False):
        async def go():
            rows, errors = await self.running()
            unread = f"\n⚠️ {' | '.join(errors)}" if errors else ""
            if not confirm:
                return f"**Preview:** {len(rows)} running servers would be stopped.\n{names(rows)}\nRun again with confirm: True.{unread}"
            return await self.stop_rows(rows) + unread
        await self.run(i, "stopall", go)

    @vps.command(name="stopidle", description="Find and stop unused VPS")
    @app_commands.describe(confirm="True to stop the previewed list", cpu="Idle if CPU is below this percent (default 3)")
    async def c_stopidle(self, i: discord.Interaction, confirm: bool = False, cpu: app_commands.Range[int, 1, 100] = 3):
        async def go():
            if confirm:
                preview, self.idle_preview = self.idle_preview, None
                if not preview or time.time() - preview[0] > 600:
                    raise Fail("Run /vps stopidle without confirm first and check the list.")
                return await self.stop_rows([r for r in preview[1] if not self.protected(r[1])])
            first, _ = await self.running()
            started = time.monotonic()
            await asyncio.sleep(60)  # second sample, to measure CPU and network
            second, _ = await self.running()
            seconds = time.monotonic() - started
            before = {v["container_name"]: info for _, v, info in first}
            idle, lines = [], []
            for uid, v, info in second:
                old = before.get(v["container_name"])
                if not old:
                    continue
                use = max(0, cpu_ns(info) - cpu_ns(old)) / (seconds * 1e9 * cores_of(v)) * 100
                kbs = max(0, net_bytes(info) - net_bytes(old)) / 1024 / seconds
                if uptime_seconds(info) > 3600 and use < cpu and kbs < 5:
                    idle.append((uid, v))
                    lines.append(f"#{v['id']} `{v['container_name']}` · CPU {use:.1f}% · {kbs:.1f} KB/s")
            if not idle:
                return "No idle servers found."
            self.idle_preview = (time.time(), idle)
            return (f"**{len(idle)} idle servers** (CPU below {cpu}%, network below 5 KB/s):\n" + "\n".join(lines) +
                    "\n\n⚠️ Small bots and websites can look idle. To stop this list: /vps stopidle confirm: True")
        await self.run(i, "stopidle", go)

    @vps.command(name="startall", description="Start VPS stopped by stopall or stopidle")
    async def c_startall(self, i: discord.Interaction):
        async def go():
            rows = [(uid, v) for uid, v in self.all_vps()
                    if v["container_name"] in self.store.data["stopped"] and not v.get("suspended")]
            if not rows:
                return "Nothing to start. This only starts servers stopped by stopall or stopidle."
            done, failed = await self.bulk(rows, lambda row: self.start_vps(row[1]))
            started = {v["container_name"] for _, v in done}
            self.store.data["stopped"] = [x for x in self.store.data["stopped"] if x not in started]
            self.store.save()
            return self.report("Started", done, failed)
        await self.run(i, "startall", go)

    @vps.command(name="suspendall", description="Suspend all VPS for maintenance")
    @app_commands.describe(confirm="True to run, empty to preview")
    async def c_suspendall(self, i: discord.Interaction, confirm: bool = False, reason: str = "Scheduled maintenance"):
        async def go():
            states, errors = await self.states()
            rows = [(uid, v) for uid, v in self.all_vps() if not v.get("suspended") and not self.protected(v)]
            if not confirm:
                return f"**Preview:** {len(rows)} servers would be suspended.\n{names(rows)}\nRun again with confirm: True."
            if errors:
                raise Fail("A node could not be read, so nothing was suspended:\n" + "\n".join(errors))

            async def suspend(row):
                name = row[1]["container_name"]
                running = states.get(name, {}).get("status") == "Running"
                await self.suspend_vps(row[1], reason, f"{i.user.name} ({i.user.id})")
                d = self.store.data
                d["suspended"] = [x for x in d["suspended"] if x["name"] != name] + [{"name": name, "running": running}]
                self.store.save()
            done, failed = await self.bulk(rows, suspend)
            return self.report("Suspended", done, failed) + "\nRestore them with /vps unsuspendall."
        await self.run(i, "suspendall", go)

    @vps.command(name="unsuspendall", description="Restore VPS suspended by suspendall")
    async def c_unsuspendall(self, i: discord.Interaction):
        async def go():
            saved = {x["name"]: x["running"] for x in self.store.data["suspended"]}
            rows = [(uid, v) for uid, v in self.all_vps() if v["container_name"] in saved]
            if not rows:
                return "Nothing to restore. This only restores servers suspended by suspendall."

            async def restore(row):
                if saved[row[1]["container_name"]]:
                    await self.start_vps(row[1])
                row[1]["suspended"] = False
                self.core.save_vps_data()
            done, failed = await self.bulk(rows, restore)
            restored = {v["container_name"] for _, v in done}
            self.store.data["suspended"] = [x for x in self.store.data["suspended"] if x["name"] not in restored]
            self.store.save()
            return self.report("Restored", done, failed)
        await self.run(i, "unsuspendall", go)

    @vps.command(name="limits", description="Show or change the auto stop limits")
    @app_commands.describe(cpu="CPU percent, 0 = off", ram="RAM percent, 0 = off", minutes="Minutes over the limit before stopping")
    async def c_limits(self, i: discord.Interaction, cpu: Optional[app_commands.Range[int, 0, 100]] = None,
                       ram: Optional[app_commands.Range[int, 0, 100]] = None,
                       minutes: Optional[app_commands.Range[int, 1, 1440]] = None):
        async def go():
            if (cpu, ram, minutes) != (None, None, None):
                self.cpu_limit = self.cpu_limit if cpu is None else cpu
                self.ram_limit = self.ram_limit if ram is None else ram
                self.limit_minutes = self.limit_minutes if minutes is None else minutes
                self.readings.clear()  # timers start again with the new limits
                self.store.data["limits"] = {"cpu": self.cpu_limit, "ram": self.ram_limit, "minutes": self.limit_minutes}
                self.store.save()
            return (f"**Limits:** {self.describe_limits()}\n"
                    f"Mining rule (separate): CPU ≥ {self.miner_cpu}% for {self.miner_minutes} min")
        await self.run(i, "limits", go)

    @vps.command(name="exempt", description="Protect a VPS from auto stop (run again to undo)")
    @app_commands.autocomplete(vps=ac_vps)
    async def c_exempt(self, i: discord.Interaction, vps: str):
        async def go():
            self.find(vps)
            exempt = self.store.data["exempt"]
            on = vps not in exempt
            exempt.append(vps) if on else exempt.remove(vps)
            self.store.save()
            return f"`{vps}` is {'now' if on else 'no longer'} exempt from auto stop and bulk actions."
        await self.run(i, "exempt", go)

    @vps.command(name="announce", description="Send a direct message to all members of a role")
    @app_commands.describe(message="Text. Type \\n for a new line", role="Customer role to message")
    async def c_announce(self, i: discord.Interaction, message: str, role: discord.Role, title: str = "Announcement"):
        async def go():
            if role.is_default():
                raise Fail("Choose your customer role, not @everyone.")
            members = [m for m in role.members if not m.bot]
            if not members:
                raise Fail("No members have this role.")
            embed, sent = card(title, message.replace("\\n", "\n")), 0
            for member in members:
                try:
                    await member.send(embed=embed)
                    sent += 1
                except discord.HTTPException:
                    pass
                await asyncio.sleep(1)
            return f"Direct messages: {sent} sent, {len(members) - sent} failed."
        await self.run(i, "announce", go)

    # ---------------- rewards (logic in rewards.py) ----------------
    @vps.command(name="setchannel", description="Channel for public activity")
    async def c_setchannel(self, i: discord.Interaction, channel: discord.TextChannel):
        await self.run(i, "setchannel", lambda: self.rewards.setchannel(channel))

    @vps.command(name="livestatus", description="Post a live node status board")
    async def c_livestatus(self, i: discord.Interaction, channel: discord.TextChannel):
        await self.run(i, "livestatus", lambda: self.rewards.livestatus(channel))

    @vps.command(name="happyhour", description="Start a 2X invite event")
    @app_commands.describe(hours="Duration in hours, 0 = end", cap="Max doubled invites per user (default 10)")
    async def c_happyhour(self, i: discord.Interaction, hours: app_commands.Range[int, 0, 720],
                          cap: app_commands.Range[int, 1, 1000] = 10):
        await self.run(i, "happyhour", lambda: self.rewards.happyhour(hours, cap))

    @vps.command(name="createcode", description="Create a VPS redeem code")
    @app_commands.rename(os_image="os")
    @app_commands.autocomplete(node=ac_node, os_image=ac_os)
    async def c_createcode(self, i: discord.Interaction, name: str, node: int, os_image: str,
                           ram: app_commands.Range[int, 1, 1024], cpu: app_commands.Range[int, 1, 256],
                           disk: app_commands.Range[int, 1, 10000], uses: app_commands.Range[int, 1, 1000],
                           hours: app_commands.Range[int, 1, 8760], days: Optional[app_commands.Range[int, 1, 3650]] = None):
        plan = dict(name=name, node=node, os=os_image, ram=ram, cpu=cpu, disk=disk, days=days)
        await self.run(i, "createcode", lambda: self.rewards.createcode(plan, uses, hours), ephemeral=True)

    @vps.command(name="codedrop", description="Drop a one-time VPS code in a channel")
    @app_commands.rename(os_image="os")
    @app_commands.autocomplete(node=ac_node, os_image=ac_os)
    async def c_codedrop(self, i: discord.Interaction, channel: discord.TextChannel, name: str, node: int, os_image: str,
                         ram: app_commands.Range[int, 1, 1024], cpu: app_commands.Range[int, 1, 256],
                         disk: app_commands.Range[int, 1, 10000], hours: app_commands.Range[int, 1, 8760] = 24,
                         days: Optional[app_commands.Range[int, 1, 3650]] = None):
        plan = dict(name=name, node=node, os=os_image, ram=ram, cpu=cpu, disk=disk, days=days)
        await self.run(i, "codedrop", lambda: self.rewards.codedrop(channel, plan, hours))

    @vps.command(name="deletecode", description="Delete a redeem code")
    async def c_deletecode(self, i: discord.Interaction, code: str):
        await self.run(i, "deletecode", lambda: self.rewards.deletecode(code), ephemeral=True)

    @app_commands.command(name="redeem", description="Redeem a VPS code")
    @app_commands.guild_only()
    async def redeem(self, i: discord.Interaction, code: str):
        await self.rewards.redeem(i, code.strip().upper())

    @app_commands.command(name="invites", description="Your live invite progress")
    @app_commands.guild_only()
    async def invites(self, i: discord.Interaction):
        await self.rewards.show_invites(i)

    # ---------------- VPS admins ----------------
    async def admin_change(self, i, member=None, add=False):
        if not self.is_main(i.user.id):
            return await i.response.send_message(
                embed=card("Access Denied", "Only a main admin can manage VPS admins.", "error"), ephemeral=True)
        admins = self.store.data["vps_admins"]
        if member:
            uid = str(member.id)
            if member.bot or self.is_master(uid):
                return await i.response.send_message(
                    embed=card("Request Failed", "Choose a normal member who is not already an admin.", "error"), ephemeral=True)
            if uid in admins:
                admins.remove(uid)
            if add:
                admins.append(uid)
            self.store.save()
        tags = lambda ids: ", ".join(f"<@{x}>" for x in ids) or "none"
        await i.response.send_message(embed=card("Admin Team", (
            f"**Main admins:** {tags(self.core.main_admin_ids)}\n"
            f"**Admins** (all commands): {tags(self.core.admin_data.get('admins', []))}\n"
            f"**VPS admins** (can only give VPS): {tags(admins)}"), "ok"), allowed_mentions=discord.AllowedMentions.none())

    @admin.command(name="add", description="Add a VPS admin")
    async def a_add(self, i: discord.Interaction, member: discord.Member):
        await self.admin_change(i, member, add=True)

    @admin.command(name="remove", description="Remove a VPS admin")
    async def a_remove(self, i: discord.Interaction, member: discord.Member):
        await self.admin_change(i, member)

    @admin.command(name="list", description="Show the admin team")
    async def a_list(self, i: discord.Interaction):
        await self.admin_change(i)

    # ---------------- SSHX ----------------
    async def sshx(self, i, name, stop=False):
        """Start or stop a browser terminal. The interaction must already be deferred."""
        async def say(title, text, color="info"):
            await i.followup.send(embed=card(title, text, color), ephemeral=True)
        try:
            uid, v = self.find(name)
            me = str(i.user.id)
            if not (self.is_master(me) or me == uid or me in v.get("shared_with", [])):
                raise Fail("You do not have access to this VPS.")
            if v.get("suspended"):
                raise Fail("This VPS is suspended.")
            if stop:
                await self.core.execute_lxc(name, in_vps(name, "pkill -x sshx; rm -f /root/.sshx.log; true"), node_id=v["node_id"])
                return await say("SSHX Stopped", f"The SSHX link of `{name}` no longer works.", "ok")
            await say("🌐 SSHX", "Creating your browser terminal. This can take up to a minute.")
            script = ("set -e; command -v sshx >/dev/null || { "
                      "command -v curl >/dev/null || { apt-get update -qq; apt-get install -y -qq curl ca-certificates; }; "
                      "curl -sSf https://sshx.io/get | sed 's/\\bsudo //g' | sh >/dev/null; }; "
                      "pkill -x sshx || true; umask 077; "
                      "setsid nohup sshx --quiet --shell /bin/bash > /root/.sshx.log 2>&1 < /dev/null &")
            await self.core.execute_lxc(name, in_vps(name, script), node_id=v["node_id"], timeout=240)
            url = None
            for _ in range(10):
                await asyncio.sleep(2)
                out = await self.core.execute_lxc(name, in_vps(name, "cat /root/.sshx.log"), node_id=v["node_id"])
                url = SSHX_URL.search(out if isinstance(out, str) else "")
                if url:
                    break
            if not url:
                raise Fail("SSHX did not return a link. Check that the VPS has internet access.")
            embed = card("🌐 SSHX Terminal", f"Browser terminal for `{name}`:\n{url.group(0)}\n\n"
                         "⚠️ Anyone with this link has **full root access**. Never share it. "
                         "Stop it when you are done: `/sshx stop: True`.", "ok")
            try:
                await i.user.send(embed=embed)
                await say("SSHX Ready", "The link was sent to you by direct message.", "ok")
            except discord.HTTPException:
                await i.followup.send(embed=embed, ephemeral=True)
        except Exception as e:
            log.error("SSHX %s: %s", name, e)
            await say("SSHX Failed", str(e)[:1000] if isinstance(e, Fail) else "Make sure the VPS is running, then try again.", "error")

    @app_commands.command(name="sshx", description="Open a browser terminal (SSHX) for your VPS")
    @app_commands.describe(vps="Leave empty if you have one VPS", stop="True to close the link")
    @app_commands.autocomplete(vps=ac_vps)
    async def sshx_command(self, i: discord.Interaction, vps: Optional[str] = None, stop: bool = False):
        await i.response.defer(ephemeral=True, thinking=True)
        if not vps:
            own = self.core.vps_data.get(str(i.user.id), [])
            if len(own) != 1:
                return await i.followup.send(embed=card(
                    "Choose a VPS", "Pick one in the `vps` option." if own else "You don't have a VPS.", "error"), ephemeral=True)
            vps = own[0]["container_name"]
        await self.sshx(i, vps, stop)

    # ---------------- automatic protection ----------------
    async def check_usage(self):
        states, errors = await self.states()
        now = time.monotonic()
        for uid, v in self.all_vps():
            name = v["container_name"]
            try:
                expires = self.store.data["expiry"].get(name)
                if expires and time.time() > expires and not v.get("suspended") and name not in self.busy:
                    await self.suspend_vps(v, "Plan expired", "Auto expiry")
                    await self.dm(uid, card("⏰ VPS Expired", f"`{name}` has expired and is suspended. Contact staff to renew.", "warn"))
                    await self.notify_admins(card("⏰ VPS Expired", f"`{name}` (owner <@{uid}>) was suspended.", "warn"))
                    continue
                info = states.get(name)
                if not info or info.get("status") != "Running" or v.get("suspended") or self.protected(v):
                    self.readings.pop(name, None)
                    continue
                usage = cpu_ns(info)
                memory = ((info.get("state") or {}).get("memory") or {}).get("usage", 0)
                # limits.memory is set in MB (decimal), so compare with the same unit
                ram = round(memory / (int(v["ram"].replace("GB", "")) * 1024 * 1_000_000) * 100)
                hit = self.readings.get(name)
                if not hit or now - hit["at"] > 300:
                    self.readings[name] = dict(usage=usage, at=now, cpu=None, ram=ram, lows=0, high=0, miner=0, done=False)
                    continue
                cpu = round(max(0, usage - hit["usage"]) / ((now - hit["at"]) * 1e9 * cores_of(v)) * 100)
                if self.ram_limit and ram > self.ram_limit:
                    ram = min(ram, await self.ram_inside(v, ram))
                hit.update(usage=usage, at=now, cpu=cpu, ram=ram)
                high = bool((self.cpu_limit and cpu > self.cpu_limit) or (self.ram_limit and ram > self.ram_limit))
                miner = bool(self.miner_cpu and cpu >= self.miner_cpu)
                if not high and not miner:  # a single low reading does not reset the timer
                    hit["lows"] += 1
                    if hit["lows"] >= 2:
                        hit.update(high=0, miner=0, done=False)
                    continue
                hit["lows"] = 0
                hit["high"] = (hit["high"] or now) if high else 0
                hit["miner"] = (hit["miner"] or now) if miner else 0
                if hit["miner"] and now - hit["miner"] >= self.miner_minutes * 60:
                    reason = "Suspected crypto mining (sustained very high CPU)."
                elif hit["high"] and now - hit["high"] >= self.limit_minutes * 60:
                    reason = "Resource limit exceeded."
                else:
                    continue
                if hit["done"]:
                    continue
                if self.alert_only:
                    hit["done"] = True
                else:
                    await self.stop_vps(v)
                    hit.update(high=0, miner=0)
                    await self.dm(uid, card("Server Stopped Automatically", f"`{name}`: {reason}", "error"))
                log.warning("%s %s CPU %s%% RAM %s%% - %s", "ALERT" if self.alert_only else "STOPPED", name, cpu, ram, reason)
                await self.notify_admins(card(
                    "Usage Alert" if self.alert_only else "Server Stopped Automatically",
                    f"{reason}\n**Server:** `{name}` (#{v['id']})\n**Owner:** <@{uid}>\n"
                    f"**Node:** {self.node_name(v)}\n**Usage:** CPU {cpu}% · RAM {ram}%",
                    "warn" if self.alert_only else "error"))
            except Exception as e:
                errors.append(f"{name}: {str(e)[:150]}")
                log.error("Usage check %s: %s", name, e)
        self.last_error = errors[-1] if errors else ""
        self.last_run = time.time()

    @tasks.loop(seconds=60)
    async def monitor(self):
        try:
            await self.check_usage()
        except Exception as e:
            self.last_error = str(e)[:200]
            log.exception("Monitor")

    @tasks.loop(seconds=60)
    async def status_board(self):
        await self.rewards.update_status()

    @monitor.before_loop
    @status_board.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()

    # ---------------- invite tracking events ----------------
    @commands.Cog.listener()
    async def on_ready(self):
        await self.rewards.start()

    @commands.Cog.listener()
    async def on_member_join(self, member):
        try:
            await self.rewards.on_join(member)
        except Exception as e:
            log.error("Invite: %s", e)

    @commands.Cog.listener()
    async def on_invite_create(self, invite):
        if self.rewards.tracking and invite.guild and invite.guild.id == self.rewards.guild_id:
            try:
                await self.rewards.snapshot(self.bot.get_guild(self.rewards.guild_id))
            except discord.HTTPException:
                pass
