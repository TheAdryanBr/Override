# cogs/platform_monitor.py
"""
Monitor de lives TikTok - Polling (10min) + WS (dados em tempo real)
"""
import asyncio
import logging
import time
from pathlib import Path
from typing import Optional, Dict, Any

import discord
from discord.ext import commands

from utils import (
    PLATFORM_LIVE_CHANNEL_ID,
    PLATFORM_PING_ROLE_ID,
    TIKTOK_USERNAME,
    STORE_LOGOS_PATH,
)

# Imports locais
try:
    from .platform_monitor.polling_detector import PollingDetector
    from .platform_monitor.ws_client import TikTokWSClient
except ImportError:
    from platform_monitor.polling_detector import PollingDetector
    from platform_monitor.ws_client import TikTokWSClient

log = logging.getLogger("platform_monitor")


class PlatformMonitor(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        
        # Estado
        self.live_active: bool = False
        self.live_username: Optional[str] = None
        self.live_message: Optional[discord.Message] = None
        self.live_data: Dict[str, Any] = {}
        
        # Componentes
        self.polling: Optional[PollingDetector] = None
        self.ws: Optional[TikTokWSClient] = None
        
        # Controle de reconexão WS (1 vez por live)
        self._ws_used_this_live = False

    async def cog_load(self):
        """Inicia polling como método principal."""
        log.info(f"[PlatformMonitor] Monitorando @{TIKTOK_USERNAME}")
        
        # Polling detecta live, WS pega dados
        self.polling = PollingDetector(
            username=TIKTOK_USERNAME,
            on_live_detected=self._on_live_detected,
            check_interval=600  # 10 minutos
        )
        await self.polling.start()

    async def cog_unload(self):
        if self.polling:
            await self.polling.stop()
        if self.ws:
            await self.ws.disconnect()

    # ==================== CALLBACKS ====================

    async def _on_live_detected(self, username: str):
        """Polling detectou live - conecta WS para pegar dados."""
        if self.live_active:
            return  # Já está processando
        
        log.info(f"[Monitor] Live detectada via polling: @{username}")
        
        # Inicia WS para pegar dados em tempo real
        if not self._ws_used_this_live:
            self.ws = TikTokWSClient(
                on_connect=self._on_ws_connect,
                on_disconnect=self._on_ws_disconnect,
                on_data=self._on_ws_data
            )
            success = await self.ws.connect(username)
            
            if not success:
                # Fallback: anuncia sem dados do WS
                await self._announce_live(username, title=None, game=None, thumb=None)
        else:
            # Já usou WS essa live, só anuncia
            await self._announce_live(username, title=None, game=None, thumb=None)

    async def _on_ws_connect(self, username: str):
        """WS conectado - live confirmada."""
        self.live_active = True
        self.live_username = username
        self._ws_used_this_live = True
        log.info(f"[Monitor] WS conectado: @{username}")

    async def _on_ws_disconnect(self, username: str):
        """WS desconectado - live acabou."""
        log.info(f"[Monitor] WS desconectado: @{username}")
        
        if self.live_active:
            await self._handle_live_end()
        
        # Reseta para próxima live
        self._ws_used_this_live = False
        if self.ws:
            self.ws = None

    async def _on_ws_data(self, username: str, data: Dict[str, Any]):
        """Recebe dados da live via WS."""
        if not self.live_active:
            # Primeiros dados, anuncia
            await self._announce_live(
                username,
                title=data.get("title"),
                game=data.get("game"),
                thumb=data.get("thumb")
            )
        else:
            # Atualiza dados existentes
            await self._update_live(data)

    # ==================== AÇÕES ====================

    async def _announce_live(
        self,
        username: str,
        title: Optional[str],
        game: Optional[str],
        thumb: Optional[str]
    ):
        """Anuncia live no Discord."""
        channel = self._get_channel()
        
        self.live_data = {
            "username": username,
            "title": title or f"🔴 @{username} ao vivo",
            "game": game or "TikTok Live",
            "thumb": thumb,
            "url": f"https://www.tiktok.com/@{username}/live",
        }

        embed = self._build_embed(**self.live_data, ended=False)
        
        # Conteúdo com ping
        content = f"🔴 **@{username}** está ao vivo!"
        if PLATFORM_PING_ROLE_ID:
            content += f" <@&{PLATFORM_PING_ROLE_ID}>"

        # Logo TikTok
        logo_path = self._get_logo_path()
        file = None
        if logo_path:
            file = discord.File(logo_path, filename="tiktok.png")
            embed.set_thumbnail(url="attachment://tiktok.png")

        try:
            if file:
                self.live_message = await channel.send(
                    content=content,
                    embed=embed,
                    file=file,
                    allowed_mentions=discord.AllowedMentions(roles=True)
                )
            else:
                self.live_message = await channel.send(
                    content=content,
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions(roles=True)
                )
            log.info(f"[Monitor] Anunciado: {username}")
        except Exception as e:
            log.error(f"[Monitor] Erro ao anunciar: {e}")

    async def _update_live(self, data: Dict[str, Any]):
        """Atualiza embed com novos dados."""
        if not self.live_message:
            return
        
        # Atualiza cache
        if data.get("title"):
            self.live_data["title"] = data["title"]
        if data.get("game"):
            self.live_data["game"] = data["game"]
        if data.get("thumb"):
            self.live_data["thumb"] = data["thumb"]

        embed = self._build_embed(**self.live_data, ended=False)
        
        # Mantém thumbnail anterior se não tiver novo
        if not data.get("thumb") and self.live_message.embeds:
            old_thumb = self.live_message.embeds[0].thumbnail
            if old_thumb:
                embed.set_thumbnail(url=old_thumb.url)

        try:
            await self.live_message.edit(embed=embed)
        except Exception as e:
            log.error(f"[Monitor] Erro ao atualizar: {e}")

    async def _handle_live_end(self):
        """Marca live como encerrada."""
        if not self.live_message:
            return

        embed = self._build_embed(**self.live_data, ended=True)

        try:
            await self.live_message.edit(embed=embed)
            log.info(f"[Monitor] Live marcada como encerrada")
        except Exception as e:
            log.error(f"[Monitor] Erro ao marcar fim: {e}")

        self.live_active = False

    # ==================== HELPERS ====================

    def _get_channel(self) -> discord.TextChannel:
        channel = self.bot.get_channel(PLATFORM_LIVE_CHANNEL_ID)
        if not channel:
            raise ValueError(f"Canal {PLATFORM_LIVE_CHANNEL_ID} não encontrado")
        return channel

    def _get_logo_path(self) -> Optional[Path]:
        for ext in ['.png', '.jpg', '.webp']:
            path = Path(STORE_LOGOS_PATH) / f"tiktok{ext}"
            if path.exists():
                return path
        return None

    def _build_embed(
        self,
        username: str,
        title: str,
        game: str,
        thumb: Optional[str],
        url: str,
        ended: bool = False,
    ) -> discord.Embed:
        """Build embed estilo promo/free_games."""
        
        if ended:
            embed = discord.Embed(
                title=f"⚫ {title} (Live encerrada)",
                url=url,
                color=discord.Color.dark_grey(),
            )
            embed.add_field(
                name="🔴 STATUS:",
                value="```diff\n- Live encerrada\n```",
                inline=False
            )
        else:
            embed = discord.Embed(
                title=title,
                url=url,
                color=discord.Color.red(),
            )
            
            # 📝 Título (se diferente do padrão)
            if title != f"🔴 @{username} ao vivo":
                embed.add_field(
                    name="📝 TÍTULO:",
                    value=f"```{title[:100]}```",
                    inline=False
                )
            
            # 🎮 Categoria
            embed.add_field(
                name="🎮 CATEGORIA:",
                value=f"```{game}```",
                inline=False
            )
            
            # 🔴 Status
            embed.add_field(
                name="🔴 STATUS:",
                value="```diff\n+ Ao vivo agora\n```",
                inline=False
            )

        # Thumbnail da live
        if thumb and not ended:
            embed.set_image(url=thumb)

        # Footer
        from datetime import datetime
        status = "Encerrada" if ended else "Ao vivo"
        embed.set_footer(text=f"TikTok • {status} • {datetime.now().strftime('%H:%M')}")

        return embed


async def setup(bot: commands.Bot):
    await bot.add_cog(PlatformMonitor(bot))