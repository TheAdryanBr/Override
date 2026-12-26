# cogs/autorole.py — Motor de cargos automáticos e temporários (Override)

import logging
import os
import re
import sqlite3
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

import discord
from discord import app_commands
from discord.ext import commands, tasks

try:
    from data.guilds.guild_manager import get_guild_config
except ImportError:
    get_guild_config = None

try:
    from utils import OWNER_ID
except ImportError:
    OWNER_ID = None

log = logging.getLogger(__name__)

# ─────────────────────────────
# CONSTANTES
# ─────────────────────────────
DB_DIR = os.path.join("data", "autorole")
DB_PATH = os.path.join(DB_DIR, "autorole.db")

BRT = timezone(timedelta(hours=-3))
BUTTON_COOLDOWN_SEC = 1.5
VIEW_TIMEOUT_SEC = 180.0
DAY_SECONDS = 86400
MAX_DAYS = 3650
MAX_CUSTOM_SLOTS = 19  # 1 (Novo) + 5 (fixos) + 19 (custom) = limite de 25 no Select

NEW_SLOT_KEY = "__new__"
PLATFORM_KEYS = ("tiktok", "twitch", "youtube")

FIXED_SLOTS: Tuple[Tuple[str, str], ...] = (
    ("default", "Cargo padrão"),
    ("bots", "Bots"),
    ("tiktok", "TikTok"),
    ("twitch", "Twitch"),
    ("youtube", "YouTube"),
)
RESERVED_KEYS = {k for k, _ in FIXED_SLOTS} | {NEW_SLOT_KEY}

VerifierFunc = Callable[[discord.Guild, discord.Member, int, str], Awaitable[bool]]


# ─────────────────────────────
# AUXILIARES
# ─────────────────────────────
def _is_dns_pause_window() -> bool:
    """Pula a janela diária de instabilidade/DNS (03:40–03:50 BRT)."""
    now = datetime.now(BRT)
    return now.hour == 3 and 40 <= now.minute < 50


def _slugify(label: str) -> str:
    norm = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "_", norm.lower()).strip("_")
    return slug[:32] or "slot"


def _format_duration(days: int) -> str:
    if days <= 0:
        return "Permanente"
    return f"{days} dia" if days == 1 else f"{days} dias"


def _can_manage_role(guild: discord.Guild, role: discord.Role) -> Optional[str]:
    """Retorna None se o bot puder gerenciar o cargo, ou a mensagem de motivo."""
    me = guild.me
    if not me or not me.guild_permissions.manage_roles:
        return "O bot não tem a permissão **Gerenciar Cargos**."
    if role == guild.default_role:
        return "Não é possível usar o cargo **@everyone**."
    if role.managed:
        return f"O cargo {role.mention} é gerenciado por uma integração/boost e não pode ser entregue pelo bot."
    if role >= me.top_role:
        return f"O cargo {role.mention} está acima ou no mesmo nível do maior cargo do bot."
    return None


def _has_admin_access(member: discord.Member) -> bool:
    if OWNER_ID is not None and member.id == int(OWNER_ID):
        return True
    if member.id == member.guild.owner_id:
        return True
    if member.guild_permissions.administrator:
        return True
    if get_guild_config is not None:
        try:
            cfg = get_guild_config(member.guild.id) or {}
            admin_role_id = cfg.get("admin")
            if admin_role_id:
                admin_role = member.guild.get_role(int(admin_role_id))
                if admin_role and admin_role in member.roles:
                    return True
        except Exception as e:
            log.warning("[AUTOROLE] Falha ao consultar permissão admin no guilds.db: %s", e)
    return False


