"""Offline integration tests for the two new Discord commands."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import database
from bot import COGS, OttoBot
from core.cwl_audit import audit_round, chart
from core.diagnostics import CLAN, PLAYER, CapturedInteraction, check_commands
from core.nav import NavError


async def main():
    os.environ.pop("ALL_PROXY", None)
    os.environ.pop("all_proxy", None)
    side = lambda tag, prefix: dict(tag=tag, name=prefix,
                                   members=[dict(tag=f"#{prefix}{i}", townhallLevel=18) for i in range(15)])
    left, right = side(CLAN, "LEGENDS"), side("#RIVAL", "Rival")
    war = dict(preparationStartTime="20261201T000000.000Z", teamSize=15, clan=left, opponent=right)
    group = dict(state="inWar", season="2026-12", clans=[left, right],
                 rounds=[dict(warTags=["#WAR"]), dict(warTags=["#0"])])
    client = SimpleNamespace(
        close=AsyncMock(),
        get_league_group=AsyncMock(return_value=SimpleNamespace(_raw_data=group)),
        get_league_war=AsyncMock(return_value=SimpleNamespace(_raw_data=war)),
        get_player=AsyncMock(return_value=SimpleNamespace(_raw_data={"tag": PLAYER})),
    )

    async def history(_, limit, tag, route):
        if not route.startswith("/cwl/history"):
            return {"items": []}
        stars = 3 if tag.startswith("#LEGENDS") else 2
        hit = dict(warTag="#PREV", stars=stars, destructionPercentage=95)
        return {"items": [dict(season=f"2026-{month:02}-01", attacks=[hit], missedAttacks=0)
                          for month in range(5, 13)]}

    with patch("core.cwl_audit.read_history", side_effect=history):
        report = await audit_round(client, CLAN)
        assert report["round"] == 1 and report["clans"][0]["rank"] == 1
        assert report["clans"][0]["scored_players"] == 15
        assert report["clans"][0]["players"][0]["cwl"]["seasons"] == 6
        assert report["matchups"][0]["favored"] == CLAN
        assert chart(report, CLAN).startswith(b"\x89PNG")
        group["state"] = "ended"
        try:
            await audit_round(client, CLAN)
        except NavError as e:
            assert "ended" in str(e)
        else:
            raise AssertionError("Completed CWL should not be audited")
        group["state"] = "inWar"

        async with OttoBot() as bot:
            bot.wait_until_ready = asyncio.Event().wait
            for cog in COGS:
                await bot.load_extension(f"cogs.{cog}")
            bot.coc = client
            audit = bot.tree.get_command("cwlaudit")
            interaction = CapturedInteraction(audit)
            await audit.callback(audit.binding, interaction, CLAN, 1)
            assert len(interaction.responses) == 6
            assert "Checking CWL and regular war history" in interaction.responses[2]
            view = interaction.views[0]
            assert [button.label for button in view.children] == ["War Prediction", "Player Strength"]
            menu_reply = AsyncMock()
            menu_interaction = SimpleNamespace(response=SimpleNamespace(send_message=menu_reply))
            await view.children[0].callback(menu_interaction)
            menu_view = menu_reply.await_args.kwargs["view"]
            assert len(menu_view.children[0].options) == 1
            menu_view.stop()
            await view.children[1].callback(menu_interaction)
            player_menu = menu_reply.await_args.kwargs["view"]
            select = player_menu.children[0]
            assert len(select.options) == 2
            select._values = [CLAN]
            reply = AsyncMock()
            await select.callback(SimpleNamespace(response=SimpleNamespace(edit_message=reply)))
            players = reply.await_args.kwargs["embed"]
            assert "#LEGENDS0" in players.description
            assert "Player Strength Index" in players.footer.text
            player_menu.stop()
            view.stop()
            from cogs.health import provider_status
            with patch("cogs.health.fetch_stats_data", new=AsyncMock(return_value={"items": []})):
                discord_result, *clash_results = await provider_status(bot)
                assert discord_result[0] is False
                assert all(ok and elapsed >= 0 for ok, elapsed in clash_results)
            capital = bot.tree.get_command("cap_stats")
            interaction = CapturedInteraction(capital)
            clan_data = {**left, "memberList": left["members"]}
            with patch("cogs.capital.get_clan", new=AsyncMock(return_value=clan_data)):
                client.get_player.side_effect = [
                    SimpleNamespace(_raw_data={"clanCapitalContributions": 2000}),
                    *[RuntimeError("sample lookup failed") for _ in range(14)],
                ]
                await capital.callback(capital.binding, interaction, CLAN)
                assert "1/15 profiles loaded" in interaction.responses[0]
                assert "Zero Contributions" not in interaction.responses[0]
                client.get_player.side_effect = RuntimeError("unavailable")
                interaction = CapturedInteraction(capital)
                await capital.callback(capital.binding, interaction, CLAN)
                assert interaction.issue()
            bot.coc = None

            # Exercise local commands, including writes, alongside explicit API error cases.
            with tempfile.TemporaryDirectory() as directory:
                production = Path(directory) / "production.sqlite"
                with patch.object(database, "DB_PATH", str(production)), \
                     patch("cogs.scraper.refresh", new=AsyncMock(return_value=({"unit": 1}, []))), \
                     patch("coc_api._fetch", new=AsyncMock(return_value={"error": "offline test"})), \
                     patch("cogs.health.fetch_stats_data", new=AsyncMock(return_value={"error": "offline test"})):
                    await database.init_db()
                    before = production.read_bytes()
                    result = await check_commands(bot.tree)
                    for name in ("help", "army", "bases", "basesave", "basedelete", "setchannel",
                                 "deltrack", "autodecode", "Read Clash link", "reminders status",
                                 "reminders toggle", "reminders remove"):
                        assert result[name] is None, (name, result[name])
                    assert result["cwlaudit"] and result["clantrack"]
                    assert len(result) == 37 and "ping" in result and "cmd_check" not in result, result
                    assert production.read_bytes() == before

            ping = bot.tree.get_command("ping")
            interaction = CapturedInteraction(ping)
            with patch("cogs.health.check_commands", new=AsyncMock(return_value=result)), \
                 patch("cogs.health.provider_status", new=AsyncMock(return_value=((True, 45), (False, 0), (True, 123)))):
                await ping.callback(ping.binding, interaction)
            assert "ClashKing API · 123 ms" in interaction.responses[-1]
            assert "Discord API · 45 ms" in interaction.responses[-1]
            admin = bot.tree.get_command("cmd_check")
            with patch("cogs.health.check_commands", new=AsyncMock(return_value={"profile": "oops", "cwlaudit": None})) as checks:
                denied = CapturedInteraction(admin)
                denied.user.id = -1
                denied.user.guild_permissions = None
                await admin.callback(admin.binding, denied)
                checks.assert_not_awaited()
                allowed = CapturedInteraction(admin)
                await admin.callback(admin.binding, allowed)
                assert "/cwlaudit 🟢" in allowed.responses[-1]
                assert "/profile 🔴" in allowed.responses[-1]

            channel = SimpleNamespace(send=AsyncMock())
            guild = SimpleNamespace(get_channel=lambda _: channel)
            with patch.object(bot, "get_guild", return_value=guild), \
                 patch("bot.all_guild_configs", new=AsyncMock(return_value=[{"guild_id": 1, "channel_id": 2}])):
                await bot.on_ready()
                await bot.on_ready()
                channel.send.assert_awaited_once()
                assert channel.send.await_args.args[0].startswith("@everyone ")
                assert channel.send.await_args.kwargs["allowed_mentions"].everyone is True
    print("CWL audit, matchup selector, providers, diagnostics and DB isolation passed.")


if __name__ == "__main__":
    asyncio.run(main())
