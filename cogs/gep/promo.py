# cogs/gep/promo.py
"""
Comando único /oferta (exclusivo do servidor principal / OWNER_ID).
- Lojas externas: usa apenas o preço, o link e a logo da loja;
  título, descrição, gêneros e capa vêm 100% da Steam (app, sub ou bundle).
- Busca estrita na Steam (não arrisca jogo errado; usa link_steam como apoio).
- Calcula cupom multiplicativo sobre o preço promocional da loja.
- Abre prévia efêmera com botão para alternar destino antes do disparo.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from cogs.gep._core import (
    GUILD_ID,
    MODE_FREE_PERMANENT,
    MODE_FREE_PLAY,
    MODE_LABELS,
    MODE_PROMO,
    OWNER_ID,
    GepClient,
    GameOffer,
    StoreProfile,
    broadcast_offer,
    build_offer_embed,
    count_eligible_targets,
    detect_store,
    extract_slug_title,
    extract_steam_id,
    format_money,
    get_store_profile,
    is_valid_http_url,
    parse_percent,
    parse_price_decimal,
)

TEST_GUILD = discord.Object(id=GUILD_ID) if GUILD_ID else None
_MODE_CYCLE = [MODE_PROMO, MODE_FREE_PERMANENT, MODE_FREE_PLAY]


def _format_raw_price_line(offer: GameOffer) -> str:
    if offer.final_price is None:
        return offer.manual_price_text or "não capturado"
    final_txt = format_money(offer.final_price, offer.currency)
    if offer.initial_price and offer.initial_price > offer.final_price:
        init_txt = format_money(offer.initial_price, offer.currency)
        pct_txt = f" (-{offer.store_discount_pct}%)" if offer.store_discount_pct else ""
        return f"{init_txt} → {final_txt}{pct_txt}"
    return final_txt


def _preview_header(bot: discord.Client, offer: GameOffer, warnings: list[str]) -> str:
    target_count = count_eligible_targets(bot, offer.mode)
    label = MODE_LABELS[offer.mode]
    destino = (
        f"Promoções [is_premium 1/2] (`{target_count}` servidor(es))"
        if offer.mode == MODE_PROMO
        else f"Jogos Gratuitos [todos] (`{target_count}` servidor(es))"
    )
    lines = [
        f"**Prévia** • Modo: **{label}** • Preço lido (`{offer.price_source}`): `{_format_raw_price_line(offer)}`",
        f"Destino: {destino}",
    ]
    for w in warnings:
        lines.append(f"⚠️ {w}")
    return "\n".join(lines)


class OfferPreviewView(discord.ui.View):
    def __init__(self, bot: commands.Bot, store: StoreProfile, offer: GameOffer):
        super().__init__(timeout=300)
        self.bot = bot
        self.store = store
        self.offer = offer
        self.message: Optional[discord.InteractionMessage] = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not OWNER_ID or interaction.user.id != OWNER_ID:
            await interaction.response.send_message(
                "🚫 Apenas o dono do bot pode usar estes botões.",
                ephemeral=True,
            )
            return False
        return True

    def _disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.delete()
            except Exception:
                try:
                    self._disable_all()
                    await self.message.edit(view=self)
                except Exception:
                    pass

    @discord.ui.button(label="✅ Enviar", style=discord.ButtonStyle.success)
    async def btn_send(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        self.stop()
        self.message = None

        # Apaga a prévia efêmera na hora (evita clique duplo e limpa o chat)
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            pass

        sent, skipped, failed, logs = await broadcast_offer(self.bot, self.store, self.offer)
        print(
            f"[GEP] Disparo ({MODE_LABELS[self.offer.mode]}): "
            f"enviados={sent} pulados={skipped} falhas={failed}"
        )
        for line in logs:
            print(f"[GEP]   {line}")

        # Só avisa no Discord se houver falha ou nenhum servidor elegível
        if sent == 0 or failed > 0:
            err_lines = [
                f"⚠️ Problema no disparo ({MODE_LABELS[self.offer.mode]}): "
                f"enviados={sent}, pulados={skipped}, falhas={failed}."
            ]
            err_lines.extend(logs[:5])
            try:
                await interaction.followup.send("\n".join(err_lines), ephemeral=True)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="🔁 Trocar destino", style=discord.ButtonStyle.primary)
    async def btn_toggle(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        idx = _MODE_CYCLE.index(self.offer.mode) if self.offer.mode in _MODE_CYCLE else 0
        self.offer.mode = _MODE_CYCLE[(idx + 1) % len(_MODE_CYCLE)]

        embed, _, _, warnings = build_offer_embed(self.store, self.offer)
        header = _preview_header(self.bot, self.offer, warnings)
        await interaction.response.edit_message(content=header, embed=embed, view=self)

    @discord.ui.button(label="❌ Cancelar", style=discord.ButtonStyle.danger)
    async def btn_cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        self.stop()
        self.message = None
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            pass

class PromoEmbed(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.client = GepClient()

    async def cog_unload(self) -> None:
        await self.client.close()

    async def _collect_offer(
        self,
        link: str,
        *,
        link_steam: Optional[str],
        cupom: Optional[str],
        desconto_cupom: Optional[str],
        ate: Optional[str],
        preco_manual: Optional[str],
        tipo: str,
    ) -> tuple[Optional[StoreProfile], Optional[GameOffer], Optional[str]]:
        if not is_valid_http_url(link):
            return None, None, "❌ Link inválido. Cole a URL completa começando com `https://`."

        coupon_code = (cupom or "").strip() or None
        coupon_pct: Optional[Decimal] = None
        warnings: list[str] = []

        if desconto_cupom and desconto_cupom.strip():
            coupon_pct = parse_percent(desconto_cupom)
            if coupon_pct is None:
                return None, None, "❌ `desconto_cupom` inválido. Use um valor entre `1` e `100` (ex.: `10` ou `15%`)."
            if not coupon_code:
                warnings.append("Porcentagem informada sem código de cupom — o campo CUPOM não será exibido.")

        store_key = detect_store(link)
        store = get_store_profile(store_key)

        steam_data = None
        page_data: dict = {}

        if store_key == "steam":
            kind, steam_id = extract_steam_id(link)
            if not kind or not steam_id:
                return None, None, "❌ Link da Steam inválido (use um link `/app/`, `/sub/` ou `/bundle/`)."
            steam_data = await self.client.fetch_steam_by_id(kind, str(steam_id))
            if not steam_data and not preco_manual:
                return None, None, "❌ Não encontrei os dados desse link na Steam BR (verifique região ou informe `preco_manual`)."
        else:
            # Da loja externa: lê o preço (e o título limpo apenas como termo de busca)
            page_data = await self.client.fetch_store_page(link, store_key)

            if link_steam and link_steam.strip():
                if not is_valid_http_url(link_steam):
                    return None, None, "❌ `link_steam` inválido. Cole a URL completa começando com `https://`."
                s_kind, s_id = extract_steam_id(link_steam)
                if not s_kind or not s_id:
                    return None, None, "❌ `link_steam` inválido. Use um link da Steam (`/app/`, `/sub/` ou `/bundle/`)."
                steam_data = await self.client.fetch_steam_by_id(s_kind, str(s_id))
                if not steam_data:
                    return None, None, "❌ Não encontrei os dados desse `link_steam` na Steam BR."
            else:
                candidates = [c for c in (page_data.get("og_title"), extract_slug_title(link)) if c]
                steam_data = await self.client.search_steam_strict(candidates)
                if not steam_data:
                    searched = ", ".join(f"`{c}`" for c in candidates) if candidates else "`nenhum título detectado`"
                    return (
                        None,
                        None,
                        f"❌ Não encontrei correspondência exata na Steam para: {searched}.\n"
                        "Para evitar postar o jogo errado, não usei os dados da loja externa.\n"
                        "Rode novamente passando `link_steam:` com o link do jogo/pacote na Steam.",
                    )

        # Dados do card: 100% vindos da Steam
        if steam_data:
            title = steam_data.get("title") or "Jogo"
            raw_desc = steam_data.get("description") or "Sem descrição disponível na Steam."
            image_url = steam_data.get("image")
            genres = steam_data.get("genres", [])
        else:
            title = "Jogo"
            raw_desc = "Sem descrição disponível na Steam."
            image_url = None
            genres = []

        desc = await self.client.translate_pt_br(raw_desc, game_title=title)

        # Preço: manual > loja do link (Steam ou externa)
        currency = "BRL"
        initial_price: Optional[Decimal] = None
        final_price: Optional[Decimal] = None
        store_discount_pct: Optional[int] = None
        manual_price_text: Optional[str] = None
        price_source = "none"

        if preco_manual and preco_manual.strip():
            parsed_manual = parse_price_decimal(preco_manual)
            price_source = "manual"
            if parsed_manual is not None:
                final_price = parsed_manual
            else:
                manual_price_text = preco_manual.strip()
        elif store_key == "steam" and steam_data and steam_data.get("final_price") is not None:
            currency = steam_data.get("currency", "BRL")
            initial_price = steam_data.get("initial_price")
            final_price = steam_data.get("final_price")
            store_discount_pct = steam_data.get("discount_pct")
            price_source = "steam_api"
        elif store_key != "steam" and page_data.get("final_price") is not None:
            currency = page_data.get("currency", "BRL")
            initial_price = page_data.get("initial_price")
            final_price = page_data.get("final_price")
            store_discount_pct = page_data.get("discount_pct")
            price_source = "scraped"
            if currency != "BRL":
                warnings.append(f"Loja retornou preço em `{currency}` — confira antes de enviar.")
        else:
            warnings.append("Não consegui ler o preço automaticamente nessa loja — confira ou use `preco_manual`.")

        # Detecção automática de gratuito vs pago
        is_explicit_free = (
            (store_key == "steam" and bool(steam_data and steam_data.get("is_free")))
            or (
                final_price is not None
                and final_price == Decimal("0.00")
                and (store_discount_pct is None or store_discount_pct == 100 or initial_price is None)
            )
        )

        if tipo in (MODE_FREE_PERMANENT, MODE_FREE_PLAY, MODE_PROMO):
            mode = tipo
        elif is_explicit_free:
            mode = MODE_FREE_PERMANENT
        else:
            mode = MODE_PROMO

        if coupon_pct is not None and mode == MODE_PROMO and final_price is None:
            warnings.append("Sem preço numérico capturado, não foi possível calcular o valor final com cupom.")

        offer = GameOffer(
            store_key=store.key,
            url=link.strip(),
            title=title,
            description=desc,
            image_url=image_url,
            genres=genres,
            mode=mode,
            currency=currency,
            initial_price=initial_price,
            final_price=final_price,
            store_discount_pct=store_discount_pct,
            manual_price_text=manual_price_text,
            deadline_text=(ate or "").strip() or None,
            coupon_code=coupon_code,
            coupon_pct=coupon_pct,
            price_source=price_source,
            warnings=warnings,
        )
        return store, offer, None

    @app_commands.command(
        name="oferta",
        description="[OWNER] Detecta grátis/promoção, calcula cupom e mostra prévia antes de enviar.",
    )
    @app_commands.describe(
        link="URL do jogo na loja (Steam, Epic, GOG, Nuuvem, GMG, etc.).",
        link_steam="Opcional: URL da Steam (/app/, /sub/ ou /bundle/) se a busca automática não achar.",
        cupom="Código promocional opcional (adiciona campo CUPOM).",
        desconto_cupom="Porcentagem do cupom (ex.: 10 ou 15%) calculada sobre o preço atual.",
        ate="Prazo opcional (ex.: 25/12/2026 às 13:00).",
        preco_manual="Fallback opcional se a loja não informar o preço (ex.: R$ 29,99 ou 0).",
        tipo="Deixe em Auto para detectar pelo preço ou force o destino.",
    )
    @app_commands.choices(
        tipo=[
            app_commands.Choice(name="Auto (detectar pelo preço)", value="auto"),
            app_commands.Choice(name="Gratuito Permanente", value=MODE_FREE_PERMANENT),
            app_commands.Choice(name="Gratuito p/ Jogar", value=MODE_FREE_PLAY),
            app_commands.Choice(name="Promoção (Premium)", value=MODE_PROMO),
        ]
    )
    async def oferta_slash(
        self,
        interaction: discord.Interaction,
        link: str,
        link_steam: Optional[str] = None,
        cupom: Optional[str] = None,
        desconto_cupom: Optional[str] = None,
        ate: Optional[str] = None,
        preco_manual: Optional[str] = None,
        tipo: Optional[app_commands.Choice[str]] = None,
    ) -> None:
        if not OWNER_ID or interaction.user.id != OWNER_ID:
            await interaction.response.send_message("🚫 Comando exclusivo do dono do bot.", ephemeral=True)
            return

        await interaction.response.defer(thinking=True, ephemeral=True)

        chosen_tipo = tipo.value if tipo else "auto"
        store, offer, err = await self._collect_offer(
            link,
            link_steam=link_steam,
            cupom=cupom,
            desconto_cupom=desconto_cupom,
            ate=ate,
            preco_manual=preco_manual,
            tipo=chosen_tipo,
        )
        if err or not store or not offer:
            await interaction.followup.send(err or "❌ Erro inesperado ao montar a oferta.", ephemeral=True)
            return

        embed, logo_path, attachment_name, warnings = build_offer_embed(store, offer)
        header = _preview_header(self.bot, offer, warnings)
        view = OfferPreviewView(self.bot, store, offer)

        if logo_path and attachment_name:
            file = discord.File(logo_path, filename=attachment_name)
            msg = await interaction.followup.send(
                content=header,
                embed=embed,
                file=file,
                view=view,
                ephemeral=True,
                wait=True,
            )
        else:
            msg = await interaction.followup.send(
                content=header,
                embed=embed,
                view=view,
                ephemeral=True,
                wait=True,
            )
        view.message = msg


async def setup(bot: commands.Bot) -> None:
    cog = PromoEmbed(bot)
    await bot.add_cog(cog)
    if TEST_GUILD:
        bot.tree.remove_command("oferta", guild=None)
        bot.tree.add_command(cog.oferta_slash, guild=TEST_GUILD, override=True)