"""Invites, happy hour, redeem codes, activity channel and live node status."""
import logging
import os
import secrets
import time

import discord

from common import BRAND, Fail, card

log = logging.getLogger("vps_rewards")

MIN_AGE = 7 * 86400  # newer Discord accounts do not count
DM_CAP = int(os.getenv("INVITE_DM_PER_HOUR", "20"))  # so a join raid cannot get the bot flagged
BLOCKED_ROLE = int(os.getenv("BLOCKED_ROLE_ID", "1553365487889547304"))  # cannot claim giveaway codes


def bar(done, total):
    return ("▰" * round(10 * min(done, total) / (total or 1))).ljust(10, "▱")


class Rewards:
    def __init__(self, features):
        self.f, self.bot = features, features.bot
        self.data, self.save = features.store.data, features.store.save
        self.guild_id = int(os.getenv("GUILD_ID") or 0)
        self.uses, self.dm_times = {}, []
        self.busy = set()
        self.tracking = False

    async def channel(self, channel_id):
        return self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)

    async def publish(self, embed):
        if not self.data["activity"]:
            return
        try:
            await (await self.channel(self.data["activity"])).send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except Exception as e:
            log.error("Activity channel: %s", e)

    # ---------------- invites ----------------
    def happy(self):
        h = self.data["happy"]
        return h if h and h["until"] > time.time() else None

    def stats(self, uid):
        return self.data["invites"].setdefault(uid, {"real": 0, "bonus": 0})

    def card(self, title, text, color="info", footer=None):
        embed = card(title, text, color)
        embed.set_footer(text=footer or f"{BRAND} Rewards • Keep inviting to earn free hosting!")
        return embed

    def add_progress(self, embed, uid):
        s, h = self.stats(uid), self.happy()
        if h:
            done = h["done"].get(uid, 0)
            embed.add_field(name="⚡ Your 2X Multiplier Progress", inline=False, value=(
                f"• Doubled Invites: `{done} / {h['cap']}`\n• 2X Bonus Invites Left: `{h['cap'] - done}`\n{bar(done, h['cap'])}"))
        embed.add_field(name="🎁 Your Total Reward Stats", inline=False, value=(
            f"• Real Invites: `{s['real']}`\n• 2X Bonus Invites: `+{s['bonus']}`\n• **Total Valid Invites:** `{s['real'] + s['bonus']}`"))
        embed.add_field(name="🎯 Server Event Goal", inline=False,
                        value=f"• Current Status: `Active` (ends <t:{int(h['until'])}:R>)" if h else "• Current Status: `No event`")
        return embed

    async def snapshot(self, guild):
        self.uses = {inv.code: (inv.uses or 0, inv.inviter.id if inv.inviter else None) for inv in await guild.invites()}

    async def start(self):
        if self.tracking or not self.guild_id:
            return
        guild = self.bot.get_guild(self.guild_id)
        if not guild:
            return log.error("Invite tracking is OFF: GUILD_ID does not match a server the bot is in.")
        try:
            await self.snapshot(guild)
        except discord.HTTPException as e:
            return log.error("Invite tracking is OFF (give the bot Manage Server): %s", e)
        self.data["joined"] = sorted({*self.data["joined"], *(str(m.id) for m in guild.members)})
        self.save()
        self.tracking = True

    async def on_join(self, member):
        if not self.tracking or member.guild.id != self.guild_id or member.bot:
            return
        before = self.uses
        await self.snapshot(member.guild)
        by = next((inviter for code, (n, inviter) in self.uses.items() if n > before.get(code, (0, None))[0]), None)
        rejoin = str(member.id) in self.data["joined"]
        if not rejoin:
            self.data["joined"].append(str(member.id))
        self.save()
        if not by or by == member.id:
            return
        inviter = self.bot.get_user(by) or await self.bot.fetch_user(by)
        if inviter.bot:
            return
        name, uid = f"**{member.name}**", str(by)
        guard = f"{BRAND} Anti-Abuse Security Guard"
        if rejoin:
            embed = self.card("ℹ️ Invite Notice: Re-join Detected", (
                f"Hello {inviter.mention},\n\n{name} joined using your invite link, but previously joined this server.\n\n"
                "**Re-joins do not qualify for referral rewards or 2X bonus multipliers.**"), "warn", guard)
        elif time.time() - member.created_at.timestamp() < MIN_AGE:
            embed = self.card("ℹ️ Invite Not Counted",
                              f"{name} joined with your link, but the account is less than 7 days old.", "warn", guard)
        else:
            s, h = self.stats(uid), self.happy()
            s["real"] += 1
            doubled = bool(h) and h["done"].get(uid, 0) < h["cap"]
            if doubled:
                s["bonus"] += 1
                h["done"][uid] = h["done"].get(uid, 0) + 1
            self.save()
            text = f"Great job, {inviter.mention}!\n{name} just joined using your invite link!"
            if doubled:
                text += "\nBecause the **2X Event** is active, this invite was **DOUBLED**! 🚀"
            embed = self.add_progress(self.card("🎉 2X Multiplier Bonus Activated!" if doubled else "📨 New Invite!", text, "ok"), uid)
        self.dm_times = [t for t in self.dm_times if time.time() - t < 3600]
        if len(self.dm_times) < DM_CAP:
            self.dm_times.append(time.time())
            await self.f.dm(by, embed)
        await self.publish(embed)

    async def show_invites(self, i):
        embed = self.card("📊 Your Invite Progress", f"{i.user.mention}, here is your live progress.")
        await i.response.send_message(embed=self.add_progress(embed, str(i.user.id)), ephemeral=True)

    # ---------------- admin commands ----------------
    async def happyhour(self, hours, cap):
        if hours <= 0:
            self.data["happy"] = None
            self.save()
            return "Happy hour ended."
        self.data["happy"] = {"until": time.time() + hours * 3600, "cap": cap, "done": {}}
        self.save()
        text = f"Every invite counts **2X** until <t:{int(self.data['happy']['until'])}:f> (up to {cap} doubled invites per user)."
        await self.publish(self.card("🎉 Happy Hour is Live!", text, "ok"))
        return text

    def check_plan(self, plan):
        if not self.f.core.get_node(plan["node"]):
            raise Fail("Node not found.")
        if plan["os"] not in [o["value"] for o in self.f.core.OS_OPTIONS]:
            raise Fail("Pick an OS from the list.")

    def make_code(self, plan, uses, hours):
        self.check_plan(plan)
        code = f"NOVA-{secrets.token_hex(4).upper()}"
        self.data["codes"][code] = {**plan, "max": uses, "until": time.time() + hours * 3600, "used": []}
        self.save()
        return code

    async def createcode(self, plan, uses, hours):
        code = self.make_code(plan, uses, hours)
        c = self.data["codes"][code]
        return f"Code: `{code}`\nPlan: **{c['name']}** · {uses} uses · expires <t:{int(c['until'])}:R>\nUsers redeem it with `/redeem`."

    def drop_embed(self, code, c, status=None):
        text = (f"{status}\n\n~~`{code}`~~" if status else
                f"**The first eligible member to claim wins a free VPS.**\n## `{code}`\nClaim it with `/redeem`")
        embed = card(f"🎁 {BRAND} VPS Giveaway", text, "warn" if status else "info")
        embed.add_field(name="Plan", value=c["name"])
        embed.add_field(name="Specifications", value=f"{c['cpu']} vCPU · {c['ram']} GB RAM · {c['disk']} GB Disk")
        embed.add_field(name="Validity", value=f"{c['days']} days" if c["days"] else "Standard")
        embed.add_field(name="Code expires", value=f"<t:{int(c['until'])}:R>")
        embed.add_field(name="Eligibility", value=f"Not open to members with <@&{BLOCKED_ROLE}>")
        return embed

    async def codedrop(self, channel, plan, hours):
        code = self.make_code(plan, 1, hours)
        c = self.data["codes"][code]
        c["giveaway"] = True  # set before posting, so the role rule applies at once
        message = await channel.send(embed=self.drop_embed(code, c))
        c["drop"] = {"channel": channel.id, "message": message.id}
        self.save()
        return f"One-time code dropped in {channel.mention}."

    async def update_drop(self, code, c, status=None):
        if not c.get("drop"):
            return
        try:
            channel = await self.channel(c["drop"]["channel"])
            message = await channel.fetch_message(c["drop"]["message"])
            await message.edit(embed=self.drop_embed(code, c, status))
        except Exception as e:
            log.error("Code drop: %s", e)

    async def deletecode(self, code):
        code = code.strip().upper()
        if code not in self.data["codes"]:
            raise Fail("Code not found.")
        del self.data["codes"][code]
        self.save()
        return f"Code `{code}` deleted."

    async def setchannel(self, channel):
        self.data["activity"] = channel.id
        self.save()
        return f"Public activity will be posted in {channel.mention}."

    async def livestatus(self, channel):
        self.data["status"] = {"channel": channel.id, "message": None}
        self.save()
        await self.update_status()
        return f"Live node status is shown in {channel.mention} and updates every minute."

    async def update_status(self):
        status = self.data["status"]
        if not status:
            return
        try:
            nodes = await self.f.node_list()
            text = "\n".join(f"{'🟢' if up else '🔴'} **{n['name']}** · {'online' if up else 'offline'}" for n, up in nodes)
            embed = card("🌐 Live Node Status", f"{text}\n\nUpdated <t:{int(time.time())}:R>")
            channel = await self.channel(status["channel"])
            if status["message"]:
                try:
                    message = await channel.fetch_message(status["message"])
                    return await message.edit(embed=embed)
                except discord.NotFound:
                    pass
            status["message"] = (await channel.send(embed=embed)).id
            self.save()
        except Exception as e:
            log.error("Live status: %s", e)

    # ---------------- redeem ----------------
    async def redeem(self, i, code):
        await i.response.defer(ephemeral=True, thinking=True)
        c, uid = self.data["codes"].get(code), str(i.user.id)
        blocked = any(r.id == BLOCKED_ROLE for r in getattr(i.user, "roles", []))
        fail = ("Invalid code." if not c else
                "This code has expired." if c["until"] < time.time() else
                f"You are not eligible for this giveaway because you have the <@&{BLOCKED_ROLE}> role." if c.get("giveaway") and blocked else
                "You have already used this code." if uid in c["used"] else
                "This code is fully used." if len(c["used"]) >= c["max"] else
                "Your previous request is still running." if uid in self.busy else None)
        if fail:
            return await i.followup.send(embed=card("Redeem Failed", fail, "error"), ephemeral=True)
        self.busy.add(uid)
        c["used"].append(uid)  # reserve before any waiting
        self.save()
        try:
            await self.update_drop(code, c, f"## ⏳ Being claimed by {i.user.mention}...")
            await i.edit_original_response(embed=card("⏳ Creating your VPS", "Deploying your server. This can take a few minutes..."))
            v = await self.f.deploy(i.user, c["node"], c["os"], c["ram"], c["cpu"], c["disk"], c["days"])
        except Exception as e:
            c["used"].remove(uid)
            self.save()
            await self.update_drop(code, c)
            log.error("Redeem: %s", e)
            reason = str(e) if isinstance(e, Fail) else "Your server could not be created."
            await self.f.dm(uid, card("Redeem Failed", f"{reason} Please contact staff.", "error"))
            try:
                await i.followup.send(embed=card("Redeem Failed", f"{reason} Please contact staff.", "error"), ephemeral=True)
            except discord.HTTPException:
                pass
            return
        finally:
            self.busy.discard(uid)
        # the VPS exists now, so the code stays used even if a message below fails
        await self.update_drop(code, c, f"## ✅ This code has been redeemed by {i.user.mention} (**{i.user.name}**)")
        await self.publish(card("🎁 Code Redeemed",
                                f"{i.user.mention} received a **{c['name']}** VPS. {c['max'] - len(c['used'])} uses left.", "ok"))
        note, extra = await self.f.send_details(i.user, v)
        try:
            await i.followup.send(embeds=[card("✅ VPS Ready", note, "ok"), *extra], ephemeral=True)
        except discord.HTTPException as e:
            log.warning("Redeem reply: %s", e)
