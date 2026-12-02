# cogs/promo_embed.py
"""
Cria embeds de promoção.
- Metadados: Steam API (direto se link Steam, busca se outra loja)
- Preço: loja original (scraping) ou Steam API (se link Steam)
"""
from __future__ import annotations

import re
import html
import asyncio
import os
from pathlib import Path
from dataclasses import dataclass
from typing import Optional, List

import discord
from discord import app_commands
from discord.ext import commands
import aiohttp

from googletrans import Translator

from utils import (
    GUILD_ID,
    PROMO_CHANNEL_ID,
    PROMO_PING_ROLE_ID,
    STORES_CONFIG,
    STORE_LOGOS_PATH,
)

TEST_GUILD = discord.Object(id=GUILD_ID)
HTTP_TIMEOUT = 15


# ─── GÊNEROS E CONFIGS (mantidos iguais) ───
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

UNTRANSLATABLE_TERMS = {
    "portal", "half-life", "counter-strike", "dota", "team fortress",
    "left 4 dead", "garry's mod", "rust", "ark", "minecraft",
    "fortnite", "valorant", "lol", "league of legends", "wow",
    "world of warcraft", "csgo", "cs:go", "gta", "grand theft auto",
    "elden ring", "dark souls", "bloodborne", "sekiro", "demon's souls",
    "god of war", "the last of us", "uncharted", "horizon",
    "ghost of tsushima", "spider-man", "batman", "arkham",
    "assassin's creed", "far cry", "watch dogs", "tom clancy",
    "rainbow six", "division", "ghost recon", "splinter cell",
    "dlc", "expansion", "season pass", "bundle", "pack", "remastered",
    "definitive edition", "goty", "game of the year", "ultimate edition",
    "deluxe", "standard", "premium", "collector", "hd", "4k", "vr",
    "multiplayer", "singleplayer", "co-op", "pvp", "pve",
    "steam", "epic", "gog", "nuuvem", "humble", "xbox", "playstation",
    "nintendo", "switch", "pc", "mobile", "android", "ios",
}

SUPPORTED_STORES = {"steam", "epic", "nuuvem", "gamersgate", "gmg"}


@dataclass
class StoreProfile:
    key: str
    display_name: str
    color: int
    logo_path: Optional[str]


@dataclass
class GameInfo:
    store_key: str
    url: str
    title: str
    description: str
    image_url: Optional[str]
    price_text: Optional[str]
    genres: List[str]
    discount_percent: Optional[int] = None


