# cogs/free_games.py
"""
Monitor de jogos grátis via FreeStuff.
Otimizado para hardware fraco (Pentium 6200 + 3GB RAM).
"""
import asyncio
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, List

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

# Importa as configurações globais e o gerenciador de banco de dados das guilds
try:
    from utils import (
        FREE_GAMES_CACHE_HOURS,
        FREE_GAMES_TIMEOUT,
        FREE_GAMES_DATA_PATH,
        STORE_LOGOS_PATH,
        STORES_CONFIG,
    )
except ImportError:
    FREE_GAMES_CACHE_HOURS = 24
    FREE_GAMES_TIMEOUT = 10
    FREE_GAMES_DATA_PATH = "./data/free_games"
    STORE_LOGOS_PATH = "./assets/logos"
    STORES_CONFIG = {
        'steam': {'name': 'Steam', 'color': 0x1b2838},
        'epic': {'name': 'Epic Games', 'color': 0x000000},
        'gog': {'name': 'GOG.com', 'color': 0x800080},
        'nuuvem': {'name': 'Nuuvem', 'color': 0x228b22},
        'humble': {'name': 'Humble Bundle', 'color': 0xcc0000},
        'prime': {'name': 'Prime Gaming', 'color': 0x00a8e8},
    }

from data.guilds.guild_manager import get_guild_config


# ─── IDs DA FONTE (FREESTUFF) ───
SOURCE_GUILD_ID = 1507230027341631568
SOURCE_CHANNEL_ID = 1507230028293734543


# ─── CONFIGURAÇÃO INTERNA ───
MAIN_GENRES = {
    "ação", "action", "aventura", "adventure", "rpg",
    "estratégia", "strategy", "simulação", "simulation",
    "esportes", "sports", "corrida", "racing", "terror", "horror",
    "fps", "tiro", "shooter", "mundo aberto", "open world",
    "sobrevivência", "survival", "quebra-cabeça", "puzzle",
    "mistério", "mystery", "lógica", "logic",
}

GENRE_MAP = {
    "action": "Ação", "adventure": "Aventura", "rpg": "RPG",
    "strategy": "Estratégia", "simulation": "Simulação", "sports": "Esportes",
    "racing": "Corrida", "casual": "Casual", "indie": "Indie",
    "horror": "Terror", "shooter": "Tiro", "fps": "FPS",
    "survival": "Sobrevivência", "open world": "Mundo Aberto",
    "puzzle": "Quebra-Cabeça", "platformer": "Plataforma",
    "fighting": "Luta", "mmo": "MMO", "early access": "Acesso Antecipado",
    "free to play": "Gratuito p/ Jogar", "mystery": "Mistério",
    "walking simulator": "Simulador de Caminhada", "logic": "Lógica",
}

_STORE_DOMAINS = {
    'store.steampowered.com': 'steam',
    'epicgames.com': 'epic',
    'gog.com': 'gog',
    'nuuvem.com': 'nuuvem',
    'humblebundle.com': 'humble',
    'gaming.amazon.com': 'prime',
}


