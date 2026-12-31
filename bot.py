#!/usr/bin/env python3
"""
Lab Bot — Discord bot for "TikTok Live & Streamer Growth Lab"

Features:
  1. Reaction roles in #grab-your-roles
     - React on the menu message -> get the role. Remove the reaction -> lose the role.
     - Time zones: EST / CST / MST / PST
     - Focus:      Battles / Gaming / TikTok Shop / Just Chatting
  2. TikTok live notifications
     - Members register their TikTok with:  !addtiktok @YourHandle
     - The bot watches those handles; when one goes live it posts an alert
       in #going-live-now with the live link.
     - Uses the unofficial TikTokLive library; if it is not installed or
       TikTok blocks a check, the rest of the bot keeps working.
  3. Mod-log receipts
     - Watches chat for flagged hate/slur words and copies the message into
       the private #mod-log channel (who, where, when, full text), so there
       is proof for a ban even if the message is deleted or edited away.
     - Also logs flagged messages that get deleted or edited.
  4. Rules post
     - !rules (owner/mods only) posts the server rules as a bot embed in
       #rules, replacing any previous rules post by this bot.

Token comes from the DISCORD_TOKEN environment variable. Never put it in code.
Server objects are found by NAME (channel/role names), so no IDs to hard-code.
"""

import asyncio
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import discord
from discord.ext import tasks

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
HANDLES_PATH = BASE_DIR / "data" / "tiktok_handles.json"
STATE_PATH = BASE_DIR / "data" / "state.json"

# ---------------------------------------------------------------- config ----

def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default

def save_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")

CONFIG = load_json(CONFIG_PATH, {})

GUILD_NAME = CONFIG.get("guild_name", "TikTok Live & Streamer Growth Lab")
MENU_CHANNEL_ENDSWITH = CONFIG.get("menu_channel_endswith", "grab-your-roles")
LIVE_CHANNEL_ENDSWITH = CONFIG.get("live_channel_endswith", "going-live-now")
MODLOG_CHANNEL_ENDSWITH = CONFIG.get("modlog_channel_endswith", "mod-log")
RULES_CHANNEL_ENDSWITH = CONFIG.get("rules_channel_endswith", "rules")
COMMANDS_CHANNEL_ENDSWITH = CONFIG.get("commands_channel_endswith", "bot-commands")
TIKTOK_POLL_SECONDS = int(CONFIG.get("tiktok_poll_seconds", 180))

# ---------------------------------------------------------- reaction roles --

TIMEZONE_ROLES = {
    "🗽": "EST",
    "❄️": "CST",
    "🏔️": "MST",
    "🌴": "PST",
}
FOCUS_ROLES = {
    "⚔️": "Battles",
    "🎮": "Gaming",
    "🛒": "TikTok Shop",
    "💬": "Just Chatting",
}
ALL_REACTION_ROLES = {**TIMEZONE_ROLES, **FOCUS_ROLES}

MENU_TEXT = """🎭 **GRAB YOUR ROLES**

React below to pick your roles — react again to remove one. Your time zone role is what people use to line up battles with you, and your focus roles unlock who sees what you post about.

**🕐 TIME ZONE**
🗽 — EST
❄️ — CST
🏔️ — MST
🌴 — PST

**🎯 FOCUS**
⚔️ — Battles
🎮 — Gaming
🛒 — TikTok Shop
💬 — Just Chatting"""

# ------------------------------------------------------------------ bot -----

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.reactions = True

bot = discord.Client(intents=intents)

state = load_json(STATE_PATH, {})          # {"menu_message_id": int}
handles = load_json(HANDLES_PATH, {})      # {"discord_user_id": "tiktok_handle"}
live_now = set()                           # handles currently known to be live
last_alert_at = {}                         # handle -> epoch of last alert (anti-spam)
offline_streak = {}                        # handle -> consecutive not-live checks
ALERT_COOLDOWN_SECONDS = 1800              # min 30 min between alerts per handle


