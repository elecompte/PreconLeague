"""Guild-only Discord commands for the Precon League. No user tokens."""
import asyncio
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import closing
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler

import discord
from discord import app_commands

LOG = logging.getLogger("league.bot")
DB = os.getenv("DB_PATH", "/data/league.db")
ENDPOINT = "https://api.convoke.games/api/game/create-game"
COOLDOWN = 120

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class LeagueError(Exception):
    pass

def reserve_game(discord_id, requested_week, interaction_id):
    """Validate membership and reserve a single launch before any network call."""
    with closing(sqlite3.connect(DB, timeout=10)) as c, c:
        c.row_factory = sqlite3.Row
        c.execute("BEGIN IMMEDIATE")
        rows = c.execute("SELECT p.id,p.name,d.discord_id FROM players p LEFT JOIN discord_profiles d ON d.player_id=p.id WHERE p.active=1 ORDER BY p.id").fetchall()
        if str(discord_id) not in {r["discord_id"] for r in rows}:
            raise LeagueError("Only active league players with linked Discord accounts can start games. Link yours at https://league.lecompte.us/.")
        if len(rows) != 4 or any(not re.fullmatch(r"[0-9]{15,22}", r["discord_id"] or "") for r in rows):
            raise LeagueError("All four active league players must link their Discord profiles first.")
        settings = json.loads(c.execute("SELECT data FROM settings WHERE id=1").fetchone()[0])
        last_week = c.execute("SELECT MAX(week) FROM (SELECT week FROM games UNION ALL SELECT week FROM upgrades)").fetchone()[0] or 1
        week = requested_week if requested_week is not None else last_week
        if not 1 <= week <= settings["weeks"]:
            raise LeagueError(f"Choose a week between 1 and {settings['weeks']}.")
        c.execute("CREATE TABLE IF NOT EXISTS discord_game_launches (interaction_id TEXT PRIMARY KEY, created INTEGER NOT NULL, game_id TEXT, url TEXT)")
        now = int(time.time())
        if c.execute("SELECT 1 FROM discord_game_launches WHERE interaction_id=? OR created>?", (str(interaction_id), now-COOLDOWN)).fetchone():
            raise LeagueError("A table was requested recently. Check the channel for its link before trying again in two minutes.")
        c.execute("INSERT INTO discord_game_launches (interaction_id,created) VALUES (?,?)", (str(interaction_id), now))
        return week, [r["discord_id"] for r in rows]

def create_table(week, key, password=""):
    payload = {"name": f"Precon League – Week {week}", "isPublic": False, "seatLimit": 4}
    if password:
        payload["password"] = password
    req = Request(ENDPOINT, data=json.dumps(payload).encode(), headers={
        "x-api-key": key, "Content-Type": "application/json",
        "Accept": "application/json", "User-Agent": "PreconLeague/1.0"
    }, method="POST")
    # Never automatically retry a create request: a timeout may still have created a room.
    with build_opener(NoRedirect()).open(req, timeout=15) as response:
        if response.status != 201:
            raise LeagueError("Convoke did not confirm table creation.")
        data = json.loads(response.read(1024*1024))
    url = data.get("url")
    game_id = data.get("id")
    if not isinstance(url, str) or not isinstance(game_id, (str, int)) or not game_id:
        raise LeagueError("Convoke returned an incomplete table response.")
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ("convoke.games", "www.convoke.games") or parsed.username or parsed.password or parsed.port not in (None,443):
        raise LeagueError("Convoke returned an unexpected link.")
    return str(game_id), url

def save_launch(interaction_id, game_id, url):
    with closing(sqlite3.connect(DB, timeout=10)) as c,c:
        c.execute("UPDATE discord_game_launches SET game_id=?,url=? WHERE interaction_id=?", (game_id,url,str(interaction_id)))

