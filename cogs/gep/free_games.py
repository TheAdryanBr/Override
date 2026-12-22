# cogs/gep/free_games.py
"""
Monitor automático de jogos grátis (FreeStuff -> servidores configurados)
e comando /garimpo (painel efêmero; canal de promoções só aparece para is_premium 1 ou 2).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any, Optional

import discord
from discord import app_commands
from discord.ext import commands

from cogs.gep._core import (
    FREE_GAMES_CACHE_HOURS,
    FREE_GAMES_DATA_PATH,
    MODE_FREE_PERMANENT,
    MODE_FREE_PLAY,
    OWNER_ID,
    GepClient,
    GameOffer,
    broadcast_offer,
    can_manage_guild_config,
    detect_free_kind,
    detect_store,
    extract_steam_id,
    get_free_games_channel_id,
    get_guild_config,
    get_promo_channel_id,
    get_store_profile,
    is_guild_promo_eligible,
    is_valid_http_url,
    missing_send_permissions,
    parse_deadline,
    save_guild_channel,
)

# ─── IDs FIXOS DA FONTE (FREESTUFF) ───
SOURCE_GUILD_ID = 1507230027341631568
SOURCE_CHANNEL_ID = 1507230028293734543
FREESTUFF_BOT_ID = 672822334641537041

_URL_RE = re.compile(r"https?://[^\s<>()\[\]\"']+")


def _walk_components(components: Any) -> tuple[list[str], list[str], list[str]]:
    """Extrai (textos, urls, imagens) tanto de ActionRow clássico quanto Components V2."""
    texts: list[str] = []
    urls: list[str] = []
    images: list[str] = []

    if not components:
        return texts, urls, images

    for comp in components:
        content = getattr(comp, "content", None)
        if isinstance(content, str) and content.strip():
            texts.append(content.strip())

        url = getattr(comp, "url", None)
        if isinstance(url, str) and is_valid_http_url(url):
            urls.append(url.strip())

        media = getattr(comp, "media", None)
        media_url = getattr(media, "url", None) if media else None
        if isinstance(media_url, str) and is_valid_http_url(media_url):
            images.append(media_url.strip())

        items = getattr(comp, "items", None)
        if items:
            for item in items:
                im = getattr(item, "media", None)
                im_url = getattr(im, "url", None) if im else None
                if isinstance(im_url, str) and is_valid_http_url(im_url):
                    images.append(im_url.strip())

        accessory = getattr(comp, "accessory", None)
        if accessory:
            t2, u2, i2 = _walk_components([accessory])
            texts.extend(t2)
            urls.extend(u2)
            images.extend(i2)

        children = getattr(comp, "children", None)
        if children:
            t3, u3, i3 = _walk_components(children)
            texts.extend(t3)
            urls.extend(u3)
            images.extend(i3)

    return texts, urls, images


def _pick_best_game_url(urls: list[str]) -> str:
    store_domains = (
        "store.steampowered.com",
        "store.epicgames.com",
        "epicgames.com",
        "gog.com",
        "nuuvem.com",
        "humblebundle.com",
        "gaming.amazon.com",
        "xbox.com",
        "store.playstation.com",
        "ubisoft.com",
    )
    for url in urls:
        lower = url.lower()
        if any(d in lower for d in store_domains):
            return url
    for url in urls:
        lower = url.lower()
        if "freestuffbot" not in lower and "discord.com" not in lower and "discordapp.com" not in lower:
            return url
    return urls[0] if urls else "https://store.steampowered.com"


def _extract_title_from_text(lines: list[str]) -> str:
    for raw in lines:
        line = re.sub(r"[*_`#>]+", "", raw).strip()
        if not line or len(line) < 2:
            continue
        low = line.lower()
        if low.startswith(("http", "get it", "open ", "claim", "free until", "gratis", "grátis")):
            continue
        line = re.sub(r"\s*[-|•]\s*(?:free|gratuito|grátis|100%).*$", "", line, flags=re.I).strip()
        if 2 <= len(line) <= 120:
            return line
    return "Jogo Gratuito"


def _parse_freestuff_message(message: discord.Message) -> Optional[dict[str, Any]]:
    comp_texts, comp_urls, comp_images = _walk_components(getattr(message, "components", None))

    title = ""
    desc_parts: list[str] = []
    urls: list[str] = list(comp_urls)
    image_url: Optional[str] = comp_images[0] if comp_images else None
    source_kind = "components_v2" if comp_texts and not message.embeds else "embed"

    if message.embeds:
        emb = message.embeds[0]
        if emb.title:
            title = emb.title.strip()
        if emb.description:
            desc_parts.append(emb.description.strip())
        if emb.url and is_valid_http_url(emb.url):
            urls.insert(0, emb.url)
        for f in emb.fields:
            desc_parts.append(f"{f.name} {f.value}")
        if emb.image and emb.image.url:
            image_url = emb.image.url
        elif not image_url and emb.thumbnail and emb.thumbnail.url:
            image_url = emb.thumbnail.url

    if comp_texts:
        desc_parts.extend(comp_texts)
        if not title:
            title = _extract_title_from_text(comp_texts)

    if message.content:
        desc_parts.append(message.content)

    full_text = "\n".join(desc_parts)
    if not title and not full_text.strip():
        return None

    for found_url in _URL_RE.findall(full_text):
        cleaned = found_url.rstrip(").,;]>")
        if is_valid_http_url(cleaned) and cleaned not in urls:
            urls.append(cleaned)

    best_url = _pick_best_game_url(urls)
    store_key = detect_store(best_url, fallback_text=f"{title}\n{full_text}")
    free_mode = detect_free_kind(f"{title}\n{full_text}")
    deadline = parse_deadline(f"{title}\n{full_text}")

    title = re.sub(r"\s*(?:is free|gratuito|free to keep|100% off).*$", "", title, flags=re.I).strip()
    if not title:
        title = "Jogo Gratuito"

    # Limpa marcações Markdown/timestamps da descrição de fallback
    clean_desc = re.sub(r"<t:\d+(?::[tTdDfFR])?>", "", full_text)
    clean_desc = re.sub(r"https?://\S+", "", clean_desc)
    clean_desc = re.sub(r"[*_`#>]+", "", clean_desc)
    clean_desc = re.sub(r"\s+", " ", clean_desc).strip()

    return {
        "origin": source_kind,
        "author_id": message.author.id,
        "title": title[:120],
        "fallback_desc": clean_desc[:320],
        "url": best_url,
        "image_url": image_url,
        "store_key": store_key,
        "mode": free_mode,
        "deadline": deadline,
    }


def _build_garimpo_panel_embed(guild: discord.Guild) -> discord.Embed:
    cfg = get_guild_config(guild.id)
    fg_id = get_free_games_channel_id(cfg)
    fg_ch = guild.get_channel(fg_id) if fg_id else None
    promo_eligible = is_guild_promo_eligible(guild.id, cfg)

    embed = discord.Embed(
        title=f"⚙️ Garimpo — {guild.name}",
        color=0x2ECC71 if fg_ch else 0x3498DB,
    )
    embed.add_field(
        name="🎮 Jogos Gratuitos",
        value=fg_ch.mention if fg_ch else "`Não configurado`",
        inline=False,
    )

    if promo_eligible:
        p_id = get_promo_channel_id(guild.id, cfg)
        p_ch = guild.get_channel(p_id) if p_id else None
        embed.add_field(
            name="🔔 Promoções (Premium)",
            value=p_ch.mention if p_ch else "`Não configurado`",
            inline=False,
        )

    embed.set_footer(text="Use os menus abaixo para definir ou alterar os canais.")
    return embed


class GarimpoConfigView(discord.ui.View):
    def __init__(self, guild: discord.Guild, promo_eligible: bool, author_id: int):
        super().__init__(timeout=180)
        self.guild_id = guild.id
        self.promo_eligible = promo_eligible
        self.author_id = author_id

        free_select = discord.ui.ChannelSelect(
            placeholder="🎮 Selecionar canal de Jogos Gratuitos",
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            min_values=1,
            max_values=1,
            row=0,
        )
        free_select.callback = self._on_select_free
        self.add_item(free_select)

        if promo_eligible:
            promo_select = discord.ui.ChannelSelect(
                placeholder="🔔 Selecionar canal de Promoções (Premium)",
                channel_types=[discord.ChannelType.text, discord.ChannelType.news],
                min_values=1,
                max_values=1,
                row=1,
            )
            promo_select.callback = self._on_select_promo
            self.add_item(promo_select)

            clear_promo = discord.ui.Button(
                label="Desativar Promoções",
                style=discord.ButtonStyle.secondary,
                row=2,
            )
            clear_promo.callback = self._on_clear_promo
            self.add_item(clear_promo)

        clear_free = discord.ui.Button(
            label="Desativar Gratuitos",
            style=discord.ButtonStyle.danger,
            row=2,
        )
        clear_free.callback = self._on_clear_free
        self.add_item(clear_free)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id and not can_manage_guild_config(interaction):
            await interaction.response.send_message(
                "🚫 Você não tem permissão para alterar essa configuração.",
                ephemeral=True,
            )
            return False
        return True

    async def _save_channel(
        self,
        interaction: discord.Interaction,
        preferred_key: str,
        fallback_key: str,
        selected_channel: Any,
        label: str,
    ) -> None:
        guild = interaction.guild
        if not guild:
            return
        resolved = guild.get_channel(selected_channel.id) or selected_channel
        missing = missing_send_permissions(resolved, guild) if isinstance(resolved, discord.abc.GuildChannel) else []
        save_guild_channel(guild.id, preferred_key, fallback_key, resolved.id)

        notice = f"✅ **{label}** definido para {resolved.mention}."
        if missing:
            notice += f"\n⚠️ Faltam permissões nesse canal: **{', '.join(missing)}**."

        await interaction.response.edit_message(
            content=notice,
            embed=_build_garimpo_panel_embed(guild),
            view=self,
        )

    async def _on_select_free(self, interaction: discord.Interaction) -> None:
        channel = interaction.data["values"][0]
        obj = interaction.guild.get_channel(int(channel)) if interaction.guild else None
        if not obj:
            await interaction.response.send_message("❌ Canal inválido.", ephemeral=True)
            return
        await self._save_channel(
            interaction, "free_games_channel", "free_games_channel_id", obj, "Canal de Jogos Gratuitos"
        )

    async def _on_select_promo(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        cfg = get_guild_config(interaction.guild.id)
        if not is_guild_promo_eligible(interaction.guild.id, cfg):
            await interaction.response.send_message(
                "❌ Promoções manuais exigem servidor Premium.",
                ephemeral=True,
            )
            return
        channel_id = int(interaction.data["values"][0])
        obj = interaction.guild.get_channel(channel_id)
        if not obj:
            await interaction.response.send_message("❌ Canal inválido.", ephemeral=True)
            return
        await self._save_channel(
            interaction, "promo_channel", "promo_channel_id", obj, "Canal de Promoções"
        )

    async def _on_clear_free(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        save_guild_channel(interaction.guild.id, "free_games_channel", "free_games_channel_id", None)
        await interaction.response.edit_message(
            content="🗑️ Alertas de **Jogos Gratuitos** desativados neste servidor.",
            embed=_build_garimpo_panel_embed(interaction.guild),
            view=self,
        )

    async def _on_clear_promo(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        save_guild_channel(interaction.guild.id, "promo_channel", "promo_channel_id", None)
        await interaction.response.edit_message(
            content="🗑️ Alertas de **Promoções** desativados neste servidor.",
            embed=_build_garimpo_panel_embed(interaction.guild),
            view=self,
        )


class FreeGamesMonitor(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.client = GepClient()
        self.data_path = FREE_GAMES_DATA_PATH
        self.data_path.mkdir(parents=True, exist_ok=True)
        self.cache_file = self.data_path / "cache.json"
        self._cache: dict[str, datetime] = {}
        self._cache_ttl = timedelta(hours=FREE_GAMES_CACHE_HOURS)
        self._load_cache()

    async def cog_unload(self) -> None:
        await self.client.close()

    # ─── CACHE SIMPLES EM JSON ───
    def _load_cache(self) -> None:
        if not self.cache_file.exists():
            return
        try:
            raw = json.loads(self.cache_file.read_text(encoding="utf-8"))
            now = datetime.now()
            for key, ts_str in raw.items():
                ts = datetime.fromisoformat(ts_str)
                if now - ts < self._cache_ttl:
                    self._cache[key] = ts
        except Exception as e:
            print(f"[FREE GAMES] Erro ao carregar cache: {e}")

    def _save_cache(self) -> None:
        try:
            payload = {k: v.isoformat() for k, v in self._cache.items()}
            self.cache_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            print(f"[FREE GAMES] Erro ao salvar cache: {e}")

    def _clean_cache(self) -> None:
        now = datetime.now()
        expired = [k for k, ts in self._cache.items() if now - ts >= self._cache_ttl]
        for k in expired:
            del self._cache[k]
        if expired:
            self._save_cache()

    def _normalize_cache_key(self, title: str) -> str:
        return re.sub(r"[^\w]", "", (title or "").lower())

    def _is_cached(self, title: str) -> bool:
        self._clean_cache()
        return self._normalize_cache_key(title) in self._cache

    def _add_to_cache(self, title: str) -> None:
        key = self._normalize_cache_key(title)
        if key:
            self._cache[key] = datetime.now()
            self._save_cache()

    # ─── PROCESSAMENTO DE MENSAGEM FREESTUFF ───
    async def _process_freestuff_message(self, message: discord.Message, *, skip_cache: bool = False) -> tuple[bool, str]:
        parsed = _parse_freestuff_message(message)
        if not parsed:
            return False, "Mensagem sem conteúdo/embed reconhecível."

        title = parsed["title"]
        if not skip_cache and self._is_cached(title):
            return False, f"Ignorado (já no cache): {title}"

        steam_data = None
        kind, steam_id = extract_steam_id(parsed["url"])
        if kind == "app" and steam_id:
            steam_data = await self.client.fetch_steam_app(steam_id)
        if not steam_data:
            steam_data = await self.client.search_steam_app(title)

        final_title = steam_data["title"] if steam_data else title
        raw_desc = steam_data["description"] if (steam_data and steam_data.get("description")) else parsed["fallback_desc"]
        translated_desc = await self.client.translate_pt_br(raw_desc, game_title=final_title)

        image_url = (steam_data.get("image") if steam_data else None) or parsed["image_url"]
        genres = steam_data.get("genres", []) if steam_data else []
        store = get_store_profile(parsed["store_key"])

        offer = GameOffer(
            store_key=store.key,
            url=parsed["url"],
            title=final_title,
            description=translated_desc,
            image_url=image_url,
            genres=genres,
            mode=parsed["mode"] if parsed["mode"] in (MODE_FREE_PERMANENT, MODE_FREE_PLAY) else MODE_FREE_PERMANENT,
            deadline_text=parsed["deadline"],
            price_source="freestuff",
        )

        sent, skipped, failed, _ = await broadcast_offer(self.bot, store, offer)
        if sent > 0:
            self._add_to_cache(title)

        summary = (
            f"origem=`{parsed['origin']}` | author_id=`{parsed['author_id']}` | "
            f"loja=`{store.key}` | tipo=`{offer.mode}` | prazo=`{offer.deadline_text or 'N/A'}` | "
            f"enviados=`{sent}` ignorados=`{skipped}` falhas=`{failed}`"
        )
        return sent > 0, summary

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if not message.guild or message.guild.id != SOURCE_GUILD_ID:
            return
        if message.channel.id != SOURCE_CHANNEL_ID:
            return
        if message.author.id != FREESTUFF_BOT_ID:
            return
        if not message.embeds and not getattr(message, "components", None):
            return

        _, summary = await self._process_freestuff_message(message, skip_cache=False)
        print(f"[FREE GAMES] {summary}")

    # ─── COMANDO DE CONFIGURAÇÃO GLOBAL: /garimpo ───
    @app_commands.command(
        name="garimpo",
        description="Configura o canal de jogos grátis (e promoções para servidores Premium).",
    )
    @app_commands.describe(canal="Opcional: definir direto o canal de jogos gratuitos.")
    async def garimpo_slash(
        self,
        interaction: discord.Interaction,
        canal: Optional[discord.TextChannel] = None,
    ) -> None:
        if not interaction.guild:
            await interaction.response.send_message("❌ Use este comando dentro de um servidor.", ephemeral=True)
            return

        if not can_manage_guild_config(interaction):
            await interaction.response.send_message(
                "🚫 Apenas o Dono, Administradores ou o cargo `admin_role` podem usar `/garimpo`.",
                ephemeral=True,
            )
            return

        notice: Optional[str] = None
        if canal is not None:
            missing = missing_send_permissions(canal, interaction.guild)
            save_guild_channel(interaction.guild.id, "free_games_channel", "free_games_channel_id", canal.id)
            notice = f"✅ **Canal de Jogos Gratuitos** salvo: {canal.mention}."
            if missing:
                notice += f"\n⚠️ Faltam permissões nesse canal: **{', '.join(missing)}**."

        cfg = get_guild_config(interaction.guild.id)
        promo_eligible = is_guild_promo_eligible(interaction.guild.id, cfg)
        view = GarimpoConfigView(interaction.guild, promo_eligible, interaction.user.id)

        await interaction.response.send_message(
            content=notice,
            embed=_build_garimpo_panel_embed(interaction.guild),
            view=view,
            ephemeral=True,
        )

    # ─── TESTE MANUAL DO DONO: !garimpo <id_ou_link> ───
    @commands.command(name="garimpo")
    async def garimpo_test(self, ctx: commands.Context, msg_ref: Optional[str] = None) -> None:
        if not OWNER_ID or ctx.author.id != OWNER_ID:
            return
        if not msg_ref:
            await ctx.send("Uso: `!garimpo <ID_ou_link_da_mensagem_do_FreeStuff>`")
            return

        ids = re.findall(r"\d{15,22}", msg_ref)
        if not ids:
            await ctx.send("❌ Não encontrei um ID de mensagem válido.")
            return
        message_id = int(ids[-1])

        try:
            source_ch = self.bot.get_channel(SOURCE_CHANNEL_ID) or await self.bot.fetch_channel(SOURCE_CHANNEL_ID)
            target_msg = await source_ch.fetch_message(message_id)
        except Exception as e:
            await ctx.send(f"❌ Erro ao buscar mensagem `{message_id}`: `{e}`")
            return

        ok, summary = await self._process_freestuff_message(target_msg, skip_cache=True)
        icon = "✅" if ok else "⚠️"
        await ctx.send(f"{icon} {summary}")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(FreeGamesMonitor(bot))