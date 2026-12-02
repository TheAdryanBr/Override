# cogs/os.py - Override Say (Controle do Dono / Chat Relay)
import io
import discord
from discord import app_commands
from discord.ext import commands
from utils import OWNER_ID


class OverrideSay(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.owner_id = OWNER_ID

        # ID do canal que está sendo espelhado no momento (Apenas 1 por vez)
        self.active_channel_id: int | None = None

        # Mapeamento: ID_da_Msg_na_DM -> ID_da_Msg_no_Servidor
        # Permite responder na DM e o bot fazer o Reply nativo no servidor
        self.msg_map: dict[int, int] = {}

    def _is_owner(self, user_id: int) -> bool:
        return int(user_id) == int(self.owner_id)

    def _is_guild_allowed(self, guild: discord.Guild) -> bool:
        """
        Regra de Acesso aos Servidores:
        1. Servidor é de Comunidade (Público no Discord)
        2. OU Servidor Privado onde o Dono (você) também é membro.
        """
        if "COMMUNITY" in guild.features:
            return True
        if guild.get_member(self.owner_id) is not None:
            return True
        return False

    # ==========================================
    # 📜 COMANDOS SLASH /os
    # ==========================================

    os_group = app_commands.Group(
        name="os",
        description="[OWNER] Comandos de controle do Override Say"
    )

    @os_group.command(name="listar", description="Lista os servidores disponíveis para acesso.")
    async def listar(self, interaction: discord.Interaction):
        if not self._is_owner(interaction.user.id):
            return await interaction.response.send_message("❌ Apenas o dono tem acesso a este comando.", ephemeral=True)

        servidores = []
        for guild in self.bot.guilds:
            if self._is_guild_allowed(guild):
                tipo = "🌐 Comunidade" if "COMMUNITY" in guild.features else "🔒 Privado (Você está dentro)"
                servidores.append(f"• **{guild.name}**\n  └ `ID:` `{guild.id}` | {tipo}")

        if not servidores:
            return await interaction.response.send_message("Nenhum servidor elegível encontrado.", ephemeral=True)

        texto = "🏰 **Servidores Disponíveis:**\n\n" + "\n\n".join(servidores)
        if len(texto) > 2000:
            texto = texto[:1990] + "\n..."

        await interaction.response.send_message(texto, ephemeral=True)

    @os_group.command(name="servidor", description="Lista os canais de texto de um servidor específico.")
    @app_commands.describe(servidor_id="ID do servidor")
    async def servidor(self, interaction: discord.Interaction, servidor_id: str):
        if not self._is_owner(interaction.user.id):
            return await interaction.response.send_message("❌ Apenas o dono tem acesso a este comando.", ephemeral=True)

        try:
            gid = int(servidor_id.strip())
            guild = self.bot.get_guild(gid)
        except ValueError:
            return await interaction.response.send_message("❌ ID de servidor inválido.", ephemeral=True)

        if not guild or not self._is_guild_allowed(guild):
            return await interaction.response.send_message("❌ Servidor não encontrado ou sem permissão de acesso.", ephemeral=True)

        canais = []
        for canal in guild.text_channels:
            if canal.permissions_for(guild.me).send_messages:
                canais.append(f"• **#{canal.name}** ➔ `ID:` `{canal.id}`")

        if not canais:
            return await interaction.response.send_message(f"Nenhum canal de texto acessível em **{guild.name}**.", ephemeral=True)

        texto = f"💬 **Canais de Texto em {guild.name}:**\n\n" + "\n".join(canais)
        if len(texto) > 2000:
            texto = texto[:1990] + "\n..."

        await interaction.response.send_message(texto, ephemeral=True)

    @os_group.command(name="espelhar", description="Inicia o espelhamento de um canal na sua DM com histórico recente.")
    @app_commands.describe(canal_id="ID do canal de texto")
    async def espelhar(self, interaction: discord.Interaction, canal_id: str):
        if not self._is_owner(interaction.user.id):
            return await interaction.response.send_message("❌ Apenas o dono tem acesso a este comando.", ephemeral=True)

        try:
            cid = int(canal_id.strip())
            channel = self.bot.get_channel(cid)
        except ValueError:
            return await interaction.response.send_message("❌ ID de canal inválido.", ephemeral=True)

        if not isinstance(channel, discord.TextChannel) or not self._is_guild_allowed(channel.guild):
            return await interaction.response.send_message("❌ Canal inválido ou em servidor não permitido.", ephemeral=True)

        self.active_channel_id = channel.id
        await interaction.response.send_message(
            f"🔴 Sessão iniciada em **#{channel.name}** (`{channel.guild.name}`). Carregando contexto...",
            ephemeral=True
        )

        owner = self.bot.get_user(self.owner_id)
        if not owner:
            return

        # 1. Envia a divisória de início de sessão na DM
        embed_inicio = discord.Embed(
            title=f"🔴 SESSÃO INICIADA: #{channel.name}",
            description=(
                f"**Servidor:** {channel.guild.name}\n"
                f"**ID do Canal:** `{channel.id}`\n\n"
                f"▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
                f"*Tudo o que você digitar aqui será retransmitido no servidor.*"
            ),
            color=discord.Color.red()
        )
        await owner.send(embed=embed_inicio)

        # 2. Busca e envia as últimas 7 mensagens para dar contexto
        historico = []
        async for msg in channel.history(limit=7):
            if not msg.author.bot:
                conteudo = msg.content if msg.content else "[Anexo/Mídia]"
                historico.append(f"• **{msg.author.display_name}**: {conteudo}")

        historico.reverse()  # Ordena da mais antiga para a mais recente

        if historico:
            embed_hist = discord.Embed(
                title="📜 Últimas mensagens no canal (Contexto):",
                description="\n".join(historico),
                color=discord.Color.dark_gray()
            )
            await owner.send(embed=embed_hist)
        else:
            await owner.send("ℹ️ *Nenhuma mensagem recente encontrada no canal.*")

    @os_group.command(name="encerrar", description="Encerra a sessão de espelhamento ativa.")
    async def encerrar(self, interaction: discord.Interaction):
        if not self._is_owner(interaction.user.id):
            return await interaction.response.send_message("❌ Apenas o dono tem acesso a este comando.", ephemeral=True)

        if self.active_channel_id is None:
            return await interaction.response.send_message("⚠️ Nenhuma sessão de espelhamento está ativa no momento.", ephemeral=True)

        self.active_channel_id = None
        self.msg_map.clear()

        await interaction.response.send_message("⚪ **Sessão encerrada.**", ephemeral=True)

        owner = self.bot.get_user(self.owner_id)
        if owner:
            embed_fim = discord.Embed(
                description=(
                    "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
                    "⚪ **SESSÃO ENCERRADA** — Suas mensagens não serão mais enviadas.\n"
                    "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬"
                ),
                color=discord.Color.light_grey()
            )
            await owner.send(embed=embed_fim)

    # ==========================================
    # 🎧 RECEPTOR DE MENSAGENS (DM & SERVIDORES)
    # ==========================================

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return

        # --------------------------------------------------
        # 1. ENVIANDO MENSAGENS DA DM ➔ PARA O SERVIDOR ESPELHADO
        # --------------------------------------------------
        if isinstance(message.channel, discord.DMChannel):
            if not self._is_owner(message.author.id):
                return

            if self.active_channel_id is None:
                return  # Nenhuma sessão ativa, ignora mensagens soltas na DM

            target_channel = self.bot.get_channel(self.active_channel_id)
            if not isinstance(target_channel, discord.TextChannel):
                return

            # Ativa a indicação "Override está digitando..." no servidor enquanto processa e envia
            async with target_channel.typing():
                # Prepara anexos (imagens, GIFs, arquivos)
                files = []
                for attachment in message.attachments:
                    fp = io.BytesIO(await attachment.read())
                    files.append(discord.File(fp, filename=attachment.filename))

                # Verifica se usou Reply (Responder) na DM
                reference = None
                if message.reference and message.reference.message_id:
                    dm_replied_id = message.reference.message_id
                    original_msg_id = self.msg_map.get(dm_replied_id)
                    if original_msg_id:
                        try:
                            reference = await target_channel.fetch_message(original_msg_id)
                        except discord.NotFound:
                            pass

                content = message.content if message.content else None

                # Envia para o servidor com citação (se houver) e anexos
                if content or files:
                    await target_channel.send(content=content, files=files, reference=reference)
                    await message.add_reaction("✅")
            return

        # --------------------------------------------------
        # 2. RECEBENDO MENSAGENS DO SERVIDOR ➔ PARA A DM
        # --------------------------------------------------
        guild = message.guild
        if not guild or not self._is_guild_allowed(guild):
            return

        owner = self.bot.get_user(self.owner_id)
        if not owner:
            return

        # CASO A: Canal está sendo ESPELHADO ATIVAMENTE
        if message.channel.id == self.active_channel_id:
            files = []
            for attachment in message.attachments:
                fp = io.BytesIO(await attachment.read())
                files.append(discord.File(fp, filename=attachment.filename))

            # Identifica se a mensagem no servidor foi um Reply
            reply_text = ""
            if message.reference and message.reference.message_id:
                try:
                    ref_msg = await message.channel.fetch_message(message.reference.message_id)
                    reply_text = f" ➔ *em resposta a @{ref_msg.author.display_name}*"
                except Exception:
                    pass

            texto_dm = f"💬 **{message.author.display_name}** (`{message.author.id}`){reply_text}:\n{message.content}"

            dm_msg = await owner.send(content=texto_dm, files=files)
            # Mapeia para permitir Reply na DM
            self.msg_map[dm_msg.id] = message.id

            # Limita tamanho da memória
            if len(self.msg_map) > 200:
                oldest_key = next(iter(self.msg_map))
                self.msg_map.pop(oldest_key, None)

        # CASO B: Não está espelhado, mas o Bot foi MENCIONADO (@Override) ➔ Notificação estilo E-mail
        elif self.bot.user in message.mentions and message.channel.id != self.active_channel_id:
            embed = discord.Embed(
                title="📩 Nova Menção Recebida!",
                color=discord.Color.blue(),
                description=message.content
            )
            embed.add_field(name="🏰 Servidor", value=f"{guild.name}", inline=True)
            embed.add_field(name="💬 Canal", value=f"{message.channel.mention}", inline=True)
            embed.add_field(name="👤 Autor", value=f"{message.author.mention} (`{message.author.id}`)", inline=False)
            embed.add_field(name="🆔 ID do Canal", value=f"`{message.channel.id}`", inline=False)
            embed.set_footer(text="Use /os espelhar com o ID do canal para entrar na conversa.")

            await owner.send(embed=embed)


async def setup(bot: commands.Bot):
    cog = OverrideSay(bot)
    await bot.add_cog(cog)