class PromoEmbed(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.session: Optional[aiohttp.ClientSession] = None
        self._stores: dict[str, StoreProfile] = {}
        self._translation_cache: dict[str, str] = {}
        self._translator: Optional[Translator] = None

    async def cog_load(self) -> None:
        timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT)
        self.session = aiohttp.ClientSession(timeout=timeout)
        self._translator = Translator()
        await self._load_stores()

    async def cog_unload(self) -> None:
        if self.session and not self.session.closed:
            await self.session.close()

    async def _load_stores(self) -> None:
        stores_dir = Path(STORE_LOGOS_PATH)
        stores_dir.mkdir(parents=True, exist_ok=True)
        extensions = ['.png', '.jpg', '.jpeg', '.webp', '.gif']

        for key, config in STORES_CONFIG.items():
            logo_path = None
            for ext in extensions:
                candidate = stores_dir / f"{key}{ext}"
                if candidate.exists():
                    logo_path = str(candidate)
                    break
            
            self._stores[key] = StoreProfile(
                key=key,
                display_name=config.get("name", key.capitalize()),
                color=config.get("color", 0x2F3136),
                logo_path=logo_path
            )

    def _get_store(self, key: str) -> StoreProfile:
        if key not in self._stores:
            config = STORES_CONFIG.get(key, {})
            return StoreProfile(
                key=key,
                display_name=config.get("name", key.capitalize()),
                color=config.get("color", 0x2F3136),
                logo_path=None
            )
        return self._stores[key]

    # ─── TRADUÇÃO (mantida, funciona bem) ───

    def _should_translate(self, text: str) -> bool:
        if not text or len(text) < 10:
            return False
        english_markers = ['the', 'and', 'you', 'game', 'play', 'with', 'for', 'this', 'that', 'have']
        desc_lower = text.lower()
        words = desc_lower.split()
        marker_count = sum(1 for marker in english_markers if marker in words)
        return marker_count >= 2

    def _protect_untranslatable(self, text: str) -> tuple[str, dict[str, str]]:
        placeholders = {}
        protected_text = text
        
        for term in UNTRANSLATABLE_TERMS:
            pattern = re.compile(re.escape(term), re.IGNORECASE)
            matches = pattern.findall(protected_text)
            
            for match in matches:
                placeholder = f"__PROTECTED_{len(placeholders)}__"
                placeholders[placeholder] = match
                protected_text = protected_text.replace(match, placeholder, 1)
        
        return protected_text, placeholders

    def _restore_protected(self, text: str, placeholders: dict[str, str]) -> str:
        result = text
        for placeholder, original in placeholders.items():
            result = result.replace(placeholder, original)
        return result

    async def _translate_text(self, text: str, dest: str = 'pt') -> str:
        if not text or len(text.strip()) < 3:
            return text
        
        cache_key = f"{text[:100]}_{dest}"
        if cache_key in self._translation_cache:
            return self._translation_cache[cache_key]
        
        protected_text, placeholders = self._protect_untranslatable(text)
        
        try:
            result = await self._translator.translate(protected_text, dest=dest)
            translated = result.text if result else protected_text
            final_text = self._restore_protected(translated, placeholders)
            
            if len(self._translation_cache) > 100:
                self._translation_cache.clear()
            self._translation_cache[cache_key] = final_text
            
            return final_text
            
        except Exception as e:
            print(f"[PromoEmbed] Erro tradução: {e}")
            return text

    # ─── STEAM API (METADADOS) ───

    async def _fetch_steam_data(self, appid: int) -> Optional[dict]:
        """Busca metadados e preço na Steam API."""
        if not self.session:
            return None
        
        url = f"https://store.steampowered.com/api/appdetails?appids={appid}&l=portuguese&cc=br"
        
        try:
            async with self.session.get(url) as resp:
                if resp.status != 200:
                    return None
                
                data = await resp.json()
                app_data = data.get(str(appid), {})
                
                if not app_data.get("success"):
                    return None
                
                game = app_data.get("data", {})
                
                title = game.get("name", "Desconhecido")
                description = game.get("short_description", "")
                image = game.get("header_image")
                
                genres = [g['description'] for g in game.get("genres", []) if g.get('description')]
                
                # Preço da Steam API (mais confiável que scraping)
                price = None
                discount = None
                price_data = game.get("price_overview")
                if price_data:
                    final = price_data.get("final_formatted", "")
                    original = price_data.get("initial_formatted", "")
                    discount = price_data.get("discount_percent", 0)
                    if discount > 0:
                        price = f"{final} ({discount}% OFF)"
                    else:
                        price = final
                elif game.get("is_free"):
                    price = "Grátis"
                
                if len(description) > 350:
                    description = description[:350] + "..."
                
                return {
                    "title": title,
                    "description": description,
                    "image": image,
                    "genres": genres,
                    "price": price,
                    "discount": discount,
                    "is_free": game.get("is_free", False),
                }
                
        except Exception as e:
            print(f"[Steam API] Erro: {e}")
            return None

    async def _search_steam_appid(self, title: str) -> Optional[int]:
        """Busca AppID na Steam pelo título."""
        if not self.session or len(title) < 3:
            return None
        
        clean = re.sub(r"\s*[-|]\s*(Steam|Epic|GOG|Nuuvem|Humble|Bundle|Pack).*$", "", title, flags=re.I)
        
        url = "https://store.steampowered.com/api/storesearch/"
        params = {"term": clean[:50], "l": "portuguese", "cc": "br"}
        
        try:
            async with self.session.get(url, params=params) as resp:
                if resp.status != 200:
                    return None
                
                data = await resp.json()
                items = data.get("items", [])
                
                if items:
                    return items[0].get("id")
        except Exception:
            pass
        
        return None

    def _extract_steam_id(self, url: str) -> Optional[int]:
        """Extrai AppID de URL Steam."""
        m = re.search(r"store\.steampowered\.com/app/(\d+)", url, re.I)
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                pass
        return None

    # ─── SCRAPING DE PREÇO (LOJAS NÃO-STEAM) ───

    async def _fetch_store_price(self, url: str, store_key: str) -> tuple[Optional[str], Optional[int]]:
        """Scraping de preço para lojas não-Steam."""
        if store_key == "steam" or not self.session:
            return None, None
        
        timeout = aiohttp.ClientTimeout(total=8)
        
        try:
            async with self.session.get(url, timeout=timeout) as resp:
                if resp.status != 200:
                    return None, None
                
                text = await resp.text()
                
                parsers = {
                    "nuuvem": self._parse_nuuvem,
                    "epic": self._parse_epic,
                    "gamersgate": self._parse_gamersgate,
                    "gmg": self._parse_gmg,
                }
                
                parser = parsers.get(store_key, self._parse_generic)
                return parser(text)
                    
        except asyncio.TimeoutError:
            print(f"[PromoEmbed] Timeout scraping {store_key}")
            return None, None
        except Exception as e:
            print(f"[PromoEmbed] Erro scraping {store_key}: {e}")
            return None, None

    def _parse_nuuvem(self, html: str) -> tuple[Optional[str], Optional[int]]:
        price_match = re.search(r'data-price="([^"]+)"', html)
        if not price_match:
            price_match = re.search(r'class="[^"]*price[^"]*"[^>]*>([^<]+)</', html)
        
        discount_match = re.search(r'(\d+)%\s*OFF', html, re.I)
        
        price = price_match.group(1).strip() if price_match else None
        discount = int(discount_match.group(1)) if discount_match else None
        
        return price, discount

    def _parse_epic(self, html: str) -> tuple[Optional[str], Optional[int]]:
        json_match = re.search(r'"price":\s*({[^}]+})', html)
        if json_match:
            try:
                import json
                price_data = json.loads(json_match.group(1))
                final = price_data.get('finalPrice', 0)
                discount = price_data.get('discountPercentage', 0)
                
                if final:
                    return f"R$ {final/100:.2f}".replace(".", ","), discount
            except:
                pass
        
        price_match = re.search(r'R\$\s*([\d.,]+)', html)
        discount_match = re.search(r'(\d+)%', html)
        
        price = f"R$ {price_match.group(1)}" if price_match else None
        discount = int(discount_match.group(1)) if discount_match else None
        
        return price, discount

    def _parse_gamersgate(self, html: str) -> tuple[Optional[str], Optional[int]]:
        price_match = re.search(r'class="[^"]*current-price[^"]*"[^>]*>([^<]+)</', html)
        if not price_match:
            price_match = re.search(r'R\$\s*([\d.,]+)', html)
        
        discount_match = re.search(r'(\d+)%', html)
        
        price = price_match.group(1).strip() if price_match else None
        discount = int(discount_match.group(1)) if discount_match else None
        
        return price, discount

    def _parse_gmg(self, html: str) -> tuple[Optional[str], Optional[int]]:
        price_match = re.search(r'data-product-price="([^"]+)"', html)
        if not price_match:
            price_match = re.search(r'R\$\s*([\d.,]+)', html)
        
        discount_match = re.search(r'(\d+)%\s*off', html, re.I)
        
        price = price_match.group(1).strip() if price_match else None
        discount = int(discount_match.group(1)) if discount_match else None
        
        return price, discount

    def _parse_generic(self, html: str) -> tuple[Optional[str], Optional[int]]:
        price_match = re.search(r'R\$\s*([\d.,]+)', html)
        discount_match = re.search(r'(\d+)%', html)
        
        price = f"R$ {price_match.group(1)}" if price_match else None
        discount = int(discount_match.group(1)) if discount_match else None
        
        return price, discount

    # ─── OPENGRAPH ───

    async def _fetch_opengraph(self, url: str) -> tuple:
        if not self.session:
            return None, None, None
        
        try:
            async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=6)) as resp:
                if resp.status != 200:
                    return None, None, None
                
                text = await resp.text()
                
                def meta(prop):
                    m = re.search(
                        rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]+content=["\']([^"\']+)["\']',
                        text, re.I
                    )
                    return html.unescape(m.group(1)) if m else None
                
                return meta("og:title"), meta("og:description"), meta("og:image")
                
        except Exception:
            return None, None, None

    # ─── FORMATAÇÃO (mantida) ───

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

    def _build_embed(self, store: StoreProfile, info: GameInfo, cupom: Optional[str]) -> discord.Embed:
        embed = discord.Embed(
            title=info.title[:100],
            url=info.url,
            color=store.color
        )
        
        desc = info.description or "Clique para ver mais."
        embed.add_field(
            name="📝 DESCRIÇÃO:",
            value=f"```{desc[:300]}```",
            inline=False
        )
        
        genres_text = "\n".join([f"• {g}" for g in info.genres[:3]])
        embed.add_field(
            name="🎮 GÊNERO:",
            value=f"```{genres_text}```",
            inline=False
        )
        
        price_value = info.price_text or "Consultar no site"
        if info.discount_percent and info.discount_percent > 0:
            price_value += f" ({info.discount_percent}% OFF)"
        
        embed.add_field(
            name="💰 PREÇO:",
            value=f"```diff\n+ {price_value}\n```",
            inline=False
        )
        
        if cupom:
            embed.add_field(
                name="🎟️ CUPOM:",
                value=f"```{cupom}```",
                inline=False
            )
        
        if info.image_url:
            embed.set_image(url=info.image_url)
        
        return embed

    # ─── COMANDO PRINCIPAL (REFATORADO) ───

    def _detect_store(self, url: str) -> str:
        u = url.lower()
        stores = {
            "store.steampowered.com": "steam",
            "store.epicgames.com": "epic",
            "gog.com": "gog",
            "nuuvem.com": "nuuvem",
            "humblebundle.com": "humble",
            "greenmangaming.com": "gmg",
            "gamersgate.com": "gamersgate",
            "gaming.amazon.com": "prime",
            "ubisoft.com": "ubisoft",
        }
        for domain, key in stores.items():
            if domain in u:
                return key
        return "steam"

    @app_commands.guilds(TEST_GUILD)
    @app_commands.command(
        name="promo",
        description="[ADMIN] Cria embed de promoção."
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def promo(
        self,
        interaction: discord.Interaction,
        link: str,
        preco: Optional[str] = None,
        cupom: Optional[str] = None,
    ):
        await interaction.response.defer(thinking=True, ephemeral=True)

        cupom = (cupom or "").strip() or None
        preco = (preco or "").strip() or None

        store_key = self._detect_store(link)
        store = self._get_store(store_key)
        is_steam = store_key == "steam"

        # ─── CASO 1: LINK DA STEAM (rápido, direto) ───
        if is_steam:
            steam_id = self._extract_steam_id(link)
            
            if not steam_id:
                await interaction.followup.send("❌ Link da Steam inválido.", ephemeral=True)
                return
            
            steam_data = await self._fetch_steam_data(steam_id)
            
            if not steam_data:
                await interaction.followup.send(
                    "❌ Não consegui buscar dados na Steam.\n"
                    "• Verifique se o jogo está disponível na região BR\n"
                    "• Ou use `preco:` para informar manualmente",
                    ephemeral=True
                )
                return
            
            # Para Steam, preço vem da API (se não informado manualmente)
            final_price = preco or steam_data.get("price")
            
            info = GameInfo(
                store_key=store_key,
                url=link,
                title=steam_data["title"],
                description=steam_data["description"],
                image_url=steam_data["image"],
                price_text=final_price,
                genres=self._ensure_3_genres(steam_data["genres"]),
                discount_percent=steam_data.get("discount") if not preco else None
            )
            
            await self._send_promo(interaction, store, info, cupom)
            return

        # ─── CASO 2: OUTRA LOJA (Steam metadados + scraping preço) ───
        
        # Passo 1: Título da página da loja
        og_title, _, _ = await self._fetch_opengraph(link)
        search_title = og_title or ""
        
        # Passo 2: Busca Steam AppID pelo título
        steam_id = await self._search_steam_appid(search_title)
        
        # Passo 3: Busca metadados Steam + scraping preço (PARALELO)
        steam_task = self._fetch_steam_data(steam_id) if steam_id else asyncio.sleep(0)
        price_task = self._fetch_store_price(link, store_key) if store_key in SUPPORTED_STORES else asyncio.sleep(0)
        
        steam_data, (scraped_price, scraped_discount) = await asyncio.gather(
            steam_task if steam_id else asyncio.sleep(0),
            price_task if store_key in SUPPORTED_STORES else asyncio.sleep(0),
            return_exceptions=True
        )
        
        # Trata exceções
        if isinstance(steam_data, Exception):
            steam_data = None
        if isinstance((scraped_price, scraped_discount), Exception):
            scraped_price, scraped_discount = None, None
        
        # Passo 4: Decide preço
        final_price = preco  # Manual tem prioridade
        
        if not final_price and scraped_price:
            final_price = scraped_price
        
        # Se não tem preço e não é cupom → erro com retry
        if not final_price and not cupom:
            view = discord.ui.View()
            retry_btn = discord.ui.Button(
                label="🔄 Tentar novamente",
                style=discord.ButtonStyle.primary,
                custom_id=f"retry_price_{interaction.id}"
            )
            
            async def retry_callback(btn_interaction: discord.Interaction):
                await btn_interaction.response.defer(ephemeral=True)
                
                new_price, new_discount = await self._fetch_store_price(link, store_key)
                
                if new_price:
                    await btn_interaction.followup.send(
                        f"✅ Preço encontrado: **{new_price}**\n"
                        f"Use `/promo link:{link} preco:{new_price}`",
                        ephemeral=True
                    )
                else:
                    await btn_interaction.followup.send(
                        "❌ Não foi possível obter o preço. Informe manualmente.",
                        ephemeral=True
                    )
            
            retry_btn.callback = retry_callback
            view.add_item(retry_btn)
            
            await interaction.followup.send(
                "❌ Não consegui obter o preço automaticamente.\n"
                "• Informe o preço: `/promo link:... preco:R$ 29,99`\n"
                "• Ou clique no botão para tentar novamente.",
                view=view,
                ephemeral=True
            )
            return
        
        # Passo 5: Monta GameInfo
        title = steam_data.get("title", og_title or "Jogo") if steam_data else (og_title or "Jogo")
        desc = steam_data.get("description", "") if steam_data else ""
        image = steam_data.get("image") if steam_data else None
        genres = steam_data.get("genres", []) if steam_data else []
        
        # Traduz se necessário
        if desc and self._should_translate(desc):
            desc = await self._translate_text(desc, 'pt')
        
        info = GameInfo(
            store_key=store_key,
            url=link,
            title=title,
            description=desc,
            image_url=image,
            price_text=final_price,
            genres=self._ensure_3_genres(genres),
            discount_percent=scraped_discount if not preco else None
        )
        
        await self._send_promo(interaction, store, info, cupom)

    # ─── ENVIO (extraído para reutilização) ───

    async def _send_promo(
        self,
        interaction: discord.Interaction,
        store: StoreProfile,
        info: GameInfo,
        cupom: Optional[str]
    ):
        """Envia embed de promoção no canal configurado."""
        embed = self._build_embed(store, info, cupom)

        promo_channel = self.bot.get_channel(PROMO_CHANNEL_ID)
        if not promo_channel:
            await interaction.followup.send("❌ Canal de promoções não encontrado.", ephemeral=True)
            return

        role_id = int(PROMO_PING_ROLE_ID) if PROMO_PING_ROLE_ID else 0
        content = f"🔔 Promoção na {store.display_name}"
        if role_id > 0:
            content += f" <@&{role_id}>"

        try:
            if store.logo_path and os.path.exists(store.logo_path):
                logo_file = discord.File(store.logo_path, filename=f"{store.key}_logo.png")
                embed.set_thumbnail(url=f"attachment://{store.key}_logo.png")
                await promo_channel.send(content=content, embed=embed, file=logo_file)
            else:
                await promo_channel.send(content=content, embed=embed)
            
            await interaction.followup.send(
                f"✅ Enviado: **{info.title[:50]}**",
                ephemeral=True
            )
            
        except Exception as e:
            await interaction.followup.send(f"❌ Erro ao enviar: {e}", ephemeral=True)

    # ─── COMANDO DE TESTE ───

    @commands.command(name="testpromo")
    @commands.has_permissions(administrator=True)
    async def test_promo(self, ctx: commands.Context, link: str):
        """Testa parsing de uma URL."""
        store_key = self._detect_store(link)
        is_steam = store_key == "steam"
        
        await ctx.send(f"🔍 Loja detectada: **{store_key}**", delete_after=5)
        
        if is_steam:
            steam_id = self._extract_steam_id(link)
            await ctx.send(f"• Steam AppID: {steam_id or 'Não encontrado'}", delete_after=5)
            
            if steam_id:
                steam_data = await self._fetch_steam_data(steam_id)
                if steam_data:
                    await ctx.send(
                        f"✅ Steam API OK:\n"
                        f"• Título: {steam_data['title'][:40]}\n"
                        f"• Preço: {steam_data.get('price', 'N/A')}\n"
                        f"• Grátis: {steam_data.get('is_free')}",
                        delete_after=10
                    )
                else:
                    await ctx.send("❌ Steam API falhou", delete_after=5)
        else:
            og_title, _, _ = await self._fetch_opengraph(link)
            await ctx.send(f"• Título OG: {og_title or 'Não encontrado'}", delete_after=5)
            
            steam_id = await self._search_steam_appid(og_title) if og_title else None
            await ctx.send(f"• Steam AppID (busca): {steam_id or 'Não encontrado'}", delete_after=5)
            
            price, discount = await self._fetch_store_price(link, store_key)
            await ctx.send(
                f"• Preço scraping: {price or 'Falhou'}\n"
                f"• Desconto: {discount or 'N/A'}",
                delete_after=5
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(PromoEmbed(bot))