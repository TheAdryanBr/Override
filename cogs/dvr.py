import asyncio
import json
import re
import time
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from data.guilds.guild_manager import (
    get_connection,
    get_guild_config,
    update_guild_setting,
)


def _parse_role_ids(raw_value) -> set[int]:
    """Lê admin_role/cargos aceitando int único, string com vírgula ou lista JSON."""
    if not raw_value:
        return set()
    if isinstance(raw_value, int):
        return {raw_value}
    if isinstance(raw_value, (list, tuple, set)):
        ids = set()
        for item in raw_value:
            try:
                ids.add(int(item))
            except (TypeError, ValueError):
                pass
        return ids
    if isinstance(raw_value, str):
        text = raw_value.strip()
        if not text:
            return set()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    return _parse_role_ids(parsed)
            except Exception:
                pass
        return {int(tok) for tok in re.findall(r"\d+", text)}
    return set()


class DVRCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._init_db()
        self._delete_delay = 3.0       # Tempo em segundos antes de deletar a sala vazia
        self._button_cooldown = 1.5    # Delay entre cliques nos botões do painel (anti-spam)
        self._input_timeout = 30.0     # Tempo limite para responder no chat (renomear/limite/líder)
        self._default_template = "✧ 𝐋𝐨𝐛𝐛𝐲 : {number}"
        self._default_trigger_cooldown = 3
        self._user_cooldowns = {}              # {user_id: timestamp}
        self._channel_button_cooldowns = {}    # {channel_id: timestamp}
        self._waiting_input_channels = set()   # {channel_id}
        self._channel_rename_timestamps = {}   # {channel_id: [timestamps]}

    async def cog_load(self):
        """Registra a View persistente para os botões funcionarem mesmo após reiniciar o bot."""
        self.bot.add_view(DVRControlView(self))

    # ─────────────────────────────────────────────────────────
    # COMANDO SLASH (/dvr)
    # ─────────────────────────────────────────────────────────
    @app_commands.command(
        name="dvr",
        description="Configura canais gatilho, nome das salas e cargo VIP do DVR."
    )
    @app_commands.describe(
        canal="Canal de voz gatilho (se 'name' ficar vazio, usa o padrão).",
        name='Ex: "𝐋𝐨𝐛𝐛𝐲 {number}" ou "𝐋𝐨𝐛𝐛𝐲 {name}". Vazio usa o padrão.',
        vip="Cargo VIP/Booster com acesso ao painel (Premium). Pode usar sozinho ou junto."
    )
    async def dvr_command(
        self,
        interaction: discord.Interaction,
        canal: Optional[discord.VoiceChannel] = None,
        name: Optional[str] = None,
        vip: Optional[discord.Role] = None,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message(
                "❌ Este comando só pode ser usado dentro de um servidor.",
                ephemeral=True,
                delete_after=10
            )

        if not self._has_bot_admin(interaction.user):
            return await interaction.response.send_message(
                "🚫 Você precisa ser o **Dono do Servidor** ou ter um cargo administrativo configurado.",
                ephemeral=True,
                delete_after=10
            )

        guild = interaction.guild
        guild_id = guild.id
        tier = self._get_premium_tier(guild_id)
        cfg = get_guild_config(guild_id)

        # /dvr enviado vazio → exibe resumo efêmero (bloco VIP só aparece se Premium 1 ou 2)
        if canal is None and name is None and vip is None:
            return await self._send_status_embed(interaction, guild, tier, cfg)

        linhas_ok = []
        linhas_aviso = []

        # ── Bloco 1: Canal gatilho e/ou modelo de nome ──
        if canal is not None:
            categoria = canal.category
            if not categoria:
                linhas_aviso.append(
                    f"⚠️ O canal {canal.mention} está fora de uma categoria. Mova ele para uma categoria primeiro."
                )
            else:
                formato_final = name.strip()[:100] if name and name.strip() else self._default_template
                with get_connection() as conn:
                    cursor = conn.cursor()
                    cursor.execute("""
                        INSERT INTO dvr_categories (category_id, guild_id, template_name)
                        VALUES (?, ?, ?)
                        ON CONFLICT(category_id) DO UPDATE SET template_name = excluded.template_name
                    """, (categoria.id, guild_id, formato_final))
                    cursor.execute("""
                        INSERT INTO dvr_triggers (trigger_id, category_id, guild_id, cooldown)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(trigger_id) DO UPDATE SET category_id = excluded.category_id, cooldown = excluded.cooldown
                    """, (canal.id, categoria.id, guild_id, self._default_trigger_cooldown))
                    conn.commit()

                linhas_ok.append(
                    f"• **Canal gatilho:** {canal.mention}\n"
                    f"• **Categoria:** `{categoria.name}`\n"
                    f"• **Formato do nome:** `{formato_final}`"
                )

        elif name is not None:
            formato_limpo = name.strip()[:100]
            if not formato_limpo:
                linhas_aviso.append("⚠️ O formato de `name` informado está vazio.")
            else:
                with get_connection() as conn:
                    rows = conn.execute(
                        "SELECT DISTINCT category_id FROM dvr_triggers WHERE guild_id = ?",
                        (guild_id,)
                    ).fetchall()
                    valid_cat_ids = [
                        row["category_id"]
                        for row in rows
                        if isinstance(guild.get_channel(row["category_id"]), discord.CategoryChannel)
                    ]

                    if len(valid_cat_ids) == 1:
                        cat_id = valid_cat_ids[0]
                        conn.execute(
                            "UPDATE dvr_categories SET template_name = ? WHERE category_id = ?",
                            (formato_limpo, cat_id)
                        )
                        conn.commit()
                        cat = guild.get_channel(cat_id)
                        linhas_ok.append(
                            f"• **Formato atualizado** na categoria `{cat.name}`: `{formato_limpo}`"
                        )
                    elif len(valid_cat_ids) == 0:
                        linhas_aviso.append(
                            "⚠️ Nenhum gatilho configurado ainda. Selecione um `canal` junto para definir o `name`."
                        )
                    else:
                        linhas_aviso.append(
                            "⚠️ Há mais de uma categoria DVR neste servidor. Selecione o `canal` junto para escolher qual alterar."
                        )

        # ── Bloco 2: Cargo VIP do painel (Premium 1 ou 2) ──
        if vip is not None:
            if tier == 0:
                linhas_aviso.append(
                    "🔒 A configuração do **cargo VIP** requer **Premium** ativo neste servidor."
                )
            else:
                update_guild_setting(guild_id, "vip_role", vip.id)
                nota_modo = (
                    " *(Modo Aberto/Amigos ativo: todos já recebem o painel mesmo sem este cargo.)*"
                    if tier == 2 else ""
                )
                linhas_ok.append(f"• **Cargo VIP do painel:** {vip.mention}{nota_modo}")

        cor = (
            discord.Color.green() if linhas_ok and not linhas_aviso
            else discord.Color.gold() if linhas_ok
            else discord.Color.orange()
        )
        titulo = "⚙️ Configuração do DVR Atualizada" if linhas_ok else "⚠️ Nenhuma alteração aplicada"
        partes = []
        if linhas_ok:
            partes.append("\n".join(linhas_ok))
        if linhas_aviso:
            partes.append("\n".join(linhas_aviso))

        embed = discord.Embed(
            title=titulo,
            description="\n\n".join(partes),
            color=cor
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def _send_status_embed(
        self,
        interaction: discord.Interaction,
        guild: discord.Guild,
        tier: int,
        cfg: dict
    ):
        """Exibe o resumo do DVR. A seção VIP só aparece quando o servidor é Premium (1 ou 2)."""
        with get_connection() as conn:
            rows = conn.execute("""
                SELECT t.trigger_id, c.template_name
                FROM dvr_triggers t
                JOIN dvr_categories c ON t.category_id = c.category_id
                WHERE t.guild_id = ?
            """, (guild.id,)).fetchall()

        gatilhos = []
        for row in rows:
            vc = guild.get_channel(row["trigger_id"])
            if vc:
                gatilhos.append(f"• {vc.mention} → `{row['template_name']}`")

        embed = discord.Embed(
            title=f"🎙️ Status do DVR — {guild.name}",
            color=discord.Color.blue()
        )
        embed.add_field(
            name="Canais Gatilho",
            value="\n".join(gatilhos) if gatilhos else "`Nenhum canal gatilho configurado.`",
            inline=False
        )

        if tier in (1, 2):
            vip_role_id = cfg.get("vip_role")
            vip_role = guild.get_role(int(vip_role_id)) if vip_role_id else None
            plano_txt = "Premium Padrão" if tier == 1 else "Premium Aberto (Amigos)"
            if vip_role:
                cargo_txt = vip_role.mention
            elif tier == 1:
                cargo_txt = "`Não definido (apenas Dono do Servidor)`"
            else:
                cargo_txt = "`Não necessário (todos liberados)`"

            embed.add_field(
                name=f"👑 Painel VIP ({plano_txt})",
                value=f"**Cargo VIP:** {cargo_txt}",
                inline=False
            )

        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ─────────────────────────────────────────────────────────
    # PERMISSÕES, PREMIUM E PAINEL VIP
    # ─────────────────────────────────────────────────────────
    def _get_premium_tier(self, guild_id: int) -> int:
        """Retorna 0 (Grátis), 1 (Premium Padrão) ou 2 (Premium Aberto / Amigos)."""
        cfg = get_guild_config(guild_id)
        try:
            return int(cfg.get("is_premium") or 0)
        except (TypeError, ValueError):
            return 0

    def _has_bot_admin(self, member: discord.Member) -> bool:
        """Libera para Dono do Servidor, Admin nativo ou cargos listados em admin_role."""
        if member.id == member.guild.owner_id:
            return True
        if member.guild_permissions.administrator:
            return True
        cfg = get_guild_config(member.guild.id)
        admin_role_ids = _parse_role_ids(cfg.get("admin_role"))
        return any(role.id in admin_role_ids for role in member.roles)

    def _can_use_vip_panel(self, member: discord.Member) -> bool:
        """
        0 = Grátis: ninguém recebe o painel.
        1 = Premium Padrão: apenas Dono do Servidor ou membros com vip_role.
        2 = Premium Aberto (Amigos): todos os membros do servidor.
        """
        guild_id = member.guild.id
        tier = self._get_premium_tier(guild_id)

        if tier == 0:
            return False
        if tier == 2:
            return True

        # tier == 1
        if member.id == member.guild.owner_id:
            return True

        cfg = get_guild_config(guild_id)
        vip_role_id = cfg.get("vip_role")
        if not vip_role_id:
            return False
        return any(role.id == int(vip_role_id) for role in member.roles)

    def _build_panel_embed(
        self,
        channel: discord.VoiceChannel,
        owner_id: int,
        is_locked: bool,
        is_hidden: bool
    ) -> discord.Embed:
        status_acesso = "🔒 Trancada" if is_locked else "🔓 Aberta"
        status_visib = "🙈 Oculta" if is_hidden else "👁️ Visível"
        limite_texto = f"{channel.user_limit} membros" if channel.user_limit > 0 else "Ilimitado"

        return discord.Embed(
            title="🎛️ Painel de Controle VIP",
            description=(
                f"👑 **Dono da Sala:** <@{owner_id}>\n"
                f"🔐 **Acesso:** `{status_acesso}` • **Visibilidade:** `{status_visib}`\n"
                f"👥 **Limite:** `{limite_texto}`\n\n"
                "Use os botões abaixo para gerenciar sua chamada:"
            ),
            color=discord.Color.gold()
        )

    # ─────────────────────────────────────────────────────────
    # BANCO DE DADOS E AUXILIARES
    # ─────────────────────────────────────────────────────────
    def _init_db(self):
        """Garante as tabelas do DVR e a coluna vip_role na tabela guild_config."""
        with get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS dvr_active_calls (
                    channel_id INTEGER PRIMARY KEY,
                    owner_id INTEGER NOT NULL,
                    trigger_id INTEGER NOT NULL,
                    guild_id INTEGER NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS dvr_categories (
                    category_id INTEGER PRIMARY KEY,
                    guild_id INTEGER NOT NULL,
                    template_name TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS dvr_triggers (
                    trigger_id INTEGER PRIMARY KEY,
                    category_id INTEGER NOT NULL,
                    guild_id INTEGER NOT NULL,
                    cooldown INTEGER DEFAULT 3
                )
            """)

            try:
                conn.execute("ALTER TABLE dvr_triggers ADD COLUMN cooldown INTEGER DEFAULT 3")
            except Exception:
                pass

            try:
                cols = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(guild_config)").fetchall()
                }
                if cols and "vip_role" not in cols:
                    conn.execute("ALTER TABLE guild_config ADD COLUMN vip_role INTEGER DEFAULT NULL")
            except Exception:
                pass

            conn.commit()

    def _get_active_call(self, channel_id: int):
        with get_connection() as conn:
            return conn.execute(
                "SELECT * FROM dvr_active_calls WHERE channel_id = ?", (channel_id,)
            ).fetchone()

    def _remove_active_call(self, channel_id: int):
        with get_connection() as conn:
            conn.execute("DELETE FROM dvr_active_calls WHERE channel_id = ?", (channel_id,))
            conn.commit()
        self._channel_button_cooldowns.pop(channel_id, None)
        self._waiting_input_channels.discard(channel_id)
        self._channel_rename_timestamps.pop(channel_id, None)

    def _add_active_call(self, channel_id: int, owner_id: int, trigger_id: int, guild_id: int):
        with get_connection() as conn:
            conn.execute("""
                INSERT INTO dvr_active_calls (channel_id, owner_id, trigger_id, guild_id)
                VALUES (?, ?, ?, ?)
            """, (channel_id, owner_id, trigger_id, guild_id))
            conn.commit()

    def _update_call_owner(self, channel_id: int, new_owner_id: int):
        with get_connection() as conn:
            conn.execute(
                "UPDATE dvr_active_calls SET owner_id = ? WHERE channel_id = ?",
                (new_owner_id, channel_id)
            )
            conn.commit()

    def _get_trigger_config(self, channel_id: int):
        with get_connection() as conn:
            row = conn.execute("""
                SELECT c.template_name, COALESCE(t.cooldown, 3) AS cooldown
                FROM dvr_triggers t
                JOIN dvr_categories c ON t.category_id = c.category_id
                WHERE t.trigger_id = ?
            """, (channel_id,)).fetchone()
            return dict(row) if row else None

    def _calculate_next_number(self, category: discord.CategoryChannel) -> int:
        """Encontra o menor número disponível considerando APENAS as salas dinâmicas ativas."""
        used_numbers = set()

        with get_connection() as conn:
            rows = conn.execute(
                "SELECT channel_id FROM dvr_active_calls WHERE guild_id = ?",
                (category.guild.id,)
            ).fetchall()
            active_ids = {row["channel_id"] for row in rows}

        for vc in category.voice_channels:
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
        except discord.NotFound:
            self._remove_active_call(channel.id)
        except Exception as e:
            print(f"[DVR] Erro ao deletar sala {channel.name}: {e}")

    # ─────────────────────────────────────────────────────────
    # EVENTO DE VOZ
    # ─────────────────────────────────────────────────────────
    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState
    ):
        if member.bot or before.channel == after.channel:
            return

        guild = member.guild

        # 1. SAIU DE UM CANAL: verifica se era sala dinâmica e ficou vazia
        if before.channel:
            active_call = self._get_active_call(before.channel.id)
            if active_call and len(before.channel.members) == 0:
                asyncio.create_task(self._schedule_delete_if_empty(before.channel))

        # 2. ENTROU NUM CANAL: verifica se é gatilho fixo
        if after.channel:
            trigger_config = self._get_trigger_config(after.channel.id)
            if not trigger_config:
                return

            me = guild.me
            perms_base = after.channel.permissions_for(me)
            if not perms_base.manage_channels or not perms_base.move_members:
                print(f"[DVR] Sem permissões em {guild.name} para gerenciar o DVR.")
                return

            current_time = time.time()
            user_id = member.id
            cooldown_limit = trigger_config["cooldown"]

            if user_id in self._user_cooldowns:
                if current_time - self._user_cooldowns[user_id] < cooldown_limit:
                    try:
                        await member.move_to(None, reason="DVR: Proteção contra Spam (Cooldown)")
                    except Exception:
                        pass
                    return

            self._user_cooldowns[user_id] = current_time

            category = after.channel.category
            if not category:
                print(f"[DVR] O canal gatilho '{after.channel.name}' não está em nenhuma categoria.")
                return

            template = trigger_config["template_name"] or self._default_template
            final_name = template.replace("{name}", member.display_name)
            if "{number}" in final_name:
                next_num = self._calculate_next_number(category)
                final_name = final_name.replace("{number}", str(next_num))

            overwrites = dict(after.channel.overwrites)
            overwrites[member] = discord.PermissionOverwrite(
                view_channel=True, connect=True, speak=True, manage_channels=False
            )
            overwrites[me] = discord.PermissionOverwrite(
                view_channel=True, connect=True, move_members=True, send_messages=True, embed_links=True
            )

            try:
                novo_canal = await guild.create_voice_channel(
                    name=final_name,
                    category=category,
                    overwrites=overwrites,
                    bitrate=getattr(after.channel, "bitrate", None),
                    user_limit=getattr(after.channel, "user_limit", 0),
                    reason=f"DVR: Sala criada para {member.display_name}"
                )

                self._add_active_call(novo_canal.id, member.id, after.channel.id, guild.id)
                await member.move_to(novo_canal, reason="DVR: Movido para sala dinâmica")

                if self._can_use_vip_panel(member):
                    default_ow = novo_canal.overwrites_for(guild.default_role)
                    is_locked = default_ow.connect is False
                    is_hidden = default_ow.view_channel is False

                    view = DVRControlView(cog=self, is_locked=is_locked, is_hidden=is_hidden)
                    embed = self._build_panel_embed(novo_canal, member.id, is_locked, is_hidden)
                    await novo_canal.send(embed=embed, view=view)

            except Exception as e:
                print(f"[DVR] Erro ao criar/mover usuário: {e}")
                try:
                    await member.move_to(None, reason="DVR: Desconexão de segurança (Falha)")
                except Exception:
                    pass


class DVRControlView(discord.ui.View):
    """Painel persistente de botões interativos enviado no chat da call VIP."""

    def __init__(self, cog: DVRCog, is_locked: bool = False, is_hidden: bool = False):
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
                "❌ Canal de voz inválido.", ephemeral=True, delete_after=10
            )
            return None

        active_call = self.cog._get_active_call(channel.id)
        if not active_call:
            await interaction.response.send_message(
                "❌ Esta sala não está mais registrada no DVR.", ephemeral=True, delete_after=10
            )
            return None

        owner_id = active_call["owner_id"]
        trigger_id = active_call["trigger_id"]

        if interaction.user.id != owner_id:
            await interaction.response.send_message(
                "❌ Apenas o dono desta sala pode usar este painel.",
                ephemeral=True,
                delete_after=10
            )
            return None

        now = time.time()
        last_click = self.cog._channel_button_cooldowns.get(channel.id, 0.0)
        if now - last_click < self.cog._button_cooldown:
            await interaction.response.send_message(
                "⏳ Aguarde um instante antes de clicar novamente.",
                ephemeral=True,
                delete_after=10
            )
            return None

        if requires_input and channel.id in self.cog._waiting_input_channels:
            await interaction.response.send_message(
                "⏳ Já existe uma ação aguardando sua resposta no chat!",
                ephemeral=True,
                delete_after=10
            )
            return None

        self.cog._channel_button_cooldowns[channel.id] = now
        return channel, owner_id, trigger_id

    def _get_channel_flags(self, channel: discord.VoiceChannel) -> tuple[bool, bool]:
        default_ow = channel.overwrites_for(channel.guild.default_role)
        return (default_ow.connect is False), (default_ow.view_channel is False)

    async def _cleanup_prompt(self, interaction: discord.Interaction):
        if interaction.response.is_done():
            try:
                await interaction.delete_original_response()
            except Exception:
                pass

    # ─── BOTÃO 1: TRANCAR / DESTRANCAR ───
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
            reason=f"DVR: Sala {'trancada' if novo_lock else 'destrancada'} pelo dono"
        )

        new_view = DVRControlView(self.cog, is_locked=novo_lock, is_hidden=is_hidden)
        embed = self.cog._build_panel_embed(channel, owner_id, novo_lock, is_hidden)
        await interaction.response.edit_message(embed=embed, view=new_view)

    # ─── BOTÃO 2: OCULTAR / MOSTRAR ───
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
            reason=f"DVR: Sala {'ocultada' if novo_hide else 'exibida'} pelo dono"
        )

        new_view = DVRControlView(self.cog, is_locked=is_locked, is_hidden=novo_hide)
        embed = self.cog._build_panel_embed(channel, owner_id, is_locked, novo_hide)
        await interaction.response.edit_message(embed=embed, view=new_view)

    # ─── BOTÃO 3: RENOMEAR SALA ───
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
                delete_after=10
            )

        self.cog._waiting_input_channels.add(channel.id)
        try:
            await interaction.response.send_message(
                '✏️ **Digite o novo nome da sala no chat abaixo** (30s):\n'
                'Exemplos: `✧ 𝐋𝐨𝐛𝐛𝐲 : Ranked` ou `✧ 𝐋𝐨𝐛𝐛𝐲 : Duo`',
                ephemeral=True
            )

            def check(m: discord.Message):
                return m.channel.id == channel.id and m.author.id == owner_id and not m.author.bot

            msg = await self.cog.bot.wait_for("message", timeout=self.cog._input_timeout, check=check)
            novo_nome = msg.content.strip()[:100]

            try:
                await msg.delete()
            except Exception:
                pass

            if not novo_nome:
                return await interaction.followup.send("❌ Nome inválido.", ephemeral=True)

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
                        reason=f"DVR: Renomeado por {interaction.user.display_name}"
                    )
                else:
                    await channel.edit(
                        name=novo_nome,
                        reason=f"DVR: Renomeado por {interaction.user.display_name}"
                    )
            except Exception:
                await channel.edit(
                    name=novo_nome,
                    reason=f"DVR: Renomeado por {interaction.user.display_name}"
                )

            if panel_msg:
                is_locked, is_hidden = self._get_channel_flags(channel)
                new_view = DVRControlView(self.cog, is_locked=is_locked, is_hidden=is_hidden)
                embed = self.cog._build_panel_embed(channel, owner_id, is_locked, is_hidden)
                await panel_msg.edit(embed=embed, view=new_view)

            await interaction.followup.send(f"✅ Nome da sala alterado para **{novo_nome}**.", ephemeral=True)

        except asyncio.TimeoutError:
            await interaction.followup.send("⌛ Tempo esgotado para digitar o novo nome.", ephemeral=True)
        finally:
            await self._cleanup_prompt(interaction)
            self.cog._waiting_input_channels.discard(channel.id)

    # ─── BOTÃO 4: LIMITE DE MEMBROS / EXPULSAR ───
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
                ephemeral=True
            )

            def check(m: discord.Message):
                return m.channel.id == channel.id and m.author.id == owner_id and not m.author.bot

            msg = await self.cog.bot.wait_for("message", timeout=self.cog._input_timeout, check=check)
            conteudo = msg.content.strip()

            try:
                await msg.delete()
            except Exception:
                pass

            if msg.mentions:
                alvo = msg.mentions[0]
                if alvo.id == owner_id:
                    return await interaction.followup.send("❌ Você não pode expulsar a si mesmo.", ephemeral=True)
                if alvo not in channel.members:
                    return await interaction.followup.send(f"❌ **{alvo.display_name}** não está nesta call.", ephemeral=True)

                await alvo.move_to(None, reason=f"DVR: Expulso da call por {interaction.user.display_name}")
                return await interaction.followup.send(f"👢 {alvo.mention} foi expulso da sala.", ephemeral=True)

            if conteudo.isdigit():
                limite = int(conteudo)
                if 0 <= limite <= 99:
                    await channel.edit(
                        user_limit=limite,
                        reason=f"DVR: Limite alterado para {limite} por {interaction.user.display_name}"
                    )
                    if panel_msg:
                        is_locked, is_hidden = self._get_channel_flags(channel)
                        new_view = DVRControlView(self.cog, is_locked=is_locked, is_hidden=is_hidden)
                        embed = self.cog._build_panel_embed(channel, owner_id, is_locked, is_hidden)
                        await panel_msg.edit(embed=embed, view=new_view)

                    texto_limite = f"{limite} membros" if limite > 0 else "Ilimitado"
                    return await interaction.followup.send(
                        f"✅ Limite da sala definido para **{texto_limite}**.",
                        ephemeral=True
                    )
                return await interaction.followup.send("❌ Escolha um número entre **0** e **99**.", ephemeral=True)

            await interaction.followup.send(
                "❌ Entrada inválida. Envie um **número** (`0` a `99`) ou **@marque** quem deseja expulsar.",
                ephemeral=True
            )

        except asyncio.TimeoutError:
            await interaction.followup.send("⌛ Tempo esgotado.", ephemeral=True)
        finally:
            await self._cleanup_prompt(interaction)
            self.cog._waiting_input_channels.discard(channel.id)

    # ─── BOTÃO 5: PASSAR LÍDER ───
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
                ephemeral=True
            )

            def check(m: discord.Message):
                return m.channel.id == channel.id and m.author.id == owner_id and not m.author.bot

            msg = await self.cog.bot.wait_for("message", timeout=self.cog._input_timeout, check=check)

            try:
                await msg.delete()
            except Exception:
                pass

            if not msg.mentions:
                return await interaction.followup.send("❌ Você precisa **@marcar** alguém no chat.", ephemeral=True)

            novo_dono = msg.mentions[0]

            if novo_dono.bot:
                return await interaction.followup.send("❌ Você não pode passar a liderança para um bot.", ephemeral=True)
            if novo_dono.id == owner_id:
                return await interaction.followup.send("❌ Você já é o dono desta sala.", ephemeral=True)
            if novo_dono not in channel.members:
                return await interaction.followup.send(
                    f"❌ **{novo_dono.display_name}** precisa estar conectado na call para virar o líder.",
                    ephemeral=True
                )

            self.cog._update_call_owner(channel.id, novo_dono.id)
            await channel.set_permissions(
                novo_dono,
                view_channel=True,
                connect=True,
                speak=True,
                manage_channels=False,
                reason="DVR: Novo dono da sala"
            )

            if panel_msg:
                is_locked, is_hidden = self._get_channel_flags(channel)
                new_view = DVRControlView(self.cog, is_locked=is_locked, is_hidden=is_hidden)
                embed = self.cog._build_panel_embed(channel, novo_dono.id, is_locked, is_hidden)
                await panel_msg.edit(embed=embed, view=new_view)

            await interaction.followup.send(f"👑 Liderança da sala transferida para {novo_dono.mention}!", ephemeral=True)

        except asyncio.TimeoutError:
            await interaction.followup.send("⌛ Tempo esgotado para marcar o novo líder.", ephemeral=True)
        finally:
            await self._cleanup_prompt(interaction)
            self.cog._waiting_input_channels.discard(channel.id)


async def setup(bot: commands.Bot):
    await bot.add_cog(DVRCog(bot))