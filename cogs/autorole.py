# cogs/autorole.py
import discord
from discord.ext import commands
from utils import MEMBER_ROLE_ID, BOT_ROLE_ID, GUILD_ID

class AutoRole(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        # Só no servidor configurado
        if member.guild.id != GUILD_ID:
            return

        # ─── BOTS ───
        if member.bot:
            if BOT_ROLE_ID:
                role = member.guild.get_role(BOT_ROLE_ID)
                if role:
                    try:
                        await member.add_roles(role, reason="AutoRole: bot detectado")
                    except discord.Forbidden:
                        pass
            return  # Bots não recebem MEMBER_ROLE_ID

        # ─── HUMANOS ───
        role = member.guild.get_role(MEMBER_ROLE_ID)
        if role is None:
            return

        try:
            await member.add_roles(role, reason="AutoRole: membro novo")
        except discord.Forbidden:
            pass
        except Exception:
            pass

async def setup(bot):
    await bot.add_cog(AutoRole(bot))