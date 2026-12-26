# cogs/os.py - Override Say (Painel único do Dono / Chat Relay)
import asyncio
import logging
import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import discord
from discord import app_commands
from discord.ext import commands

from utils import OWNER_ID

logger = logging.getLogger("override.os")

# ========== PATHS & CONSTANTES ==========
BASE_DIR = os.path.dirname(os.path.dirname(__file__))
OS_DATA_DIR = os.path.join(BASE_DIR, "data", "os")
OS_DB_PATH = os.path.join(OS_DATA_DIR, "os.db")

BRT = timezone(timedelta(hours=-3))
PER_PAGE = 10
MAX_RECENTS = 10
HISTORY_LIMIT = 7
MAX_MSG_MAP = 200
MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024  # 8 MB (acima disso envia só o link)
BUTTON_COOLDOWN_SEC = 1.5
AUTO_CLOSE_SEC = 3.5
PANEL_TIMEOUT_SEC = 300


def _now_brt() -> str:
    return datetime.now(BRT).strftime("%d-%m-%Y %H:%M:%S")


def _cut(text: str, limit: int) -> str:
    text = text.strip() if text else ""
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"


# ========== BANCO DE DADOS (data/os/os.db) ==========
class OSDB:
    """Persistência leve dos canais recentes no SQLite (journal_mode=DELETE)."""

    def __init__(self, db_path: str = OS_DB_PATH):
        self.db_path = db_path
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=DELETE;")
            conn.execute("PRAGMA synchronous=FULL;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS os_recents (
                    channel INTEGER PRIMARY KEY,
                    guild INTEGER NOT NULL,
                    guild_name TEXT NOT NULL,
                    channel_name TEXT NOT NULL,
                    last_used TEXT NOT NULL
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_os_recents_guild ON os_recents (guild)"
            )

    @staticmethod
    def _sort_key(row):
        try:
            return datetime.strptime(row["last_used"], "%d-%m-%Y %H:%M:%S")
        except Exception:
            return datetime.min

    def upsert_recent(
        self, channel_id: int, guild_id: int, guild_name: str, channel_name: str
    ) -> None:
        now = _now_brt()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO os_recents (channel, guild, guild_name, channel_name, last_used)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(channel) DO UPDATE SET
                    guild = excluded.guild,
                    guild_name = excluded.guild_name,
                    channel_name = excluded.channel_name,
                    last_used = excluded.last_used
                """,
                (int(channel_id), int(guild_id), guild_name, channel_name, now),
            )
            rows = conn.execute(
                "SELECT channel, last_used FROM os_recents"
            ).fetchall()
            if len(rows) > MAX_RECENTS:
                ordered = sorted(rows, key=self._sort_key, reverse=True)
                to_delete = [(r["channel"],) for r in ordered[MAX_RECENTS:]]
                conn.executemany("DELETE FROM os_recents WHERE channel = ?", to_delete)

    def list_recents(self) -> List[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT channel, guild, guild_name, channel_name, last_used FROM os_recents"
            ).fetchall()
        ordered = sorted(rows, key=self._sort_key, reverse=True)
        return [dict(r) for r in ordered[:MAX_RECENTS]]

    def delete_channel(self, channel_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM os_recents WHERE channel = ?", (int(channel_id),))

    def delete_guild(self, guild_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM os_recents WHERE guild = ?", (int(guild_id),))


# ========== MODAL DE BUSCA ==========
class OSSearchModal(discord.ui.Modal):
    def __init__(self, panel_view: "OSPanelView", target: str):
        title = "Buscar servidor" if target == "guild" else "Buscar canal público"
        super().__init__(title=title)
        self.panel_view = panel_view
        self.target = target

        current = (
            panel_view.guild_query if target == "guild" else panel_view.channel_query
        )
        placeholder = (
            "Nome ou ID (deixe vazio para limpar)"
            if target == "guild"
            else "Nome, categoria ou ID (vazio = limpar)"
        )
        self.query_input = discord.ui.TextInput(
            label="Termo de busca",
            placeholder=placeholder,
            default=current or None,
            required=False,
            max_length=80,
        )
        self.add_item(self.query_input)

    async def on_submit(self, interaction: discord.Interaction):
        query = (self.query_input.value or "").strip()
        if self.target == "guild":
            self.panel_view.guild_query = query
            self.panel_view.guild_page = 0
        else:
            self.panel_view.channel_query = query
            self.panel_view.channel_page = 0

        self.panel_view.rebuild()
        await self.panel_view.safe_edit(interaction)


# ========== PAINEL ÚNICO (/os) ==========
class OSPanelView(discord.ui.View):
    def __init__(self, cog: "OverrideSay"):
        super().__init__(timeout=PANEL_TIMEOUT_SEC)
        self.cog = cog

        self.selected_guild_id: Optional[int] = None
        self.selected_channel_id: Optional[int] = None

        self.guild_query: str = ""
        self.channel_query: str = ""
        self.guild_page: int = 0
        self.channel_page: int = 0

        self.guild_total_pages: int = 1
        self.channel_total_pages: int = 1

        self.show_recents: bool = True
        self.message: Optional[discord.InteractionMessage] = None

        self._last_action_at: float = 0.0
        self.rebuild()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not self.cog._is_owner(interaction.user.id):
            try:
                await interaction.response.send_message(
                    "❌ Apenas o dono tem acesso a este painel.", ephemeral=True
                )
            except discord.HTTPException:
                pass
            return False
        return True

    def _check_cooldown(self) -> bool:
        now = time.monotonic()
        if now - self._last_action_at < BUTTON_COOLDOWN_SEC:
            return False
        self._last_action_at = now
        return True

    async def safe_edit(self, interaction: discord.Interaction) -> None:
        embed = self.build_embed()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(embed=embed, view=self)
            else:
                await interaction.response.edit_message(embed=embed, view=self)
        except discord.NotFound:
            pass
        except discord.HTTPException as e:
            logger.warning("Erro ao editar painel /os: %s", e)

    async def _finish_and_close(
        self, interaction: discord.Interaction, embed: discord.Embed
    ) -> None:
        self.stop()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(embed=embed, view=None)
            else:
                await interaction.response.edit_message(embed=embed, view=None)
        except discord.NotFound:
            return
        except discord.HTTPException as e:
            logger.warning("Erro ao finalizar painel /os: %s", e)
            return

        async def _auto_delete():
            await asyncio.sleep(AUTO_CLOSE_SEC)
            try:
                await interaction.delete_original_response()
            except (discord.NotFound, discord.HTTPException):
                pass

        asyncio.create_task(_auto_delete())

    async def on_timeout(self) -> None:
        self.stop()
        if self.message:
            try:
                await self.message.edit(view=None)
            except (discord.NotFound, discord.HTTPException):
                pass

    # ---------- Filtros ----------
    def _get_guilds(self) -> List[discord.Guild]:
        guilds = self.cog._list_allowed_guilds()
        q = self.guild_query.lower()
        if q:
            guilds = [g for g in guilds if q in g.name.lower() or q in str(g.id)]
        return guilds

    def _get_channels(self, guild: discord.Guild) -> List[discord.TextChannel]:
        channels = self.cog._list_public_channels(guild)
        q = self.channel_query.lower()
        if q:
            channels = [
                c
                for c in channels
                if q in c.name.lower()
                or q in str(c.id)
                or (c.category and q in c.category.name.lower())
            ]
        return channels

    def _get_valid_recents(self) -> List[Tuple[discord.TextChannel, str]]:
        valid: List[Tuple[discord.TextChannel, str]] = []
        for row in self.cog.db.list_recents():
            ch = self.cog.bot.get_channel(int(row["channel"]))
            if (
                isinstance(ch, discord.TextChannel)
                and self.cog._is_guild_allowed(ch.guild)
                and self.cog._is_channel_public(ch)
            ):
                valid.append((ch, row["last_used"]))
        return valid

    # ---------- Embed ----------
    def build_embed(self) -> discord.Embed:
        active_id = self.cog.active_channel_id
        active_ch = self.cog.bot.get_channel(active_id) if active_id else None

        if isinstance(active_ch, discord.TextChannel):
            status_line = (
                f"🔴 **Espelhando:** {active_ch.mention} "
                f"(`#{active_ch.name}` • **{active_ch.guild.name}**)"
            )
            color = discord.Color.red()
        else:
            status_line = "⚪ **Sessão ativa:** Nenhuma"
            color = discord.Color.blurple()

        desc_lines = [status_line, ""]

        if self.selected_guild_id:
            sel_guild = self.cog.bot.get_guild(self.selected_guild_id)
            if sel_guild and self.cog._is_guild_allowed(sel_guild):
                tipo = (
                    "🌐 Comunidade"
                    if self.cog._is_community(sel_guild)
                    else "👥 Privado (você está dentro)"
                )
                ch_count = len(self.cog._list_public_channels(sel_guild))
                desc_lines.append(
                    f"**Servidor selecionado:** {sel_guild.name} ({tipo} • {ch_count} canais públicos)"
                )
            else:
                desc_lines.append("**Servidor selecionado:** *(indisponível)*")
        else:
            desc_lines.append("**Servidor selecionado:** *Nenhum*")

        if self.selected_channel_id:
            sel_ch = self.cog.bot.get_channel(self.selected_channel_id)
            if isinstance(sel_ch, discord.TextChannel):
                cat = sel_ch.category.name if sel_ch.category else "Sem categoria"
                desc_lines.append(
                    f"**Canal pronto:** `#{sel_ch.name}` em **{sel_ch.guild.name}** (`{cat}`)"
                )
        else:
            desc_lines.append("**Canal pronto:** *Selecione um canal público abaixo*")

        filtros = []
        if self.guild_query:
            filtros.append(f"Servidores: `{self.guild_query}`")
        if self.channel_query:
            filtros.append(f"Canais: `{self.channel_query}`")
        if filtros:
            desc_lines.extend(["", "🔍 **Filtros:** " + " | ".join(filtros)])

        embed = discord.Embed(
            title="🎛️ Override Say — Painel de Controle",
            description="\n".join(desc_lines),
            color=color,
        )
        embed.set_footer(
            text=(
                f"Servidores: pág. {self.guild_page + 1}/{self.guild_total_pages}"
                + (
                    f"  •  Canais: pág. {self.channel_page + 1}/{self.channel_total_pages}"
                    if self.selected_guild_id and not self.show_recents
                    else ""
                )
                + "  •  Apenas canais públicos"
            )
        )
        return embed

    # ---------- Componentes dinâmicos (rows 0..4) ----------
    def rebuild(self) -> None:
        self.clear_items()

        # ROW 0: Servidores (10/10)
        guilds = self._get_guilds()
        self.guild_total_pages = max(1, (len(guilds) + PER_PAGE - 1) // PER_PAGE)
        self.guild_page = max(0, min(self.guild_page, self.guild_total_pages - 1))
        g_slice = guilds[self.guild_page * PER_PAGE : (self.guild_page + 1) * PER_PAGE]

        guild_options: List[discord.SelectOption] = []
        for g in g_slice:
            is_comm = self.cog._is_community(g)
            emoji = "🌐" if is_comm else "👥"
            tipo_txt = "Comunidade" if is_comm else "Amigos (você está)"
            n_pub = len(self.cog._list_public_channels(g))
            guild_options.append(
                discord.SelectOption(
                    label=_cut(g.name, 100),
                    value=str(g.id),
                    description=_cut(f"{tipo_txt} • {n_pub} canais públicos", 100),
                    emoji=emoji,
                    default=(g.id == self.selected_guild_id),
                )
            )

        if guild_options:
            placeholder = (
                f"1️⃣ Selecione o servidor ({len(guilds)} disponíveis)"
                if not self.guild_query
                else f"1️⃣ Servidores filtrados ({len(guilds)})"
            )
            guild_select = discord.ui.Select(
                placeholder=_cut(placeholder, 150),
                options=guild_options,
                row=0,
                custom_id="os:guild_select",
            )
            guild_select.callback = self._on_guild_select
        else:
            guild_select = discord.ui.Select(
                placeholder="Nenhum servidor elegível encontrado",
                options=[discord.SelectOption(label="Vazio", value="__none__")],
                disabled=True,
                row=0,
                custom_id="os:guild_select_empty",
            )
        self.add_item(guild_select)

        # ROW 1: Canais públicos do servidor selecionado OU Recentes
        sel_guild = (
            self.cog.bot.get_guild(self.selected_guild_id)
            if self.selected_guild_id
            else None
        )
        recents = self._get_valid_recents()

        if sel_guild and self.cog._is_guild_allowed(sel_guild) and not self.show_recents:
            channels = self._get_channels(sel_guild)
            self.channel_total_pages = max(
                1, (len(channels) + PER_PAGE - 1) // PER_PAGE
            )
            self.channel_page = max(
                0, min(self.channel_page, self.channel_total_pages - 1)
            )
            c_slice = channels[
                self.channel_page * PER_PAGE : (self.channel_page + 1) * PER_PAGE
            ]

            ch_options: List[discord.SelectOption] = []
            for c in c_slice:
                cat_name = c.category.name if c.category else "Sem categoria"
                is_active = c.id == self.cog.active_channel_id
                ch_options.append(
                    discord.SelectOption(
                        label=_cut(f"#{c.name}", 100),
                        value=str(c.id),
                        description=_cut(cat_name, 100),
                        emoji="🔴" if is_active else "💬",
                        default=(c.id == self.selected_channel_id),
                    )
                )

            if ch_options:
                c_placeholder = (
                    f"2️⃣ Selecione o canal público ({len(channels)} em {sel_guild.name})"
                    if not self.channel_query
                    else f"2️⃣ Canais filtrados ({len(channels)})"
                )
                ch_select = discord.ui.Select(
                    placeholder=_cut(c_placeholder, 150),
                    options=ch_options,
                    row=1,
                    custom_id="os:channel_select",
                )
                ch_select.callback = self._on_channel_select
            else:
                ch_select = discord.ui.Select(
                    placeholder="Nenhum canal público acessível nesse servidor",
                    options=[discord.SelectOption(label="Vazio", value="__none__")],
                    disabled=True,
                    row=1,
                    custom_id="os:channel_select_empty",
                )
            self.add_item(ch_select)
        elif recents:
            self.channel_total_pages = 1
            self.channel_page = 0
            rec_options = []
            for ch, last_used in recents[:PER_PAGE]:
                is_active = ch.id == self.cog.active_channel_id
                rec_options.append(
                    discord.SelectOption(
                        label=_cut(f"#{ch.name} — {ch.guild.name}", 100),
                        value=str(ch.id),
                        description=_cut(f"Último uso: {last_used}", 100),
                        emoji="🔴" if is_active else "⏱️",
                        default=(ch.id == self.selected_channel_id),
                    )
                )
            rec_select = discord.ui.Select(
                placeholder="⏱️ Atalho: canais usados recentemente",
                options=rec_options,
                row=1,
                custom_id="os:recent_select",
            )
            rec_select.callback = self._on_recent_select
            self.add_item(rec_select)
        else:
            self.channel_total_pages = 1
            self.channel_page = 0

        # ROW 2: Paginação (só aparece se > 10 servidores ou > 10 canais)
        show_guild_pag = self.guild_total_pages > 1
        show_ch_pag = (
            sel_guild is not None
            and not self.show_recents
            and self.channel_total_pages > 1
        )
        if show_guild_pag or show_ch_pag:
            if show_guild_pag:
                btn_gp = discord.ui.Button(
                    label="◀ Serv.",
                    style=discord.ButtonStyle.secondary,
                    disabled=(self.guild_page <= 0),
                    row=2,
                )
                btn_gp.callback = self._on_guild_prev
                self.add_item(btn_gp)

                btn_gn = discord.ui.Button(
                    label="Serv. ▶",
                    style=discord.ButtonStyle.secondary,
                    disabled=(self.guild_page >= self.guild_total_pages - 1),
                    row=2,
                )
                btn_gn.callback = self._on_guild_next
                self.add_item(btn_gn)

            if show_ch_pag:
                btn_cp = discord.ui.Button(
                    label="◀ Canal",
                    style=discord.ButtonStyle.secondary,
                    disabled=(self.channel_page <= 0),
                    row=2,
                )
                btn_cp.callback = self._on_channel_prev
                self.add_item(btn_cp)

                btn_cn = discord.ui.Button(
                    label="Canal ▶",
                    style=discord.ButtonStyle.secondary,
                    disabled=(self.channel_page >= self.channel_total_pages - 1),
                    row=2,
                )
                btn_cn.callback = self._on_channel_next
                self.add_item(btn_cn)

        # ROW 3: Busca, Recentes e Atualizar (máx. 5 botões)
        btn_search_g = discord.ui.Button(
            label="Buscar serv.",
            emoji="🔍",
            style=discord.ButtonStyle.secondary,
            row=3,
        )
        btn_search_g.callback = self._on_search_guild
        self.add_item(btn_search_g)

        if sel_guild is not None and not self.show_recents:
            btn_search_c = discord.ui.Button(
                label="Buscar canal",
                emoji="🔎",
                style=discord.ButtonStyle.secondary,
                row=3,
            )
            btn_search_c.callback = self._on_search_channel
            self.add_item(btn_search_c)

        if recents and not self.show_recents:
            btn_recents = discord.ui.Button(
                label="Recentes",
                emoji="⏱️",
                style=discord.ButtonStyle.secondary,
                row=3,
            )
            btn_recents.callback = self._on_show_recents
            self.add_item(btn_recents)

        if self.guild_query or self.channel_query:
            btn_clear = discord.ui.Button(
                label="Limpar busca",
                emoji="🧹",
                style=discord.ButtonStyle.secondary,
                row=3,
            )
            btn_clear.callback = self._on_clear_search
            self.add_item(btn_clear)

        btn_refresh = discord.ui.Button(
            label="Atualizar",
            emoji="🔄",
            style=discord.ButtonStyle.secondary,
            row=3,
        )
        btn_refresh.callback = self._on_refresh
        self.add_item(btn_refresh)

        # ROW 4: Ações principais
        can_start = False
        if self.selected_channel_id:
            ch = self.cog.bot.get_channel(self.selected_channel_id)
            can_start = (
                isinstance(ch, discord.TextChannel)
                and self.cog._is_guild_allowed(ch.guild)
                and self.cog._is_channel_public(ch)
            )

        btn_start = discord.ui.Button(
            label="Iniciar",
            emoji="▶️",
            style=discord.ButtonStyle.success,
            disabled=(not can_start),
            row=4,
        )
        btn_start.callback = self._on_start
        self.add_item(btn_start)

        btn_stop = discord.ui.Button(
            label="Encerrar",
            emoji="🛑",
            style=discord.ButtonStyle.danger,
            disabled=(self.cog.active_channel_id is None),
            row=4,
        )
        btn_stop.callback = self._on_stop
        self.add_item(btn_stop)

        btn_close = discord.ui.Button(
            label="Fechar",
            emoji="✖️",
            style=discord.ButtonStyle.secondary,
            row=4,
        )
        btn_close.callback = self._on_close
        self.add_item(btn_close)

    # ---------- Callbacks ----------
    async def _on_guild_select(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        if val == "__none__":
            return await interaction.response.defer()
        self.selected_guild_id = int(val)
        self.selected_channel_id = None
        self.channel_query = ""
        self.channel_page = 0
        self.show_recents = False
        self.rebuild()
        await self.safe_edit(interaction)

    async def _on_channel_select(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        if val == "__none__":
            return await interaction.response.defer()
        self.selected_channel_id = int(val)
        self.rebuild()
        await self.safe_edit(interaction)

    async def _on_recent_select(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        ch = self.cog.bot.get_channel(int(val))
        if not isinstance(ch, discord.TextChannel):
            self.cog.db.delete_channel(int(val))
            self.rebuild()
            return await self.safe_edit(interaction)
        self.selected_guild_id = ch.guild.id
        self.selected_channel_id = ch.id
        self.rebuild()
        await self.safe_edit(interaction)

    async def _on_guild_prev(self, interaction: discord.Interaction):
        if not self._check_cooldown():
            return await interaction.response.defer()
        self.guild_page = max(0, self.guild_page - 1)
        self.rebuild()
        await self.safe_edit(interaction)

    async def _on_guild_next(self, interaction: discord.Interaction):
        if not self._check_cooldown():
            return await interaction.response.defer()
        self.guild_page = min(self.guild_total_pages - 1, self.guild_page + 1)
        self.rebuild()
        await self.safe_edit(interaction)

    async def _on_channel_prev(self, interaction: discord.Interaction):
        if not self._check_cooldown():
            return await interaction.response.defer()
        self.channel_page = max(0, self.channel_page - 1)
        self.rebuild()
        await self.safe_edit(interaction)

    async def _on_channel_next(self, interaction: discord.Interaction):
        if not self._check_cooldown():
            return await interaction.response.defer()
        self.channel_page = min(self.channel_total_pages - 1, self.channel_page + 1)
        self.rebuild()
        await self.safe_edit(interaction)

    async def _on_search_guild(self, interaction: discord.Interaction):
        await interaction.response.send_modal(OSSearchModal(self, "guild"))

    async def _on_search_channel(self, interaction: discord.Interaction):
        await interaction.response.send_modal(OSSearchModal(self, "channel"))

    async def _on_show_recents(self, interaction: discord.Interaction):
        if not self._check_cooldown():
            return await interaction.response.defer()
        self.show_recents = True
        self.rebuild()
        await self.safe_edit(interaction)

    async def _on_clear_search(self, interaction: discord.Interaction):
        if not self._check_cooldown():
            return await interaction.response.defer()
        self.guild_query = ""
        self.channel_query = ""
        self.guild_page = 0
        self.channel_page = 0
        self.rebuild()
        await self.safe_edit(interaction)

    async def _on_refresh(self, interaction: discord.Interaction):
        if not self._check_cooldown():
            return await interaction.response.defer()
        self.rebuild()
        await self.safe_edit(interaction)

    async def _on_start(self, interaction: discord.Interaction):
        if not self._check_cooldown():
            return await interaction.response.defer()
        if not self.selected_channel_id:
            return await interaction.response.send_message(
                "⚠️ Selecione um canal público primeiro.", ephemeral=True
            )

        ch = self.cog.bot.get_channel(self.selected_channel_id)
        if (
            not isinstance(ch, discord.TextChannel)
            or not self.cog._is_guild_allowed(ch.guild)
            or not self.cog._is_channel_public(ch)
        ):
            self.selected_channel_id = None
            self.rebuild()
            return await interaction.response.send_message(
                "❌ Esse canal não está mais disponível ou deixou de ser público.",
                ephemeral=True,
            )

        # Defer sem ephemeral=True para atualizar o painel original
        await interaction.response.defer()
        ok, msg = await self.cog.start_mirror(ch)
        embed = discord.Embed(
            description=msg,
            color=discord.Color.green() if ok else discord.Color.red(),
        )
        if ok:
            await self._finish_and_close(interaction, embed)
        else:
            await interaction.followup.send(embed=embed, ephemeral=True)

    async def _on_stop(self, interaction: discord.Interaction):
        if not self._check_cooldown():
            return await interaction.response.defer()
        await interaction.response.defer()
        ok, msg = await self.cog.stop_mirror(notify_dm=True)
        embed = discord.Embed(
            description=msg,
            color=discord.Color.light_grey() if ok else discord.Color.orange(),
        )
        await self._finish_and_close(interaction, embed)

    async def _on_close(self, interaction: discord.Interaction):
        self.stop()
        try:
            await interaction.response.edit_message(
                embed=discord.Embed(
                    description="✖️ Painel fechado.", color=discord.Color.dark_grey()
                ),
                view=None,
            )
            await asyncio.sleep(1.5)
            await interaction.delete_original_response()
        except (discord.NotFound, discord.HTTPException):
            pass


# ========== COG PRINCIPAL ==========
class OverrideSay(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.owner_id = int(OWNER_ID)
        self.db = OSDB()

        self.active_channel_id: Optional[int] = None
        # Mapeamento: ID_da_Msg_na_DM -> ID_da_Msg_no_Servidor
        self.msg_map: Dict[int, int] = {}

    # ---------- Regras de acesso ----------
    def _is_owner(self, user_id: int) -> bool:
        return int(user_id) == self.owner_id

    def _is_community(self, guild: discord.Guild) -> bool:
        return "COMMUNITY" in guild.features

    def _is_guild_allowed(self, guild: discord.Guild) -> bool:
        """Comunidade (público) OU servidor privado onde o dono também é membro."""
        if self._is_community(guild):
            return True
        if guild.get_member(self.owner_id) is not None:
            return True
        return False

    def _is_channel_public(self, channel: discord.abc.GuildChannel) -> bool:
        """Canal de texto visível para @everyone e acessível para o bot ler/enviar."""
        if not isinstance(channel, discord.TextChannel):
            return False
        guild = channel.guild
        if not guild.me:
            return False
        perms_everyone = channel.permissions_for(guild.default_role)
        perms_me = channel.permissions_for(guild.me)
        return (
            perms_everyone.view_channel
            and perms_me.view_channel
            and perms_me.send_messages
            and perms_me.read_message_history
        )

    def _list_allowed_guilds(self) -> List[discord.Guild]:
        guilds = [g for g in self.bot.guilds if self._is_guild_allowed(g)]
        guilds.sort(key=lambda g: (not self._is_community(g), g.name.lower()))
        return guilds

    def _list_public_channels(self, guild: discord.Guild) -> List[discord.TextChannel]:
        channels = [c for c in guild.text_channels if self._is_channel_public(c)]
        channels.sort(
            key=lambda c: (
                c.category.position if c.category else -1,
                c.position,
                c.name.lower(),
            )
        )
        return channels

    async def _get_owner_user(self) -> Optional[discord.User]:
        owner = self.bot.get_user(self.owner_id)
        if owner is not None:
            return owner
        try:
            return await self.bot.fetch_user(self.owner_id)
        except discord.HTTPException as e:
            logger.warning("Não foi possível buscar usuário dono (%s): %s", self.owner_id, e)
            return None

    async def _safe_send_owner(
        self,
        *,
        content: Optional[str] = None,
        embed: Optional[discord.Embed] = None,
        files: Optional[List[discord.File]] = None,
    ) -> Optional[discord.Message]:
        owner = await self._get_owner_user()
        if not owner:
            return None
        try:
            return await owner.send(content=content, embed=embed, files=files or [])
        except discord.Forbidden:
            logger.warning("DM do dono está fechada; não foi possível enviar mensagem.")
            return None
        except discord.HTTPException as e:
            logger.warning("Falha ao enviar DM para o dono: %s", e)
            return None

    # ---------- Controle de Sessão ----------
    async def start_mirror(self, channel: discord.TextChannel) -> Tuple[bool, str]:
        previous_id = self.active_channel_id
        owner = await self._get_owner_user()
        if not owner:
            return False, "❌ Não consegui localizar sua conta para abrir a DM."

        trocou = ""
        if previous_id and previous_id != channel.id:
            prev_ch = self.bot.get_channel(previous_id)
            prev_name = (
                f"#{prev_ch.name}"
                if isinstance(prev_ch, discord.TextChannel)
                else f"`{previous_id}`"
            )
            trocou = f"\n*Trocado de {prev_name}.*"

        embed_inicio = discord.Embed(
            title=f"🔴 SESSÃO INICIADA: #{channel.name}",
            description=(
                f"**Servidor:** {channel.guild.name}\n"
                f"**Canal:** {channel.mention} (`{channel.id}`){trocou}\n\n"
                f"▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
                f"*Tudo o que você digitar aqui será retransmitido no servidor.*\n"
                f"*Use `/os` → **Encerrar** para parar.*"
            ),
            color=discord.Color.red(),
        )
        sent = await self._safe_send_owner(embed=embed_inicio)
        if sent is None:
            return (
                False,
                "❌ Não consegui enviar mensagem na sua DM. Verifique se suas **Mensagens Diretas** estão abertas.",
            )

        self.active_channel_id = channel.id
        self.msg_map.clear()
        self.db.upsert_recent(
            channel.id, channel.guild.id, channel.guild.name, channel.name
        )

        # Histórico das últimas 7 mensagens para dar contexto
        historico: List[str] = []
        try:
            async for msg in channel.history(limit=HISTORY_LIMIT):
                if msg.author.bot:
                    continue
                if msg.content:
                    conteudo = _cut(msg.content.replace("\n", " "), 250)
                elif msg.attachments:
                    conteudo = "[Anexo/Mídia]"
                else:
                    conteudo = "[Embed/Sticker]"
                historico.append(f"• **{msg.author.display_name}**: {conteudo}")
        except (discord.Forbidden, discord.HTTPException) as e:
            logger.warning("Sem permissão/erro ao ler histórico de #%s: %s", channel.name, e)

        historico.reverse()
        if historico:
            embed_hist = discord.Embed(
                title=f"📜 Últimas {len(historico)} mensagens (Contexto):",
                description=_cut("\n".join(historico), 3900),
                color=discord.Color.dark_gray(),
            )
            await self._safe_send_owner(embed=embed_hist)
        else:
            await self._safe_send_owner(
                embed=discord.Embed(
                    description="ℹ️ *Nenhuma mensagem recente encontrada no canal.*",
                    color=discord.Color.dark_gray(),
                )
            )

        return (
            True,
            f"🔴 **Sessão iniciada!** Espelhando **#{channel.name}** (`{channel.guild.name}`) na sua DM.",
        )

    async def stop_mirror(self, notify_dm: bool = True) -> Tuple[bool, str]:
        if self.active_channel_id is None:
            return False, "⚠️ Nenhuma sessão de espelhamento está ativa no momento."

        self.active_channel_id = None
        self.msg_map.clear()

        if notify_dm:
            embed_fim = discord.Embed(
                description=(
                    "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
                    "⚪ **SESSÃO ENCERRADA** — Suas mensagens não serão mais enviadas.\n"
                    "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬"
                ),
                color=discord.Color.light_grey(),
            )
            await self._safe_send_owner(embed=embed_fim)

        return True, "⚪ **Sessão encerrada.** A DM voltou ao modo passivo de notificações."

    # ---------- Comando Único /os ----------
    @app_commands.command(
        name="os",
        description="[OWNER] Abre o painel do Override Say",
    )
    async def os_command(self, interaction: discord.Interaction):
        if not self._is_owner(interaction.user.id):
            return await interaction.response.send_message(
                "❌ Apenas o dono tem acesso a este comando.", ephemeral=True
            )

        view = OSPanelView(self)
        embed = view.build_embed()
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        try:
            view.message = await interaction.original_response()
        except (discord.NotFound, discord.HTTPException):
            pass

    # ---------- Limpeza automática ----------
    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        self.db.delete_channel(channel.id)
        if channel.id == self.active_channel_id:
            await self.stop_mirror(notify_dm=False)
            await self._safe_send_owner(
                embed=discord.Embed(
                    description=(
                        f"⚠️ O canal espelhado (**#{channel.name}**) foi deletado.\n"
                        "A sessão foi encerrada automaticamente."
                    ),
                    color=discord.Color.orange(),
                )
            )

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        self.db.delete_guild(guild.id)
        if self.active_channel_id:
            ch = self.bot.get_channel(self.active_channel_id)
            if ch is None or getattr(getattr(ch, "guild", None), "id", None) == guild.id:
                await self.stop_mirror(notify_dm=False)
                await self._safe_send_owner(
                    embed=discord.Embed(
                        description=(
                            f"⚠️ O bot saiu de **{guild.name}**. "
                            "A sessão foi encerrada automaticamente."
                        ),
                        color=discord.Color.orange(),
                    )
                )

    # ---------- Receptor de Mensagens (DM & Servidores) ----------
    async def _collect_attachments(
        self, attachments: List[discord.Attachment]
    ) -> Tuple[List[discord.File], List[str]]:
        files: List[discord.File] = []
        extra_links: List[str] = []
        for att in attachments:
            if att.size and att.size > MAX_ATTACHMENT_BYTES:
                extra_links.append(att.url)
                continue
            try:
                files.append(await att.to_file())
            except Exception:
                extra_links.append(att.url)
        return files, extra_links

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return

        # 1. DM DO DONO -> SERVIDOR ESPELHADO
        if isinstance(message.channel, discord.DMChannel):
            if not self._is_owner(message.author.id):
                return
            if self.active_channel_id is None:
                return

            target_channel = self.bot.get_channel(self.active_channel_id)
            if not isinstance(target_channel, discord.TextChannel):
                await self.stop_mirror(notify_dm=False)
                await self._safe_send_owner(
                    embed=discord.Embed(
                        description="⚠️ Canal espelhado não existe mais. Sessão encerrada.",
                        color=discord.Color.orange(),
                    )
                )
                return

            if not self._is_guild_allowed(target_channel.guild) or not self._is_channel_public(target_channel):
                await self.stop_mirror(notify_dm=False)
                await self._safe_send_owner(
                    embed=discord.Embed(
                        description="⚠️ Permissão perdida ou canal deixou de ser público. Sessão encerrada.",
                        color=discord.Color.orange(),
                    )
                )
                return

            try:
                async with target_channel.typing():
                    files, extra_links = await self._collect_attachments(message.attachments)

                    reference = None
                    if message.reference and message.reference.message_id:
                        orig_id = self.msg_map.get(message.reference.message_id)
                        if orig_id:
                            try:
                                reference = await target_channel.fetch_message(orig_id)
                            except (discord.NotFound, discord.HTTPException):
                                pass

                    parts = []
                    if message.content:
                        parts.append(message.content)
                    if extra_links:
                        parts.append("\n".join(extra_links))
                    content = "\n".join(parts) if parts else None

                    if content or files:
                        await target_channel.send(
                            content=content,
                            files=files,
                            reference=reference,
                        )
                        try:
                            await message.add_reaction("✅")
                        except discord.HTTPException:
                            pass
            except (discord.Forbidden, discord.HTTPException) as e:
                logger.warning("Erro ao enviar mensagem via /os para #%s: %s", target_channel.name, e)
                try:
                    await message.add_reaction("❌")
                except discord.HTTPException:
                    pass
            return

        # 2. SERVIDOR -> DM DO DONO
        guild = message.guild
        if not guild or not self._is_guild_allowed(guild):
            return

        # CASO A: Canal espelhado ativamente
        if message.channel.id == self.active_channel_id:
            files, extra_links = await self._collect_attachments(message.attachments)

            reply_text = ""
            if message.reference and message.reference.message_id:
                try:
                    ref_msg = await message.channel.fetch_message(
                        message.reference.message_id
                    )
                    reply_text = f" ➔ *em resposta a @{ref_msg.author.display_name}*"
                except (discord.NotFound, discord.HTTPException):
                    pass

            body = message.content or ""
            if extra_links:
                body = (body + "\n" + "\n".join(extra_links)).strip()

            header = f"💬 **{message.author.display_name}** (`{message.author.id}`){reply_text}:\n"
            texto_dm = _cut(header + body, 2000)

            dm_msg = await self._safe_send_owner(content=texto_dm, files=files)
            if dm_msg:
                self.msg_map[dm_msg.id] = message.id
                if len(self.msg_map) > MAX_MSG_MAP:
                    oldest_key = next(iter(self.msg_map))
                    self.msg_map.pop(oldest_key, None)
            return

        # CASO B: Bot mencionado fora da sessão ativa (só canal público ou onde o dono é membro)
        if self.bot.user and self.bot.user in message.mentions:
            owner_in_guild = guild.get_member(self.owner_id) is not None
            if not owner_in_guild and not self._is_channel_public(message.channel):
                return

            embed = discord.Embed(
                title="📩 Nova Menção Recebida!",
                color=discord.Color.blue(),
                description=_cut(message.content or "*[Sem texto]*", 3900),
            )
            embed.add_field(name="🏰 Servidor", value=guild.name, inline=True)
            embed.add_field(name="💬 Canal", value=message.channel.mention, inline=True)
            embed.add_field(
                name="👤 Autor",
                value=f"{message.author.mention} (`{message.author.id}`)",
                inline=False,
            )
            embed.add_field(
                name="🔗 Atalho",
                value=f"[Ir para a mensagem]({message.jump_url})",
                inline=False,
            )
            embed.set_footer(
                text="Use /os para abrir o painel e espelhar este canal."
            )
            await self._safe_send_owner(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(OverrideSay(bot))