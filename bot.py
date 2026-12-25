import os, json, time, asyncio, aiohttp, discord
from discord.ext import commands, tasks
from dotenv import load_dotenv

load_dotenv()
AI_ON = bool(os.environ.get("AI_API_KEY"))
GUILD = discord.Object(int(os.environ["GUILD_ID"]))
STAFF = int(os.environ["STAFF_ROLE_ID"])
ADMIN = int(os.environ["MAIN_ADMIN_ID"])
CATEGORY = int(os.environ["TICKET_CATEGORY_ID"])
CATS = {
    "Purchase VPS": ("🛒", "VPS plans and orders"),
    "Account Issue": ("❗", "Login, suspension or account problems"),
    "Report Bug": ("🐞", "Report node glitches, errors, or service defects"),
    "Technical Questions": ("💻", "Setup, server and code help"),
    "General Support": ("⚙️", "Any other help"),
    "General Question": ("ℹ️", "Questions about NovaNodes"),
    "Claim Giveaway Reward": ("🎁", "Share your giveaway proof"),
}
DB = json.load(open("tickets.json")) if os.path.exists("tickets.json") else {"n": 0, "t": {}, "points": {}}
T, busy = DB["t"], set()
G, R, B, X = (discord.ButtonStyle.success, discord.ButtonStyle.danger,
              discord.ButtonStyle.primary, discord.ButtonStyle.secondary)

def save():
    with open("tickets.json", "w") as f: json.dump(DB, f)

def view(*items):
    v = discord.ui.View(timeout=None)
    for cid, label, emoji, style in items:
        v.add_item(discord.ui.Button(custom_id=cid, label=label, emoji=emoji, style=style))
    return v

CLOSE = ("close", "Close Ticket", "🔒", R)
def embed(title, text, color=0x2ecc71):
    return discord.Embed(title=title, description=text, color=color)

def is_staff(m):
    return m.id == ADMIN or m.guild_permissions.administrator or any(r.id == STAFF for r in m.roles)

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)

async def staff_visible(ch, on):
    role = ch.guild.get_role(STAFF)
    await ch.set_permissions(role, view_channel=on, send_messages=on)

async def ask_ai(ch, t):
    if not AI_ON:
        t["ai"] = False
        save()
        return await ch.send(f"<@&{STAFF}> AI abhi band hai, staff jald reply karega.")
    if ch.id in busy: return
    busy.add(ch.id)
    owner = await ch.guild.fetch_member(t["owner"])
    try:
        await ch.set_permissions(owner, view_channel=True, send_messages=False)
        kb = open("knowledge.txt", encoding="utf-8").read()
        msgs = [{"role": "system", "content":
            "You are Eon, the AI support agent of NovaNodes. Reply in the user's language, briefly. "
            "Use only the facts below. You cannot unsuspend, refund or change anything, and never claim you did; "
            "say staff must check it.\n\n" + kb},
            {"role": "user", "content": f"[{t['cat']}] {t['desc']}"}]
        async for m in ch.history(limit=15):
            if m.content:
                msgs.insert(2, {"role": "assistant" if m.author == bot.user else "user", "content": m.content})
        async with ch.typing(), aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
            async with s.post(os.environ["AI_BASE_URL"] + "/chat/completions",
                    headers={"Authorization": "Bearer " + os.environ["AI_API_KEY"]},
                    json={"model": os.environ["AI_MODEL"], "messages": msgs}) as r:
                r.raise_for_status()
                answer = (await r.json())["choices"][0]["message"]["content"]
        if t["ai"]:
            await ch.send(answer[:2000], allowed_mentions=discord.AllowedMentions.none())
    except Exception as e:
        print("AI error:", e)
        await ch.send(f"Eon abhi reply nahi kar paa raha. <@&{STAFF}> please help.")
    finally:
        t.update(last=time.time(), warned=False)
        save()
        busy.discard(ch.id)
        if str(ch.id) in T:
            await ch.set_permissions(owner, view_channel=True, send_messages=True, attach_files=True)