def find_channel(guild, name_endswith):
    for ch in guild.text_channels:
        if ch.name.endswith(name_endswith):
            return ch
    return None


def find_role(guild, name):
    return discord.utils.get(guild.roles, name=name)


async def ensure_menu(guild):
    """Post the reaction-role menu in #grab-your-roles if it is not there yet."""
    channel = find_channel(guild, MENU_CHANNEL_ENDSWITH)
    if channel is None:
        print(f"[menu] channel ending '{MENU_CHANNEL_ENDSWITH}' not found in {guild.name}")
        return

    menu_id = state.get("menu_message_id")
    message = None
    if menu_id:
        try:
            message = await channel.fetch_message(menu_id)
        except Exception:
            message = None
    if message is None:
        # Look for an existing menu posted by this bot before posting a new one.
        async for msg in channel.history(limit=50):
            if msg.author == bot.user and "GRAB YOUR ROLES" in msg.content:
                message = msg
                break
    if message is None:
        message = await channel.send(MENU_TEXT)
        print(f"[menu] posted new role menu in #{channel.name} ({message.id})")

    state["menu_message_id"] = message.id
    save_json(STATE_PATH, state)

    for emoji in ALL_REACTION_ROLES:
        try:
            await message.add_reaction(emoji)
        except Exception as e:
            print(f"[menu] could not add reaction {emoji}: {e}")



# --- Discord 429 backoff (2026-12-31) ---
# Render free shares an egress IP; Discord global-rate-limits it, so all
# three bots get 429s untouched. On any 429, go quiet 30 min: no replies,
# no alerts, no poking Discord, instead of feeding the block.
DISCORD_COOLDOWN_UNTIL = 0.0

def _in_cooldown():
    return time.time() < DISCORD_COOLDOWN_UNTIL

def _note_429(where):
    global DISCORD_COOLDOWN_UNTIL
    DISCORD_COOLDOWN_UNTIL = time.time() + 1800
    print(f"[bot] Discord 429 in {where}; quiet for 30 minutes", flush=True)

@bot.event
async def on_error(event, *args, **kwargs):
    import sys
    exc = sys.exc_info()[1]
    if isinstance(exc, discord.HTTPException) and exc.status == 429:
        _note_429(event)
        return
    raise exc

@bot.event
async def on_ready():
    print(f"[bot] logged in as {bot.user} ({bot.user.id})")
    for guild in bot.guilds:
        print(f"[bot] in server: {guild.name} ({guild.id})")
        if guild.name == GUILD_NAME:
            await ensure_menu(guild)
            await load_handles_from_discord(guild)
    if not tiktok_watch_loop.is_running():
        tiktok_watch_loop.start()


@bot.event
async def on_raw_reaction_add(payload):
    if payload.user_id == bot.user.id:
        return
    if payload.message_id != state.get("menu_message_id"):
        return
    role_name = ALL_REACTION_ROLES.get(str(payload.emoji))
    if not role_name:
        return
    guild = bot.get_guild(payload.guild_id)
    member = guild.get_member(payload.user_id) if guild else None
    role = find_role(guild, role_name) if guild else None
    if member and role:
        try:
            await member.add_roles(role, reason="Reaction role (grab-your-roles)")
            print(f"[roles] +{role_name} -> {member}")
        except Exception as e:
            print(f"[roles] FAILED +{role_name} -> {member}: {e} "
                  f"(bot role must sit ABOVE '{role_name}' in the role list)")


@bot.event
async def on_raw_reaction_remove(payload):
    if payload.message_id != state.get("menu_message_id"):
        return
    role_name = ALL_REACTION_ROLES.get(str(payload.emoji))
    if not role_name:
        return
    guild = bot.get_guild(payload.guild_id)
    if guild is None:
        return
    member = guild.get_member(payload.user_id)
    role = find_role(guild, role_name)
    if member and role:
        try:
            await member.remove_roles(role, reason="Reaction role removed (grab-your-roles)")
            print(f"[roles] -{role_name} -> {member}")
        except Exception as e:
            print(f"[roles] FAILED -{role_name} -> {member}: {e}")



