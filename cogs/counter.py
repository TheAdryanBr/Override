# cogs/counter.py - Sistema de Contadores por Canal de Voz (Multi-Guild + SQLite)

import asyncio
import json
import logging
import os
import sqlite3
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, List, Optional, Set, Tuple, Union

import discord
from discord import app_commands
from discord.ext import commands, tasks

logger = logging.getLogger(__name__)

# Integração segura com o gerenciador principal (data/guilds/guilds.db)
try:
    from data.guilds.guild_manager import get_guild_config
    HAS_GUILD_MANAGER = True
except ImportError:
    HAS_GUILD_MANAGER = False
    get_guild_config = None  # type: ignore

# Horário de Brasília (funciona mesmo sem tzdata instalado)
try:
    from zoneinfo import ZoneInfo
    _BR_TZ = ZoneInfo("America/Sao_Paulo")
except Exception:
    _BR_TZ = timezone(timedelta(hours=-3))

# ─────────────────────────────────────────────────────────────
# CAMINHOS E CONSTANTES
# ─────────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COUNTER_DATA_DIR = os.path.join(BASE_DIR, "data", "counter")
DB_PATH = os.path.join(COUNTER_DATA_DIR, "counter.db")
LEGACY_JSON_PATH = os.path.join(COUNTER_DATA_DIR, "multi_counters.json")

DEFAULT_CATEGORY_NAME = "✧═════《🌏𝐒𝐭𝐚𝐭𝐮𝐬🌏》════✧"

PRESET_ALL_FORMAT = "✧ 𝐀𝐥𝐥 𝐌𝐞𝐦𝐛𝐞𝐫𝐬 : {count}"
PRESET_MEMBERS_FORMAT = "✧ 𝐌𝐞𝐦𝐛𝐞𝐫𝐬 : {count}"
PRESET_BOTS_FORMAT = "✧ 𝐁𝐨𝐭𝐬 : {count}"

# Rate limit oficial do Discord: máx. 2 edições de nome / 10 min por canal
RENAME_WINDOW_SEC = 600
RENAME_MAX_PER_WINDOW = 2
MIN_RENAME_INTERVAL_SEC = 60

UPDATE_LOOP_SEC = 300
EVENT_DEBOUNCE_SEC = 15

# UI
BUTTON_COOLDOWN_SEC = 1.5
AUTO_CLOSE_SEC = 3.5
PANEL_TIMEOUT_SEC = 300
SELECT_MAX_OPTIONS = 25
NEW_CHANNEL_VALUE = "__NEW__"

# Janela de queda diária de DNS do provedor (03:40 às 03:50 BRT)
DNS_BLACKOUT_START = (3, 40)
DNS_BLACKOUT_END = (3, 50)


# ─────────────────────────────────────────────────────────────
# UTILITÁRIOS DE TEMPO, FORMATO E PERMISSÃO
# ─────────────────────────────────────────────────────────────
def _now_str() -> str:
    return datetime.now(_BR_TZ).strftime("%d-%m-%Y %H:%M:%S")


def _in_dns_blackout() -> bool:
    now = datetime.now(_BR_TZ)
    hm = (now.hour, now.minute)
    return DNS_BLACKOUT_START <= hm <= DNS_BLACKOUT_END