class Details(discord.ui.Modal, title="Open a Ticket"):
    desc = discord.ui.TextInput(label="Apni problem batao", style=discord.TextStyle.paragraph, max_length=1000)
    def __init__(self, cat):
        super().__init__()
        self.cat = cat

    async def on_submit(self, i):
        await i.response.defer(ephemeral=True, thinking=True)
        g, u = i.guild, i.user
        if any(t["owner"] == u.id for t in T.values()):
            return await i.followup.send("Tumhara ek ticket pehle se open hai.", ephemeral=True)
        DB["n"] += 1
        num = DB["n"]
        P = discord.PermissionOverwrite
        yes = P(view_channel=True, send_messages=True, attach_files=True)
        ow = {g.default_role: P(view_channel=False), u: yes, g.get_role(STAFF): yes,
              g.me: P(view_channel=True, send_messages=True, manage_channels=True)}
        try:
            ow[await g.fetch_member(ADMIN)] = yes
        except discord.NotFound:
            print("MAIN_ADMIN_ID server mein nahi mila")
        ch = await g.create_text_channel(f"ticket-{u.name}-{num}", category=g.get_channel(CATEGORY), overwrites=ow)
        t = T[str(ch.id)] = dict(owner=u.id, cat=self.cat, desc=str(self.desc), handler=None, ai=True,
                                 no_close=False, last=time.time(), warned=False)
        save()
        emoji, focus = CATS[self.cat]
        e = embed(f"{emoji} {self.cat}", f"Hello {u.mention}, thanks for reaching out! 👋\n\n"
                  f"> **Category Focus:** *{focus}*\n> " + ("Our AI support specialist **Eon** is monitoring this channel." if AI_ON else "Our staff will help you here."))
        e.set_author(name=f"Support Ticket • #{num}")
        for name, val in [("👤 Creator", u.mention), ("🏷️ Ticket ID", f"`#{num}`"), ("🤖 AI Agent", "`🟢 Eon Online`" if AI_ON else "`🔴 Eon Offline`"),
                ("📝 Opening Case Description", str(self.desc)),
                ("🔒 Channel Status", "⏳ **Locked for AI Analysis** until Eon replies." if AI_ON else "🔓 Staff ke reply ka wait karein."),
                ("💡 Fast Resolution Tips", "• Error logs in ``` code blocks\n• Screenshots attach karo")]:
            e.add_field(name=name, value=val, inline=False)
        await ch.send(u.mention, embed=e, view=view(CLOSE))
        await i.followup.send(f"Ticket ban gaya: {ch.mention}", ephemeral=True)
        await ask_ai(ch, t)

async def close(ch, by):
    t = T.pop(str(ch.id), None)
    if not t: return
    if t["handler"]:
        k = str(t["handler"])
        DB["points"][k] = DB["points"].get(k, 0) + 1
    save()
    await ch.send(f"🔒 Ticket closed by {by}. 5 second mein delete hoga.")
    await asyncio.sleep(5)
    await ch.delete()

async def release(ch, t):
    if t["handler"] not in (None, ADMIN):
        old = await ch.guild.fetch_member(t["handler"])
        await ch.set_permissions(old, overwrite=None)
    t.update(handler=None, last=time.time())
    await staff_visible(ch, True)
    save()

async def take(ch, m, t):
    if t["handler"]: await release(ch, t)
    t.update(handler=m.id, ai=False, staff_last=time.time(), queued=False, asked=False)
    save()
    await ch.set_permissions(m, view_channel=True, send_messages=True, attach_files=True)
    await staff_visible(ch, False)
    await ch.send(embed=embed("✅ Ticket Handled by Staff", f"🙋 {m.mention} has taken over this ticket.\n\n"
        "• Automated AI responses are now paused."),
        view=view(("transfer", "Transfer Ticket", "🔄", X), ("ai", "Continue with AI", "➕", X), CLOSE))

async def queue_notice(ch, who):
    await ch.send(f"<@&{STAFF}>", embed=embed("⏳ Ticket Available for Takeover",
        f"{who}\n\n• Shared staff visibility has been restored.", 0xf1c40f),
        view=view(("take", "Take Over Ticket", "✋", B), CLOSE))

@bot.listen()
async def on_interaction(i):
    if i.type != discord.InteractionType.component: return
    cid = i.data["custom_id"]
    if cid == "panel":
        return await i.response.send_modal(Details(i.data["values"][0]))
    t = T.get(str(i.channel_id))
    if not t or cid not in ("close", "take", "transfer", "ai", "resume", "ping"): return
    owner, staff = i.user.id == t["owner"], is_staff(i.user)
    allowed = owner or staff if cid == "close" else owner if cid in ("resume", "ping") else staff
    if not allowed:
        return await i.response.send_message("Ye button tumhare liye nahi hai.", ephemeral=True)
    await i.response.defer()
    ch = i.channel
    if cid == "close": await close(ch, i.user.mention)
    elif cid == "take": await take(ch, i.user, t)
    elif cid == "transfer":
        await release(ch, t)
        await queue_notice(ch, f"{i.user.mention} ne ticket transfer kiya hai.")
    elif cid in ("ai", "resume"):
        await release(ch, t)
        t["ai"] = True
        if AI_ON: await ch.send("🤖 Eon is back.")
        await ask_ai(ch, t)
    else:
        await staff_visible(ch, True)
        await ch.send(f"🔔 <@&{STAFF}> user wait kar raha hai.")

