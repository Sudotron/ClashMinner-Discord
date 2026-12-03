"""Discord presentation for the CWL strength audit."""
import asyncio
import io

import discord
from discord import app_commands
from discord.ext import commands

from core.autocomplete import linked_tag_choices
from core.cwl_audit import audit_round, chart
from core.helpers import normalize_tag, resolve_tag
from core.nav import NavError


CSI_FOOTER = "🏆 CSI = Clan Strength Index · Sum of the lineup’s PSI"
PSI_FOOTER = "⚔️ PSI = Player Strength Index · Historical war score out of 100"


class AuditView(discord.ui.View):
    def __init__(self, report):
        super().__init__(timeout=300)
        self.clans = {c["tag"]: c for c in report["clans"]}
        self.matchups = report["matchups"]
        self.prediction.disabled = not self.matchups

    @discord.ui.button(label="War Prediction", emoji="⚔️", style=discord.ButtonStyle.primary)
    async def prediction(self, interaction, button):
        menu = discord.ui.Select(
            placeholder="Choose a matchup",
            options=[discord.SelectOption(label=" vs ".join(self.clans[t]["name"] for t in m["clans"])[:100],
                                          value=str(i))
                     for i, m in enumerate(self.matchups)])

        async def pick(event):
            matchup = self.matchups[int(menu.values[0])]
            clans = [self.clans[tag] for tag in matchup["clans"]]
            lines = [f"**{matchup['message']}**"]
            for clan in clans:
                score = f"{clan['csi']:.2f}/{clan['max_csi']}" if clan["csi"] is not None else "—"
                lines.append(f"{discord.utils.escape_markdown(clan['name'])} · CSI {score} · "
                             f"{clan['scored_players']}/{clan['size'] or '?'} scored")
            if "gap" in matchup:
                lines.append(f"CSI gap {matchup['gap']:.2f}")
            embed = discord.Embed(description="\n".join(lines), color=0x155E75)
            embed.set_footer(text=CSI_FOOTER)
            await event.response.edit_message(content=None, embed=embed,
                                              allowed_mentions=discord.AllowedMentions.none())

        menu.callback = pick
        view = discord.ui.View(timeout=120)
        view.add_item(menu)
        await interaction.response.send_message("Choose a war from this CWL round.", view=view, ephemeral=True)


    @discord.ui.button(label="Player Strength", emoji="📊", style=discord.ButtonStyle.secondary)
    async def player_strength(self, interaction, button):
        menu = discord.ui.Select(
            placeholder="Choose a clan",
            options=[discord.SelectOption(label=clan["name"][:100], value=tag)
                     for tag, clan in self.clans.items()])

        async def pick(event):
            clan = self.clans[menu.values[0]]
            players = sorted(clan["players"], key=lambda p: (p["psi"] is None, -(p["psi"] or 0), p["tag"]))
            lines = []
            for player in players:
                name = discord.utils.escape_markdown(player.get("name") or player["tag"])
                score = f'{player["psi"]:.2f}' if player["psi"] is not None else "No history"
                lines.append(f'**{name}** · `{player["tag"]}` · {score}')
            embed = discord.Embed(
                title=f'{clan["name"]} · Player Strength',
                description="\n".join(lines) or "No published lineup for this round.",
                color=0x155E75)
            embed.set_footer(text=PSI_FOOTER)
            await event.response.edit_message(content=None, embed=embed,
                                              allowed_mentions=discord.AllowedMentions.none())

        menu.callback = pick
        view = discord.ui.View(timeout=120)
        view.add_item(menu)
        await interaction.response.send_message("Choose a clan to see its round lineup.", view=view, ephemeral=True)


class CwlAudit(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.audit_lock = asyncio.Lock()

    @app_commands.command(name="cwlaudit", description="Rank this CWL group's lineups and compare round matchups")
    @app_commands.describe(tag="Clan tag (optional with a linked clan)", round="CWL round (defaults to latest published)")
    async def cwlaudit(self, interaction: discord.Interaction, tag: str | None = None,
                       round: app_commands.Range[int, 1, 7] | None = None):
        await interaction.response.send_message("🔎 Finding the CWL group…")
        tag = await resolve_tag(interaction.user.id, tag, "clan")
        if not tag:
            raise NavError("Provide a clan tag or link a clan first.")
        tag = normalize_tag(tag)
        if self.audit_lock.locked():
            raise NavError("A CWL audit is already running. Try again shortly.")
        async def progress(message):
            await interaction.edit_original_response(content=message)

        async with self.audit_lock:
            try:
                report = await asyncio.wait_for(audit_round(self.bot.coc, tag, round, progress=progress), timeout=150)
            except TimeoutError as error:
                raise NavError("CWL history lookup timed out. Try again shortly.") from error
        picture = await asyncio.to_thread(chart, report, tag)
        lines = []
        for clan in report["clans"]:
            name = discord.utils.escape_markdown(clan["name"])
            score = f"{clan['csi']:.2f}/{clan['max_csi']}" if clan["csi"] is not None else "—"
            place = f"#{clan['rank']}" if clan["rank"] else clan["status"]
            lines.append(f"**{place} {name}** · {score} · "
                         f"{clan['scored_players']}/{clan['size'] or '?'} scored")
        embed = discord.Embed(title=f"CWL Audit · {report['season']} · Round {report['round']}",
                              description="\n".join(lines), color=0x155E75)
        embed.set_image(url="attachment://ranking.png")
        embed.set_footer(text=f"{CSI_FOOTER}\n{PSI_FOOTER}\nSources: Supercell and ClashKing")
        view = AuditView(report)
        file = discord.File(io.BytesIO(picture), filename="ranking.png")
        try:
            await interaction.edit_original_response(content=None, embed=embed, attachments=[file],
                                                     view=view, allowed_mentions=discord.AllowedMentions.none())
        finally:
            file.close()

    @cwlaudit.autocomplete("tag")
    async def clan_choices(self, interaction: discord.Interaction, current: str):
        return await linked_tag_choices(interaction, current, "clan")


async def setup(bot):
    await bot.add_cog(CwlAudit(bot))