# ─────────────────────────────
# BANCO DE DADOS (data/autorole/autorole.db)
# ─────────────────────────────
class AutoroleDB:
    def __init__(self, path: str = DB_PATH):
        self.path = path
        db_dir = os.path.dirname(self.path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=DELETE;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS autorole_slots (
                    guild INTEGER NOT NULL,
                    slot_key TEXT NOT NULL,
                    label TEXT NOT NULL,
                    role INTEGER DEFAULT NULL,
                    days INTEGER NOT NULL DEFAULT 0,
                    protected INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild, slot_key)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS autorole_active (
                    guild INTEGER NOT NULL,
                    user INTEGER NOT NULL,
                    role INTEGER NOT NULL,
                    source TEXT NOT NULL DEFAULT 'autorole',
                    expires_at INTEGER NOT NULL,
                    PRIMARY KEY (guild, user, role, source)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_autorole_expires ON autorole_active (expires_at)"
            )
            conn.commit()

    def ensure_fixed_slots(self, guild_id: int) -> None:
        with self._connect() as conn:
            for slot_key, label in FIXED_SLOTS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO autorole_slots (guild, slot_key, label, role, days, protected)
                    VALUES (?, ?, ?, NULL, 0, 1)
                    """,
                    (guild_id, slot_key, label),
                )
            conn.commit()

    def list_slots(self, guild_id: int) -> List[dict]:
        self.ensure_fixed_slots(guild_id)
        order_map = {key: idx for idx, (key, _) in enumerate(FIXED_SLOTS)}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM autorole_slots WHERE guild = ?",
                (guild_id,),
            ).fetchall()
        items = [dict(r) for r in rows]
        items.sort(
            key=lambda r: (
                0 if r["protected"] else 1,
                order_map.get(r["slot_key"], 999),
                r["label"].lower(),
            )
        )
        return items

    def get_slot(self, guild_id: int, slot_key: str) -> Optional[dict]:
        if slot_key in {k for k, _ in FIXED_SLOTS}:
            self.ensure_fixed_slots(guild_id)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM autorole_slots WHERE guild = ? AND slot_key = ?",
                (guild_id, slot_key),
            ).fetchone()
        return dict(row) if row else None

    def create_custom_slot(self, guild_id: int, label: str, days: int) -> Tuple[Optional[dict], Optional[str]]:
        self.ensure_fixed_slots(guild_id)
        with self._connect() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM autorole_slots WHERE guild = ? AND protected = 0",
                (guild_id,),
            ).fetchone()[0]
            if count >= MAX_CUSTOM_SLOTS:
                return None, f"Limite de {MAX_CUSTOM_SLOTS} opções customizadas atingido."

            existing_keys = {
                r["slot_key"]
                for r in conn.execute(
                    "SELECT slot_key FROM autorole_slots WHERE guild = ?",
                    (guild_id,),
                ).fetchall()
            }
            base = _slugify(label)
            key = base
            suffix = 2
            while key in RESERVED_KEYS or key in existing_keys:
                key = f"{base[:28]}_{suffix}"
                suffix += 1

            conn.execute(
                """
                INSERT INTO autorole_slots (guild, slot_key, label, role, days, protected)
                VALUES (?, ?, ?, NULL, ?, 0)
                """,
                (guild_id, key, label, days),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM autorole_slots WHERE guild = ? AND slot_key = ?",
                (guild_id, key),
            ).fetchone()
        return dict(row), None

    def update_slot_info(self, guild_id: int, slot_key: str, label: Optional[str], days: int) -> Optional[dict]:
        slot = self.get_slot(guild_id, slot_key)
        if not slot:
            return None
        new_label = slot["label"] if slot["protected"] or not label else label
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE autorole_slots
                SET label = ?, days = ?
                WHERE guild = ? AND slot_key = ?
                """,
                (new_label, days, guild_id, slot_key),
            )
            conn.commit()
        return self.get_slot(guild_id, slot_key)

    def set_slot_role(self, guild_id: int, slot_key: str, role_id: Optional[int]) -> Optional[dict]:
        if not self.get_slot(guild_id, slot_key):
            return None
        with self._connect() as conn:
            conn.execute(
                "UPDATE autorole_slots SET role = ? WHERE guild = ? AND slot_key = ?",
                (role_id, guild_id, slot_key),
            )
            conn.commit()
        return self.get_slot(guild_id, slot_key)

    def count_active_for_slot(self, guild_id: int, role_id: int, source: str) -> int:
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT COUNT(*) FROM autorole_active
                WHERE guild = ? AND role = ? AND source = ?
                """,
                (guild_id, role_id, source),
            ).fetchone()[0]

    def set_active(
        self,
        guild_id: int,
        user_id: int,
        role_id: int,
        source: str,
        days: int,
        extend: bool = True,
    ) -> int:
        now = int(time.time())
        with self._connect() as conn:
            base_ts = now
            if extend:
                row = conn.execute(
                    """
                    SELECT expires_at FROM autorole_active
                    WHERE guild = ? AND user = ? AND role = ? AND source = ?
                    """,
                    (guild_id, user_id, role_id, source),
                ).fetchone()
                if row and row["expires_at"] > now:
                    base_ts = row["expires_at"]
            expires_at = base_ts + (days * DAY_SECONDS)
            conn.execute(
                """
                INSERT OR REPLACE INTO autorole_active (guild, user, role, source, expires_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (guild_id, user_id, role_id, source, expires_at),
            )
            conn.commit()
        return expires_at

    def renew_active(self, guild_id: int, user_id: int, role_id: int, source: str, days: int) -> int:
        expires_at = int(time.time()) + (max(1, days) * DAY_SECONDS)
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE autorole_active
                SET expires_at = ?
                WHERE guild = ? AND user = ? AND role = ? AND source = ?
                """,
                (expires_at, guild_id, user_id, role_id, source),
            )
            conn.commit()
        return expires_at

    def delete_active(self, guild_id: int, user_id: int, role_id: int, source: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                DELETE FROM autorole_active
                WHERE guild = ? AND user = ? AND role = ? AND source = ?
                """,
                (guild_id, user_id, role_id, source),
            )
            conn.commit()

    def delete_active_for_role(self, guild_id: int, user_id: int, role_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM autorole_active WHERE guild = ? AND user = ? AND role = ?",
                (guild_id, user_id, role_id),
            )
            conn.commit()

    def delete_active_for_user(self, guild_id: int, user_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM autorole_active WHERE guild = ? AND user = ?",
                (guild_id, user_id),
            )
            conn.commit()

    def get_expired(self, now_ts: int) -> List[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT guild, user, role, source, expires_at
                FROM autorole_active
                WHERE expires_at <= ?
                ORDER BY expires_at ASC
                """,
                (now_ts,),
            ).fetchall()
        return [dict(r) for r in rows]

    def has_other_active_source(self, guild_id: int, user_id: int, role_id: int, exclude_source: str, now_ts: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM autorole_active
                WHERE guild = ? AND user = ? AND role = ?
                  AND source != ? AND expires_at > ?
                LIMIT 1
                """,
                (guild_id, user_id, role_id, exclude_source, now_ts),
            ).fetchone()
        return row is not None


