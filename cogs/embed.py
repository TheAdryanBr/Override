# cogs/embed.py
import json
import asyncio
import discord
from discord import app_commands
from discord.ext import commands

from utils import GUILD_ID, OWNER_ID

MAX_PARTS = 10
TEST_GUILD = discord.Object(id=GUILD_ID)


class EmbedConfirmView(discord.ui.View):
    def __init__(self, embeds: list[discord.Embed], channel: discord.TextChannel, author_id: int):
        super().__init__(timeout=120)
        self.embeds = embeds
        self.channel = channel
        self.author_id = author_id
        self._sent = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("❌ Apenas quem enviou o comando pode usar.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="✅ Confirmar", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self._sent:
            await interaction.response.send_message("❌ Já foi enviado.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)

        # Envia os embeds
        sent_count = 0
        for i, emb in enumerate(self.embeds):
            try:
                await self.channel.send(embed=emb)
                sent_count += 1
                await asyncio.sleep(0.3)
            except discord.HTTPException as e:
                error_msg = f"❌ Erro no embed {i + 1}: {e.text}"
                if e.code == 50035:
                    error_msg += "\nVerifique se tem título ou descrição."
                await interaction.followup.send(error_msg, ephemeral=True)
                return
            except Exception as e:
                await interaction.followup.send(f"❌ Erro inesperado no embed {i + 1}: {e}", ephemeral=True)
                return

        self._sent = True
        
        # ✅ NOVO: Deleta a mensagem efêmera de preview em vez de editar
        try:
            await interaction.delete_original_response()
        except discord.NotFound:
            pass  # Já sumiu
        except Exception as e:
            print(f"[Embed] Erro ao deletar preview: {e}")

        # Confirmação rápida que some em 5 segundos
        confirm_msg = await interaction.followup.send(
            f"✅ {sent_count} embed(s) enviado(s) em {self.channel.mention}!",
            ephemeral=True
        )
        
        # ✅ Auto-delete da confirmação após 5 segundos
        await asyncio.sleep(5)
        try:
            await interaction.delete_original_response()
        except:
            pass

        self.stop()

    @discord.ui.button(label="❌ Cancelar", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        # ✅ Deleta a mensagem efêmera
        try:
            await interaction.response.defer(ephemeral=True)
            await interaction.delete_original_response()
        except discord.NotFound:
            pass
        except Exception as e:
            print(f"[Embed] Erro ao deletar no cancelar: {e}")
            await interaction.followup.send("❌ Envio cancelado.", ephemeral=True)
        
        self.stop()


class EmbedSender(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.guilds(TEST_GUILD)
    @app_commands.command(
        name="embed",
        description="[ADMIN] Envia embeds a partir de arquivo JSON."
    )
    @app_commands.describe(
        canal="Canal onde os embeds serão enviados",
        arquivo="Arquivo .json com a estrutura do embed"
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def embed(
        self,
        interaction: discord.Interaction,
        canal: discord.TextChannel,
        arquivo: discord.Attachment
    ):
        if interaction.user.id != OWNER_ID and not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("❌ Apenas administradores ou dono.", ephemeral=True)
            return

        if not arquivo.filename.endswith(".json"):
            await interaction.response.send_message("❌ O arquivo precisa ser `.json`.", ephemeral=True)
            return

        try:
            data = await arquivo.read()
            payload = json.loads(data.decode("utf-8"))
        except json.JSONDecodeError as e:
            await interaction.response.send_message(f"❌ JSON inválido: {e}", ephemeral=True)
            return
        except Exception as e:
            await interaction.response.send_message(f"❌ Erro ao ler arquivo: {e}", ephemeral=True)
            return

        # Detecta formato
        raw_embeds = []
        
        if isinstance(payload, dict):
            if "embeds" in payload and isinstance(payload["embeds"], list):
                raw_embeds = payload["embeds"]
            else:
                raw_embeds = [payload]
                
        elif isinstance(payload, list):
            raw_embeds = payload
            
        else:
            await interaction.response.send_message("❌ Formato inválido.", ephemeral=True)
            return

        if len(raw_embeds) > MAX_PARTS:
            await interaction.response.send_message(f"❌ Máximo: {MAX_PARTS} embeds.", ephemeral=True)
            return

        # Validação
        embeds: list[discord.Embed] = []
        erros = []
        
        for i, item in enumerate(raw_embeds):
            try:
                if item is None:
                    continue
                    
                if not isinstance(item, dict):
                    erros.append(f"Embed {i + 1}: formato inválido")
                    continue
                
                if not item.get("title") and not item.get("description"):
                    erros.append(f"Embed {i + 1}: precisa de 'title' ou 'description'")
                    continue
                
                if item.get("title") and len(item["title"]) > 256:
                    item["title"] = item["title"][:253] + "..."
                
                if item.get("description") and len(item["description"]) > 4096:
                    item["description"] = item["description"][:4093] + "..."
                
                if "color" in item and isinstance(item["color"], str):
                    try:
                        item["color"] = int(item["color"])
                    except ValueError:
                        pass
                
                emb = discord.Embed.from_dict(item)
                embeds.append(emb)
                
            except Exception as e:
                erros.append(f"Embed {i + 1}: {str(e)}")

        if erros:
            erro_msg = "❌ **Erros:**\n" + "\n".join(f"• {e}" for e in erros[:5])
            if len(erros) > 5:
                erro_msg += f"\n...e mais {len(erros) - 5}."
            await interaction.response.send_message(erro_msg, ephemeral=True)
            return

        if not embeds:
            await interaction.response.send_message("❌ Nenhum embed válido.", ephemeral=True)
            return

        # Preview
        preview = discord.Embed(
            title="📋 Prévia de Envio",
            description=f"Canal: {canal.mention}\nEmbeds: **{len(embeds)}**",
            color=discord.Color.blurple()
        )

        for i, emb in enumerate(embeds[:5], 1):
            titulo = (emb.title[:50] + "...") if emb.title and len(emb.title) > 50 else (emb.title or "(sem título)")
            preview.add_field(name=f"Embed {i}:", value=titulo, inline=True)
        
        if len(embeds) > 5:
            preview.add_field(name="...", value=f"+{len(embeds) - 5}", inline=True)

        view = EmbedConfirmView(embeds, canal, interaction.user.id)
        await interaction.response.send_message(embed=preview, view=view, ephemeral=True)

    @embed.error
    async def embed_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message("❌ Você precisa ser administrador.", ephemeral=True)
        else:
            await interaction.response.send_message(f"❌ Erro: {error}", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(EmbedSender(bot))
    print("[Embed] Cog carregado.")