class FreeGamesMonitor(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        
        # ─── PASTAS E ARQUIVOS ───
        self.data_path = Path(FREE_GAMES_DATA_PATH)
        self.data_path.mkdir(parents=True, exist_ok=True)
        
        self.cache_file = self.data_path / "cache.json"
        self.log_file = self.data_path / "log.txt"
        
        # ─── CACHE ───
        self._cache: dict[str, datetime] = {}
        self._cache_ttl = timedelta(hours=FREE_GAMES_CACHE_HOURS)
        self._load_cache()
        
        # ─── SESSION ───
        self.session: Optional[aiohttp.ClientSession] = getattr(bot, '_http_session', None)
        self._owns_session = self.session is None
        
        # ─── REGEX ───
        self._steam_appid_re = re.compile(r'(?:store\.steampowered\.com/app/)(\d+)')

    def _log(self, msg: str):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] {msg}\n"
        print(f"[FREE GAMES] {msg}")
        
        try:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass

    def _load_cache(self):
        try:
            if self.cache_file.exists():
                with open(self.cache_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                
                now = datetime.now()
                for name, ts_str in data.items():
                    ts = datetime.fromisoformat(ts_str)
                    if now - ts < self._cache_ttl:
                        self._cache[name] = ts
                
                self._log(f"Cache carregado: {len(self._cache)} jogos válidos")
        except Exception as e:
            self._log(f"Erro ao carregar cache: {e}")

    def _save_cache(self):
        try:
            data = {name: ts.isoformat() for name, ts in self._cache.items()}
            with open(self.cache_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        except Exception as e:
            self._log(f"Erro ao salvar cache: {e}")

    def _clean_cache(self):
        now = datetime.now()
        expired = [name for name, ts in self._cache.items() if now - ts > self._cache_ttl]
        
        for name in expired:
            del self._cache[name]
            self._log(f"Cache expirado: {name}")
        
        if expired:
            self._save_cache()

    def _is_cached(self, name: str) -> bool:
        self._clean_cache()
        return name.lower() in self._cache

    def _add_to_cache(self, name: str):
        self._cache[name.lower()] = datetime.now()
        self._save_cache()

    async def cog_load(self):
        if self._owns_session:
            self.session = aiohttp.ClientSession(
                headers={"User-Agent": "OverrideBot/1.0"},
                timeout=aiohttp.ClientTimeout(total=FREE_GAMES_TIMEOUT)
            )
        self._log("Monitor carregado e pronto para escutar eventos!")

    async def cog_unload(self):
        if self._owns_session and self.session:
            await self.session.close()

    # ─── UTILITÁRIOS ───

    def _detect_store(self, text: str) -> str:
        text_lower = text.lower()
        for domain, key in _STORE_DOMAINS.items():
            if domain in text_lower:
                return key
        return 'steam'

    def _extract_appid(self, text: str) -> Optional[str]:
        match = self._steam_appid_re.search(text)
        return match.group(1) if match else None

    def _extract_game_name(self, embed: discord.Embed) -> str:
        if embed.title:
            name = embed.title
            name = re.sub(r'[^\w\s\-:]', '', name)
            name = re.sub(r'\s*(?:gratuito|free|gratis|100%|\d+%).*$', '', name, flags=re.I)
            return name.strip()[:100]
        
        for field in embed.fields:
            if 'jogo' in field.name.lower() or 'game' in field.name.lower():
                return field.value.strip()[:100]
        
        return 'Jogo Gratuito'

    def _normalize_name(self, name: str) -> str:
        return re.sub(r'[^\w]', '', name.lower())

    # ─── STEAM API ───

    async def _fetch_steam(self, app_id: str, retries: int = 3) -> Optional[dict]:
        if not self.session:
            return None
        
        url = f"https://store.steampowered.com/api/appdetails?appids={app_id}&l=portuguese&cc=br"
        
        for attempt in range(retries):
            try:
                async with self.session.get(url) as resp:
                    if resp.status != 200:
                        if attempt < retries - 1:
                            await asyncio.sleep(1 + attempt * 2)
                            continue
                        return None
                    
                    data = await resp.json()
                    app_data = data.get(str(app_id), {})
                    
                    if not app_data.get('success'):
                        return None
                    
                    game = app_data.get('data', {})
                    desc = game.get('short_description', 'Sem descrição.')
                    if len(desc) > 500:
                        desc = desc[:500] + "..."
                    
                    return {
                        'name': game.get('name', 'Desconhecido')[:100],
                        'description': desc,
                        'image': game.get('header_image', ''),
                        'genres': [g['description'] for g in game.get('genres', [])[:5]],
                        'is_free': game.get('is_free', False),
                        'price': game.get('price_overview', {}),
                    }
            except Exception as e:
                self._log(f"Erro Steam API ({app_id}): {e}")
                if attempt < retries - 1:
                    await asyncio.sleep(1 + attempt * 2)
        
        return None

    async def _search_steam(self, name: str) -> Optional[dict]:
        if not self.session or len(name) < 3:
            return None
        
        try:
            url = "https://store.steampowered.com/api/storesearch/"
            params = {'term': name[:50], 'l': 'portuguese', 'cc': 'br'}
            
            async with self.session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=FREE_GAMES_TIMEOUT)) as resp:
                if resp.status != 200:
                    return None
                
                data = await resp.json()
                items = data.get('items', [])
                
                if items:
                    app_id = str(items[0].get('id', ''))
                    if app_id:
                        return await self._fetch_steam(app_id)
        except Exception as e:
            self._log(f"Erro busca Steam por nome: {e}")
        
        return None

    # ─── FORMATAÇÃO ───

    def _get_store_config(self, key: str) -> dict:
        return STORES_CONFIG.get(key, STORES_CONFIG['steam'])

    def _get_logo_path(self, key: str) -> Optional[Path]:
        stores_dir = Path(STORE_LOGOS_PATH)
        for ext in ['.png', '.jpg', '.jpeg', '.webp', '.gif']:
            path = stores_dir / f"{key}{ext}"
            if path.exists():
                return path
        return None

    def _ensure_3_genres(self, genres: List[str]) -> List[str]:
        cleaned = []
        skip_words = {"grátis", "gratis", "free", "early access", "free to play",
                      "single-player", "multi-player", "online", "co-op",
                      "steam achievements", "compat. total c/ comando",
                      "proezas steam", "um jogador"}
        
        for g in genres:
            g_clean = g.strip()
            g_lower = g_clean.lower()
            
            if any(skip in g_lower for skip in skip_words):
                continue
            
            if g_lower in GENRE_MAP:
                g_clean = GENRE_MAP[g_lower]
            
            if g_clean and g_clean not in cleaned:
                cleaned.append(g_clean)
        
        main = [g for g in cleaned if any(m in g.lower() for m in MAIN_GENRES)]
        secondary = [g for g in cleaned if g not in main]
        result = main + secondary
        
        defaults = ["Aventura", "Indie", "Casual"]
        for d in defaults:
            if len(result) >= 3:
                break
            if d not in result:
                result.append(d)
        
        return result[:3]

    def _format_price(self, steam_data: Optional[dict], original: discord.Embed) -> str:
        title_text = original.title or ""
        desc_text = original.description or ""
        text = f"{title_text} {desc_text}".lower()
        
        if any(x in text for x in ['fim de semana', 'weekend', 'free weekend', 'gratuito até', 'free until']):
            return "Gratuito (final de semana)"
        
        if steam_data and steam_data.get('is_free'):
            return "Gratuito"
        
        if steam_data:
            price = steam_data.get('price', {})
            if price:
                discount = price.get('discount_percent', 0)
                final = price.get('final_formatted', 'Gratuito')
                if discount > 0:
                    return f"{final} ({discount}% OFF)"
                return final
        
        return "Gratuito"

    # ─── LISTENER PRINCIPAL ───

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """Escuta mensagens do servidor/canal fonte do FreeStuff."""
        
        if message.guild and message.guild.id != SOURCE_GUILD_ID:
            return
        
        if message.channel.id != SOURCE_CHANNEL_ID:
            return
        
        if not message.embeds:
            return
        
        self._log(f"Nova mensagem capturada do FreeStuff no canal fonte {SOURCE_CHANNEL_ID}!")
        
        embed = message.embeds[0]
        title_safe = embed.title or ""
        desc_safe = embed.description or ""
        url_safe = embed.url or ""

        store_key = self._detect_store(f"{title_safe} {desc_safe} {url_safe}")
        game_name = self._extract_game_name(embed)
        app_id = self._extract_appid(f"{url_safe} {desc_safe}")
        
        cache_key = self._normalize_name(game_name)
        if self._is_cached(cache_key):
            self._log(f"Jogo ignorado por já estar no cache: {game_name}")
            return
        
        steam_data = None
        if app_id:
            steam_data = await self._fetch_steam(app_id)
        
        if not steam_data:
            steam_data = await self._search_steam(game_name)
        
        enviado = await self._broadcast_embed(store_key, game_name, url_safe, steam_data, embed)
        
        if enviado:
            self._add_to_cache(cache_key)

    # ─── TRANSMISSÃO MULTI-GUILD VIA GUILD_MANAGER ───

    async def _broadcast_embed(
        self,
        store_key: str,
        game_name: str,
        url: str,
        steam_data: Optional[dict],
        original: discord.Embed
    ) -> bool:
        """Envia o jogo para o canal configurado no guild_manager de cada servidor."""
        
        config = self._get_store_config(store_key)
        
        fallback_desc = original.description or "Clique no link para resgatar o jogo gratuito!"
        if len(fallback_desc) > 300:
            fallback_desc = fallback_desc[:297] + "..."

        title = steam_data['name'] if steam_data else game_name
        desc = steam_data['description'] if steam_data else fallback_desc
        
        image = None
        if steam_data and steam_data.get('image'):
            image = steam_data['image']
        elif original.image:
            image = original.image.url
        elif original.thumbnail:
            image = original.thumbnail.url
        
        genres = self._ensure_3_genres(steam_data['genres'] if steam_data else [])
        price = self._format_price(steam_data, original)
        
        disparos_com_sucesso = 0

        for guild in self.bot.guilds:
            guild_cfg = get_guild_config(guild.id)
            
            # Busca com preferência para as chaves simplificadas
            dest_channel_id = (
                guild_cfg.get("free_games_channel")
                or guild_cfg.get("free_games_channel_id")
                or guild_cfg.get("games_channel")
            )
            
            if not dest_channel_id:
                continue

            try:
                dest_channel_id = int(dest_channel_id)
                channel = guild.get_channel(dest_channel_id)
                if not channel:
                    channel = await self.bot.fetch_channel(dest_channel_id)
            except Exception as e:
                self._log(f"Erro ao encontrar canal {dest_channel_id} na guild '{guild.name}': {e}")
                continue

            if not isinstance(channel, discord.TextChannel):
                continue

            embed = discord.Embed(
                title=title[:100],
                url=url or "https://store.steampowered.com",
                color=config['color']
            )
            
            desc_formatted = f"```{desc[:300]}```"
            embed.add_field(name="📝 DESCRIÇÃO:", value=desc_formatted, inline=False)
            
            genres_text = "\n".join([f"• {g}" for g in genres[:3]])
            genres_formatted = f"```{genres_text}```"
            embed.add_field(name="🎮 GÊNERO:", value=genres_formatted, inline=False)
            
            price_formatted = f"```diff\n+ {price}\n```"
            embed.add_field(name="💰 PREÇO:", value=price_formatted, inline=False)
            
            if image:
                embed.set_image(url=image)
            
            logo_path = self._get_logo_path(store_key)
            file = None
            if logo_path:
                file = discord.File(logo_path, filename=f"{store_key}_logo.png")
                embed.set_thumbnail(url=f"attachment://{store_key}_logo.png")
            
            ping_role_id = guild_cfg.get("free_games_role") or guild_cfg.get("free_games_role_id")
            store_name = config.get('name', 'Loja')
            content = f"🎮 Jogo gratuito na **{store_name}**"
            if ping_role_id:
                content += f" <@&{ping_role_id}>"

            try:
                if file:
                    await channel.send(content=content, embed=embed, file=file)
                else:
                    await channel.send(content=content, embed=embed)
                
                disparos_com_sucesso += 1
                self._log(f"Enviado em '{guild.name}' (#{channel.name})")
            except Exception as e:
                self._log(f"Erro ao enviar na guild '{guild.name}': {e}")

        return disparos_com_sucesso > 0

    # ─── COMANDOS DE DIAGNÓSTICO ───

    @commands.command(name="testfree")
    async def test_free_prefix(self, ctx: commands.Context):
        """Versão comando de prefixo (!testfree)."""
        await self._run_testfree(ctx)

    @app_commands.command(name="testfree", description="Verifica a configuração do monitor de jogos grátis.")
    async def test_free_slash(self, interaction: discord.Interaction):
        """Versão comando Slash (/testfree)."""
        await interaction.response.defer(ephemeral=True)
        await self._run_testfree(interaction)

    async def _run_testfree(self, ctx_or_interaction):
        linhas = []
        linhas.append("✅ **Monitor FreeGames Ativo**")
        linhas.append(f"• **Source Guild:** `{SOURCE_GUILD_ID}`")
        linhas.append(f"• **Source Channel:** `{SOURCE_CHANNEL_ID}`")
        linhas.append("")
        linhas.append("**Canais Configurados por Servidor:**")
        
        for guild in self.bot.guilds:
            cfg = get_guild_config(guild.id)
            c_id = cfg.get("free_games_channel") or cfg.get("free_games_channel_id")
            r_id = cfg.get("free_games_role") or cfg.get("free_games_role_id")
            
            status_canal = f"<#{c_id}> (`{c_id}`)" if c_id else "❌ Não configurado"
            status_role = f"<@&{r_id}>" if r_id else "Nenhum"
            
            linhas.append(f"🏰 **{guild.name}**:")
            linhas.append(f"  └ Canal: {status_canal} | Cargo: {status_role}")
            
        texto = "\n".join(linhas)

        if isinstance(ctx_or_interaction, discord.Interaction):
            await ctx_or_interaction.followup.send(texto, ephemeral=True)
        else:
            await ctx_or_interaction.send(texto)


async def setup(bot: commands.Bot):
    await bot.add_cog(FreeGamesMonitor(bot))