# ─────────────────────────────
# UI — MODAL & PAINEL (3 LINHAS)
# ─────────────────────────────
class SlotModal(discord.ui.Modal):
    def __init__(self, view: "AutorolePanelView", slot: Optional[dict]):
        self.panel = view
        self.slot = slot
        is_new = slot is None
        is_protected = bool(slot and slot["protected"])

        title = "Criar opção de cargo" if is_new else f"Editar: {slot['label'][:36]}"
        super().__init__(title=title)

        self.name_input: Optional[discord.ui.TextInput] = None
        if not is_protected:
            self.name_input = discord.ui.TextInput(
                label="Nome da opção",
                placeholder="Ex.: VIP Loja",
                default="" if is_new else slot["label"],
                required=True,
                max_length=40,
            )
            self.add_item(self.name_input)

        self.days_input = discord.ui.TextInput(
            label="Tempo em dias (<= 0 = permanente)",
            placeholder="0 para permanente ou 1 a 3650",
            default="0" if is_new else str(slot["days"]),
            required=True,
            max_length=5,
        )
        self.add_item(self.days_input)

    async def on_submit(self, interaction: discord.Interaction):
        raw_days = (self.days_input.value or "").strip()
        try:
            parsed_days = int(raw_days)
        except ValueError:
            return await interaction.response.send_message(
                "❌ Informe um número inteiro para os dias (ex.: `0`, `7`, `30`).",
                ephemeral=True,
                delete_after=8,
            )

        if parsed_days > MAX_DAYS:
            return await interaction.response.send_message(
                f"❌ O tempo máximo permitido é **{MAX_DAYS} dias**.",
                ephemeral=True,
                delete_after=8,
            )

        days = 0 if parsed_days <= 0 else parsed_days
        guild_id = interaction.guild_id

        if self.slot is None:
            label = (self.name_input.value or "").strip()
            if not label:
                return await interaction.response.send_message(
                    "❌ Informe um nome válido para a opção.",
                    ephemeral=True,
                    delete_after=8,
                )
            created, err = self.panel.cog.db.create_custom_slot(guild_id, label, days)
            if err:
                return await interaction.response.send_message(
                    f"❌ {err}",
                    ephemeral=True,
                    delete_after=8,
                )
            self.panel.selected_key = created["slot_key"]
            notice = f"✅ Opção **{created['label']}** criada ({_format_duration(days)}). Selecione o cargo abaixo."
        else:
            new_label = self.name_input.value.strip() if self.name_input else None
            updated = self.panel.cog.db.update_slot_info(guild_id, self.slot["slot_key"], new_label, days)
            if not updated:
                return await interaction.response.send_message(
                    "❌ Não foi possível atualizar essa opção.",
                    ephemeral=True,
                    delete_after=8,
                )
            self.panel.selected_key = updated["slot_key"]
            notice = f"✅ **{updated['label']}** atualizado ({_format_duration(days)})."

        self.panel.rebuild_components(interaction.guild)
        try:
            await interaction.response.edit_message(
                embed=self.panel.build_embed(interaction.guild, notice=notice),
                view=self.panel,
            )
        except (discord.NotFound, discord.HTTPException):
            pass


