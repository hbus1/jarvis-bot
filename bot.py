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

Token comes from the DISCORD_TOKEN environment variable. Never put it in code.
Server objects are found by NAME (channel/role names), so no IDs to hard-code.
"""

import asyncio
import json
import os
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


@bot.event
async def on_ready():
    print(f"[bot] logged in as {bot.user} ({bot.user.id})")
    for guild in bot.guilds:
        print(f"[bot] in server: {guild.name} ({guild.id})")
        if guild.name == GUILD_NAME:
            await ensure_menu(guild)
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
        if result and handle not in live_now:
            live_now.add(handle)
            member = guild.get_member(int(user_id))
            who = member.mention if member else f"@{handle}"
            try:
                await channel.send(
                    f"🚀 {who} is **LIVE on TikTok** right now — go tap the screen and share!\n"
                    f"https://www.tiktok.com/@{handle}/live"
                )
                print(f"[tiktok] LIVE alert posted for {handle}")
            except Exception as e:
                print(f"[tiktok] failed to post live alert for {handle}: {e}")
        elif not result and handle in live_now:
            live_now.discard(handle)
            print(f"[tiktok] {handle} is no longer live")


# ---------------------------------------------------------------- commands --

@bot.event
async def on_message(message):
    if message.author.bot:
        return
    content = message.content.strip()

    if content.lower().startswith("!addtiktok"):
        parts = content.split()
        if len(parts) != 2:
            await message.reply("Usage: `!addtiktok @YourTikTokHandle`")
            return
        handle = parts[1].lstrip("@").strip()
        handles[str(message.author.id)] = handle
        save_json(HANDLES_PATH, handles)
        await message.reply(
            f"✅ Got it — I'll watch **@{handle}** and post in the going-live channel when you start a TikTok Live."
        )
        print(f"[tiktok] registered {message.author} -> @{handle}")

    elif content.lower().startswith("!removetiktok"):
        if handles.pop(str(message.author.id), None):
            save_json(HANDLES_PATH, handles)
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


# ------------------------------------------------------------- keep-alive ---
# Free web hosts (Render) require the service to listen on $PORT and will
# sleep it when idle; an external pinger (e.g. UptimeRobot) hitting this
# tiny HTTP endpoint keeps the bot awake. Only starts when PORT is set, so
# local/PC runs are unaffected.

def _start_keep_alive():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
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
    bot.run(token)


if __name__ == "__main__":
    main()
