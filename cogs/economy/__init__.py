from .cog import EconomiaCog

async def setup(bot):
    await bot.add_cog(EconomiaCog(bot))