class AutorolePanelView(discord.ui.View):
    def __init__(self, cog: "AutoroleCog", guild: discord.Guild, author_id: int):
        super().__init__(timeout=VIEW_TIMEOUT_SEC)
        self.cog = cog
        self.guild_id = guild.id
        self.author_id = author_id
        self.selected_key = "default"
        self.message: Optional[discord.Message] = None
        self._last_click: Dict[int, float] = {}
        self.rebuild_components(guild)

    def _check_owner_and_cooldown(self, interaction: discord.Interaction, use_cooldown: bool = True) -> Optional[str]:
        if interaction.user.id != self.author_id:
            return "❌ Apenas quem abriu este painel pode usá-lo."
        if use_cooldown:
            now = time.monotonic()
            last = self._last_click.get(interaction.user.id, 0.0)
            if now - last < BUTTON_COOLDOWN_SEC:
                return "⏳ Aguarde um instante antes de clicar novamente."
            self._last_click[interaction.user.id] = now
        return None

    def _get_slots(self) -> List[dict]:
        return self.cog.db.list_slots(self.guild_id)

    def _get_selected_slot(self, slots: List[dict]) -> Optional[dict]:
        if self.selected_key == NEW_SLOT_KEY:
            return None
        for s in slots:
            if s["slot_key"] == self.selected_key:
                return s
        self.selected_key = slots[0]["slot_key"] if slots else NEW_SLOT_KEY
        return slots[0] if slots else None

    def rebuild_components(self, guild: discord.Guild) -> None:
        self.clear_items()
        slots = self._get_slots()
        selected_slot = self._get_selected_slot(slots)
        custom_count = sum(1 for s in slots if not s["protected"])

        # Row 0 — Select das opções (➕ Novo + 5 fixas + customizadas)
        options: List[discord.SelectOption] = []
        if custom_count < MAX_CUSTOM_SLOTS:
            options.append(
                discord.SelectOption(
                    label="➕ Novo",
                    value=NEW_SLOT_KEY,
                    description="Criar uma nova opção de cargo/tempo",
                    default=(self.selected_key == NEW_SLOT_KEY),
                )
            )
        for s in slots:
            desc = f"{_format_duration(s['days'])}"
            if s["role"]:
                role_obj = guild.get_role(s["role"])
                role_txt = f"@{role_obj.name}" if role_obj else "Cargo removido"
                desc = f"{role_txt} • {desc}"
            else:
                desc = f"Sem cargo • {desc}"
            options.append(
                discord.SelectOption(
                    label=s["label"][:100],
                    value=s["slot_key"],
                    description=desc[:100],
                    default=(s["slot_key"] == self.selected_key),
                )
            )

        slot_select = discord.ui.Select(
            placeholder="Selecione uma opção...",
            options=options[:25],
            min_values=1,
            max_values=1,
            row=0,
        )
        slot_select.callback = self._on_select_slot
        self.add_item(slot_select)

        # Row 1 — RoleSelect do cargo existente (limpar = desvincular)
        default_roles = []
        if selected_slot and selected_slot["role"]:
            role_obj = guild.get_role(selected_slot["role"])
            if role_obj:
                default_roles = [
                    discord.SelectDefaultValue(id=role_obj.id, type=discord.SelectDefaultValueType.role)
                ]

        role_select = discord.ui.RoleSelect(
            placeholder=(
                "Crie a opção primeiro antes de vincular um cargo"
                if selected_slot is None
                else "Selecione o cargo (limpe para desvincular)"
            ),
            min_values=0,
            max_values=1,
            default_values=default_roles,
            disabled=(selected_slot is None),
            row=1,
        )
        role_select.callback = self._on_select_role
        self.add_item(role_select)

        # Row 2 — Botões (Criar / Editar e Fechar)
        edit_btn = discord.ui.Button(
            label="Criar / Editar",
            style=discord.ButtonStyle.primary,
            row=2,
        )
        edit_btn.callback = self._on_edit_button
        self.add_item(edit_btn)

        close_btn = discord.ui.Button(
            label="Fechar",
            style=discord.ButtonStyle.secondary,
            row=2,
        )
        close_btn.callback = self._on_close_button
        self.add_item(close_btn)

    def build_embed(self, guild: discord.Guild, notice: Optional[str] = None) -> discord.Embed:
        slots = self._get_slots()
        selected = self._get_selected_slot(slots)

        embed = discord.Embed(
            title="⚙️ Autorole",
            color=discord.Color.blurple(),
        )

        if notice:
            embed.description = notice
        elif selected is None:
            embed.description = "Clique em **Criar / Editar** para criar uma nova opção de cargo e definir o tempo em dias."
        else:
            role_obj = guild.get_role(selected["role"]) if selected["role"] else None
            if selected["role"] and not role_obj:
                role_display = f"⚠️ Cargo não encontrado (`{selected['role']}`)"
            elif role_obj:
                role_display = f"{role_obj.mention} (`{role_obj.id}`)"
            else:
                role_display = "`Nenhum (desativado)`"

            kind = "Fixa (protegida)" if selected["protected"] else "Customizada"
            embed.add_field(name="Opção", value=f"**{selected['label']}** • {kind}", inline=True)
            embed.add_field(name="Duração", value=_format_duration(selected["days"]), inline=True)
            embed.add_field(name="Cargo vinculado", value=role_display, inline=False)

            if selected["days"] >= 1 and selected["role"]:
                active_count = self.cog.db.count_active_for_slot(
                    guild.id, selected["role"], selected["slot_key"]
                )
                embed.add_field(name="Ativos temporários", value=str(active_count), inline=True)

            embed.set_footer(text=f"ID da chave: {selected['slot_key']} • <= 0 dias = permanente | >= 1 = temporário")

        return embed

    async def _on_select_slot(self, interaction: discord.Interaction):
        err = self._check_owner_and_cooldown(interaction, use_cooldown=False)
        if err:
            return await interaction.response.send_message(err, ephemeral=True, delete_after=6)

        self.selected_key = interaction.data["values"][0]
        self.rebuild_components(interaction.guild)
        try:
            await interaction.response.edit_message(
                embed=self.build_embed(interaction.guild),
                view=self,
            )
        except (discord.NotFound, discord.HTTPException):
            pass

    async def _on_select_role(self, interaction: discord.Interaction):
        err = self._check_owner_and_cooldown(interaction, use_cooldown=True)
        if err:
            return await interaction.response.send_message(err, ephemeral=True, delete_after=6)

        slots = self._get_slots()
        slot = self._get_selected_slot(slots)
        if slot is None:
            return await interaction.response.send_message(
                "❌ Crie ou selecione uma opção antes de escolher o cargo.",
                ephemeral=True,
                delete_after=6,
            )

        selected_ids = interaction.data.get("values", [])
        if not selected_ids:
            self.cog.db.set_slot_role(interaction.guild_id, slot["slot_key"], None)
            self.rebuild_components(interaction.guild)
            try:
                return await interaction.response.edit_message(
                    embed=self.build_embed(
                        interaction.guild,
                        notice=f"🔓 Cargo desvinculado de **{slot['label']}**.",
                    ),
                    view=self,
                )
            except (discord.NotFound, discord.HTTPException):
                return

        role_id = int(selected_ids[0])
        role = interaction.guild.get_role(role_id)
        if not role:
            return await interaction.response.send_message(
                "❌ Cargo não encontrado neste servidor.",
                ephemeral=True,
                delete_after=6,
            )

        perm_err = _can_manage_role(interaction.guild, role)
        if perm_err:
            return await interaction.response.send_message(
                f"❌ {perm_err}",
                ephemeral=True,
                delete_after=8,
            )

        self.cog.db.set_slot_role(interaction.guild_id, slot["slot_key"], role.id)
        self.rebuild_components(interaction.guild)
        try:
            await interaction.response.edit_message(
                embed=self.build_embed(
                    interaction.guild,
                    notice=f"✅ Cargo {role.mention} vinculado a **{slot['label']}**.",
                ),
                view=self,
            )
        except (discord.NotFound, discord.HTTPException):
            pass

    async def _on_edit_button(self, interaction: discord.Interaction):
        err = self._check_owner_and_cooldown(interaction, use_cooldown=True)
        if err:
            return await interaction.response.send_message(err, ephemeral=True, delete_after=6)

        slots = self._get_slots()
        slot = self._get_selected_slot(slots)
        await interaction.response.send_modal(SlotModal(self, slot))

    async def _on_close_button(self, interaction: discord.Interaction):
        err = self._check_owner_and_cooldown(interaction, use_cooldown=False)
        if err:
            return await interaction.response.send_message(err, ephemeral=True, delete_after=6)

        self.stop()
        try:
            await interaction.response.defer()
            await interaction.delete_original_response()
        except (discord.NotFound, discord.HTTPException):
            pass

    async def on_timeout(self) -> None:
        self.stop()
        if self.message:
            try:
                await self.message.edit(view=None)
            except (discord.NotFound, discord.HTTPException):
                pass