# ------------------------------------------- persistent handle storage ----
# The watched-handle list lives in a bot message in the private
# #bot-commands channel (the "fridge note"), so it survives restarts on
# hosts with ephemeral disks (Render free). The local JSON file is only a
# cache/fallback.

HANDLES_MARKER = "JARVIS_TIKTOK_HANDLES_DO_NOT_DELETE"
_handles_msg_id = None


def _handles_note_text():
    return ("📌 **TikTok watch list** (JARVIS reads this on startup — "
            "don't delete this message)\n"
            f"`{HANDLES_MARKER}`\n```json\n{json.dumps(handles)}\n```")


async def _find_handles_message(guild):
    global _handles_msg_id
    channel = find_channel(guild, COMMANDS_CHANNEL_ENDSWITH)
    if channel is None:
        return None, None
    if _handles_msg_id:
        try:
            return channel, await channel.fetch_message(_handles_msg_id)
        except Exception:
            _handles_msg_id = None
    async for msg in channel.history(limit=50):
        if msg.author == bot.user and HANDLES_MARKER in msg.content:
            _handles_msg_id = msg.id
            return channel, msg
    return channel, None


async def load_handles_from_discord(guild):
    """Merge the fridge-note list into memory on startup."""
    try:
        channel, msg = await _find_handles_message(guild)
        if msg is None:
            if handles:
                await save_handles_to_discord(guild)
            return
        m = re.search(r"```json\s*(\{.*?\})\s*```", msg.content, re.S)
        if m:
            stored = json.loads(m.group(1))
            if isinstance(stored, dict):
                handles.update({str(k): str(v) for k, v in stored.items()})
                save_json(HANDLES_PATH, handles)
                print(f"[tiktok] loaded {len(handles)} handle(s) from Discord note")
    except Exception as e:
        print(f"[tiktok] could not load handles from Discord: {e}")


async def save_handles_to_discord(guild):
    """Write the current list to the fridge note (create it if needed)."""
    global _handles_msg_id
    try:
        channel, msg = await _find_handles_message(guild)
        if channel is None:
            print("[tiktok] bot-commands channel not found; list kept in file only")
            return
        if msg is None:
            msg = await channel.send(_handles_note_text())
            _handles_msg_id = msg.id
            try:
                await msg.pin()
            except Exception:
                pass
        else:
            await msg.edit(content=_handles_note_text())
    except Exception as e:
        print(f"[tiktok] could not save handles to Discord: {e}")


# -------------------------------------------------- tiktok live watching ----

try:
    from TikTokLive import TikTokLiveClient
    TIKTOK_AVAILABLE = True
except Exception as e:
    print(f"[tiktok] TikTokLive not available ({e}); live notifications disabled")
    TIKTOK_AVAILABLE = False


def _make_tiktok_client(handle):
    """Create a TikTokLiveClient with the no_proxy env vars scrubbed.

    Some hosts (including this bot's test environment) set NO_PROXY with a
    bracketed IPv6 entry that httpx cannot parse, which makes client
    construction throw. httpx reads those variables only when the client is
    created, so scrub just NO_PROXY/no_proxy for the construction and
    restore them right after. The real http proxies stay in place.
    """
    proxy_keys = [k for k in os.environ if k.lower() == "no_proxy"]
    saved = {k: os.environ.pop(k) for k in proxy_keys}
    try:
        return TikTokLiveClient(unique_id=handle)
    finally:
        os.environ.update(saved)


async def check_handle_live(handle):
    """Return True/False if the handle is live, or None if the check failed."""
    if not TIKTOK_AVAILABLE:
        return None
    try:
        client = _make_tiktok_client(handle)
        is_live = client.is_live()
        if asyncio.iscoroutine(is_live):
            is_live = await is_live
        return bool(is_live)
    except Exception as e:
        print(f"[tiktok] check failed for {handle}: {e}")
        return None