def _normalize_format(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return "Counter : {number}"
    if "{number}" not in text and "{count}" not in text:
        # Reserva espaço para " {number}" (9 chars) dentro do limite de 92
        text = f"{text[:83].rstrip()} {{number}}"
    return text[:92]

# 1. Helper seguro (aceita {number} e mantém compatibilidade com {count} já salvo no counter.db)
def _format_counter_name(fmt: str, count: int) -> str:
    clean = (fmt or "").strip()
    if not clean:
        return f"Members: {count}"
    if "{number}" not in clean and "{count}" not in clean:
        clean = f"{clean} {{number}}"
    return clean.replace("{number}", str(count)).replace("{count}", str(count))

def _parse_role_list(raw: Any) -> Set[int]:
    """Aceita inteiro único, string com vírgulas ou lista JSON da coluna 'admin'."""
    if raw is None:
        return set()
    if isinstance(raw, int):
        return {raw} if raw > 0 else set()
    if isinstance(raw, (list, tuple, set)):
        out: Set[int] = set()
        for item in raw:
            try:
                val = int(item)
                if val > 0:
                    out.add(val)
            except (TypeError, ValueError):
                continue
        return out
    text = str(raw).strip()
    if not text:
        return set()
    if text.startswith("["):
        try:
            return _parse_role_list(json.loads(text))
        except Exception:
            pass
    out = set()
    for part in text.split(","):
        part = part.strip()
        if part.isdigit():
            val = int(part)
            if val > 0:
                out.add(val)
    return out


def _has_bot_admin(bot: commands.Bot, member: Union[discord.Member, discord.User]) -> bool:
    """Libera para Dono do Bot, Dono do Servidor, Admin nativo ou cargo 'admin' em guilds.db."""
    if not isinstance(member, discord.Member):
        return False
    guild = member.guild

    owner_id = getattr(bot, "owner_id", None)
    owner_ids = getattr(bot, "owner_ids", None) or ()
    if (owner_id and member.id == owner_id) or (member.id in owner_ids):
        return True

    if member.id == guild.owner_id or member.guild_permissions.administrator:
        return True

    if HAS_GUILD_MANAGER and get_guild_config is not None:
        try:
            cfg = get_guild_config(guild.id)
            admin_roles = _parse_role_list(cfg.get("admin"))
            if admin_roles and any(r.id in admin_roles for r in member.roles):
                return True
        except Exception as e:
            logger.warning("Erro ao ler admin de guilds.db para guild %s: %s", guild.id, e)

    return False


async def _safe_delete_original(interaction: discord.Interaction, delay: float = AUTO_CLOSE_SEC) -> None:
    if delay > 0:
        await asyncio.sleep(delay)
    try:
        await interaction.delete_original_response()
    except (discord.NotFound, discord.HTTPException):
        pass


# ─────────────────────────────────────────────────────────────
# BANCO DE DADOS LOCAL (data/counter/counter.db)
# ─────────────────────────────────────────────────────────────
@dataclass
class CounterSpec:
    channel: int
    guild: int
    role: str        # "ALL" ou ID numérico do cargo como string
    format: str
    created_at: Optional[str] = None


class CounterDB:
    """Gerencia as tabelas 'counter_guilds' e 'counters' em data/counter/counter.db."""

    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self.init_db()

    @contextmanager
    def _conn(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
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

    def init_db(self) -> None:
        with self._conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS counter_guilds (
                    guild INTEGER PRIMARY KEY,
                    category INTEGER DEFAULT NULL,
                    updated_at TEXT DEFAULT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS counters (
                    channel INTEGER PRIMARY KEY,
                    guild INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    format TEXT NOT NULL,
                    created_at TEXT DEFAULT NULL
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_counters_guild
                ON counters (guild)
            """)

    def migrate_from_legacy_json(self, json_path: str = LEGACY_JSON_PATH) -> int:
        """
        Migra data/counter/multi_counters.json -> counter.db uma única vez,
        apenas se o banco ainda estiver vazio. Mantém o JSON antigo intacto
        como backup para você conferir antes de apagar.
        """
        if not os.path.exists(json_path):
            return 0

        with self._conn() as conn:
            count_c = conn.execute("SELECT COUNT(*) FROM counters").fetchone()[0]
            count_g = conn.execute("SELECT COUNT(*) FROM counter_guilds").fetchone()[0]
            if count_c > 0 or count_g > 0:
                return 0

        try:
            with open(json_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as e:
            logger.warning("Não foi possível ler %s para migração: %s", json_path, e)
            return 0

        if not isinstance(raw, dict):
            return 0

        migrated = 0
        now = _now_str()

        with self._conn() as conn:
            for guild_str, data in raw.items():
                if not str(guild_str).isdigit() or not isinstance(data, dict):
                    continue
                gid = int(guild_str)

                cat_raw = data.get("category_id") or data.get("category")
                cat_id = int(cat_raw) if cat_raw and str(cat_raw).isdigit() else None
                if cat_id is not None:
                    conn.execute(
                        """
                        INSERT INTO counter_guilds (guild, category, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(guild) DO UPDATE SET
                            category = excluded.category,
                            updated_at = excluded.updated_at
                        """,
                        (gid, cat_id, now),
                    )

                for item in data.get("counters", []):
                    if not isinstance(item, dict):
                        continue
                    ch_raw = item.get("channel_id") or item.get("channel")
                    role_raw = item.get("role_id") if "role_id" in item else item.get("role")
                    fmt_raw = item.get("name_format") or item.get("format") or "{count}"

                    if not ch_raw or not str(ch_raw).isdigit():
                        continue
                    ch_id = int(ch_raw)

                    role_str = str(role_raw).strip() if role_raw is not None else ""
                    if role_str.upper() == "ALL":
                        role_norm = "ALL"
                    elif role_str.isdigit():
                        role_norm = role_str
                        if int(role_str) == gid:
                            logger.warning(
                                "[COUNTER] Migração: guild %s, canal %s está com role=%s "
                                "igual ao ID do servidor (@everyone). Revise no /counter se "
                                "queria usar 'ALL' ou o cargo de Membros.",
                                gid, ch_id, role_norm,
                            )
                    else:
                        continue

                    fmt_norm = _normalize_format(str(fmt_raw))
                    conn.execute(
                        """
                        INSERT INTO counters (channel, guild, role, format, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(channel) DO UPDATE SET
                            guild = excluded.guild,
                            role = excluded.role,
                            format = excluded.format
                        """,
                        (ch_id, gid, role_norm, fmt_norm, now),
                    )
                    migrated += 1

        if migrated > 0:
            logger.info(
                "[COUNTER] Migrados %d contadores de multi_counters.json para counter.db. "
                "O JSON antigo foi mantido como backup até você conferi-lo.",
                migrated,
            )
        return migrated

    def get_category(self, guild_id: int) -> Optional[int]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT category FROM counter_guilds WHERE guild = ?",
                (int(guild_id),),
            ).fetchone()
        return int(row["category"]) if row and row["category"] else None

    def set_category(self, guild_id: int, category_id: Optional[int]) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO counter_guilds (guild, category, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(guild) DO UPDATE SET
                    category = excluded.category,
                    updated_at = excluded.updated_at
                """,
                (int(guild_id), int(category_id) if category_id else None, _now_str()),
            )

    def get_counters(self, guild_id: int) -> List[CounterSpec]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT channel, guild, role, format, created_at FROM counters WHERE guild = ? ORDER BY rowid ASC",
                (int(guild_id),),
            ).fetchall()
        return [
            CounterSpec(
                channel=int(r["channel"]),
                guild=int(r["guild"]),
                role=str(r["role"]),
                format=str(r["format"]),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def get_counter(self, channel_id: int) -> Optional[CounterSpec]:
        with self._conn() as conn:
            r = conn.execute(
                "SELECT channel, guild, role, format, created_at FROM counters WHERE channel = ?",
                (int(channel_id),),
            ).fetchone()
        if not r:
            return None
        return CounterSpec(
            channel=int(r["channel"]),
            guild=int(r["guild"]),
            role=str(r["role"]),
            format=str(r["format"]),
            created_at=r["created_at"],
        )

    def upsert_counter(self, guild_id: int, channel_id: int, role: str, fmt: str) -> CounterSpec:
        role_norm = "ALL" if str(role).upper() == "ALL" else str(int(role))
        fmt_norm = _normalize_format(fmt)
        now = _now_str()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO counters (channel, guild, role, format, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(channel) DO UPDATE SET
                    guild = excluded.guild,
                    role = excluded.role,
                    format = excluded.format
                """,
                (int(channel_id), int(guild_id), role_norm, fmt_norm, now),
            )
        return CounterSpec(
            channel=int(channel_id),
            guild=int(guild_id),
            role=role_norm,
            format=fmt_norm,
            created_at=now,
        )

    def delete_counter(self, channel_id: int, guild_id: Optional[int] = None) -> bool:
        with self._conn() as conn:
            if guild_id is not None:
                cur = conn.execute(
                    "DELETE FROM counters WHERE channel = ? AND guild = ?",
                    (int(channel_id), int(guild_id)),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM counters WHERE channel = ?",
                    (int(channel_id),),
                )
            return cur.rowcount > 0


# ─────────────────────────────────────────────────────────────
# UI: MODAL DE FORMATO + PAINEL DINÂMICO (/counter)
# ─────────────────────────────────────────────────────────────
class CounterFormatModal(discord.ui.Modal, title="Texto / Formato do Contador"):
    format_input = discord.ui.TextInput(
        label="Formato do canal (use {number} ou {count})",
        placeholder="Ex.: ✧ VIPs : {number}",
        max_length=90,
        required=True,
    )

    def __init__(self, view: "CounterPanelView"):
        super().__init__()
        self.panel_view = view
        self.format_input.default = view.add_format

    async def on_submit(self, interaction: discord.Interaction):
        self.panel_view.add_format = _normalize_format(self.format_input.value)
        self.panel_view.rebuild()
        await interaction.response.edit_message(
            embed=self.panel_view.build_embed(),
            view=self.panel_view,
        )
        
class CounterPanelView(discord.ui.View):
    """Painel efêmero único do /counter (Preset | Add / Edit | Remove), em até 5 linhas."""

    def __init__(self, cog: "CounterCog", guild: discord.Guild, author_id: int):
        super().__init__(timeout=PANEL_TIMEOUT_SEC)
        self.cog = cog
        self.guild = guild
        self.author_id = author_id

        self.mode: str = "preset"  # "preset" | "add" | "remove"
        self.message: Optional[discord.Message] = None
        self._last_click: Dict[int, float] = {}
        self._btn_all: Optional[discord.ui.Button] = None

        # Estado do modo Preset
        self.preset_members_role: Optional[discord.Role] = None
        self.preset_bots_role: Optional[discord.Role] = None

        # Estado do modo Add / Edit
        self.add_channel_value: str = NEW_CHANNEL_VALUE
        self.add_role: Optional[str] = None  # "ALL" ou str(role.id)
        self.add_format: str = "✧ VIPs : {count}"
        self.add_is_existing_counter: bool = False

        # Estado do modo Remove
        self.remove_channel_id: Optional[int] = None

        self.rebuild()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "❌ Apenas quem abriu este painel pode usá-lo.",
                ephemeral=True,
                delete_after=6,
            )
            return False
        return True

    def _on_cooldown(self, user_id: int) -> bool:
        now = time.monotonic()
        last = self._last_click.get(user_id, 0.0)
        if now - last < BUTTON_COOLDOWN_SEC:
            return True
        self._last_click[user_id] = now
        return False

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.edit(view=None)
            except (discord.NotFound, discord.HTTPException):
                pass

    def _role_label(self, role_val: Optional[str]) -> str:
        if not role_val:
            return "`não selecionado`"
        if role_val.upper() == "ALL":
            return "🌐 Total do servidor (`ALL`)"
        role = self.guild.get_role(int(role_val)) if role_val.isdigit() else None
        return role.mention if role else f"`ID {role_val} (removido)`"

    def _build_voice_options(self) -> Tuple[List[discord.SelectOption], bool]:
        """
        Retorna até 25 opções para o Select do modo Add / Edit:
        - Sempre inclui 'Criar canal privado novo' no topo.
        - Prioriza contadores já cadastrados e canais da categoria de Status,
          depois ordena o restante por categoria/posição (evita bug de busca Unicode).
        """
        existing_map = {c.channel: c for c in self.cog.db.get_counters(self.guild.id)}
        saved_cat_id = self.cog.db.get_category(self.guild.id)

        options: List[discord.SelectOption] = [
            discord.SelectOption(
                label="➕ Criar canal privado novo",
                value=NEW_CHANNEL_VALUE,
                description="Cria na categoria de Status automaticamente",
                default=(self.add_channel_value == NEW_CHANNEL_VALUE),
            )
        ]

        voice_channels = list(self.guild.voice_channels)

        def sort_key(ch: discord.VoiceChannel):
            is_counter = 0 if ch.id in existing_map else 1
            in_status = 0 if (saved_cat_id and ch.category_id == saved_cat_id) else 1
            cat_pos = ch.category.position if ch.category else -1
            return (is_counter, in_status, cat_pos, ch.position)

        voice_channels.sort(key=sort_key)
        truncated = len(voice_channels) > (SELECT_MAX_OPTIONS - 1)

        for ch in voice_channels[: SELECT_MAX_OPTIONS - 1]:
            cat_name = ch.category.name if ch.category else "Sem categoria"
            prefix = "📊 " if ch.id in existing_map else ""
            desc = f"{cat_name} • já é contador" if ch.id in existing_map else cat_name
            options.append(
                discord.SelectOption(
                    label=f"{prefix}{ch.name}"[:100],
                    value=str(ch.id),
                    description=desc[:100],
                    default=(self.add_channel_value == str(ch.id)),
                )
            )

        return options, truncated

    def build_embed(self) -> discord.Embed:
        counters = self.cog.db.get_counters(self.guild.id)
        cat_id = self.cog.db.get_category(self.guild.id)
        cat_obj = self.guild.get_channel(cat_id) if cat_id else None
        cat_text = (
            f"`{cat_obj.name}`"
            if isinstance(cat_obj, discord.CategoryChannel)
            else "`será criada automaticamente`"
        )

        embed = discord.Embed(
            title="📊 Painel de Contadores",
            color=discord.Color.blurple(),
        )

        if self.mode == "preset":
            total_now = self.guild.member_count or len(self.guild.members)
            m_txt = self.preset_members_role.mention if self.preset_members_role else "`não selecionado`"
            b_txt = self.preset_bots_role.mention if self.preset_bots_role else "`não selecionado`"
            embed.description = (
                "Cria (ou atualiza sem duplicar) os **3 canais privados** na categoria de Status:\n"
                f"• `{_format_counter_name(PRESET_ALL_FORMAT, total_now)}` *(automático)*\n"
                f"• `{PRESET_MEMBERS_FORMAT}` → {m_txt}\n"
                f"• `{PRESET_BOTS_FORMAT}` → {b_txt}"
            )
            embed.add_field(name="Categoria", value=cat_text, inline=True)
            embed.add_field(name="Ativos agora", value=f"`{len(counters)}` contador(es)", inline=True)

        elif self.mode == "add":
            if self.add_channel_value == NEW_CHANNEL_VALUE:
                ch_txt = "➕ Novo canal privado na categoria de Status"
            else:
                ch = self.guild.get_channel(int(self.add_channel_value))
                tag = " *(editando contador existente)*" if self.add_is_existing_counter else ""
                ch_txt = f"{ch.mention}{tag}" if ch else f"`ID {self.add_channel_value}`"

            preview_count = self.cog.count_members(self.guild, self.add_role) if self.add_role else 0
            preview_name = _format_counter_name(self.add_format, preview_count)

            embed.description = (
                "Crie um canal novo ou escolha um canal existente para vincular/editar.\n"
                "Se o canal já for um contador, salvar substitui a configuração dele."
            )
            embed.add_field(name="Canal", value=ch_txt, inline=False)
            embed.add_field(name="Cargo / Alvo", value=self._role_label(self.add_role), inline=True)
            embed.add_field(name="Formato", value=f"`{self.add_format}`", inline=True)
            embed.add_field(name="Prévia do nome", value=f"`{preview_name}`", inline=False)

        else:  # remove
            embed.description = (
                "Selecione um contador ativo para **desvincular** (mantém o canal no servidor) "
                "ou **apagar o canal** definitivamente."
            )
            if counters:
                lines = []
                for c in counters[:12]:
                    ch = self.guild.get_channel(c.channel)
                    ch_name = ch.mention if ch else f"`ID {c.channel} (sumido)`"
                    lines.append(f"• {ch_name} → {self._role_label(c.role)}")
                if len(counters) > 12:
                    lines.append(f"*… e mais {len(counters) - 12}*")
                embed.add_field(name=f"Contadores ativos ({len(counters)})", value="\n".join(lines), inline=False)
            else:
                embed.add_field(name="Contadores ativos", value="Nenhum contador configurado ainda.", inline=False)

        embed.set_footer(text="Apenas você vê este painel • fecha após salvar ou em 5 min")
        return embed

    def rebuild(self) -> None:
        self.clear_items()
        self._btn_all = None

        # ROW 0: Seletor de ação principal
        mode_select = discord.ui.Select(
            placeholder="Escolha a ação...",
            row=0,
            options=[
                discord.SelectOption(
                    label="Preset",
                    value="preset",
                    description="Cria ou atualiza All Members, Members e Bots",
                    emoji="✨",
                    default=(self.mode == "preset"),
                ),
                discord.SelectOption(
                    label="Add / Edit",
                    value="add",
                    description="Cria canal novo ou configura/edita um existente",
                    emoji="➕",
                    default=(self.mode == "add"),
                ),
                discord.SelectOption(
                    label="Remove",
                    value="remove",
                    description="Desvincula ou apaga um contador ativo",
                    emoji="🗑️",
                    default=(self.mode == "remove"),
                ),
            ],
        )
        mode_select.callback = self._on_mode_change
        self.add_item(mode_select)

        if self.mode == "preset":
            m_select = discord.ui.RoleSelect(
                placeholder="Selecione o cargo de Membros (humanos)...",
                min_values=1,
                max_values=1,
                row=1,
            )
            m_select.callback = self._on_preset_members
            self.add_item(m_select)

            b_select = discord.ui.RoleSelect(
                placeholder="Selecione o cargo de Bots...",
                min_values=1,
                max_values=1,
                row=2,
            )
            b_select.callback = self._on_preset_bots
            self.add_item(b_select)

            btn_create = discord.ui.Button(
                label="Criar / Atualizar Preset",
                emoji="✅",
                style=discord.ButtonStyle.success,
                row=3,
            )
            btn_create.callback = self._on_preset_save
            self.add_item(btn_create)

            btn_close = discord.ui.Button(
                label="Fechar",
                emoji="✖️",
                style=discord.ButtonStyle.secondary,
                row=3,
            )
            btn_close.callback = self._on_close
            self.add_item(btn_close)

        elif self.mode == "add":
            opts, truncated = self._build_voice_options()
            ph = "Canal de voz (mostrando até 24)..." if truncated else "Escolha o canal de voz (ou criar novo)..."
            ch_select = discord.ui.Select(
                placeholder=ph,
                options=opts,
                row=1,
            )
            ch_select.callback = self._on_add_channel
            self.add_item(ch_select)

            r_select = discord.ui.RoleSelect(
                placeholder="Escolha o cargo a contar (ou use Total ALL abaixo)...",
                min_values=1,
                max_values=1,
                row=2,
            )
            r_select.callback = self._on_add_role
            self.add_item(r_select)

            btn_fmt = discord.ui.Button(
                label="Texto / Formato",
                emoji="✏️",
                style=discord.ButtonStyle.primary,
                row=3,
            )
            btn_fmt.callback = self._on_add_format_modal
            self.add_item(btn_fmt)

            all_active = (self.add_role == "ALL")
            btn_all = discord.ui.Button(
                label="Usar Total (ALL)",
                emoji="🌐",
                style=discord.ButtonStyle.primary if all_active else discord.ButtonStyle.secondary,
                row=3,
            )
            btn_all.callback = self._on_add_use_all
            self._btn_all = btn_all
            self.add_item(btn_all)

            btn_save = discord.ui.Button(
                label="Salvar",
                emoji="✅",
                style=discord.ButtonStyle.success,
                row=4,
            )
            btn_save.callback = self._on_add_save
            self.add_item(btn_save)

            btn_close = discord.ui.Button(
                label="Fechar",
                emoji="✖️",
                style=discord.ButtonStyle.secondary,
                row=4,
            )
            btn_close.callback = self._on_close
            self.add_item(btn_close)

        else:  # remove
            counters = self.cog.db.get_counters(self.guild.id)

            if counters:
                rm_opts: List[discord.SelectOption] = []
                for c in counters[:SELECT_MAX_OPTIONS]:
                    ch = self.guild.get_channel(c.channel)
                    ch_label = ch.name if ch else f"Canal removido ({c.channel})"
                    role_desc = "ALL" if c.role.upper() == "ALL" else f"Cargo {c.role}"
                    if c.role.isdigit():
                        r_obj = self.guild.get_role(int(c.role))
                        if r_obj:
                            role_desc = f"@{r_obj.name}"
                    rm_opts.append(
                        discord.SelectOption(
                            label=ch_label[:100],
                            value=str(c.channel),
                            description=f"{role_desc} • {c.format}"[:100],
                            default=(self.remove_channel_id == c.channel),
                        )
                    )
                rm_select = discord.ui.Select(
                    placeholder="Selecione o contador para remover...",
                    options=rm_opts,
                    row=1,
                )
                rm_select.callback = self._on_remove_select
            else:
                rm_select = discord.ui.Select(
                    placeholder="Nenhum contador cadastrado neste servidor",
                    options=[discord.SelectOption(label="Vazio", value="none")],
                    disabled=True,
                    row=1,
                )
            self.add_item(rm_select)

            has_sel = self.remove_channel_id is not None
            btn_unlink = discord.ui.Button(
                label="Desvincular",
                emoji="🔌",
                style=discord.ButtonStyle.primary,
                disabled=not has_sel,
                row=2,
            )
            btn_unlink.callback = self._on_remove_unlink
            self.add_item(btn_unlink)

            btn_delete = discord.ui.Button(
                label="Apagar canal",
                emoji="🗑️",
                style=discord.ButtonStyle.danger,
                disabled=not has_sel,
                row=2,
            )
            btn_delete.callback = self._on_remove_delete
            self.add_item(btn_delete)

            btn_close = discord.ui.Button(
                label="Fechar",
                emoji="✖️",
                style=discord.ButtonStyle.secondary,
                row=2,
            )
            btn_close.callback = self._on_close
            self.add_item(btn_close)

    # ─── Callbacks ───
    async def _on_mode_change(self, interaction: discord.Interaction):
        self.mode = interaction.data["values"][0]
        if self.mode == "remove":
            counters = self.cog.db.get_counters(self.guild.id)
            valid_ids = {c.channel for c in counters}
            if self.remove_channel_id not in valid_ids:
                self.remove_channel_id = counters[0].channel if len(counters) == 1 else None
        self.rebuild()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_preset_members(self, interaction: discord.Interaction):
        role_id = int(interaction.data["values"][0])
        self.preset_members_role = self.guild.get_role(role_id)
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_preset_bots(self, interaction: discord.Interaction):
        role_id = int(interaction.data["values"][0])
        self.preset_bots_role = self.guild.get_role(role_id)
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_preset_save(self, interaction: discord.Interaction):
        if self._on_cooldown(interaction.user.id):
            return await interaction.response.send_message(
                "⏳ Aguarde um instante antes de clicar de novo.",
                ephemeral=True,
                delete_after=4,
            )

        if not self.preset_members_role or not self.preset_bots_role:
            return await interaction.response.send_message(
                "❌ Selecione os cargos de **Membros** e **Bots** antes de criar o preset.",
                ephemeral=True,
                delete_after=6,
            )

        await interaction.response.defer(ephemeral=True)
        try:
            category, results = await self.cog.apply_preset(
                self.guild,
                self.preset_members_role,
                self.preset_bots_role,
            )
        except discord.Forbidden:
            return await interaction.followup.send(
                "❌ Sem permissão para criar ou editar canais/categoria neste servidor.",
                ephemeral=True,
                delete_after=8,
            )
        except Exception as e:
            logger.exception("Erro ao aplicar preset de contadores em %s: %s", self.guild.id, e)
            return await interaction.followup.send(
                "❌ Ocorreu um erro ao montar o preset. Confira o log do bot.",
                ephemeral=True,
                delete_after=8,
            )

        lines = [f"• {ch.mention} *({status})*" for ch, status in results]
        done = discord.Embed(
            title="✅ Preset aplicado com sucesso!",
            description=f"**Categoria:** `{category.name}`\n\n" + "\n".join(lines),
            color=discord.Color.green(),
        )
        await interaction.edit_original_response(embed=done, view=None)
        self.stop()
        asyncio.create_task(_safe_delete_original(interaction))

    async def _on_add_channel(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        self.add_channel_value = val
        self.add_is_existing_counter = False

        if val != NEW_CHANNEL_VALUE and val.isdigit():
            existing = self.cog.db.get_counter(int(val))
            if existing and existing.guild == self.guild.id:
                self.add_role = existing.role
                self.add_format = existing.format
                self.add_is_existing_counter = True

        self.rebuild()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_add_role(self, interaction: discord.Interaction):
        self.add_role = str(interaction.data["values"][0])
        if self._btn_all is not None:
            self._btn_all.style = discord.ButtonStyle.secondary
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_add_use_all(self, interaction: discord.Interaction):
        self.add_role = "ALL"
        self.rebuild()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_add_format_modal(self, interaction: discord.Interaction):
        await interaction.response.send_modal(CounterFormatModal(self))

    async def _on_add_save(self, interaction: discord.Interaction):
        if self._on_cooldown(interaction.user.id):
            return await interaction.response.send_message(
                "⏳ Aguarde um instante antes de clicar de novo.",
                ephemeral=True,
                delete_after=4,
            )

        if not self.add_role:
            return await interaction.response.send_message(
                "❌ Selecione um **cargo** ou clique em **Usar Total (ALL)** antes de salvar.",
                ephemeral=True,
                delete_after=6,
            )

        await interaction.response.defer(ephemeral=True)
        try:
            count = self.cog.count_members(self.guild, self.add_role)
            final_fmt = _normalize_format(self.add_format)
            target_name = _format_counter_name(final_fmt, count)

            if self.add_channel_value == NEW_CHANNEL_VALUE:
                category = await self.cog.get_or_create_category(self.guild)
                channel = await self.cog.create_private_voice_channel(self.guild, category, target_name)
                action_label = "Contador criado"
            else:
                ch = self.guild.get_channel(int(self.add_channel_value))
                if not isinstance(ch, discord.VoiceChannel):
                    return await interaction.followup.send(
                        "❌ Canal de voz não encontrado. Selecione outro canal.",
                        ephemeral=True,
                        delete_after=6,
                    )
                channel = ch
                action_label = "Contador atualizado" if self.add_is_existing_counter else "Contador vinculado"
                await self.cog.safe_rename(channel, target_name, force=True)

            self.cog.db.upsert_counter(self.guild.id, channel.id, self.add_role, final_fmt)

        except discord.Forbidden:
            return await interaction.followup.send(
                "❌ Sem permissão para criar ou editar canais de voz neste servidor.",
                ephemeral=True,
                delete_after=8,
            )
        except Exception as e:
            logger.exception("Erro ao salvar contador em %s: %s", self.guild.id, e)
            return await interaction.followup.send(
                "❌ Ocorreu um erro ao salvar o contador. Confira o log do bot.",
                ephemeral=True,
                delete_after=8,
            )

        done = discord.Embed(
            title=f"✅ {action_label}!",
            description=(
                f"• **Canal:** {channel.mention}\n"
                f"• **Alvo:** {self._role_label(self.add_role)}\n"
                f"• **Formato:** `{final_fmt}`"
            ),
            color=discord.Color.green(),
        )
        await interaction.edit_original_response(embed=done, view=None)
        self.stop()
        asyncio.create_task(_safe_delete_original(interaction))

    async def _on_remove_select(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        self.remove_channel_id = int(val) if val.isdigit() else None
        self.rebuild()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_remove_unlink(self, interaction: discord.Interaction):
        if self._on_cooldown(interaction.user.id):
            return await interaction.response.send_message(
                "⏳ Aguarde um instante antes de clicar de novo.",
                ephemeral=True,
                delete_after=4,
            )
        if not self.remove_channel_id:
            return await interaction.response.send_message(
                "❌ Selecione um contador primeiro.",
                ephemeral=True,
                delete_after=5,
            )

        ch_id = self.remove_channel_id
        self.cog.db.delete_counter(ch_id, self.guild.id)
        done = discord.Embed(
            title="✅ Contador desvinculado!",
            description=f"O canal `{ch_id}` saiu do `counter.db`, mas continua intacto no servidor.",
            color=discord.Color.green(),
        )
        await interaction.response.edit_message(embed=done, view=None)
        self.stop()
        asyncio.create_task(_safe_delete_original(interaction))

    async def _on_remove_delete(self, interaction: discord.Interaction):
        if self._on_cooldown(interaction.user.id):
            return await interaction.response.send_message(
                "⏳ Aguarde um instante antes de clicar de novo.",
                ephemeral=True,
                delete_after=4,
            )
        if not self.remove_channel_id:
            return await interaction.response.send_message(
                "❌ Selecione um contador primeiro.",
                ephemeral=True,
                delete_after=5,
            )

        await interaction.response.defer(ephemeral=True)
        ch_id = self.remove_channel_id
        ch = self.guild.get_channel(ch_id)
        deleted_note = "apagado do servidor"

        if ch:
            try:
                await ch.delete(reason="Counter: removido pelo painel /counter")
            except discord.NotFound:
                deleted_note = "já não existia no servidor"
            except discord.Forbidden:
                return await interaction.followup.send(
                    "❌ Sem permissão para apagar o canal (use **Desvincular** se preferir manter).",
                    ephemeral=True,
                    delete_after=8,
                )
        else:
            deleted_note = "já não existia no servidor"

        self.cog.db.delete_counter(ch_id, self.guild.id)
        done = discord.Embed(
            title="🗑️ Contador removido!",
            description=f"Canal `{ch_id}` ({deleted_note}) e removido do `counter.db`.",
            color=discord.Color.orange(),
        )
        await interaction.edit_original_response(embed=done, view=None)
        self.stop()
        asyncio.create_task(_safe_delete_original(interaction))

    async def _on_close(self, interaction: discord.Interaction):
        self.stop()
        try:
            await interaction.response.defer()
        except (discord.NotFound, discord.HTTPException):
            pass
        await _safe_delete_original(interaction, delay=0.0)


# ─────────────────────────────────────────────────────────────
# COG PRINCIPAL
# ─────────────────────────────────────────────────────────────
class CounterCog(commands.Cog):
    """Sistema de contadores em canais de voz (SQLite próprio + painel único /counter)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = CounterDB(DB_PATH)
        self.db.migrate_from_legacy_json(LEGACY_JSON_PATH)

        self._update_lock = asyncio.Lock()
        self._pending_guilds: Set[int] = set()
        self._debounce_tasks: Dict[int, asyncio.Task] = {}

        # Janela deslizante por canal: até 2 edições / 600s + mín. 60s entre edições
        self._rename_history: Dict[int, Deque[float]] = {}
        self._last_applied_name: Dict[int, str] = {}

    async def cog_load(self) -> None:
        if not self.update_loop.is_running():
            self.update_loop.start()

    def cog_unload(self) -> None:
        self.update_loop.cancel()
        for task in list(self._debounce_tasks.values()):
            if not task.done():
                task.cancel()
        self._debounce_tasks.clear()

    def count_members(self, guild: discord.Guild, role_val: str) -> int:
        if str(role_val).upper() == "ALL":
            return guild.member_count or len(guild.members)
        if not str(role_val).isdigit():
            return 0
        role = guild.get_role(int(role_val))
        return len(role.members) if role else 0

    async def get_or_create_category(self, guild: discord.Guild) -> discord.CategoryChannel:
        cat_id = self.db.get_category(guild.id)
        if cat_id:
            existing = guild.get_channel(cat_id)
            if isinstance(existing, discord.CategoryChannel):
                return existing

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(connect=False, view_channel=True)
        }
        category = await guild.create_category(
            name=DEFAULT_CATEGORY_NAME,
            overwrites=overwrites,
            reason="Counter: categoria de Status",
        )
        self.db.set_category(guild.id, category.id)
        return category

    async def create_private_voice_channel(
        self,
        guild: discord.Guild,
        category: discord.CategoryChannel,
        name: str,
    ) -> discord.VoiceChannel:
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(connect=False, view_channel=True)
        }
        return await guild.create_voice_channel(
            name=name[:100],
            category=category,
            overwrites=overwrites,
            reason="Counter: criação de canal contador",
        )

    def _can_rename_now(self, channel_id: int) -> bool:
        now = time.monotonic()
        hist = self._rename_history.get(channel_id)
        if not hist:
            return True
        while hist and now - hist[0] >= RENAME_WINDOW_SEC:
            hist.popleft()
        if not hist:
            return True
        if now - hist[-1] < MIN_RENAME_INTERVAL_SEC:
            return False
        return len(hist) < RENAME_MAX_PER_WINDOW

    def _record_rename(self, channel_id: int, new_name: str) -> None:
        hist = self._rename_history.setdefault(channel_id, deque())
        hist.append(time.monotonic())
        self._last_applied_name[channel_id] = new_name

    async def safe_rename(
        self,
        channel: discord.VoiceChannel,
        new_name: str,
        *,
        force: bool = False,
    ) -> bool:
        clean_name = new_name[:100]
        if channel.name == clean_name:
            self._last_applied_name[channel.id] = clean_name
            return False

        if not force:
            if self._last_applied_name.get(channel.id) == clean_name:
                return False
            if not self._can_rename_now(channel.id):
                return False
        else:
            hist = self._rename_history.get(channel.id)
            if hist:
                now = time.monotonic()
                while hist and now - hist[0] >= RENAME_WINDOW_SEC:
                    hist.popleft()
                if len(hist) >= RENAME_MAX_PER_WINDOW:
                    return False

        try:
            await channel.edit(name=clean_name, reason="Counter: atualização")
            self._record_rename(channel.id, clean_name)
            return True
        except discord.HTTPException as e:
            logger.warning("[COUNTER] Falha ao renomear canal %s: %s", channel.id, e)
            return False

    async def apply_preset(
        self,
        guild: discord.Guild,
        members_role: discord.Role,
        bots_role: discord.Role,
    ) -> Tuple[discord.CategoryChannel, List[Tuple[discord.VoiceChannel, str]]]:
        category = await self.get_or_create_category(guild)
        existing_specs = self.db.get_counters(guild.id)

        targets = [
            ("ALL", PRESET_ALL_FORMAT),
            (str(members_role.id), PRESET_MEMBERS_FORMAT),
            (str(bots_role.id), PRESET_BOTS_FORMAT),
        ]

        results: List[Tuple[discord.VoiceChannel, str]] = []
        used_channel_ids: Set[int] = set()

        for role_val, fmt in targets:
            count = self.count_members(guild, role_val)
            desired_name = _format_counter_name(fmt, count)

            matched_channel: Optional[discord.VoiceChannel] = None
            for spec in existing_specs:
                if spec.channel in used_channel_ids:
                    continue
                ch = guild.get_channel(spec.channel)
                if not isinstance(ch, discord.VoiceChannel):
                    continue
                if spec.format == fmt or spec.role == role_val:
                    matched_channel = ch
                    break

            if matched_channel is not None:
                used_channel_ids.add(matched_channel.id)
                self.db.upsert_counter(guild.id, matched_channel.id, role_val, fmt)
                await self.safe_rename(matched_channel, desired_name, force=True)
                results.append((matched_channel, "atualizado"))
            else:
                new_ch = await self.create_private_voice_channel(guild, category, desired_name)
                used_channel_ids.add(new_ch.id)
                self.db.upsert_counter(guild.id, new_ch.id, role_val, fmt)
                self._last_applied_name[new_ch.id] = desired_name
                results.append((new_ch, "criado"))

        return category, results

    async def update_guild_counters(self, guild: discord.Guild) -> None:
        if guild.unavailable:
            return
        specs = self.db.get_counters(guild.id)
        if not specs:
            return

        for spec in specs:
            channel = guild.get_channel(spec.channel)
            if not isinstance(channel, discord.VoiceChannel):
                if self.bot.is_ready():
                    self.db.delete_counter(spec.channel, guild.id)
                    self._rename_history.pop(spec.channel, None)
                    self._last_applied_name.pop(spec.channel, None)
                continue

            count = self.count_members(guild, spec.role)
            new_name = _format_counter_name(spec.format, count)
            await self.safe_rename(channel, new_name, force=False)

    def _schedule_guild_update(self, guild_id: int) -> None:
        if guild_id in self._pending_guilds:
            return
        self._pending_guilds.add(guild_id)

        async def _run():
            try:
                await asyncio.sleep(EVENT_DEBOUNCE_SEC)
                guild = self.bot.get_guild(guild_id)
                if guild and not _in_dns_blackout():
                    async with self._update_lock:
                        await self.update_guild_counters(guild)
            finally:
                self._pending_guilds.discard(guild_id)
                self._debounce_tasks.pop(guild_id, None)

        self._debounce_tasks[guild_id] = asyncio.create_task(_run())

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        self._schedule_guild_update(member.guild.id)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        self._schedule_guild_update(member.guild.id)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if before.roles != after.roles:
            self._schedule_guild_update(after.guild.id)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        guild_id = channel.guild.id
        if isinstance(channel, discord.VoiceChannel):
            self.db.delete_counter(channel.id, guild_id)
            self._rename_history.pop(channel.id, None)
            self._last_applied_name.pop(channel.id, None)
        elif isinstance(channel, discord.CategoryChannel):
            if self.db.get_category(guild_id) == channel.id:
                self.db.set_category(guild_id, None)

    @tasks.loop(seconds=UPDATE_LOOP_SEC)
    async def update_loop(self):
        if _in_dns_blackout():
            return
        async with self._update_lock:
            for guild in list(self.bot.guilds):
                await self.update_guild_counters(guild)

    @update_loop.before_loop
    async def before_update_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="counter", description="Configure voice channel counters for your server")
    @app_commands.guild_only()
    async def counter_cmd(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return

        if not _has_bot_admin(self.bot, interaction.user):
            return await interaction.response.send_message(
                "❌ Apenas o **Dono do Servidor**, **Administradores** ou o cargo configurado em `admin` podem usar `/counter`.",
                ephemeral=True,
                delete_after=8,
            )

        view = CounterPanelView(self, guild, interaction.user.id)
        try:
            await interaction.response.send_message(
                embed=view.build_embed(),
                view=view,
                ephemeral=True,
            )
            view.message = await interaction.original_response()
        except discord.NotFound:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(CounterCog(bot))