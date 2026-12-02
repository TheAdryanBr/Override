# cogs/welcome.py

import traceback
from typing import Optional, Tuple
import discord
from discord.ext import commands

# Tenta importar gerenciador multi-guild ou utilitários estáticos
try:
    from data.guilds.guild_manager import get_guild_config
    HAS_GUILD_MANAGER = True
except ImportError:
    HAS_GUILD_MANAGER = False

try:
    from utils import WELCOME_CHANNEL_ID, WELCOME_LOG_CHANNEL_ID, GUILD_ID
except ImportError:
    WELCOME_CHANNEL_ID = None
    WELCOME_LOG_CHANNEL_ID = None
    GUILD_ID = None

_WELCOME_COLOR = 0xDC3C3C


def _build_welcome_embed(member: discord.Member) -> discord.Embed:
    guild_name = member.guild.name
    title = f"``` {member.display_name} | 𝘽𝙚𝙢-𝙫𝙞𝙣𝙙𝙤(𝙖)! ao {guild_name}```"
    description = f"```Espero que goste do lobby do {guild_name}.```"
    
    embed = discord.Embed(
        title=title,
        description=description,
        color=discord.Color(_WELCOME_COLOR)
    )
    
    avatar = getattr(member, "display_avatar", None) or getattr(member, "avatar", None)
    if avatar:
        embed.set_thumbnail(url=avatar.url)
    
    embed.add_field(
        name="📢│𝙁𝙞𝙦𝙪𝙚 𝙖𝙩𝙚𝙣𝙩𝙤!",
        value="Leias as <#1505491227150127115>\nDuvidas e sugestões no canal: <#1505620340934709258>",
        inline=False
    )
    
    return embed


class WelcomeCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    def _get_guild_settings(self, guild: discord.Guild) -> Tuple[Optional[discord.TextChannel], Optional[discord.TextChannel]]:
        welcome_ch = None
        log_ch = None

        # 1. Tenta carregar do gerenciador multi-guild
        if HAS_GUILD_MANAGER:
            config = get_guild_config(guild.id)
            w_id = config.get("welcome_channel_id")
            l_id = config.get("welcome_log_channel_id")
            if w_id:
                welcome_ch = guild.get_channel(int(w_id))
            if l_id:
                log_ch = guild.get_channel(int(l_id))

        # 2. Fallback para variáveis globais caso seja o servidor principal
        if not welcome_ch and WELCOME_CHANNEL_ID:
            if GUILD_ID is None or str(guild.id) == str(GUILD_ID):
                welcome_ch = guild.get_channel(WELCOME_CHANNEL_ID)

        if not log_ch and WELCOME_LOG_CHANNEL_ID:
            if GUILD_ID is None or str(guild.id) == str(GUILD_ID):
                log_ch = guild.get_channel(WELCOME_LOG_CHANNEL_ID)

        # 3. Fallback inteligente por nome de canal para welcome
        if not welcome_ch:
            candidates = {
                "welcome", "welcomes", "boas-vindas", "bem-vindos", 
                "entradas", "entrada", "welcome-channel"
            }
            for ch in guild.text_channels:
                if ch.name.lower() in candidates:
                    welcome_ch = ch
                    break

        return welcome_ch, log_ch

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return

        channel, log_channel = self._get_guild_settings(member.guild)
        
        if not channel:
            print(f"[WELCOME] Nenhum canal de boas-vindas encontrado para '{member.guild.name}' ({member.guild.id})")
            return

        # Envia a mensagem de Boas-Vindas
        try:
            embed = _build_welcome_embed(member)
            await channel.send(
                content=member.mention,
                embed=embed,
                allowed_mentions=discord.AllowedMentions(users=True)
            )
            print(f"[WELCOME] ✅ Boas-vindas enviada para {member.name} em '{member.guild.name}'")
        except discord.Forbidden:
            print(f"[WELCOME] ❌ Sem permissão para enviar em #{channel.name} ({member.guild.name})")
        except Exception as e:
            print(f"[WELCOME] ❌ Erro ao enviar boas-vindas em '{member.guild.name}': {e}")
            traceback.print_exc()

        # Envia o Log de Entrada (se configurado)
        if log_channel and isinstance(log_channel, discord.TextChannel):
            try:
                await log_channel.send(
                    content=f"🟢 Entrada: {member.mention} (`{member.id}`)",
                    allowed_mentions=discord.AllowedMentions.none()
                )
            except Exception as e:
                print(f"[WELCOME] Erro ao enviar log em '{member.guild.name}': {e}")

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if member.bot:
            return

        channel, _ = self._get_guild_settings(member.guild)
        if not channel:
            return

        try:
            await channel.send(
                content=f"{member.mention} Iniciou uma partida e saiu do lobby. (Saiu do servidor)",
                allowed_mentions=discord.AllowedMentions.none()
            )
            print(f"[WELCOME] ✅ Mensagem de saída enviada para {member.name} em '{member.guild.name}'")
        except Exception as e:
            print(f"[WELCOME] Erro ao enviar saída em '{member.guild.name}': {e}")


async def setup(bot: commands.Bot):
    await bot.add_cog(WelcomeCog(bot))