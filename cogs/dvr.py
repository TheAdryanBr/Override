import asyncio
import time
import re
import discord
from discord import app_commands
from discord.ext import commands

# Importações do gerenciador de banco de dados
from data.guilds.guild_manager import (
    get_connection,
    get_guild_config,
    is_guild_premium,
    is_user_premium_in_guild,
)


class DVRCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._init_db()
        self._delete_delay = 3.0       # Tempo em segundos antes de deletar a sala vazia
        self._button_cooldown = 1.5    # Delay entre cliques nos botões do painel (anti-spam)
        self._input_timeout = 30.0     # Tempo limite para responder no chat (renomear/limite/líder)
        self._user_cooldowns = {}      # Controle de spam na criação: {user_id: timestamp}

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
    # PAINEL INTERATIVO VIP (EMBED + VIEW)
    # ─────────────────────────────────────────────────────────
    def _can_use_vip_panel(self, member: discord.Member) -> bool:
        """Verifica se o servidor é Premium e se o membro possui VIP/Booster no servidor."""
        guild_id = member.guild.id

        if not is_guild_premium(guild_id):
            return False

        # 1. Cadastrado na lista VIP do servidor (server_premium_users)
        if is_user_premium_in_guild(guild_id, member.id):
            return True

        # 2. Booster nativo do Discord
        if member.premium_since is not None:
            return True

        # 3. Cargos de Booster/VIP configurados no guild_config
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

                # Herda permissões do canal pai e garante acesso ao dono
                overwrites = dict(after.channel.overwrites)
                overwrites[member] = discord.PermissionOverwrite(
                    view_channel=True, connect=True, speak=True, manage_channels=False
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
                        view = DVRControlView(
                            cog=self,
                            channel=novo_canal,
                            trigger_id=after.channel.id,
                            owner_id=member.id
                        )
                        embed = self._build_panel_embed(
                            novo_canal, member.id, view.is_locked, view.is_hidden
                        )
                        panel_msg = await novo_canal.send(embed=embed, view=view)
                        view.panel_message = panel_msg

                except Exception as e:
                    print(f"[DVR] Erro ao criar/mover usuário: {e}")
                    try:
                        await member.move_to(None, reason="DVR: Desconexão de segurança (Falha)")
                    except Exception:
                        pass


class DVRControlView(discord.ui.View):
    """Painel de botões interativos enviado no chat da call VIP."""

    def __init__(self, cog: DVRCog, channel: discord.VoiceChannel, trigger_id: int, owner_id: int):
        super().__init__(timeout=None)
        self.cog = cog
        self.channel = channel
        self.trigger_id = trigger_id
        self.owner_id = owner_id
        self.panel_message: discord.Message | None = None

        self._last_click = 0.0
        self.waiting_input = False
        self._rename_timestamps: list[float] = []

        # Detecta o estado inicial das permissões do canal criado
        default_ow = channel.overwrites_for(channel.guild.default_role)
        self.is_locked = default_ow.connect is False
        self.is_hidden = default_ow.view_channel is False
        self._sync_button_styles()

    def _sync_button_styles(self):
        """Atualiza rótulos e cores dos botões de alternância."""
        self.btn_lock.label = "Destrancar" if self.is_locked else "Trancar"
        self.btn_lock.emoji = "🔓" if self.is_locked else "🔒"
        self.btn_lock.style = discord.ButtonStyle.danger if self.is_locked else discord.ButtonStyle.secondary

        self.btn_hide.label = "Mostrar" if self.is_hidden else "Ocultar"
        self.btn_hide.emoji = "👁️" if self.is_hidden else "🙈"
        self.btn_hide.style = discord.ButtonStyle.primary if self.is_hidden else discord.ButtonStyle.secondary

    async def _validate_click(self, interaction: discord.Interaction, requires_input: bool = False) -> bool:
        """Valida se quem clicou é o dono e respeita o delay anti-spam."""
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "❌ Apenas o dono desta sala pode usar este painel.",
                ephemeral=True
            )
            return False

        now = time.time()
        if now - self._last_click < self.cog._button_cooldown:
            await interaction.response.send_message(
                "⏳ Aguarde um instante antes de clicar novamente.",
                ephemeral=True
            )
            return False

        if requires_input and self.waiting_input:
            await interaction.response.send_message(
                "⏳ Já existe uma ação aguardando sua resposta no chat!",
                ephemeral=True
            )
            return False

        self._last_click = now
        return True

    async def _refresh_panel(self, interaction: discord.Interaction = None):
        """Atualiza a mensagem única do painel sem criar mensagens novas."""
        self._sync_button_styles()
        embed = self.cog._build_panel_embed(
            self.channel, self.owner_id, self.is_locked, self.is_hidden
        )
        if interaction and not interaction.response.is_done():
            await interaction.response.edit_message(embed=embed, view=self)
        elif self.panel_message:
            await self.panel_message.edit(embed=embed, view=self)

    # ─── BOTÃO 1: TRANCAR / DESTRANCAR ───
    @discord.ui.button(label="Trancar", emoji="🔒", style=discord.ButtonStyle.secondary, row=0)
    async def btn_lock(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._validate_click(interaction):
            return

        guild = self.channel.guild
        self.is_locked = not self.is_locked

        overwrite = self.channel.overwrites_for(guild.default_role)
        overwrite.connect = False if self.is_locked else None

        await self.channel.set_permissions(
            guild.default_role,
            overwrite=overwrite,
            reason=f"DVR: Sala {'trancada' if self.is_locked else 'destrancada'} pelo dono"
        )
        await self._refresh_panel(interaction)

    # ─── BOTÃO 2: OCULTAR / MOSTRAR ───
    @discord.ui.button(label="Ocultar", emoji="🙈", style=discord.ButtonStyle.secondary, row=0)
    async def btn_hide(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._validate_click(interaction):
            return

        guild = self.channel.guild
        self.is_hidden = not self.is_hidden

        overwrite = self.channel.overwrites_for(guild.default_role)
        overwrite.view_channel = False if self.is_hidden else None

        await self.channel.set_permissions(
            guild.default_role,
            overwrite=overwrite,
            reason=f"DVR: Sala {'ocultada' if self.is_hidden else 'exibida'} pelo dono"
        )
        await self._refresh_panel(interaction)

    # ─── BOTÃO 3: RENOMEAR SALA ───
    @discord.ui.button(label="Renomear", emoji="✏️", style=discord.ButtonStyle.secondary, row=0)
    async def btn_rename(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._validate_click(interaction, requires_input=True):
            return

        # Proteção contra o limite da API do Discord (2 renomeações a cada 10 min por canal)
        now = time.time()
        self._rename_timestamps = [t for t in self._rename_timestamps if now - t < 600]
        if len(self._rename_timestamps) >= 2:
            restante = int(600 - (now - self._rename_timestamps[0]))
            minutos = max(1, (restante + 59) // 60)
            return await interaction.response.send_message(
                f"⚠️ O Discord limita a troca de nome a **2 vezes a cada 10 minutos**. Tente novamente em ~{minutos} min.",
                ephemeral=True
            )

        self.waiting_input = True
        try:
            await interaction.response.send_message(
                '✏️ **Digite o novo nome da sala no chat abaixo** (30s):\n'
                'Exemplos: `✧ 𝐋𝐨𝐛𝐛𝐲 : Ranked` ou `✧ 𝐋𝐨𝐛𝐛𝐲 : Duo`',
                ephemeral=True
            )

            def check(m: discord.Message):
                return m.channel.id == self.channel.id and m.author.id == self.owner_id and not m.author.bot

            msg = await self.cog.bot.wait_for("message", timeout=self.cog._input_timeout, check=check)
            novo_nome = msg.content.strip()[:100]

            try:
                await msg.delete()
            except Exception:
                pass

            if not novo_nome:
                return await interaction.followup.send("❌ Nome inválido.", ephemeral=True)

            self._rename_timestamps.append(time.time())

            # Posiciona a sala personalizada no topo da categoria (logo abaixo do canal gatilho)
            target_position = None
            if self.channel.category:
                trigger_ch = self.channel.guild.get_channel(self.trigger_id)
                if trigger_ch and trigger_ch.category_id == self.channel.category_id:
                    target_position = trigger_ch.position + 1

            try:
                if target_position is not None:
                    await self.channel.edit(
                        name=novo_nome,
                        position=target_position,
                        reason=f"DVR: Renomeado por {interaction.user.display_name}"
                    )
                else:
                    await self.channel.edit(
                        name=novo_nome,
                        reason=f"DVR: Renomeado por {interaction.user.display_name}"
                    )
            except Exception:
                await self.channel.edit(
                    name=novo_nome,
                    reason=f"DVR: Renomeado por {interaction.user.display_name}"
                )

            await self._refresh_panel()
            await interaction.followup.send(f"✅ Nome da sala alterado para **{novo_nome}**.", ephemeral=True)

        except asyncio.TimeoutError:
            await interaction.followup.send("⌛ Tempo esgotado para digitar o novo nome.", ephemeral=True)
        finally:
            self.waiting_input = False

    # ─── BOTÃO 4: LIMITE DE MEMBROS / EXPULSAR ───
    @discord.ui.button(label="Limite / Expulsar", emoji="👥", style=discord.ButtonStyle.secondary, row=1)
    async def btn_limit_kick(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._validate_click(interaction, requires_input=True):
            return

        self.waiting_input = True
        try:
            await interaction.response.send_message(
                "👥 **Envie no chat abaixo** (30s):\n"
                "• Um **número** (`0` a `99`) para definir o limite de membros (`0` = sem limite)\n"
                "• Ou **@marque** alguém da call para expulsar da sala",
                ephemeral=True
            )

            def check(m: discord.Message):
                return m.channel.id == self.channel.id and m.author.id == self.owner_id and not m.author.bot

            msg = await self.cog.bot.wait_for("message", timeout=self.cog._input_timeout, check=check)
            conteudo = msg.content.strip()

            try:
                await msg.delete()
            except Exception:
                pass

            # 1. Se marcou alguém -> Expulsa da call
            if msg.mentions:
                alvo = msg.mentions[0]
                if alvo.id == self.owner_id:
                    return await interaction.followup.send("❌ Você não pode expulsar a si mesmo.", ephemeral=True)
                if alvo not in self.channel.members:
                    return await interaction.followup.send(f"❌ **{alvo.display_name}** não está nesta call.", ephemeral=True)

                await alvo.move_to(None, reason=f"DVR: Expulso da call por {interaction.user.display_name}")
                return await interaction.followup.send(f"👢 {alvo.mention} foi expulso da sala.", ephemeral=True)

            # 2. Se enviou um número -> Define o limite de membros
            if conteudo.isdigit():
                limite = int(conteudo)
                if 0 <= limite <= 99:
                    await self.channel.edit(
                        user_limit=limite,
                        reason=f"DVR: Limite alterado para {limite} por {interaction.user.display_name}"
                    )
                    await self._refresh_panel()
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
            self.waiting_input = False

    # ─── BOTÃO 5: PASSAR LÍDER ───
    @discord.ui.button(label="Passar Líder", emoji="👑", style=discord.ButtonStyle.secondary, row=1)
    async def btn_transfer_owner(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._validate_click(interaction, requires_input=True):
            return

        self.waiting_input = True
        try:
            await interaction.response.send_message(
                "👑 **Marque (`@usuario`) no chat abaixo** a pessoa da call que será o novo dono da sala (30s):",
                ephemeral=True
            )

            def check(m: discord.Message):
                return m.channel.id == self.channel.id and m.author.id == self.owner_id and not m.author.bot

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
            if novo_dono.id == self.owner_id:
                return await interaction.followup.send("❌ Você já é o dono desta sala.", ephemeral=True)
            if novo_dono not in self.channel.members:
                return await interaction.followup.send(
                    f"❌ **{novo_dono.display_name}** precisa estar conectado na call para virar o líder.",
                    ephemeral=True
                )

            # Atualiza dono na memória, no SQLite e garante acesso explícito ao canal
            self.owner_id = novo_dono.id
            self.cog._update_call_owner(self.channel.id, novo_dono.id)
            await self.channel.set_permissions(
                novo_dono,
                view_channel=True,
                connect=True,
                speak=True,
                manage_channels=False,
                reason="DVR: Novo dono da sala"
            )

            await self._refresh_panel()
            await interaction.followup.send(f"👑 Liderança da sala transferida para {novo_dono.mention}!", ephemeral=True)

        except asyncio.TimeoutError:
            await interaction.followup.send("⌛ Tempo esgotado para marcar o novo líder.", ephemeral=True)
        finally:
            self.waiting_input = False


async def setup(bot: commands.Bot):
    await bot.add_cog(DVRCog(bot))