@bot.event
async def on_message(m):
    t = T.get(str(m.channel.id))
    if not t or m.author.bot: return
    t.update(last=time.time(), warned=False)
    if m.author.id != t["owner"] and is_staff(m.author):
        if not t["handler"]: await take(m.channel, m.author, t)
        elif t["handler"] == m.author.id: t.update(staff_last=time.time(), queued=False, asked=False)
    elif t["ai"]:
        await ask_ai(m.channel, t)
    save()

@tasks.loop(seconds=30)
async def watcher():
    for cid, t in list(T.items()):
        try:
            ch = bot.get_channel(int(cid))
            if not ch:
                T.pop(cid, None); save(); continue
            now = time.time()
            if t["handler"]:
                idle = now - t["staff_last"]
                if idle >= 1200 and not t["queued"]:
                    t["queued"] = True
                    await staff_visible(ch, True)
                    await queue_notice(ch, f"<@{t['handler']}> has been inactive for **20 minutes**.")
                if idle >= 1500 and not t["asked"]:
                    t["asked"] = True
                    await ch.send(f"<@{t['owner']}>", embed=embed("⏰ Staff Inactivity — Need Immediate Assistance?",
                        "Staff 25 minutes se quiet hai. AI se continue karein ya team ko ping karein?"),
                        view=view(("resume", "Resume with AI Assistant", "🤖", G), ("ping", "Keep Waiting & Ping Team", "🔔", X)))
                save()
            elif t["ai"] and not t["no_close"] and cid not in map(str, busy):
                idle = now - t["last"]
                if idle >= 900: await close(ch, "auto-close")
                elif idle >= 780 and not t["warned"]:
                    t["warned"] = True; save()
                    await ch.send(f"<@{t['owner']}> ⏰ **Inactivity Reminder** — ticket **2 minutes** mein close and delete hoga. Reply karo!")
        except Exception as e:
            print("watcher:", e)

@bot.tree.command(description="Ticket panel bhejo", guild=GUILD)
async def panel(i: discord.Interaction):
    if i.user.id != ADMIN and not i.user.guild_permissions.administrator:
        return await i.response.send_message("Allowed nahi.", ephemeral=True)
    e = embed("🎫 Ticket System", "Please select a category below to create a ticket:\n\n" +
              "\n".join(f"{em} **{n}**" for n, (em, _) in CATS.items()), 0x5865f2)
    e.set_image(url="attachment://banner.png")
    e.set_footer(text="NovaNodes | The Premium Freemium • Ticket System")
    v = discord.ui.View(timeout=None)
    v.add_item(discord.ui.Select(custom_id="panel", placeholder="Select a ticket category...",
        options=[discord.SelectOption(label=n, emoji=em) for n, (em, _) in CATS.items()]))
    await i.response.send_message("Panel bhej diya.", ephemeral=True)
    await i.channel.send(embed=e, view=v, file=discord.File("banner.png"))

@bot.tree.command(name="close", description="Ticket band karo", guild=GUILD)
async def close_cmd(i: discord.Interaction):
    t = T.get(str(i.channel_id))
    if not t or not (i.user.id == t["owner"] or is_staff(i.user)):
        return await i.response.send_message("Allowed nahi.", ephemeral=True)
    await i.response.send_message("Closing...", ephemeral=True)
    await close(i.channel, i.user.mention)

@bot.tree.command(description="Is ticket ka auto-close band karo", guild=GUILD)
async def no_auto_close(i: discord.Interaction):
    t = T.get(str(i.channel_id))
    if not t or not (i.user.id == t["owner"] or is_staff(i.user)):
        return await i.response.send_message("Allowed nahi.", ephemeral=True)
    t["no_close"] = True; save()
    await i.response.send_message(embed=embed("🛡️ Auto-Close Protection Enabled",
        f"• Inactivity timers paused.\n• Ticket `/close` tak open rahega.\n• Set by {i.user.mention}."))

@bot.event
async def setup_hook():
    await bot.tree.sync(guild=GUILD)
    watcher.start()

@watcher.before_loop
async def wait(): await bot.wait_until_ready()

bot.run(os.environ["DISCORD_TOKEN"])
