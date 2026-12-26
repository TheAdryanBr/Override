import asyncio
import logging
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from data.guilds.guild_manager import get_guild_config, update_guild_setting

try:
    from utils import OWNER_ID
except ImportError:
    OWNER_ID = None

log = logging.getLogger("override.dvr")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DVR_DATA_DIR = os.path.join(BASE_DIR, "data", "dvr")
DVR_DB_PATH = os.path.join(DVR_DATA_DIR, "dvr.db")

DEFAULT_TEMPLATE = "✧ 𝐋𝐨𝐛𝐛𝐲 : {number}"
DEFAULT_COOLDOWN = 3

TEMPLATE_PRESETS = [
    ("Lobby numerado", "✧ 𝐋𝐨𝐛𝐛𝐲 : {number}", "Ex: ✧ 𝐋𝐨𝐛𝐛𝐲 : 1"),
    ("Lobby com nome", "✧ 𝐋𝐨𝐛𝐛𝐲 : {name}", "Ex: ✧ 𝐋𝐨𝐛𝐛𝐲 : Jogador"),
]

CUSTOM_OPTION_VALUE = "__custom__"
MAX_TRIGGERS_PREVIEW = 10


def _is_guild_admin(interaction: discord.Interaction) -> bool:
    """Permite dono do bot, dono do servidor, adm do Discord ou cargo 'admin' em guilds.db."""
    if not interaction.guild:
        return False
    user = interaction.user
    if OWNER_ID and user.id == OWNER_ID:
        return True
    if user.id == interaction.guild.owner_id:
        return True
    if isinstance(user, discord.Member):
        if user.guild_permissions.administrator:
            return True
        cfg = get_guild_config(interaction.guild.id)
        admin_role_id = cfg.get("admin")
        if admin_role_id and any(r.id == int(admin_role_id) for r in user.roles):
            return True
    return False


async def _delete_later(coro_msg, delay: float = 10.0):
    """Apaga uma mensagem de followup após um atraso curto sem travar o fluxo principal."""
    try:
        msg = await coro_msg
        await asyncio.sleep(delay)
        await msg.delete()
    except Exception:
        pass


class DVRTemplateModal(discord.ui.Modal, title="Texto / Formato da Sala"):
    template_input = discord.ui.TextInput(
        label="Modelo do nome (use {number} e/ou {name})",
        placeholder="Ex: ✧ 𝐋𝐨𝐛𝐛𝐲 : {number} ou Call de {name}",
        max_length=100,
        required=True,
    )
    
    def __init__(self, panel: "DVRConfigView"):
        super().__init__()
        self.panel = panel
        self.template_input.default = panel.template[:100]

    async def on_submit(self, interaction: discord.Interaction):
        valor = self.template_input.value.strip()[:100]
        if not valor:
            return await interaction.response.send_message(
                "❌ O modelo de nome não pode ficar vazio.",
                ephemeral=True,
                delete_after=8,
            )

        self.panel.template = valor
        self.panel._rebuild_items()
        await interaction.response.edit_message(
            embed=self.panel.build_embed(),
            view=self.panel,
        )


