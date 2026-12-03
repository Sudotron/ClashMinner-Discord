"""Exercise actual command callbacks with captured Discord replies and disposable state."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import discord
from discord import app_commands

import config
from core.helpers import ApiError
from core.nav import NavError
from database import add_base, diagnostic_db, init_db, link_account, upsert_reminder_config

PLAYER = "#8P9YGGJYQ"
CLAN = "#2G8R22QCJ"
ARMY = "https://link.clashofclans.com/en?action=CopyArmy&army=u1x0"
LAYOUT = "https://link.clashofclans.com/en?action=OpenLayout&id=TH15%3AWB%3ADIAGNOSTIC"
GUILD_ID = 1
CHANNEL_ID = 2
USER_ID = 3
CASE_ORDER = {"clantrack": 0, "trackinfo": 1, "deltrack": 2}


class CapturedInteraction:
    def __init__(self, command):
        self.command = command
        self.responses = []
        self.views = []
        self.guild_id = GUILD_ID
        self.user = SimpleNamespace(id=config.OWNER_ID or USER_ID, display_name="Diagnostic",
                                    mention="<@3>", guild_permissions=discord.Permissions.all(),
                                    display_avatar=SimpleNamespace(url="https://cdn.discordapp.com/embed/avatars/0.png"))
        self.guild = SimpleNamespace(id=GUILD_ID, me=self.user)
        self.channel = SimpleNamespace(id=CHANNEL_ID, mention="<#2>", permissions_for=self.permissions)
        self.response = SimpleNamespace(send_message=self.send, defer=self.defer)
        self.followup = SimpleNamespace(send=self.send)
        self.edit_original_response = self.send

    @staticmethod
    def permissions(_):
        return discord.Permissions.all()

    async def defer(self, **kwargs):
        pass

    async def send(self, content=None, *, embed=None, file=None, view=None, **kwargs):
        if view:
            self.views.append(view)
        self.responses.append(content or (embed.description if embed else "") or "")
        if file:
            file.close()
        return SimpleNamespace(edit=self.send)

    def issue(self):
        if not self.responses:
            return "No reply"
        for content in self.responses:
            plain = content.strip()
            if (plain.startswith(("❌", "No clan is currently being tracked", "Loot data not available",
                                  "No reminders are set up"))
                    or "❌ unable to fetch data" in plain):
                return plain.lstrip("❌ ").splitlines()[0][:100] if plain.lstrip("❌ ") else "Error reply"
        return None


def arguments(interaction, base_id):
    tag = {"tag": CLAN}
    player = {"tag": PLAYER}
    clan = {"clan": CLAN}
    channel = {"channel": interaction.channel}
    return {
        **dict.fromkeys(("player", "todo", "audit", "progress", "poster", "link"), player),
        **dict.fromkeys(("clan", "clansorted", "clanwar", "cwl", "cwlaudit", "cap_stats", "clantrack"), tag),
        **dict.fromkeys(("waropt", "activity", "leaderboard", "missing-hits", "reminders remove"), clan),
        "adminlink": dict(user=interaction.user, **tag),
        "setchannel": channel,
        "autodecode": {"enabled": True},
        "reminders setup": dict(clan, **channel),
        "reminders toggle": dict(clan, type=app_commands.Choice(name="War", value="war")),
        "army": {"link": ARMY},
        "basesave": {"link": LAYOUT, "category": app_commands.Choice(name="War", value="War")},
        "basedelete": {"base_id": base_id},
        "Read Clash link": {"message": SimpleNamespace(content=ARMY)},
    }


async def check(command, base_id):
    interaction = CapturedInteraction(command)
    try:
        kwargs = arguments(interaction, base_id).get(command.qualified_name, {})
        binding = getattr(command, "binding", None)
        args = (binding, interaction) if binding is not None else (interaction,)
        timeout = 155 if command.name == "cwlaudit" else 20
        await asyncio.wait_for(command.callback(*args, **kwargs), timeout=timeout)
        return interaction.issue()
    except TimeoutError:
        return "Timed out"
    except Exception as error:
        if isinstance(error, (ApiError, NavError)):
            return str(error).splitlines()[0][:100] if str(error) else type(error).__name__
        return type(error).__name__
    finally:
        for view in interaction.views:
            view.stop()


async def check_commands(tree):
    commands = sorted((cmd for cmd in tree.walk_commands()
                       if isinstance(cmd, app_commands.Command) and cmd.name != "cmd_check"),
                      key=lambda cmd: (CASE_ORDER.get(cmd.qualified_name, 3), cmd.qualified_name))
    commands += tree.get_commands(type=discord.AppCommandType.message)
    with TemporaryDirectory(prefix="clashminer-health-") as directory:
        token = diagnostic_db.set(str(Path(directory) / "checks.sqlite"))
        try:
            await init_db()
            user_id = config.OWNER_ID or USER_ID
            await link_account(user_id, PLAYER, "player", label="Diagnostic Player")
            await link_account(user_id, CLAN, "clan", label="Diagnostic Clan")
            await upsert_reminder_config(GUILD_ID, CLAN, CHANNEL_ID)
            base_id = await add_base(GUILD_ID, user_id, 15, "War",
                                     LAYOUT.replace("DIAGNOSTIC", "FIXTURE"), None)
            # Separate independent checks from callbacks that share temporary state.
            serial = {"clantrack", "trackinfo", "deltrack", "link", "adminlink", "accounts",
                      "bases", "basesave", "basedelete", "reminders setup", "reminders toggle",
                      "reminders status", "reminders remove"}
            grouped = [c for c in commands if c.qualified_name not in serial]
            limiter = asyncio.Semaphore(4)

            async def limited(command):
                async with limiter:
                    return await check(command, base_id)

            result = dict(zip((c.qualified_name for c in grouped),
                              await asyncio.gather(*(limited(c) for c in grouped))))
            for command in sorted((c for c in commands if c.qualified_name in serial),
                                  key=lambda c: (c.qualified_name == "reminders remove",
                                                 CASE_ORDER.get(c.qualified_name, 3))):
                result[command.qualified_name] = await check(command, base_id)
            return result
        finally:
            diagnostic_db.reset(token)