def run():
    token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    key = os.getenv("CONVOKE_API_KEY", "").strip()
    guild_id = os.getenv("DISCORD_GUILD_ID", "").strip()
    channel_id = os.getenv("DISCORD_GAME_CHANNEL_ID", "").strip()
    password = os.getenv("CONVOKE_TABLE_PASSWORD", "")
    if not token or not key or not guild_id.isdecimal() or not channel_id.isdecimal():
        LOG.warning("Discord game bot disabled: configure bot token, Convoke key, guild ID and game channel ID.")
        return
    guild = discord.Object(id=int(guild_id))

    class LeagueClient(discord.Client):
        async def setup_hook(self):
            self.tree = app_commands.CommandTree(self)
            group = app_commands.Group(name="league", description="Precon League commands")

            @group.command(name="start", description="Create a private Convoke table when your league is ready to play")
            @app_commands.describe(week="League week (defaults to the latest recorded week)")
            async def start(interaction: discord.Interaction, week: app_commands.Range[int,1,52] = None):
                if interaction.guild_id != int(guild_id) or interaction.channel_id != int(channel_id):
                    await interaction.response.send_message(f"Use this command in <#{channel_id}>.", ephemeral=True)
                    return
                if not interaction.app_permissions.send_messages or not interaction.app_permissions.embed_links:
                    await interaction.response.send_message("The bot needs Send Messages and Embed Links in this channel.", ephemeral=True)
                    return
                await interaction.response.defer(ephemeral=True, thinking=True)
                try:
                    actual_week, members = await asyncio.to_thread(reserve_game, interaction.user.id, week, interaction.id)
                except LeagueError as e:
                    await interaction.edit_original_response(content=str(e))
                    return
                except Exception:
                    LOG.exception("League roster validation failed")
                    await interaction.edit_original_response(content="Unable to read the league roster. Check the bot logs.")
                    return
                try:
                    game_id, url = await asyncio.to_thread(create_table, actual_week, key, password)
                except HTTPError as e:
                    LOG.warning("Convoke create returned HTTP %s", e.code)
                    await interaction.edit_original_response(content=f"Convoke returned HTTP {e.code}. Check the bot configuration. No automatic retry was made.")
                    return
                except Exception as e:
                    LOG.warning("Convoke create failed: %s", type(e).__name__)
                    await interaction.edit_original_response(content="Convoke did not return a confirmed table link. A room might have been created; check before retrying.")
                    return
                try:
                    await asyncio.to_thread(save_launch, interaction.id, game_id, url)
                except Exception:
                    LOG.warning("Could not persist table ID; attempting announcement anyway.")
                embed = discord.Embed(title=f"Precon League – Week {actual_week}", description="Your private four-seat Convoke table is ready. Join using the link below; seats are not reserved.", color=0xD9BA70)
                embed.add_field(name="Join game", value=f"[Open Convoke]({url})", inline=False)
                if password:
                    embed.add_field(name="Table password", value=discord.utils.escape_markdown(password), inline=False)
                view = discord.ui.View(timeout=None)
                view.add_item(discord.ui.Button(label="Join Convoke game", url=url))
                try:
                    await interaction.channel.send(content=" ".join(f"<@{m}>" for m in members), embed=embed, view=view,
                        allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[discord.Object(id=int(m)) for m in members], replied_user=False))
                except Exception:
                    LOG.warning("Table created but announcement failed.")
                    await interaction.edit_original_response(content=f"Table created, but I could not post in the channel. Share this link with your group: {url}" + (f"\nPassword: {password}" if password else ""))
                    return
                await interaction.edit_original_response(content="Game created and posted in the league channel.")

            self.tree.add_command(group, guild=guild)
            await self.tree.sync(guild=guild)
            LOG.info("Registered /league start in configured guild")

        async def on_ready(self):
            LOG.info("Precon League Discord bot connected")

    client = LeagueClient(intents=discord.Intents.none(), allowed_mentions=discord.AllowedMentions.none())
    client.run(token, log_handler=None)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run()