@tasks.loop(seconds=TIKTOK_POLL_SECONDS)
async def tiktok_watch_loop():
    if _in_cooldown():
        return
    guild = discord.utils.get(bot.guilds, name=GUILD_NAME)
    if guild is None or not handles:
        return
    channel = find_channel(guild, LIVE_CHANNEL_ENDSWITH)
    if channel is None:
        return
    for user_id, handle in list(handles.items()):
        result = await check_handle_live(handle)
        if result is None:
            continue
        if result:
            offline_streak[handle] = 0
            if handle in live_now:
                continue
            if time.time() - last_alert_at.get(handle, 0) < ALERT_COOLDOWN_SECONDS:
                live_now.add(handle)  # already alerted recently; don't spam
                continue
            who = f"@{handle}"  # plain username, never ping anyone
            try:
                await channel.send(
                    f"🚀 {who} is **LIVE on TikTok** right now — go tap the screen and share!\n"
                    f"https://www.tiktok.com/@{handle}/live",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                live_now.add(handle)
                last_alert_at[handle] = time.time()
                print(f"[tiktok] LIVE alert posted for {handle}")
            except Exception as e:
                print(f"[tiktok] failed to post live alert for {handle}: {e}")
        elif handle in live_now:
            # TikTok checks flap; require 3 not-live checks in a row
            # before treating the live as over, so one bad check
            # doesn't trigger a repeat alert.
            offline_streak[handle] = offline_streak.get(handle, 0) + 1
            if offline_streak[handle] >= 3:
                live_now.discard(handle)
                offline_streak[handle] = 0
                print(f"[tiktok] {handle} is no longer live")


# ------------------------------------------------------------- mod-log ------

# Flagged hate/slur words. Matched on word boundaries after light leetspeak
# normalization, so "n1gger"-style spellings are caught too. This list is for
# moderation receipts only; add/remove words here as needed.
FLAGGED_WORDS = [
    "nigger", "nigga", "faggot", "fag", "retard", "retarded", "tranny",
    "kike", "spic", "wetback", "chink", "gook", "coon", "beaner",
    "raghead", "towelhead", "dyke", "homo", "queerbash", "shemale",
    "cripple", "mongoloid", "jap", "paki", "wop", "dago", "kraut",
    "redskin", "squaw", "halfbreed", "mulatto", "darkie", "pickaninny",
    "tar baby", "jungle bunny", "porch monkey", "sand nigger",
    "gas the jews", "kill yourself", "kys", "neck yourself",
    # Threats / harm toward others or self
    "kill them", "kill him", "kill her", "kill it", "kill you",
    "kill them all", "kill all of them", "i will kill", "i'll kill",
    "im gonna kill", "i'm gonna kill", "going to kill you",
    "gonna kill you", "murder you", "murder them", "shoot you",
    "shoot them", "shoot him", "shoot her", "stab you", "stab them",
    "beat you to death", "beat them to death", "hang them",
    "hang him", "hang her", "lynch them", "lynch him", "lynch her",
    "go die", "just die", "die already", "hope you die",
    "hope they die", "wish you were dead", "wish they were dead",
    "hang yourself", "slit your wrists", "cut yourself",
    "drink bleach", "eat bleach", "jump off a bridge",
    "off yourself", "unalive yourself", "end yourself",
    "rape you", "rape her", "rape him", "rape them",
    "i know where you live", "dox you", "doxx you",
    "swat you", "swatting you",
]
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s",
                       "7": "t", "@": "a", "$": "s", "!": "i"})
_FLAGGED_RE = re.compile(
    r"\b(" + "|".join(re.escape(w) for w in FLAGGED_WORDS) + r")\b",
    re.IGNORECASE,
)


def find_flagged(text):
    """Return the flagged word found in text, or None."""
    if not text:
        return None
    m = _FLAGGED_RE.search(text.translate(_LEET))
    return m.group(1).lower() if m else None


