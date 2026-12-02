# cogs/counter.py - Voice Counter System (/counter preset e /counter add)
import asyncio
import json
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Union

import discord
from discord import app_commands
from discord.ext import commands, tasks

# ========== CONFIGURAÇÃO DE PATH ==========
BASE_DIR = os.path.dirname(os.path.dirname(__file__))
COUNTER_DATA_DIR = os.path.join(BASE_DIR, "data", "counter")
os.makedirs(COUNTER_DATA_DIR, exist_ok=True)

CONFIG_PATH = os.path.join(COUNTER_DATA_DIR, "multi_counters.json")

# ========== CONFIGURAÇÕES ==========
MIN_RENAME_INTERVAL_SEC = 60
UPDATE_LOOP_SEC = 300
EVENT_DEBOUNCE_SEC = 15
PRESET_CATEGORY_NAME = "✧═════《🌏𝐒𝐭𝐚𝐭𝐮𝐬🌏》════✧"


def _load_config() -> dict:
    if not os.path.exists(CONFIG_PATH):
        return {}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_config(cfg: dict) -> None:
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


@dataclass
class CounterSpec:
    channel_id: int
    role_id: Union[int, str]
    name_format: str


class CounterCog(commands.Cog):
    """Sistema de contadores em canais de voz."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.cfg: Dict[str, Any] = _load_config()
        self._update_lock = asyncio.Lock()
        self._pending_event_update = False
        self._event_task: Optional[asyncio.Task] = None
        self._last_rename_at: Dict[int, float] = {}
        self._last_applied_name: Dict[int, str] = {}

        self.update_loop.start()

    def cog_unload(self):
        self.update_loop.cancel()
        if self._event_task and not self._event_task.done():
            self._event_task.cancel()

    # GRUPO PRINCIPAL: /counter ...
    counter_group = app_commands.Group(
        name="counter",
        description="Gerencia os contadores de membros no servidor"
    )

    # ========== PERSISTÊNCIA E BANCO ==========

    def _get_counters(self, guild_id: int) -> List[CounterSpec]:
        g_data = self.cfg.get(str(guild_id), {})
        out: List[CounterSpec] = []
        for item in g_data.get("counters", []):
            role_val = item.get("role_id")
            if str(role_val).upper() != "ALL":
                try:
                    role_val = int(role_val)
                except (ValueError, TypeError):
                    continue

            out.append(
                CounterSpec(
                    channel_id=int(item.get("channel_id")),
                    role_id=role_val,
                    name_format=str(item.get("name_format", "{count}")),
                )
            )
        return out

    def _save_counters(self, guild_id: int, counters: List[CounterSpec]) -> None:
        g_data = self.cfg.get(str(guild_id), {})
        g_data["counters"] = [
            {
                "channel_id": c.channel_id,
                "role_id": c.role_id,
                "name_format": c.name_format,
            }
            for c in counters
        ]
        self.cfg[str(guild_id)] = g_data
        _save_config(self.cfg)

    def _upsert_counter(self, guild_id: int, spec: CounterSpec) -> None:
        counters = self._get_counters(guild_id)
        for i, c in enumerate(counters):
            if c.channel_id == spec.channel_id:
                counters[i] = spec
                self._save_counters(guild_id, counters)
                return
        counters.append(spec)
        self._save_counters(guild_id, counters)

    # ========== AUXILIARES ==========

    def _count_members(self, guild: discord.Guild, role_id: Union[int, str]) -> int:
        if str(role_id).upper() == "ALL":
            return guild.member_count or len(guild.members)

        role = guild.get_role(int(role_id))
        if not role:
            return 0
        return len(role.members)

    async def _get_or_create_category(self, guild: discord.Guild) -> discord.CategoryChannel:
        cat = discord.utils.get(guild.categories, name=PRESET_CATEGORY_NAME)
        if cat:
            return cat

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(connect=False)
        }
        return await guild.create_category(name=PRESET_CATEGORY_NAME, overwrites=overwrites)

    async def _create_private_voice_channel(
        self, guild: discord.Guild, category: discord.CategoryChannel, name: str
    ) -> discord.VoiceChannel:
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(
                connect=False,
                view_channel=True
            )
        }
        return await guild.create_voice_channel(
            name=name,
            category=category,
            overwrites=overwrites,
            reason="Criação de canal contador"
        )

    # ========== ATUALIZAÇÃO AUTOMÁTICA ==========

    async def _safe_rename(self, channel: discord.VoiceChannel, new_name: str) -> bool:
        now = time.time()
        last = self._last_rename_at.get(channel.id, 0.0)

        if now - last < MIN_RENAME_INTERVAL_SEC:
            return False

        if self._last_applied_name.get(channel.id) == new_name:
            return False

        self._last_rename_at[channel.id] = now
        self._last_applied_name[channel.id] = new_name

        try:
            await channel.edit(name=new_name, reason="Counter: update")
            return True
        except Exception:
            return False

    async def update_guild_counters(self, guild: discord.Guild, *, force: bool = False) -> None:
        counters = self._get_counters(guild.id)
        if not counters:
            return

        valid_counters: List[CounterSpec] = []
        has_changes = False

        for spec in counters:
            channel = guild.get_channel(spec.channel_id)

            if not isinstance(channel, discord.VoiceChannel):
                has_changes = True
                continue

            valid_counters.append(spec)
            count = self._count_members(guild, spec.role_id)

            try:
                new_name = spec.name_format.format(count=count)
            except Exception:
                new_name = f"Counter: {count}"

            if not force and channel.name == new_name:
                self._last_applied_name[channel.id] = new_name
                continue

            await self._safe_rename(channel, new_name)

        if has_changes:
            self._save_counters(guild.id, valid_counters)

    async def update_all(self, *, force: bool = False) -> None:
        async with self._update_lock:
            for guild in self.bot.guilds:
                await self.update_guild_counters(guild, force=force)

    def _schedule_event_update(self) -> None:
        if self._pending_event_update:
            return
        self._pending_event_update = True

        async def _run():
            await asyncio.sleep(EVENT_DEBOUNCE_SEC)
            self._pending_event_update = False
            await self.update_all(force=False)

        self._event_task = self.bot.loop.create_task(_run())

    # ========== LISTENERS ==========

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        self._schedule_event_update()

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        self._schedule_event_update()

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if before.roles != after.roles:
            self._schedule_event_update()

    @tasks.loop(seconds=UPDATE_LOOP_SEC)
    async def update_loop(self):
        await self.update_all(force=False)

    @update_loop.before_loop
    async def before_update_loop(self):
        await self.bot.wait_until_ready()

    # ========== SUBCOMANDOS DE /counter ==========

    # 1️⃣ SUBCOMANDO: /counter preset (Pede apenas member e bots)
    @counter_group.command(name="preset", description="Cria a estrutura de contadores padrão do servidor")
    @app_commands.describe(
        member="Cargo dos Membros Humanos",
        bots="Cargo dos Bots"
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def counter_preset(
        self,
        interaction: discord.Interaction,
        member: discord.Role,
        bots: discord.Role
    ):
        guild = interaction.guild
        if not guild:
            return

        await interaction.response.defer(ephemeral=True)
        category = await self._get_or_create_category(guild)

        presets = [
            {"role_id": "ALL", "format": "✧ 𝐀𝐥𝐥 𝐌𝐞𝐦𝐛𝐞𝐫𝐬 : {count}"},
            {"role_id": member.id, "format": "✧ 𝐌𝐞𝐦𝐛𝐞𝐫𝐬 : {count}"},
            {"role_id": bots.id, "format": "✧ 𝐁𝐨𝐭𝐬 : {count}"},
        ]

        created_mentions = []

        for p in presets:
            r_id = p["role_id"]
            fmt = p["format"]
            count = self._count_members(guild, r_id)
            initial_name = fmt.format(count=count)

            voice_ch = await self._create_private_voice_channel(guild, category, initial_name)

            spec = CounterSpec(
                channel_id=voice_ch.id,
                role_id=r_id,
                name_format=fmt
            )
            self._upsert_counter(guild.id, spec)
            created_mentions.append(voice_ch.mention)

        channels_text = "\n".join([f"• {m}" for m in created_mentions])

        return await interaction.followup.send(
            f"✅ **Preset de contadores criado com sucesso!**\n\n"
            f"**Categoria:** `{category.name}`\n"
            f"**Canais:**\n{channels_text}",
            ephemeral=True
        )

    # 2️⃣ SUBCOMANDO: /counter add (Pede apenas role e text)
    @counter_group.command(name="add", description="Adiciona um contador individual por cargo")
    @app_commands.describe(
        role="Cargo específico a ser contado",
        text="Texto do contador (ex: '✧ VIPs :')"
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def counter_add(
        self,
        interaction: discord.Interaction,
        role: discord.Role,
        text: str
    ):
        guild = interaction.guild
        if not guild:
            return

        await interaction.response.defer(ephemeral=True)
        category = await self._get_or_create_category(guild)

        clean_text = text.strip()
        name_format = f"{clean_text} {{count}}"
        count = self._count_members(guild, role.id)
        initial_name = f"{clean_text} {count}"

        voice_ch = await self._create_private_voice_channel(guild, category, initial_name)

        spec = CounterSpec(
            channel_id=voice_ch.id,
            role_id=role.id,
            name_format=name_format
        )
        self._upsert_counter(guild.id, spec)

        return await interaction.followup.send(
            f"✅ **Contador criado com sucesso!**\n"
            f"• Canal: {voice_ch.mention}\n"
            f"• Cargo: {role.mention}\n"
            f"• Categoria: `{category.name}`",
            ephemeral=True
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(CounterCog(bot))