class DVRConfigView(discord.ui.View):
    """Painel efêmero único do /dvr para gerenciar gatilhos e cargo VIP."""

    def __init__(self, cog: "DVRCog", guild: discord.Guild, author: discord.abc.User):
        super().__init__(timeout=300)
        self.cog = cog
        self.guild = guild
        self.author_id = author.id
        self.author_name = author.display_name
        self.interaction: Optional[discord.Interaction] = None

        cfg = get_guild_config(guild.id)
        self.premium = int(cfg.get("premium", 0) or 0)
        raw_vip = cfg.get("vips")
        self.initial_vip_id: Optional[int] = int(raw_vip) if raw_vip else None
        self.selected_vip_id: Optional[int] = self.initial_vip_id
        self.vip_changed = False

        self.selected_channel_id: Optional[int] = None
        self.template: str = DEFAULT_TEMPLATE

        self._rebuild_items()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "❌ Apenas quem abriu este painel pode usá-lo.",
                ephemeral=True,
                delete_after=8,
            )
            return False
        return True

    async def on_timeout(self):
        if not self.interaction:
            return
        try:
            for item in self.children:
                item.disabled = True
            await self.interaction.edit_original_response(view=self)
        except discord.HTTPException:
            pass

    def _get_selected_channel(self) -> Optional[discord.VoiceChannel]:
        if not self.selected_channel_id:
            return None
        ch = self.guild.get_channel(self.selected_channel_id)
        return ch if isinstance(ch, discord.VoiceChannel) else None

    def _is_existing_trigger(self) -> bool:
        if not self.selected_channel_id:
            return False
        return self.cog._get_trigger(self.selected_channel_id) is not None

    def _rebuild_items(self):
        self.clear_items()

        # ─── Linha 0: Seleção do canal gatilho (voz) ───
        ch_defaults = []
        selected_ch = self._get_selected_channel()
        if selected_ch:
            ch_defaults = [
                discord.SelectDefaultValue(
                    id=selected_ch.id,
                    type=discord.SelectDefaultValueType.channel,
                )
            ]

        channel_select = discord.ui.ChannelSelect(
            placeholder="1. Selecione o canal de voz gatilho...",
            channel_types=[discord.ChannelType.voice],
            min_values=1,
            max_values=1,
            default_values=ch_defaults,
            row=0,
        )
        channel_select.callback = self._on_channel_select
        self.add_item(channel_select)

        # ─── Linha 1: Apenas os 2 presets rápidos ───
        preset_values = {value for _, value, _ in TEMPLATE_PRESETS}
        is_custom = self.template not in preset_values

        options = [
            discord.SelectOption(
                label=label,
                value=value,
                description=desc,
                default=(self.template == value),
            )
            for label, value, desc in TEMPLATE_PRESETS
        ]

        template_select = discord.ui.Select(
            placeholder=(
                "2. Formato personalizado ativo (troque ou edite)"
                if is_custom
                else "2. Escolha um preset de nome..."
            ),
            options=options,
            min_values=1,
            max_values=1,
            row=1,
        )
        template_select.callback = self._on_template_select
        self.add_item(template_select)

        # ─── Linha 2: Botão externo para editar / personalizar (inclusive presets) ───
        btn_edit_template = discord.ui.Button(
            label="Personalizar / Editar",
            emoji="✏️",
            style=discord.ButtonStyle.primary,
            row=2,
        )
        btn_edit_template.callback = self._on_edit_template
        self.add_item(btn_edit_template)

        # ─── Linha 3: Cargo VIP (controlado pelo plano em guilds.db) ───
        if self.premium == 0:
            vip_locked_btn = discord.ui.Button(
                label="Cargo VIP (Exclusivo Premium)",
                emoji="🔒",
                style=discord.ButtonStyle.secondary,
                row=3,
            )
            vip_locked_btn.callback = self._on_vip_locked
            self.add_item(vip_locked_btn)
        elif self.premium == 1:
            role_defaults = []
            if self.selected_vip_id and self.guild.get_role(self.selected_vip_id):
                role_defaults = [
                    discord.SelectDefaultValue(
                        id=self.selected_vip_id,
                        type=discord.SelectDefaultValueType.role,
                    )
                ]
            vip_select = discord.ui.RoleSelect(
                placeholder="3. Cargo VIP com painel na call (opcional)...",
                min_values=0,
                max_values=1,
                default_values=role_defaults,
                row=3,
            )
            vip_select.callback = self._on_vip_select
            self.add_item(vip_select)
        else:  # premium == 2
            vip_all_btn = discord.ui.Button(
                label="Painel VIP liberado para todos (Nível 2)",
                emoji="🌟",
                style=discord.ButtonStyle.success,
                disabled=True,
                row=3,
            )
            self.add_item(vip_all_btn)

        # ─── Linha 4: Ações ───
        btn_save = discord.ui.Button(
            label="Salvar",
            emoji="✅",
            style=discord.ButtonStyle.success,
            row=4,
        )
        btn_save.callback = self._on_save
        self.add_item(btn_save)

        btn_remove = discord.ui.Button(
            label="Remover gatilho",
            emoji="🗑️",
            style=discord.ButtonStyle.danger,
            disabled=not self._is_existing_trigger(),
            row=4,
        )
        btn_remove.callback = self._on_remove
        self.add_item(btn_remove)

        btn_close = discord.ui.Button(
            label="Fechar",
            emoji="✖️",
            style=discord.ButtonStyle.secondary,
            row=4,
        )
        btn_close.callback = self._on_close
        self.add_item(btn_close)
        
    def build_embed(self) -> discord.Embed:
        ch = self._get_selected_channel()
        preview_name = (
            self.template
            .replace("{name}", self.author_name)
            .replace("{number}", "1")
        )[:100]

        if ch:
            if ch.category:
                cat_text = f"`{ch.category.name}` (segue a categoria automaticamente)"
            else:
                cat_text = "⚠️ **Sem categoria** — as salas criadas ficarão soltas no topo."
            ch_text = ch.mention
            status_tag = " *(editando gatilho existente)*" if self._is_existing_trigger() else ""
        else:
            ch_text = "`Nenhum selecionado`"
            cat_text = "`Detectada automaticamente pelo canal`"
            status_tag = ""

        if self.premium == 0:
            vip_text = "🔒 Exclusivo do plano **Premium** *(pago)*"
        elif self.premium == 2:
            vip_text = "🌟 Todos os membros *(Premium Nível 2)*"
        else:
            role = self.guild.get_role(self.selected_vip_id) if self.selected_vip_id else None
            vip_text = (
                f"{role.mention} *(+ Dono do Servidor)*"
                if role
                else "`Nenhum definido` *(apenas Dono do Servidor)*"
            )

        embed = discord.Embed(
            title="🎛️ Configuração do DVR",
            description=(
                "Configure salas de voz dinâmicas usando os menus abaixo e clique em **Salvar**.\n"
                "Se você mover o canal gatilho de categoria depois, as próximas salas já vão junto automaticamente."
            ),
            color=discord.Color.gold() if self.premium > 0 else discord.Color.blurple(),
        )
        embed.add_field(
            name=f"Canal Gatilho{status_tag}",
            value=f"{ch_text}\n**Categoria:** {cat_text}",
            inline=False,
        )
        embed.add_field(
            name="Formato do Nome",
            value=f"`{self.template}`\n**Prévia:** `{preview_name}`",
            inline=False,
        )
        embed.add_field(
            name="Acesso ao Painel da Call (VIP)",
            value=vip_text,
            inline=False,
        )

        # Lista resumida dos gatilhos já cadastrados neste servidor
        triggers = self.cog._list_guild_triggers(self.guild.id)
        if triggers:
            lines = []
            for row in triggers[:MAX_TRIGGERS_PREVIEW]:
                t_ch = self.guild.get_channel(row["trigger"])
                if t_ch:
                    cat_label = t_ch.category.name if t_ch.category else "Sem categoria"
                    lines.append(f"• {t_ch.mention} ({cat_label}) → `{row['template']}`")
                else:
                    lines.append(f"• `Canal removido ({row['trigger']})` → `{row['template']}`")
            extra = len(triggers) - MAX_TRIGGERS_PREVIEW
            if extra > 0:
                lines.append(f"*... e mais {extra} gatilho(s).*")
            embed.add_field(
                name=f"Gatilhos ativos ({len(triggers)})",
                value="\n".join(lines)[:1024],
                inline=False,
            )
        else:
            embed.add_field(
                name="Gatilhos ativos (0)",
                value="`Nenhum canal gatilho configurado neste servidor ainda.`",
                inline=False,
            )

        embed.set_footer(text="Para configurar outro canal, basta abrir /dvr novamente.")
        return embed

    async def _on_channel_select(self, interaction: discord.Interaction):
        selected = interaction.data.get("values", [])
        if not selected:
            return await interaction.response.defer()

        channel_id = int(selected[0])
        self.selected_channel_id = channel_id

        # Se já existe gatilho cadastrado para esse canal, carrega o formato atual dele
        existing = self.cog._get_trigger(channel_id)
        if existing:
            self.template = existing["template"]

        self._rebuild_items()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_template_select(self, interaction: discord.Interaction):
        selected = interaction.data.get("values", [])
        if not selected:
            return await interaction.response.defer()

        self.template = selected[0]
        self._rebuild_items()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_edit_template(self, interaction: discord.Interaction):
        await interaction.response.send_modal(DVRTemplateModal(self))

    async def _on_vip_locked(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            "🔒 **Cargo VIP indisponível no plano Grátis.**\n"
            "Esse recurso (cargo VIP e painel de controle dentro das calls) faz parte do plano **Premium**.",
            ephemeral=True,
            delete_after=10,
        )

    async def _on_vip_select(self, interaction: discord.Interaction):
        selected = interaction.data.get("values", [])
        self.selected_vip_id = int(selected[0]) if selected else None
        self.vip_changed = True
        self._rebuild_items()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_save(self, interaction: discord.Interaction):
        if not self.selected_channel_id:
            if self.premium == 1 and self.vip_changed:
                update_guild_setting(self.guild.id, "vips", self.selected_vip_id)
                role = self.guild.get_role(self.selected_vip_id) if self.selected_vip_id else None
                role_label = role.mention if role else "`Nenhum (somente Dono)`"
                done_embed = discord.Embed(
                    title="✅ Cargo VIP atualizado!",
                    description=f"**Cargo VIP:** {role_label}",
                    color=discord.Color.green(),
                )
                self.stop()
                await interaction.response.edit_message(embed=done_embed, view=None)
                await asyncio.sleep(3)
                try:
                    await interaction.delete_original_response()
                except discord.HTTPException:
                    pass
                return

            return await interaction.response.send_message(
                "⚠️ Selecione primeiro um **canal de voz** no menu 1.",
                ephemeral=True,
                delete_after=8,
            )

        ch = self._get_selected_channel()
        if not ch:
            return await interaction.response.send_message(
                "❌ Canal de voz não encontrado. Selecione outro canal.",
                ephemeral=True,
                delete_after=8,
            )

        self.cog._save_trigger(ch.id, self.guild.id, self.template, DEFAULT_COOLDOWN)

        vip_line = ""
        if self.premium == 1 and self.vip_changed:
            update_guild_setting(self.guild.id, "vips", self.selected_vip_id)
            role = self.guild.get_role(self.selected_vip_id) if self.selected_vip_id else None
            vip_line = f"\n• **Cargo VIP:** {role.mention if role else '`Nenhum`'}"

        cat_line = f"`{ch.category.name}`" if ch.category else "⚠️ `Sem categoria`"
        done_embed = discord.Embed(
            title="✅ Configuração salva!",
            description=(
                f"• **Canal gatilho:** {ch.mention}\n"
                f"• **Categoria atual:** {cat_line}\n"
                f"• **Formato:** `{self.template}`{vip_line}"
            ),
            color=discord.Color.green(),
        )
        self.stop()
        await interaction.response.edit_message(embed=done_embed, view=None)
        await asyncio.sleep(3.5)
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            pass

    async def _on_remove(self, interaction: discord.Interaction):
        if not self.selected_channel_id or not self._is_existing_trigger():
            return await interaction.response.send_message(
                "⚠️ Selecione um canal que já seja um gatilho ativo.",
                ephemeral=True,
                delete_after=8,
            )

        ch = self._get_selected_channel()
        label = ch.mention if ch else f"`{self.selected_channel_id}`"
        self.cog._delete_trigger(self.selected_channel_id)

        done_embed = discord.Embed(
            title="🗑️ Gatilho removido!",
            description=f"O canal {label} não cria mais salas dinâmicas.",
            color=discord.Color.orange(),
        )
        self.stop()
        await interaction.response.edit_message(embed=done_embed, view=None)
        await asyncio.sleep(3.5)
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            pass

    async def _on_close(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(
            content="✖️ Painel do DVR fechado.",
            embed=None,
            view=None,
        )
        await asyncio.sleep(0.6)
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            pass


class DVRControlView(discord.ui.View):
    """Painel persistente de botões interativos enviado no chat da call VIP."""

    def __init__(self, cog: "DVRCog", is_locked: bool = False, is_hidden: bool = False):
        super().__init__(timeout=None)
        self.cog = cog
        self._apply_button_styles(is_locked, is_hidden)

    def _apply_button_styles(self, is_locked: bool, is_hidden: bool):
        self.btn_lock.label = "Destrancar" if is_locked else "Trancar"
        self.btn_lock.emoji = "🔓" if is_locked else "🔒"
        self.btn_lock.style = discord.ButtonStyle.danger if is_locked else discord.ButtonStyle.secondary

        self.btn_hide.label = "Mostrar" if is_hidden else "Ocultar"
        self.btn_hide.emoji = "👁️" if is_hidden else "🙈"
        self.btn_hide.style = discord.ButtonStyle.primary if is_hidden else discord.ButtonStyle.secondary

    async def _validate_interaction(self, interaction: discord.Interaction, requires_input: bool = False):
        channel = interaction.channel
        if not isinstance(channel, discord.VoiceChannel):
            await interaction.response.send_message(
                "❌ Canal de voz inválido.",
                ephemeral=True,
                delete_after=10,
            )
            return None

        active_call = self.cog._get_active_call(channel.id)
        if not active_call:
            await interaction.response.send_message(
                "❌ Esta sala não está mais registrada no DVR.",
                ephemeral=True,
                delete_after=10,
            )
            return None

        owner_id = active_call["owner"]
        trigger_id = active_call["trigger"]

        if interaction.user.id != owner_id:
            await interaction.response.send_message(
                "❌ Apenas o dono desta sala pode usar este painel.",
                ephemeral=True,
                delete_after=10,
            )
            return None

        now = time.time()
        last_click = self.cog._channel_button_cooldowns.get(channel.id, 0.0)
        if now - last_click < self.cog._button_cooldown:
            await interaction.response.send_message(
                "⏳ Aguarde um instante antes de clicar novamente.",
                ephemeral=True,
                delete_after=10,
            )
            return None

        if requires_input and channel.id in self.cog._waiting_input_channels:
            await interaction.response.send_message(
                "⏳ Já existe uma ação aguardando sua resposta no chat!",
                ephemeral=True,
                delete_after=10,
            )
            return None

        self.cog._channel_button_cooldowns[channel.id] = now
        return channel, owner_id, trigger_id

    def _get_channel_flags(self, channel: discord.VoiceChannel) -> tuple[bool, bool]:
        default_ow = channel.overwrites_for(channel.guild.default_role)
        return (default_ow.connect is False), (default_ow.view_channel is False)

    @discord.ui.button(
        label="Trancar", emoji="🔒", style=discord.ButtonStyle.secondary, row=0, custom_id="dvr:lock"
    )
    async def btn_lock(self, interaction: discord.Interaction, button: discord.ui.Button):
        ctx_data = await self._validate_interaction(interaction)
        if not ctx_data:
            return

        channel, owner_id, _ = ctx_data
        guild = channel.guild
        is_locked, is_hidden = self._get_channel_flags(channel)
        novo_lock = not is_locked

        overwrite = channel.overwrites_for(guild.default_role)
        overwrite.connect = False if novo_lock else None

        await channel.set_permissions(
            guild.default_role,
            overwrite=overwrite,
            reason=f"DVR: Sala {'trancada' if novo_lock else 'destrancada'} pelo dono",
        )

        new_view = DVRControlView(self.cog, is_locked=novo_lock, is_hidden=is_hidden)
        embed = self.cog._build_panel_embed(channel, owner_id, novo_lock, is_hidden)
        await interaction.response.edit_message(embed=embed, view=new_view)

    @discord.ui.button(
        label="Ocultar", emoji="🙈", style=discord.ButtonStyle.secondary, row=0, custom_id="dvr:hide"
    )
    async def btn_hide(self, interaction: discord.Interaction, button: discord.ui.Button):
        ctx_data = await self._validate_interaction(interaction)
        if not ctx_data:
            return

        channel, owner_id, _ = ctx_data
        guild = channel.guild
        is_locked, is_hidden = self._get_channel_flags(channel)
        novo_hide = not is_hidden

        overwrite = channel.overwrites_for(guild.default_role)
        overwrite.view_channel = False if novo_hide else None

        await channel.set_permissions(
            guild.default_role,
            overwrite=overwrite,
            reason=f"DVR: Sala {'ocultada' if novo_hide else 'exibida'} pelo dono",
        )

        new_view = DVRControlView(self.cog, is_locked=is_locked, is_hidden=novo_hide)
        embed = self.cog._build_panel_embed(channel, owner_id, is_locked, novo_hide)
        await interaction.response.edit_message(embed=embed, view=new_view)

    @discord.ui.button(
        label="Renomear", emoji="✏️", style=discord.ButtonStyle.secondary, row=0, custom_id="dvr:rename"
    )
    async def btn_rename(self, interaction: discord.Interaction, button: discord.ui.Button):
        ctx_data = await self._validate_interaction(interaction, requires_input=True)
        if not ctx_data:
            return

        channel, owner_id, trigger_id = ctx_data
        panel_msg = interaction.message

        now = time.time()
        timestamps = [t for t in self.cog._channel_rename_timestamps.get(channel.id, []) if now - t < 600]
        self.cog._channel_rename_timestamps[channel.id] = timestamps

        if len(timestamps) >= 2:
            restante = int(600 - (now - timestamps[0]))
            minutos = max(1, (restante + 59) // 60)
            return await interaction.response.send_message(
                f"⚠️ O Discord limita a troca de nome a **2 vezes a cada 10 minutos**. Tente novamente em ~{minutos} min.",
                ephemeral=True,
                delete_after=10,
            )

        self.cog._waiting_input_channels.add(channel.id)
        try:
            await interaction.response.send_message(
                "✏️ **Digite o novo nome da sala no chat abaixo** (30s):\n"
                "Exemplos: `✧ 𝐋𝐨𝐛𝐛𝐲 : Ranked` ou `✧ 𝐋𝐨𝐛𝐛𝐲 : Duo`",
                ephemeral=True,
            )

            def check(m: discord.Message):
                return m.channel.id == channel.id and m.author.id == owner_id and not m.author.bot

            msg = await self.cog.bot.wait_for("message", timeout=self.cog._input_timeout, check=check)
            novo_nome = msg.content.strip()[:100]

            try:
                await msg.delete()
            except Exception:
                pass

            try:
                await interaction.delete_original_response()
            except discord.HTTPException:
                pass

            if not novo_nome:
                asyncio.create_task(_delete_later(
                    interaction.followup.send("❌ Nome inválido.", ephemeral=True, wait=True)
                ))
                return

            self.cog._channel_rename_timestamps.setdefault(channel.id, []).append(time.time())

            target_position = None
            if channel.category:
                trigger_ch = channel.guild.get_channel(trigger_id)
                if trigger_ch and trigger_ch.category_id == channel.category_id:
                    target_position = trigger_ch.position + 1

            try:
                if target_position is not None:
                    await channel.edit(
                        name=novo_nome,
                        position=target_position,
                        reason=f"DVR: Renomeado por {interaction.user.display_name}",
                    )
                else:
                    await channel.edit(
                        name=novo_nome,
                        reason=f"DVR: Renomeado por {interaction.user.display_name}",
                    )
            except Exception:
                await channel.edit(
                    name=novo_nome,
                    reason=f"DVR: Renomeado por {interaction.user.display_name}",
                )

            if panel_msg:
                is_locked, is_hidden = self._get_channel_flags(channel)
                new_view = DVRControlView(self.cog, is_locked=is_locked, is_hidden=is_hidden)
                embed = self.cog._build_panel_embed(channel, owner_id, is_locked, is_hidden)
                await panel_msg.edit(embed=embed, view=new_view)

            asyncio.create_task(_delete_later(
                interaction.followup.send(
                    f"✅ Nome da sala alterado para **{novo_nome}**.",
                    ephemeral=True,
                    wait=True,
                )
            ))

        except asyncio.TimeoutError:
            try:
                await interaction.delete_original_response()
            except discord.HTTPException:
                pass
            asyncio.create_task(_delete_later(
                interaction.followup.send(
                    "⌛ Tempo esgotado para digitar o novo nome.",
                    ephemeral=True,
                    wait=True,
                )
            ))
        finally:
            self.cog._waiting_input_channels.discard(channel.id)

    @discord.ui.button(
        label="Limite / Expulsar", emoji="👥", style=discord.ButtonStyle.secondary, row=1, custom_id="dvr:limit_kick"
    )
    async def btn_limit_kick(self, interaction: discord.Interaction, button: discord.ui.Button):
        ctx_data = await self._validate_interaction(interaction, requires_input=True)
        if not ctx_data:
            return

        channel, owner_id, _ = ctx_data
        panel_msg = interaction.message

        self.cog._waiting_input_channels.add(channel.id)
        try:
            await interaction.response.send_message(
                "👥 **Envie no chat abaixo** (30s):\n"
                "• Um **número** (`0` a `99`) para definir o limite de membros (`0` = sem limite)\n"
                "• Ou **@marque** alguém da call para expulsar da sala",
                ephemeral=True,
            )

            def check(m: discord.Message):
                return m.channel.id == channel.id and m.author.id == owner_id and not m.author.bot

            msg = await self.cog.bot.wait_for("message", timeout=self.cog._input_timeout, check=check)
            conteudo = msg.content.strip()

            try:
                await msg.delete()
            except Exception:
                pass

            try:
                await interaction.delete_original_response()
            except discord.HTTPException:
                pass

            if msg.mentions:
                alvo = msg.mentions[0]
                if alvo.id == owner_id:
                    asyncio.create_task(_delete_later(
                        interaction.followup.send(
                            "❌ Você não pode expulsar a si mesmo.",
                            ephemeral=True,
                            wait=True,
                        )
                    ))
                    return
                if alvo not in channel.members:
                    asyncio.create_task(_delete_later(
                        interaction.followup.send(
                            f"❌ **{alvo.display_name}** não está nesta call.",
                            ephemeral=True,
                            wait=True,
                        )
                    ))
                    return

                await alvo.move_to(None, reason=f"DVR: Expulso da call por {interaction.user.display_name}")
                asyncio.create_task(_delete_later(
                    interaction.followup.send(
                        f"👢 {alvo.mention} foi expulso da sala.",
                        ephemeral=True,
                        wait=True,
                    )
                ))
                return

            if conteudo.isdigit():
                limite = int(conteudo)
                if 0 <= limite <= 99:
                    await channel.edit(
                        user_limit=limite,
                        reason=f"DVR: Limite alterado para {limite} por {interaction.user.display_name}",
                    )
                    if panel_msg:
                        is_locked, is_hidden = self._get_channel_flags(channel)
                        new_view = DVRControlView(self.cog, is_locked=is_locked, is_hidden=is_hidden)
                        embed = self.cog._build_panel_embed(channel, owner_id, is_locked, is_hidden)
                        await panel_msg.edit(embed=embed, view=new_view)

                    texto_limite = f"{limite} membros" if limite > 0 else "Ilimitado"
                    asyncio.create_task(_delete_later(
                        interaction.followup.send(
                            f"✅ Limite da sala definido para **{texto_limite}**.",
                            ephemeral=True,
                            wait=True,
                        )
                    ))
                    return

                asyncio.create_task(_delete_later(
                    interaction.followup.send(
                        "❌ Escolha um número entre **0** e **99**.",
                        ephemeral=True,
                        wait=True,
                    )
                ))
                return

            asyncio.create_task(_delete_later(
                interaction.followup.send(
                    "❌ Entrada inválida. Envie um **número** (`0` a `99`) ou **@marque** quem deseja expulsar.",
                    ephemeral=True,
                    wait=True,
                )
            ))

        except asyncio.TimeoutError:
            try:
                await interaction.delete_original_response()
            except discord.HTTPException:
                pass
            asyncio.create_task(_delete_later(
                interaction.followup.send("⌛ Tempo esgotado.", ephemeral=True, wait=True)
            ))
        finally:
            self.cog._waiting_input_channels.discard(channel.id)

    @discord.ui.button(
        label="Passar Líder", emoji="👑", style=discord.ButtonStyle.secondary, row=1, custom_id="dvr:transfer"
    )
    async def btn_transfer_owner(self, interaction: discord.Interaction, button: discord.ui.Button):
        ctx_data = await self._validate_interaction(interaction, requires_input=True)
        if not ctx_data:
            return

        channel, owner_id, _ = ctx_data
        panel_msg = interaction.message

        self.cog._waiting_input_channels.add(channel.id)
        try:
            await interaction.response.send_message(
                "👑 **Marque (`@usuario`) no chat abaixo** a pessoa da call que será o novo dono da sala (30s):",
                ephemeral=True,
            )

            def check(m: discord.Message):
                return m.channel.id == channel.id and m.author.id == owner_id and not m.author.bot

            msg = await self.cog.bot.wait_for("message", timeout=self.cog._input_timeout, check=check)

            try:
                await msg.delete()
            except Exception:
                pass

            try:
                await interaction.delete_original_response()
            except discord.HTTPException:
                pass

            if not msg.mentions:
                asyncio.create_task(_delete_later(
                    interaction.followup.send(
                        "❌ Você precisa **@marcar** alguém no chat.",
                        ephemeral=True,
                        wait=True,
                    )
                ))
                return

            novo_dono = msg.mentions[0]

            if novo_dono.bot:
                asyncio.create_task(_delete_later(
                    interaction.followup.send(
                        "❌ Você não pode passar a liderança para um bot.",
                        ephemeral=True,
                        wait=True,
                    )
                ))
                return
            if novo_dono.id == owner_id:
                asyncio.create_task(_delete_later(
                    interaction.followup.send(
                        "❌ Você já é o dono desta sala.",
                        ephemeral=True,
                        wait=True,
                    )
                ))
                return
            if novo_dono not in channel.members:
                asyncio.create_task(_delete_later(
                    interaction.followup.send(
                        f"❌ **{novo_dono.display_name}** precisa estar conectado na call para virar o líder.",
                        ephemeral=True,
                        wait=True,
                    )
                ))
                return

            self.cog._update_call_owner(channel.id, novo_dono.id)
            await channel.set_permissions(
                novo_dono,
                view_channel=True,
                connect=True,
                speak=True,
                manage_channels=False,
                reason="DVR: Novo dono da sala",
            )

            if panel_msg:
                is_locked, is_hidden = self._get_channel_flags(channel)
                new_view = DVRControlView(self.cog, is_locked=is_locked, is_hidden=is_hidden)
                embed = self.cog._build_panel_embed(channel, novo_dono.id, is_locked, is_hidden)
                await panel_msg.edit(embed=embed, view=new_view)

            asyncio.create_task(_delete_later(
                interaction.followup.send(
                    f"👑 Liderança da sala transferida para {novo_dono.mention}!",
                    ephemeral=True,
                    wait=True,
                )
            ))

        except asyncio.TimeoutError:
            try:
                await interaction.delete_original_response()
            except discord.HTTPException:
                pass
            asyncio.create_task(_delete_later(
                interaction.followup.send(
                    "⌛ Tempo esgotado para marcar o novo líder.",
                    ephemeral=True,
                    wait=True,
                )
            ))
        finally:
            self.cog._waiting_input_channels.discard(channel.id)


class DVRCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._delete_delay = 3.0
        self._button_cooldown = 1.5
        self._input_timeout = 30.0
        self._user_cooldowns: dict[int, float] = {}
        self._channel_button_cooldowns: dict[int, float] = {}
        self._waiting_input_channels: set[int] = set()
        self._channel_rename_timestamps: dict[int, list[float]] = {}
        self._cleaned_once = False
        self._init_db()

    async def cog_load(self):
        self.bot.add_view(DVRControlView(self))

    @commands.Cog.listener()
    async def on_ready(self):
        if self._cleaned_once:
            return
        self._cleaned_once = True
        removed = self._cleanup_orphan_calls()
        if removed:
            log.info(f"[DVR] {removed} sala(s) órfã(s) limpa(s) do dvr.db.")

    # ─────────────────────────────────────────────────────────
    # BANCO DE DADOS (data/dvr/dvr.db)
    # ─────────────────────────────────────────────────────────
    @contextmanager
    def _db(self):
        os.makedirs(DVR_DATA_DIR, exist_ok=True)
        conn = sqlite3.connect(DVR_DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self):
        with self._db() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS dvr_triggers (
                    trigger INTEGER PRIMARY KEY,
                    guild INTEGER NOT NULL,
                    template TEXT NOT NULL DEFAULT '✧ 𝐋𝐨𝐛𝐛𝐲 : {number}',
                    cooldown INTEGER NOT NULL DEFAULT 3
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS dvr_calls (
                    channel INTEGER PRIMARY KEY,
                    owner INTEGER NOT NULL,
                    trigger INTEGER NOT NULL,
                    guild INTEGER NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)

    def _save_trigger(self, trigger_id: int, guild_id: int, template: str, cooldown: int = DEFAULT_COOLDOWN):
        with self._db() as conn:
            conn.execute(
                """
                INSERT INTO dvr_triggers (trigger, guild, template, cooldown)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(trigger) DO UPDATE SET
                    guild = excluded.guild,
                    template = excluded.template,
                    cooldown = excluded.cooldown
                """,
                (trigger_id, guild_id, template, cooldown),
            )

    def _delete_trigger(self, trigger_id: int):
        with self._db() as conn:
            conn.execute("DELETE FROM dvr_triggers WHERE trigger = ?", (trigger_id,))

    def _get_trigger(self, trigger_id: int) -> Optional[dict]:
        with self._db() as conn:
            row = conn.execute(
                "SELECT * FROM dvr_triggers WHERE trigger = ?",
                (trigger_id,),
            ).fetchone()
            return dict(row) if row else None

    def _list_guild_triggers(self, guild_id: int) -> list[dict]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT * FROM dvr_triggers WHERE guild = ? ORDER BY trigger ASC",
                (guild_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def _add_active_call(self, channel_id: int, owner_id: int, trigger_id: int, guild_id: int):
        with self._db() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO dvr_calls (channel, owner, trigger, guild)
                VALUES (?, ?, ?, ?)
                """,
                (channel_id, owner_id, trigger_id, guild_id),
            )

    def _get_active_call(self, channel_id: int) -> Optional[dict]:
        with self._db() as conn:
            row = conn.execute(
                "SELECT * FROM dvr_calls WHERE channel = ?",
                (channel_id,),
            ).fetchone()
            return dict(row) if row else None

    def _update_call_owner(self, channel_id: int, new_owner_id: int):
        with self._db() as conn:
            conn.execute(
                "UPDATE dvr_calls SET owner = ? WHERE channel = ?",
                (new_owner_id, channel_id),
            )

    def _remove_active_call(self, channel_id: int):
        with self._db() as conn:
            conn.execute("DELETE FROM dvr_calls WHERE channel = ?", (channel_id,))

    def _cleanup_orphan_calls(self) -> int:
        with self._db() as conn:
            rows = conn.execute("SELECT channel, guild FROM dvr_calls").fetchall()
            stale_ids = []
            for row in rows:
                guild = self.bot.get_guild(row["guild"])
                ch = guild.get_channel(row["channel"]) if guild else None
                if not ch:
                    stale_ids.append((row["channel"],))
            if stale_ids:
                conn.executemany("DELETE FROM dvr_calls WHERE channel = ?", stale_ids)
            return len(stale_ids)

    # ─────────────────────────────────────────────────────────
    # COMANDO ÚNICO (/dvr)
    # ─────────────────────────────────────────────────────────
    @app_commands.command(
        name="dvr",
        description="Abre o painel para configurar as salas de voz dinâmicas (DVR)",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def dvr_command(self, interaction: discord.Interaction):
        if not _is_guild_admin(interaction):
            return await interaction.response.send_message(
                "❌ Apenas administradores podem configurar o DVR.",
                ephemeral=True,
                delete_after=8,
            )

        view = DVRConfigView(self, interaction.guild, interaction.user)
        await interaction.response.send_message(
            embed=view.build_embed(),
            view=view,
            ephemeral=True,
        )
        view.interaction = interaction

    # ─────────────────────────────────────────────────────────
    # AUXILIARES DE SALAS E PAINEL VIP
    # ─────────────────────────────────────────────────────────
    def _can_use_panel(self, member: discord.Member) -> bool:
        cfg = get_guild_config(member.guild.id)
        premium = int(cfg.get("premium", 0) or 0)
        if premium == 0:
            return False
        if premium == 2:
            return True
        if member.id == member.guild.owner_id:
            return True
        if OWNER_ID and member.id == OWNER_ID:
            return True
        vip_role_id = cfg.get("vips")
        if vip_role_id and any(r.id == int(vip_role_id) for r in member.roles):
            return True
        return False

    def _build_panel_embed(
        self,
        channel: discord.VoiceChannel,
        owner_id: int,
        is_locked: bool,
        is_hidden: bool,
    ) -> discord.Embed:
        limite = f"{channel.user_limit} membros" if channel.user_limit > 0 else "Ilimitado"
        status_acesso = "🔒 Trancada" if is_locked else "🔓 Aberta"
        status_vis = "🙈 Oculta" if is_hidden else "👁️ Visível"

        embed = discord.Embed(
            title="🎛️ Painel de Controle da Sala",
            description=(
                f"**Dono:** <@{owner_id}>\n"
                f"**Acesso:** {status_acesso}  •  **Visibilidade:** {status_vis}\n"
                f"**Limite:** `{limite}`"
            ),
            color=discord.Color.gold(),
        )
        embed.set_footer(text="Apenas o dono da sala pode usar os botões abaixo.")
        return embed

    def _calculate_next_number(
        self,
        guild: discord.Guild,
        category: Optional[discord.CategoryChannel],
    ) -> int:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT channel FROM dvr_calls WHERE guild = ?",
                (guild.id,),
            ).fetchall()
            active_ids = {row["channel"] for row in rows}

        pool = (
            category.voice_channels
            if category
            else [vc for vc in guild.voice_channels if vc.category is None]
        )
        used_numbers = set()
        for vc in pool:
            if vc.id in active_ids:
                matches = re.findall(r"\d+", vc.name)
                if matches:
                    used_numbers.add(int(matches[-1]))

        num = 1
        while num in used_numbers:
            num += 1
        return num

    async def _schedule_delete_if_empty(self, channel: discord.VoiceChannel):
        await asyncio.sleep(self._delete_delay)
        try:
            ch = self.bot.get_channel(channel.id)
            if ch and len(ch.members) == 0:
                await ch.delete(reason="DVR: Sala dinâmica vazia (auto)")
                self._remove_active_call(ch.id)
                self._channel_button_cooldowns.pop(ch.id, None)
                self._channel_rename_timestamps.pop(ch.id, None)
                self._waiting_input_channels.discard(ch.id)
        except discord.NotFound:
            self._remove_active_call(channel.id)
        except Exception as e:
            log.warning(f"[DVR] Erro ao deletar sala {channel.name}: {e}")

    # ─────────────────────────────────────────────────────────
    # EVENTO DE VOZ
    # ─────────────────────────────────────────────────────────
    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        if member.bot or before.channel == after.channel:
            return

        guild = member.guild

        # 1. Saiu de uma sala dinâmica vazia -> agenda exclusão
        if before.channel:
            if self._get_active_call(before.channel.id) and len(before.channel.members) == 0:
                asyncio.create_task(self._schedule_delete_if_empty(before.channel))

        # 2. Entrou em um canal gatilho -> cria nova sala dinâmica
        if after.channel:
            trigger_cfg = self._get_trigger(after.channel.id)
            if not trigger_cfg:
                return

            me = guild.me
            perms_base = after.channel.permissions_for(me)
            if not perms_base.manage_channels or not perms_base.move_members:
                log.warning(f"[DVR] Sem permissões em '{guild.name}' para criar/mover salas.")
                return

            now = time.time()
            cooldown_limit = int(trigger_cfg.get("cooldown") or DEFAULT_COOLDOWN)
            last_created = self._user_cooldowns.get(member.id, 0.0)
            if now - last_created < cooldown_limit:
                try:
                    await member.move_to(None, reason="DVR: Proteção contra Spam (Cooldown)")
                except Exception:
                    pass
                return
            self._user_cooldowns[member.id] = now

            # Lê sempre a categoria ATUAL do gatilho (se arrastar o canal, adapta na hora; se None, cria no topo)
            category = after.channel.category
            template = trigger_cfg.get("template") or DEFAULT_TEMPLATE
            final_name = template.replace("{name}", member.display_name)
            if "{number}" in final_name:
                next_num = self._calculate_next_number(guild, category)
                final_name = final_name.replace("{number}", str(next_num))
            final_name = final_name[:100]

            overwrites = dict(after.channel.overwrites)
            overwrites[member] = discord.PermissionOverwrite(
                view_channel=True, connect=True, speak=True, manage_channels=False
            )
            bot_ow = after.channel.overwrites_for(me)
            bot_ow.view_channel = True
            bot_ow.connect = True
            bot_ow.send_messages = True
            bot_ow.embed_links = True
            overwrites[me] = bot_ow

            try:
                novo_canal = await guild.create_voice_channel(
                    name=final_name,
                    category=category,
                    overwrites=overwrites,
                    bitrate=getattr(after.channel, "bitrate", None),
                    user_limit=getattr(after.channel, "user_limit", 0),
                    reason=f"DVR: Sala criada para {member.display_name}",
                )

                self._add_active_call(novo_canal.id, member.id, after.channel.id, guild.id)
                await member.move_to(novo_canal, reason="DVR: Movido para sala dinâmica")

                if self._can_use_panel(member):
                    default_ow = novo_canal.overwrites_for(guild.default_role)
                    is_locked = default_ow.connect is False
                    is_hidden = default_ow.view_channel is False
                    embed = self._build_panel_embed(novo_canal, member.id, is_locked, is_hidden)
                    view = DVRControlView(self, is_locked=is_locked, is_hidden=is_hidden)
                    await novo_canal.send(embed=embed, view=view)

            except Exception as e:
                log.error(f"[DVR] Erro ao criar/mover usuário em '{guild.name}': {e}")
                try:
                    await member.move_to(None, reason="DVR: Desconexão de segurança (Falha)")
                except Exception:
                    pass


async def setup(bot: commands.Bot):
    await bot.add_cog(DVRCog(bot))