# ─────────────────────────────
# COG PRINCIPAL
# ─────────────────────────────
class AutoroleCog(commands.Cog, name="Autorole"):
    """Motor de autorole e cargos temporários reutilizáveis (lives / economy)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = AutoroleDB()
        self._verifiers: Dict[str, VerifierFunc] = {}

    async def cog_load(self) -> None:
        if not self.expire_loop.is_running():
            self.expire_loop.start()

    async def cog_unload(self) -> None:
        if self.expire_loop.is_running():
            self.expire_loop.cancel()

    # ─────────────────────────────
    # API INTERNA PARA LIVES / ECONOMY
    # ─────────────────────────────
    def register_verifier(self, source: str, callback: VerifierFunc) -> None:
        """Registra um verificador assíncrono: callback(guild, member, role_id, source) -> bool."""
        self._verifiers[source] = callback

    def unregister_verifier(self, source: str) -> None:
        self._verifiers.pop(source, None)

    def get_slot(self, guild_id: int, slot_key: str) -> Optional[dict]:
        """Permite que outros cogs consultem o cargo ID e duração de um slot."""
        return self.db.get_slot(guild_id, slot_key)

    async def grant_temp_role(
        self,
        guild: discord.Guild,
        member: discord.Member,
        role_id: int,
        days: int,
        source: str = "autorole",
        extend: bool = True,
    ) -> bool:
        """Entrega um cargo reutilizável; se days >= 1 agenda expiração no SQLite."""
        role = guild.get_role(int(role_id))
        if not role:
            return False

        perm_err = _can_manage_role(guild, role)
        if perm_err:
            log.warning("[AUTOROLE] Sem permissão em %s (%s): %s", guild.id, role.id, perm_err)
            return False

        if role not in member.roles:
            try:
                await member.add_roles(role, reason=f"Autorole ({source})")
            except (discord.Forbidden, discord.HTTPException) as e:
                log.warning("[AUTOROLE] Erro ao dar cargo %s para %s: %s", role.id, member.id, e)
                return False

        if days <= 0:
            self.db.delete_active(guild.id, member.id, role.id, source)
        else:
            self.db.set_active(guild.id, member.id, role.id, source, days, extend=extend)
        return True

    async def revoke_temp_role(
        self,
        guild: discord.Guild,
        member: discord.Member,
        role_id: int,
        source: str,
    ) -> bool:
        """Remove a origem do banco e só tira o cargo se não restar outra origem ativa."""
        now_ts = int(time.time())
        if self.db.has_other_active_source(guild.id, member.id, int(role_id), source, now_ts):
            self.db.delete_active(guild.id, member.id, int(role_id), source)
            return True

        role = guild.get_role(int(role_id))
        if not role or role not in member.roles:
            self.db.delete_active(guild.id, member.id, int(role_id), source)
            return True

        perm_err = _can_manage_role(guild, role)
        if perm_err:
            log.warning("[AUTOROLE] Sem permissão ao remover %s (%s): %s", guild.id, role.id, perm_err)
            return False

        try:
            await member.remove_roles(role, reason=f"Autorole removido ({source})")
        except discord.NotFound:
            pass
        except (discord.Forbidden, discord.HTTPException) as e:
            log.warning("[AUTOROLE] Erro ao remover cargo %s de %s: %s", role.id, member.id, e)
            return False

        self.db.delete_active(guild.id, member.id, role.id, source)
        return True

    # ─────────────────────────────
    # EVENTOS DE MEMBROS
    # ─────────────────────────────
    async def _assign_on_join(self, member: discord.Member) -> None:
        guild = member.guild
        if member.bot:
            slot = self.db.get_slot(guild.id, "bots")
            if slot and slot["role"]:
                await self.grant_temp_role(
                    guild, member, slot["role"], slot["days"], source="bots", extend=False
                )
            return

        default_slot = self.db.get_slot(guild.id, "default")
        if default_slot and default_slot["role"]:
            await self.grant_temp_role(
                guild,
                member,
                default_slot["role"],
                default_slot["days"],
                source="default",
                extend=False,
            )

        for key in PLATFORM_KEYS:
            verifier = self._verifiers.get(key)
            if not verifier:
                continue
            slot = self.db.get_slot(guild.id, key)
            if not slot or not slot["role"]:
                continue
            try:
                is_valid = await verifier(guild, member, slot["role"], key)
            except Exception as e:
                log.warning("[AUTOROLE] Erro no verificador '%s' na entrada (%s): %s", key, member.id, e)
                continue
            if is_valid:
                await self.grant_temp_role(
                    guild, member, slot["role"], slot["days"], source=key, extend=False
                )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if not member.bot and getattr(member, "pending", False):
            return
        await self._assign_on_join(member)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        # Concluiu a tela de regras do servidor
        if getattr(before, "pending", False) and not getattr(after, "pending", False):
            await self._assign_on_join(after)

        # Se perdeu o cargo manualmente, para de verificar imediatamente
        removed_roles = set(before.roles) - set(after.roles)
        for role in removed_roles:
            self.db.delete_active_for_role(after.guild.id, after.id, role.id)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        self.db.delete_active_for_user(member.guild.id, member.id)

    # ─────────────────────────────
    # LOOP DE 1H (RECUPERA APÓS QUEDA DE ENERGIA)
    # ─────────────────────────────
    @tasks.loop(hours=1)
    async def expire_loop(self):
        if _is_dns_pause_window():
            return

        now_ts = int(time.time())
        expired_rows = self.db.get_expired(now_ts)
        if not expired_rows:
            return

        for row in expired_rows:
            guild_id = row["guild"]
            user_id = row["user"]
            role_id = row["role"]
            source = row["source"]

            guild = self.bot.get_guild(guild_id)
            if not guild:
                continue

            role = guild.get_role(role_id)
            if not role:
                self.db.delete_active(guild_id, user_id, role_id, source)
                continue

            member = guild.get_member(user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(user_id)
                except discord.NotFound:
                    self.db.delete_active(guild_id, user_id, role_id, source)
                    continue
                except discord.HTTPException as e:
                    log.warning("[AUTOROLE] Falha temporária ao buscar membro %s: %s", user_id, e)
                    continue

            # Se já está sem o cargo, para de verificar
            if role not in member.roles:
                self.db.delete_active(guild_id, user_id, role_id, source)
                continue

            # Se houver verificador externo (ex.: lives), consulta antes de remover
            verifier = self._verifiers.get(source)
            if verifier is not None:
                try:
                    still_valid = await verifier(guild, member, role_id, source)
                except Exception as e:
                    log.warning("[AUTOROLE] Verificador '%s' falhou para %s: %s", source, user_id, e)
                    continue

                if still_valid:
                    slot = self.db.get_slot(guild_id, source)
                    renew_days = slot["days"] if slot and slot["days"] >= 1 else 1
                    self.db.renew_active(guild_id, user_id, role_id, source, renew_days)
                    continue

            # Outra origem mantém o mesmo cargo ativo? Apenas encerra esta linha.
            if self.db.has_other_active_source(guild_id, user_id, role_id, source, now_ts):
                self.db.delete_active(guild_id, user_id, role_id, source)
                continue

            perm_err = _can_manage_role(guild, role)
            if perm_err:
                log.warning("[AUTOROLE] Não foi possível expirar cargo %s de %s: %s", role_id, user_id, perm_err)
                continue

            try:
                await member.remove_roles(role, reason=f"Autorole expirado ({source})")
            except discord.NotFound:
                pass
            except (discord.Forbidden, discord.HTTPException) as e:
                log.warning("[AUTOROLE] Falha ao remover cargo expirado %s de %s: %s", role_id, user_id, e)
                continue

            self.db.delete_active(guild_id, user_id, role_id, source)

    @expire_loop.before_loop
    async def _before_expire_loop(self):
        await self.bot.wait_until_ready()

    # ─────────────────────────────
    # COMANDO /autorole
    # ─────────────────────────────
    @app_commands.command(name="autorole", description="Configure automatic and temporary roles")
    @app_commands.guild_only()
    async def autorole_cmd(self, interaction: discord.Interaction):
        if not isinstance(interaction.user, discord.Member) or not _has_admin_access(interaction.user):
            return await interaction.response.send_message(
                "❌ Apenas administradores podem usar o `/autorole`.",
                ephemeral=True,
                delete_after=8,
            )

        view = AutorolePanelView(self, interaction.guild, interaction.user.id)
        embed = view.build_embed(interaction.guild)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        try:
            view.message = await interaction.original_response()
        except (discord.NotFound, discord.HTTPException):
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(AutoroleCog(bot))