async def modlog(guild, title, message, extra=""):
    """Copy a flagged message into #mod-log as a receipt."""
    if guild is None:
        return
    channel = find_channel(guild, MODLOG_CHANNEL_ENDSWITH)
    if channel is None:
        print("[modlog] no channel ending 'mod-log' found; receipt skipped")
        return
    embed = discord.Embed(
        title=title,
        description=(message.content or "*(no text)*")[:4000],
        color=0xE74C3C,
        timestamp=datetime.now(timezone.utc),
    )
    embed.add_field(name="Who", value=f"{message.author.mention} ({message.author} · {message.author.id})", inline=False)
    embed.add_field(name="Where", value=f"{message.channel.mention} · [jump to message]({message.jump_url})", inline=False)
    if extra:
        embed.add_field(name="Note", value=extra, inline=False)
    try:
        await channel.send(embed=embed)
        print(f"[modlog] receipt saved for {message.author} in #{message.channel.name}")
    except Exception as e:
        print(f"[modlog] FAILED to save receipt: {e}")


@bot.event
async def on_message_delete(message):
    if message.author.bot or message.guild is None:
        return
    word = find_flagged(message.content)
    if word:
        await modlog(message.guild, "🗑️ Flagged message deleted", message,
                     extra=f"Flagged word: `{word}`. The original was deleted; this copy is the receipt.")


@bot.event
async def on_message_edit(before, after):
    if before.author.bot or before.guild is None or before.content == after.content:
        return
    word = find_flagged(before.content)
    if word and not find_flagged(after.content):
        await modlog(before.guild, "✏️ Flagged message edited away", before,
                     extra=f"Flagged word: `{word}`. Edited to: {(after.content or '*(empty)*')[:500]}")


# TikTok Lab rules (unchanged).
RULES_TEXT = """1. Be respectful to everyone.
2. Respect everyone no matter their race, sexual preference, religion, or political stance.
3. Keep chats on topic / USE THE RIGHT CHANNELS.
4. Listen to the mods.
5. No NSFW, no gore, no scams, no phishing."""

# Detail's Run rules (this server only).
DETAIL_RULES_TEXT = """1. Be respectful to everyone.
2. Respect everyone no matter their race, sexual preference, religion or political stance.
3. Keep chats on topic/use the right channels.
4. Listen to the mods.
5. No NSFW, no gore, no scams, no phishing.
6. Be respectful when in call with someone streaming.
7. No spam or self-promotion (server invites, advertisements, etc) without permission from a staff member."""


async def post_rules(guild):
    """Post (or replace) the rules embed in #rules."""
    channel = find_channel(guild, RULES_CHANNEL_ENDSWITH)
    if channel is None:
        return None
    async for msg in channel.history(limit=50):
        if msg.author == bot.user and msg.embeds and "Server Rules" in (msg.embeds[0].title or ""):
            try:
                await msg.delete()
            except Exception:
                pass
    rules_text = DETAIL_RULES_TEXT if guild.name == "Detail's Run" else RULES_TEXT
    embed = discord.Embed(title="📜 Server Rules", description=rules_text, color=0x00E5FF)
    embed.set_footer(text="Breaking the rules can get you muted or banned. Staff decision is final.")
    return await channel.send(embed=embed)


# ---------------------------------------------------------------- commands --

