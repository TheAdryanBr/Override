# cogs/background_traffic.py
import asyncio
import os
import aiohttp
from discord.ext import commands

# Desativa completamente se não estiver em ambiente "dorminhoco"
ENABLED = os.getenv("BG_TRAFFIC_ENABLED", "0").lower() in ("1", "true", "yes")

# Apenas 1 endpoint leve (GitHub é confiável)
ENDPOINT = "https://api.github.com/zen"
INTERVAL_MIN = 10 * 60  # 10 minutos (fixo, não aleatório)
INTERVAL_MAX = 15 * 60  # 15 minutos


class BackgroundTrafficCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.task = None

    @commands.Cog.listener()
    async def on_ready(self):
        if not ENABLED:
            return  # Silencioso, não faz nada
            
        if self.task is None or self.task.done():
            self.task = self.bot.loop.create_task(self._loop())

    async def _loop(self):
        """Loop minimalista de keep-alive."""
        await self.bot.wait_until_ready()
        
        while not self.bot.is_closed():
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                    async with session.get(
                        ENDPOINT, 
                        headers={"User-Agent": "OverrideBot/1.0"}
                    ) as resp:
                        # Só consome, não loga nada
                        await resp.text()
            except Exception:
                # Silencioso em qualquer erro (não polui logs)
                pass
            
            # Intervalo fixo de 10-15 minutos
            await asyncio.sleep(INTERVAL_MIN + (hash(asyncio.get_event_loop()) % (INTERVAL_MAX - INTERVAL_MIN)))

    def cog_unload(self):
        if self.task and not self.task.done():
            self.task.cancel()


async def setup(bot: commands.Bot):
    await bot.add_cog(BackgroundTrafficCog(bot))