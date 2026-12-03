"""Live service checks and isolated command diagnostics."""
import asyncio
from time import monotonic

import discord
from discord import app_commands
from discord.ext import commands

from coc_api import _official_payload, fetch_stats_data, format_tag
from core.diagnostics import PLAYER, check_commands
from core.perms import is_admin


async def provider_status(bot):
    async def discord_api():
        if bot.user is None:
            return False
        user = await bot.fetch_user(bot.user.id)
        return user.id == bot.user.id

    async def official():
        if bot.coc is None:
            return False
        row = _official_payload(await bot.coc.get_player(PLAYER, lookup_cache=False, update_cache=False))
        return row.get("tag") == PLAYER

    async def clashking():
        row = await fetch_stats_data(f"/v2/player/{format_tag(PLAYER)}/cwl/history?limit=1")
        return isinstance(row, dict) and isinstance(row.get("items"), list)

    async def timed(check):
        start = monotonic()
        try:
            ok = await asyncio.wait_for(check(), 12)
        except Exception:
            ok = False
        return ok, (monotonic() - start) * 1000

    return await asyncio.gather(timed(discord_api), timed(official), timed(clashking))


class Health(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()

    @app_commands.command(name="ping", description="Show bot status and Discord, CoC and ClashKing latency")
    async def ping(self, interaction: discord.Interaction):
        await interaction.response.send_message("📡 Checking service latency…", ephemeral=True)
        discord_result, official, clashking = await provider_status(self.bot)

        def api_line(name, result):
            ok, elapsed = result
            return f"🟢 {name} · {elapsed:.0f} ms" if ok else f"🔴 {name} · unavailable"

        ready = self.bot.is_ready()
        summary = "\n".join((
            "🟢 Bot active" if ready else "🔴 Bot not ready",
            api_line("Discord API", discord_result),
            api_line("Official Clash of Clans API", official),
            api_line("ClashKing API", clashking),
        ))
        await interaction.edit_original_response(
            content=None, embed=discord.Embed(title="Clash Miner status", description=summary, color=0x155E75))

    @app_commands.command(name="cmd_check", description="Admin: run isolated background checks of bot commands")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def cmd_check(self, interaction: discord.Interaction):
        if not is_admin(interaction):
            await interaction.response.send_message("You need Manage Server to run this check.", ephemeral=True)
            return
        if self.lock.locked():
            await interaction.response.send_message("Command checks are already running.", ephemeral=True)
            return
        async with self.lock:
            await interaction.response.send_message("🔍 Checking bot commands in the background…", ephemeral=True)
            results = await check_commands(self.bot.tree)
        results["cmd_check"] = None
        lines = []
        for name, issue in sorted(results.items()):
            label = name if name == "Read Clash link" else f"/{name}"
            lines.append(f"{label} {'🟢' if issue is None else '🔴'}")
        embed = discord.Embed(title="Command status", description="\n".join(lines), color=0x155E75)
        await interaction.edit_original_response(content=None, embed=embed)


async def setup(bot):
    await bot.add_cog(Health(bot))