@bot.event
async def on_message(message):
    if message.author.bot:
        return
    if _in_cooldown():
        return

    # Mod-log receipt for flagged words (skip the mod-log channel itself).
    if message.guild and not message.channel.name.endswith(MODLOG_CHANNEL_ENDSWITH):
        word = find_flagged(message.content)
        if word:
            await modlog(message.guild, "🚩 Flagged message", message,
                         extra=f"Flagged word: `{word}`")

    content = message.content.strip()

    if content.lower() == "!rules":
        member = message.author
        is_staff = (
            message.guild and (
                member.id == message.guild.owner_id
                or member.guild_permissions.administrator
                or (discord.utils.get(member.roles, name="Lab Mods") is not None or discord.utils.get(member.roles, name="Mod") is not None)
            )
        )
        if not is_staff:
            return
        posted = await post_rules(message.guild)
        try:
            await message.delete()
        except Exception:
            pass
        if posted:
            print(f"[rules] rules embed posted in #{posted.channel.name}")
        return

    if content.lower().startswith("!addtiktok"):
        parts = content.split()
        if len(parts) != 2:
            await message.reply("Usage: `!addtiktok @YourTikTokHandle`")
            return
        handle = parts[1].lstrip("@").strip()
        handles[str(message.author.id)] = handle
        save_json(HANDLES_PATH, handles)
        if message.guild:
            await save_handles_to_discord(message.guild)
        await message.reply(
            f"✅ Got it — I'll watch **@{handle}** and post in the going-live channel when you start a TikTok Live."
        )
        print(f"[tiktok] registered {message.author} -> @{handle}")

    elif content.lower().startswith("!removetiktok"):
        parts = content.split()
        if len(parts) == 2:
            # !removetiktok @handle — staff can remove anyone by handle.
            target = parts[1].lstrip("@").strip().lower()
            member = message.author
            is_staff = (
                message.guild and (
                    member.id == message.guild.owner_id
                    or member.guild_permissions.administrator
                    or (discord.utils.get(member.roles, name="Lab Mods") is not None or discord.utils.get(member.roles, name="Mod") is not None)
                )
            )
            removed = [uid for uid, h in handles.items() if h.lower() == target]
            if removed and (is_staff or str(message.author.id) in removed):
                for uid in removed:
                    handles.pop(uid, None)
                live_now.discard(target)
                save_json(HANDLES_PATH, handles)
                if message.guild:
                    await save_handles_to_discord(message.guild)
                await message.reply(f"✅ Removed **@{target}** — I won't watch that TikTok anymore.")
            elif removed:
                await message.reply("Only staff can remove someone else's TikTok. Use `!removetiktok` with nothing after it to remove your own.")
            else:
                await message.reply(f"**@{target}** isn't on the watch list.")
        elif handles.pop(str(message.author.id), None):
            save_json(HANDLES_PATH, handles)
            if message.guild:
                await save_handles_to_discord(message.guild)
            await message.reply("✅ Removed — I won't watch your TikTok anymore.")
        else:
            await message.reply("You don't have a TikTok handle registered.")

    elif content.lower().startswith("!tiktoklist"):
        if not handles:
            await message.reply("Nobody has registered a TikTok handle yet. Use `!addtiktok @YourHandle`.")
            return
        lines = []
        for uid, h in handles.items():
            member = message.guild.get_member(int(uid))
            name = member.display_name if member else uid
            lines.append(f"• {name} → @{h}")
        await message.reply("**Watched TikTok handles:**\n" + "\n".join(lines))



async def _loop_429_handler(exc):
    if isinstance(exc, discord.HTTPException) and exc.status == 429:
        _note_429('watch loop')
        return
    raise exc

@tiktok_watch_loop.error
async def _tiktok_watch_loop_error(exc):
    await _loop_429_handler(exc)

# ------------------------------------------------------------- keep-alive ---
# Free web hosts (Render) require the service to listen on $PORT and will
# sleep it when idle; an external pinger (e.g. UptimeRobot) hitting this
# tiny HTTP endpoint keeps the bot awake. Only starts when PORT is set, so
# local/PC runs are unaffected.

def _start_keep_alive():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_HEAD(self):
            self.send_response(200)
            self.end_headers()

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"JARVIS bot is running.")

        def log_message(self, *args):
            pass

    port = int(os.environ["PORT"])
    server = HTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"[keep-alive] listening on port {port}")


def main():
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        raise SystemExit("DISCORD_TOKEN environment variable is not set.")
    if os.environ.get("PORT"):
        _start_keep_alive()
    try:
        bot.run(token)
    except discord.HTTPException as e:
        if e.status != 429:
            raise
        print("[bot] Discord 429 at login; waiting 30 minutes before exit "
              "so we stop poking it", flush=True)
        time.sleep(1800)
        raise SystemExit("Discord 429 cooldown done; restarting for one retry")


if __name__ == "__main__":
    main()
