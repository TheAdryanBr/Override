import asyncio
import time
import re
import discord
from discord import app_commands
from discord.ext import commands

from data.guilds.guild_manager import (
    get_connection,
    get_guild_config,
    is_guild_premium,
    is_user_premium_in_guild,
    update_guild_setting,
)

try:
    from utils import OWNER_ID
except ImportError:
    OWNER_ID = None


class DVRCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._init_db()
        self._delete_delay = 3.0       # Tempo em segundos antes de deletar a sala vazia
        self._button_cooldown = 1.5    # Delay entre cliques nos botões do painel (anti-spam)
        self._input_timeout = 30.0     # Tempo limite para responder no chat (renomear/limite/líder)
        self._user_cooldowns = {}      # Controle de spam na criação: {user_id: timestamp}
        self._channel_button_cooldowns = {}   # {channel_id: timestamp}
        self._waiting_input_channels = set()  # {channel_id}
        self._channel_rename_timestamps = {}  # {channel_id: [timestamps]}

    async def cog_load(self):
        """Registra a View persistente para os botões funcionarem mesmo após reiniciar o bot."""
        self.bot.add_view(DVRControlView(self))

    # ─────────────────────────────────────────────────────────
    # COMANDO SLASH (/dvr)
    # ─────────────────────────────────────────────────────────
    @app_commands.command(
        name="dvr",
        description="Configura um canal gatilho para criar salas de voz dinâmicas (DVR)"
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        canal="✧ Selecione um canal de voz (Evite ficar mudando ele de categoria). ✧",
        name_room='✧ Ex: "✧ 𝐋𝐨𝐛𝐛𝐲 : {number}" = "✧ 𝐋𝐨𝐛𝐛𝐲 : 1" ou "✧ 𝐋𝐨𝐛𝐛𝐲 : {name}" = "✧ 𝐋𝐨𝐛𝐛𝐲 : The" ✧'
    )
    @app_commands.rename(
        canal="canal",
        name_room="name-room"
    )
    async def dvr_command(
        self,
        interaction: discord.Interaction,
        canal: discord.VoiceChannel,
        name_room: str = None
    ):
        guild_id = interaction.guild_id
        categoria = canal.category

        if not categoria:
            return await interaction.response.send_message(
                "✧ O canal está fora de uma categoria, insira ele em uma categoria. ✧",
                ephemeral=True
            )

        formato_final = name_room or "✧ 𝐋𝐨𝐛𝐛𝐲 : {number}"
        delay_padrao = 3  # Delay padrão fixo (em segundos)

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
            """, (canal.id, categoria.id, guild_id, delay_padrao))

            conn.commit()

        embed = discord.Embed(
            title="⚙️ Configuração do DVR Atualizada",
            description=(
                f"• **Canal (Fixo):** {canal.mention}\n"
                f"• **Categoria Detectada:** `{categoria.name}`\n"
                f"• **Formato do Nome:** `{formato_final}`"
            ),
            color=discord.Color.green()
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ─────────────────────────────────────────────────────────
    # COMANDOS RÁPIDOS DE PREMIUM E VIP (!premium e !vip)
    # ─────────────────────────────────────────────────────────
    @commands.command(name="premium")
    async def toggle_server_premium(self, ctx: commands.Context, guild_id: int = None):
        """[Dono do Bot] Ativa ou desativa o status Premium de um servidor."""
        if OWNER_ID and ctx.author.id != OWNER_ID:
            return

        target_id = guild_id or (ctx.guild.id if ctx.guild else None)
        if not target_id:
            return await ctx.send("❌ Informe o ID do servidor ou use o comando dentro dele.")

        novo_status = 0 if is_guild_premium(target_id) else 1
        update_guild_setting(target_id, "is_premium", novo_status)

        estado = "**ATIVADO** 👑" if novo_status == 1 else "**DESATIVADO**"
        await ctx.send(f"✅ Status Premium do servidor `{target_id}` agora está {estado}.")

    @commands.command(name="vip")
    @commands.has_permissions(administrator=True)
    async def toggle_user_vip(self, ctx: commands.Context, member: discord.Member):
        """[Admin] Adiciona ou remove um membro da lista VIP do servidor."""
        if not ctx.guild:
            return

        guild_id = ctx.guild.id
        if is_user_premium_in_guild(guild_id, member.id):
            with get_connection() as conn:
                conn.execute(
                    "DELETE FROM server_premium_users WHERE guild_id = ? AND user_id = ?",
                    (guild_id, member.id)
                )
                conn.commit()
            await ctx.send(f"🗑️ {member.mention} foi **removido** da lista VIP deste servidor.")
        else:
            with get_connection() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO server_premium_users (guild_id, user_id) VALUES (?, ?)",
                    (guild_id, member.id)
                )
                conn.commit()
            await ctx.send(f"👑 {member.mention} foi **adicionado** à lista VIP deste servidor!")

    # ─────────────────────────────────────────────────────────
    # PAINEL INTERATIVO VIP (VERIFICAÇÃO + EMBED)
    # ─────────────────────────────────────────────────────────
    def _can_use_vip_panel(self, member: discord.Member) -> bool:
        """Verifica se o servidor é Premium e se o membro possui VIP/Booster no servidor."""
        guild_id = member.guild.id

        if not is_guild_premium(guild_id):
            return False

        # 1. Dono do Servidor ou Dono do Bot
        if member.id == member.guild.owner_id or (OWNER_ID and member.id == OWNER_ID):
            return True

        # 2. Cadastrado na lista VIP do servidor (server_premium_users)
        if is_user_premium_in_guild(guild_id, member.id):
            return True

        # 3. Booster nativo do Discord
        if member.premium_since is not None:
            return True

        # 4. Cargos de Booster/VIP configurados no guild_config
        cfg = get_guild_config(guild_id)
        vip_role_ids = {
            r_id for r_id in (cfg.get("booster_role"), cfg.get("custom_booster_role")) if r_id
        }
        return any(role.id in vip_role_ids for role in member.roles)

    def _build_panel_embed(self, channel: discord.VoiceChannel, owner_id: int, is_locked: bool, is_hidden: bool) -> discord.Embed:
        """Monta o Embed atualizado do painel da sala VIP."""
        status_acesso = "🔒 Trancada" if is_locked else "🔓 Aberta"
        status_visib = "🙈 Oculta" if is_hidden else "👁️ Visível"
        limite_texto = f"{channel.user_limit} membros" if channel.user_limit > 0 else "Ilimitado"

        embed = discord.Embed(
            title="🎛️ Painel de Controle VIP",
            description=(
                f"👑 **Dono da Sala:** <@{owner_id}>\n"
                f"🔐 **Acesso:** `{status_acesso}` • **Visibilidade:** `{status_visib}`\n"
                f"👥 **Limite:** `{limite_texto}`\n\n"
                "Use os botões abaixo para gerenciar sua chamada:"
            ),
            color=discord.Color.gold()
        )
        return embed

    # ─────────────────────────────────────────────────────────
    # BANCO DE DADOS E AUXILIARES
    # ─────────────────────────────────────────────────────────
    def _init_db(self):
        """Garante que as tabelas de chamadas ativas e gatilhos existam no banco de dados."""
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
            rows = conn.execute("SELECT channel_id FROM dvr_active_calls").fetchall()
            active_ids = {row["channel_id"] for row in rows}

        for vc in category.voice_channels:
            if vc.id in active_ids:
                matches = re.findall(r'\d+', vc.name)
                if matches:
                    used_numbers.add(int(matches[-1]))

        num = 1
        while num in used_numbers:
            num += 1

        return num

    async def _schedule_delete_if_empty(self, channel: discord.VoiceChannel):
        """Espera um tempo e deleta a sala se ela continuar vazia."""
        await asyncio.sleep(self._delete_delay)

        try:
            ch = self.bot.get_channel(channel.id)
            if ch and len(ch.members) == 0:
                await ch.delete(reason="DVR: Sala dinâmica vazia (auto)")
                self._remove_active_call(ch.id)
                print(f"[DVR] Sala {ch.name} deletada com sucesso.")
        except discord.NotFound:
            self._remove_active_call(channel.id)
        except Exception as e:
            print(f"[DVR] Erro ao deletar sala {channel.name}: {e}")

    # ─────────────────────────────────────────────────────────
    # EVENTO DE VOZ
    # ─────────────────────────────────────────────────────────
    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot:
            return

        if before.channel == after.channel:
            return

        guild = member.guild

        # 1. SAIU DE UM CANAL: Verifica se era uma sala dinâmica e ficou vazia
        if before.channel:
            active_call = self._get_active_call(before.channel.id)
            if active_call:
                if len(before.channel.members) == 0:
                    asyncio.create_task(self._schedule_delete_if_empty(before.channel))

        # 2. ENTROU NUM CANAL: Verifica se é um canal Gatilho (Fixo)
        if after.channel:
            trigger_config = self._get_trigger_config(after.channel.id)

            if trigger_config:
                me = guild.me
                perms_base = after.channel.permissions_for(me)
                if not perms_base.manage_channels or not perms_base.move_members:
                    print(f"[DVR] Sem permissões em {guild.name} para gerenciar o DVR.")
                    return

                # Verificação de Cooldown / Anti-Spam
                current_time = time.time()
                user_id = member.id
                cooldown_limit = trigger_config["cooldown"]

                if user_id in self._user_cooldowns:
                    elapsed = current_time - self._user_cooldowns[user_id]
                    if elapsed < cooldown_limit:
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

                template = trigger_config["template_name"] or "✧ 𝐋𝐨𝐛𝐛𝐲 : {number}"
                final_name = template.replace("{name}", member.display_name)

                if "{number}" in final_name:
                    next_num = self._calculate_next_number(category)
                    final_name = final_name.replace("{number}", str(next_num))

                # Herda permissões do canal pai e garante acesso ao dono e ao bot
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
                    print(f"[DVR] Sala '{final_name}' criada para {member.display_name}.")

                    # Envia o Painel VIP no chat da call se o servidor e o membro forem elegíveis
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
        """Atualiza rótulos e cores dos botões de alternância mantendo os custom_ids fixos."""
        self.btn_lock.label = "Destrancar" if is_locked else "Trancar"
        self.btn_lock.emoji = "🔓" if is_locked else "🔒"
        self.btn_lock.style = discord.ButtonStyle.danger if is_locked else discord.ButtonStyle.secondary

        self.btn_hide.label = "Mostrar" if is_hidden else "Ocultar"
        self.btn_hide.emoji = "👁️" if is_hidden else "🙈"
        self.btn_hide.style = discord.ButtonStyle.primary if is_hidden else discord.ButtonStyle.secondary

    async def _validate_interaction(self, interaction: discord.Interaction, requires_input: bool = False):
        """Valida o canal, o dono no SQLite e o delay anti-spam. Retorna (channel, owner_id, trigger_id) ou None."""
        channel = interaction.channel
        if not isinstance(channel, discord.VoiceChannel):
            await interaction.response.send_message("❌ Canal de voz inválido.", ephemeral=True)
            return None

        active_call = self.cog._get_active_call(channel.id)
        if not active_call:
            await interaction.response.send_message("❌ Esta sala não está mais registrada no DVR.", ephemeral=True)
            return None

        owner_id = active_call["owner_id"]
        trigger_id = active_call["trigger_id"]

        if interaction.user.id != owner_id:
            await interaction.response.send_message(
                "❌ Apenas o dono desta sala pode usar este painel.",
                ephemeral=True
            )
            return None

        now = time.time()
        last_click = self.cog._channel_button_cooldowns.get(channel.id, 0.0)
        if now - last_click < self.cog._button_cooldown:
            await interaction.response.send_message(
                "⏳ Aguarde um instante antes de clicar novamente.",
                ephemeral=True
            )
            return None

        if requires_input and channel.id in self.cog._waiting_input_channels:
            await interaction.response.send_message(
                "⏳ Já existe uma ação aguardando sua resposta no chat!",
                ephemeral=True
            )
            return None

        self.cog._channel_button_cooldowns[channel.id] = now
        return channel, owner_id, trigger_id

    def _get_channel_flags(self, channel: discord.VoiceChannel) -> tuple[bool, bool]:
        default_ow = channel.overwrites_for(channel.guild.default_role)
        return (default_ow.connect is False), (default_ow.view_channel is False)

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

        # Proteção contra o limite da API do Discord (2 renomeações a cada 10 min por canal)
        now = time.time()
        timestamps = [t for t in self.cog._channel_rename_timestamps.get(channel.id, []) if now - t < 600]
        self.cog._channel_rename_timestamps[channel.id] = timestamps

        if len(timestamps) >= 2:
            restante = int(600 - (now - timestamps[0]))
            minutos = max(1, (restante + 59) // 60)
            return await interaction.response.send_message(
                f"⚠️ O Discord limita a troca de nome a **2 vezes a cada 10 minutos**. Tente novamente em ~{minutos} min.",
                ephemeral=True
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

            # 1. Se marcou alguém -> Expulsa da call
            if msg.mentions:
                alvo = msg.mentions[0]
                if alvo.id == owner_id:
                    return await interaction.followup.send("❌ Você não pode expulsar a si mesmo.", ephemeral=True)
                if alvo not in channel.members:
                    return await interaction.followup.send(f"❌ **{alvo.display_name}** não está nesta call.", ephemeral=True)

                await alvo.move_to(None, reason=f"DVR: Expulso da call por {interaction.user.display_name}")
                return await interaction.followup.send(f"👢 {alvo.mention} foi expulso da sala.", ephemeral=True)

            # 2. Se enviou um número -> Define o limite de membros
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
            self.cog._waiting_input_channels.discard(channel.id)


async def setup(bot: commands.Bot):
    await bot.add_cog(DVRCog(bot))