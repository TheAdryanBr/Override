# cogs/free_games.py
"""
Monitor leve de jogos grátis via FreeStuff.
Otimizado para hardware modesto (Pentium P6200 + 3GB RAM).
"""
import asyncio
import difflib
import html
import json
import os
import re
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, List, Tuple

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

try:
    from utils import (
        FREE_GAMES_CACHE_HOURS,
        FREE_GAMES_TIMEOUT,
        FREE_GAMES_DATA_PATH,
        STORE_LOGOS_PATH,
        STORES_CONFIG as UTILS_STORES_CONFIG,
    )
except ImportError:
    FREE_GAMES_CACHE_HOURS = 24
    FREE_GAMES_TIMEOUT = 10
    FREE_GAMES_DATA_PATH = "./data/free_games"
    STORE_LOGOS_PATH = "./data/gep/store_icons"
    UTILS_STORES_CONFIG = {}

from data.guilds.guild_manager import get_guild_config, update_guild_setting


# ─── IDs FIXOS DA FONTE (FREESTUFF) ───
SOURCE_GUILD_ID = 1507230027341631568
SOURCE_CHANNEL_ID = 1507230028293734543
FREESTUFF_BOT_ID = 672822334641537041

# Horário de Brasília (sem depender de tzdata no sistema)
BRT_TZ = timezone(timedelta(hours=-3))

# Modelo Gemini usado apenas como último fallback (se os tradutores HTTP falharem)
GEMINI_FALLBACK_MODEL = os.getenv("FREE_GAMES_GEMINI_MODEL", "gemini-3.5-flash-lite")

# Email opcional para elevar cota do MyMemory (5k -> 50k chars/dia)
MYMEMORY_EMAIL = os.getenv("MYMEMORY_EMAIL", "").strip()

# ─── LOJAS E DOMÍNIOS ───
DEFAULT_STORES_CONFIG = {
    "steam": {"name": "Steam", "color": 0x1B2838},
    "epic": {"name": "Epic Games", "color": 0x2F3136},
    "gog": {"name": "GOG.com", "color": 0x800080},
    "xbox": {"name": "Xbox", "color": 0x107C10},
    "playstation": {"name": "PlayStation", "color": 0x003791},
    "ubisoft": {"name": "Ubisoft", "color": 0x0070FF},
    "nuuvem": {"name": "Nuuvem", "color": 0x228B22},
    "humble": {"name": "Humble Bundle", "color": 0xCC0000},
    "prime": {"name": "Prime Gaming", "color": 0x00A8E8},
    "gamersgate": {"name": "GamersGate", "color": 0x4B5563},
    "gmg": {"name": "Green Man Gaming", "color": 0x2E7D32},
    "rsi": {"name": "Roberts Space Industries", "color": 0x1E3A5F},
}
STORES_CONFIG = {**DEFAULT_STORES_CONFIG, **(UTILS_STORES_CONFIG or {})}

_STORE_DOMAINS = (
    ("store.steampowered.com", "steam"),
    ("steampowered.com", "steam"),
    ("steamcommunity.com", "steam"),
    ("store.epicgames.com", "epic"),
    ("epicgames.com", "epic"),
    ("gog.com", "gog"),
    ("xbox.com", "xbox"),
    ("microsoft.com", "xbox"),
    ("store.playstation.com", "playstation"),
    ("playstation.com", "playstation"),
    ("store.ubisoft.com", "ubisoft"),
    ("ubisoft.com", "ubisoft"),
    ("nuuvem.com", "nuuvem"),
    ("humblebundle.com", "humble"),
    ("gaming.amazon.com", "prime"),
    ("gamersgate.com", "gamersgate"),
    ("greenmangaming.com", "gmg"),
    ("robertsspaceindustries.com", "rsi"),
)

# ─── GÊNEROS / TAGS (mantém Indie, RPG, FPS, MMO intactos) ───
MAIN_GENRES = {
    "ação", "action", "aventura", "adventure", "rpg",
    "estratégia", "strategy", "simulação", "simulation",
    "esportes", "sports", "corrida", "racing", "terror", "horror",
    "fps", "tiro", "shooter", "mundo aberto", "open world",
    "sobrevivência", "survival", "quebra-cabeça", "puzzle",
    "plataforma", "platformer", "luta", "fighting", "mistério", "mystery",
}

GENRE_MAP = {
    "action": "Ação",
    "adventure": "Aventura",
    "strategy": "Estratégia",
    "simulation": "Simulação",
    "sports": "Esportes",
    "racing": "Corrida",
    "casual": "Casual",
    "indie": "Indie",
    "horror": "Terror",
    "shooter": "Tiro",
    "fps": "FPS",
    "rpg": "RPG",
    "mmo": "MMO",
    "massively multiplayer": "MMO",
    "survival": "Sobrevivência",
    "open world": "Mundo Aberto",
    "puzzle": "Quebra-Cabeça",
    "platformer": "Plataforma",
    "fighting": "Luta",
    "early access": "Acesso Antecipado",
    "mystery": "Mistério",
    "logic": "Lógica",
    "utilities": "Utilitários",
}

_SKIP_GENRES = {
    "grátis", "gratis", "free", "free to play", "gratuito para jogar",
    "gratuito p/ jogar", "single-player", "multi-player", "co-op",
    "um jogador", "steam achievements", "proezas steam",
}

_PT_STOPWORDS = {
    "você", "seu", "sua", "seus", "suas", "para", "com", "uma", "que",
    "dos", "das", "pela", "pelo", "mais", "sobre", "este", "esta", "como",
    "não", "jogo", "entre", "onde", "também", "agora", "seu", "em",
}
_EN_STOPWORDS = {
    "the", "and", "with", "from", "your", "that", "this", "into", "where",
    "you", "play", "world", "game", "will", "their", "have", "through",
}

_MONTHS = {
    "jan": 1, "january": 1, "janeiro": 1,
    "feb": 2, "february": 2, "fev": 2, "fevereiro": 2,
    "mar": 3, "march": 3, "março": 3, "marco": 3,
    "apr": 4, "april": 4, "abr": 4, "abril": 4,
    "may": 5, "mai": 5, "maio": 5,
    "jun": 6, "june": 6, "junho": 6,
    "jul": 7, "july": 7, "julho": 7,
    "aug": 8, "august": 8, "ago": 8, "agosto": 8,
    "sep": 9, "sept": 9, "september": 9, "set": 9, "setembro": 9,
    "oct": 10, "october": 10, "out": 10, "outubro": 10,
    "nov": 11, "november": 11, "novembro": 11,
    "dec": 12, "december": 12, "dez": 12, "dezembro": 12,
}

# Cores de destaque para diferenciar os 2 tipos de oferta
COLOR_PERMANENT = 0x2ECC71   # Verde: resgate permanente
COLOR_TEMPORARY = 0xF39C12   # Âmbar: grátis só para jogar

_STEAM_APPID_RE = re.compile(r"store\.steampowered\.com/app/(\d+)")
_URL_RE = re.compile(r"https?://[^\s<>)\]]+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_DISCORD_TS_RE = re.compile(r"<t:(\d{9,11})(?::[tTdDfFR])?>")
_NUMERIC_DATE_RE = re.compile(
    r"(?P<cue>until|até|ate|ends?)\s*:?\s*(?P<a>\d{1,2})[/-](?P<b>\d{1,2})(?:[/-](?P<y>\d{2,4}))?",
    re.IGNORECASE,
)
_BARE_DATE_RE = re.compile(r"\b(?P<a>\d{1,2})/(?P<b>\d{1,2})/(?P<y>\d{4})\b")
_TEXT_MONTH_EN_RE = re.compile(
    r"(?:until|ends?)\s+(?P<m>[A-Za-zçÇ]+)\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(?P<y>\d{4}))?",
    re.IGNORECASE,
)
_TEXT_MONTH_DM_RE = re.compile(
    r"(?:until|até|ate|ends?)\s+(?P<d>\d{1,2})\s+(?:de\s+)?(?P<m>[A-Za-zçÇ]+)\.?(?:\s+(?:de\s+)?(?P<y>\d{4}))?",
    re.IGNORECASE,
)


class FreeGamesMonitor(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

        self.data_path = Path(FREE_GAMES_DATA_PATH)
        self.data_path.mkdir(parents=True, exist_ok=True)
        self.cache_file = self.data_path / "cache.json"

        self._cache: dict[str, datetime] = {}
        self._cache_ttl = timedelta(hours=FREE_GAMES_CACHE_HOURS)
        self._seen_messages: deque[int] = deque(maxlen=100)
        self._load_cache()

        self.session: Optional[aiohttp.ClientSession] = getattr(bot, "_http_session", None)
        self._owns_session = self.session is None

        # Detecta o caminho de ícones priorizando data/gep/store_icons
        self.logos_dir = Path(STORE_LOGOS_PATH)
        if not self.logos_dir.exists() and Path("./data/gep/store_icons").exists():
            self.logos_dir = Path("./data/gep/store_icons")

    def _log(self, msg: str):
        print(f"[GARIMPO] {msg}")

    # ─── CACHE LEVE ───

    def _load_cache(self):
        try:
            if not self.cache_file.exists():
                return
            with open(self.cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            now = datetime.now()
            for key, ts_str in data.items():
                ts = datetime.fromisoformat(ts_str)
                if now - ts < self._cache_ttl:
                    self._cache[key] = ts
            self._log(f"Cache carregado ({len(self._cache)} entradas)")
        except Exception as e:
            self._log(f"Falha ao carregar cache: {e}")

    def _save_cache(self):
        try:
            data = {key: ts.isoformat() for key, ts in self._cache.items()}
            with open(self.cache_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        except Exception as e:
            self._log(f"Falha ao salvar cache: {e}")

    def _is_cached(self, key: str) -> bool:
        now = datetime.now()
        expired = [k for k, ts in self._cache.items() if now - ts >= self._cache_ttl]
        if expired:
            for k in expired:
                del self._cache[k]
            self._save_cache()
        return key in self._cache

    def _add_to_cache(self, key: str):
        self._cache[key] = datetime.now()
        self._save_cache()

    async def cog_load(self):
        if self._owns_session:
            connector = aiohttp.TCPConnector(limit=4)
            self.session = aiohttp.ClientSession(
                headers={"User-Agent": "OverrideBot/1.0"},
                timeout=aiohttp.ClientTimeout(total=FREE_GAMES_TIMEOUT),
                connector=connector,
            )
        self._log("Monitor carregado e pronto!")

    async def cog_unload(self):
        if self._owns_session and self.session and not self.session.closed:
            await self.session.close()

    # ─── UTILITÁRIOS DE PARSING ───

    def _normalize_name(self, name: str) -> str:
        return re.sub(r"[^\w]", "", name.lower())

    def _clean_text(self, text: str) -> str:
        if not text:
            return ""
        text = html.unescape(text)
        text = _HTML_TAG_RE.sub(" ", text)
        return re.sub(r"\s+", " ", text).strip()

    def _collect_embed_text(self, embed: discord.Embed) -> str:
        parts = [
            embed.author.name if embed.author and embed.author.name else "",
            embed.title or "",
            embed.description or "",
            embed.footer.text if embed.footer and embed.footer.text else "",
        ]
        for field in embed.fields:
            parts.append(f"{field.name} {field.value}")
        return "\n".join(p for p in parts if p)

    def _extract_urls(self, message: discord.Message, embed: discord.Embed) -> List[str]:
        urls: List[str] = []
        if embed.url:
            urls.append(embed.url)

        # Link buttons vindos de message.components (FreeStuff costuma enviar assim)
        if len(message.embeds) == 1:
            for row in message.components or []:
                for child in getattr(row, "children", ()):
                    btn_url = getattr(child, "url", None)
                    if btn_url:
                        urls.append(btn_url)

        # URLs no corpo ou nos fields do embed
        text_blob = self._collect_embed_text(embed)
        for found in _URL_RE.findall(text_blob):
            urls.append(found.rstrip(".,;:"))

        # Deduplica preservando a ordem
        return list(dict.fromkeys(urls))

    def _detect_store_and_url(
        self, message: discord.Message, embed: discord.Embed
    ) -> Tuple[str, str]:
        urls = self._extract_urls(message, embed)

        # 1) Prioriza URL direta de loja conhecida
        for url in urls:
            low = url.lower()
            for domain, key in _STORE_DOMAINS:
                if domain in low:
                    return key, url

        # 2) Se não achou domínio conhecido na URL, analisa o texto
        text_low = self._collect_embed_text(embed).lower()
        store_hints = (
            ("epic games", "epic"),
            ("steam", "steam"),
            ("gog.com", "gog"),
            ("gog", "gog"),
            ("xbox", "xbox"),
            ("playstation", "playstation"),
            ("ubisoft", "ubisoft"),
            ("prime gaming", "prime"),
            ("humble", "humble"),
            ("nuuvem", "nuuvem"),
        )
        store_key = "steam"
        for hint, key in store_hints:
            if re.search(rf"\b{re.escape(hint)}\b", text_low):
                store_key = key
                break

        # Mantém a primeira URL válida do FreeStuff (ex: redirecionamento), sem inventar link da Steam
        best_url = next((u for u in urls if u.startswith(("http://", "https://"))), "")
        return store_key, best_url

    def _extract_appid(self, urls: List[str], text: str) -> Optional[str]:
        for candidate in urls + [text]:
            match = _STEAM_APPID_RE.search(candidate)
            if match:
                return match.group(1)
        return None

    def _extract_game_name(self, embed: discord.Embed) -> str:
        if embed.title:
            name = embed.title
            name = re.sub(r"\[[^\]]*\]|\([^)]*(?:free|gr[aá]tis|100%|dlc)[^)]*\)", "", name, flags=re.I)
            name = re.sub(r"\s*(?:-\s*)?(?:100%|gratuito|free|gr[aá]tis).*$", "", name, flags=re.I)
            name = name.strip(" -:|•\t\n")
            if name:
                return name[:100]

        for field in embed.fields:
            fname = field.name.lower()
            if "jogo" in fname or "game" in fname or "title" in fname:
                return field.value.strip()[:100]

        return "Jogo Gratuito"

    def _extract_fallback_description(self, embed: discord.Embed) -> str:
        desc = (embed.description or "").strip()
        if not desc:
            return "Clique no título para conferir a oferta na loja."
        # Remove linhas que costumam ser só preço/prazo/link em markdown
        lines = []
        for raw_line in desc.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if re.search(r"^(?:~~)?[\$€£R\s]*\d", line) and "free" in line.lower():
                continue
            if re.match(r"^\[.*\]\(https?://", line):
                continue
            lines.append(line)
        cleaned = " ".join(lines) if lines else desc
        return self._clean_text(cleaned)[:420]

    def _detect_offer_type(self, embed: discord.Embed) -> str:
        """Retorna 'keep' (resgate permanente), 'play' (só jogar) ou 'unknown'."""
        text = self._collect_embed_text(embed).lower()

        play_patterns = (
            "free weekend", "weekend free", "play for free", "free to play for",
            "fim de semana", "final de semana", "jogue de graça", "jogar de graça",
            "gratuito para jogar", "grátis para jogar", "free trial", "teste grátis",
            "teste gratuito", "temporariamente jogável",
        )
        keep_patterns = (
            "free to keep", "keep forever", "100% discount", "100% off", "-100%",
            "resgate permanente", "permanente", "para sempre", "resgate agora",
            "grátis para manter", "gratuito para manter", "sua para sempre",
        )

        # Checa sinais de fim de semana/teste primeiro para não confundir "free until"
        if any(p in text for p in play_patterns):
            return "play"
        if any(p in text for p in keep_patterns):
            return "keep"
        # Padrão mais comum do FreeStuff (100% discount) quando não há aviso de weekend/trial
        if "free" in text or "grátis" in text or "gratis" in text or "gratuito" in text:
            return "keep"
        return "unknown"

    def _extract_deadline(self, embed: discord.Embed) -> Optional[str]:
        text = self._collect_embed_text(embed)

        # 1) Timestamp nativo do Discord (<t:1766275200:d>)
        ts_match = _DISCORD_TS_RE.search(text)
        if ts_match:
            try:
                ts = int(ts_match.group(1))
                dt = datetime.fromtimestamp(ts, tz=BRT_TZ)
                return dt.strftime("%d/%m/%Y às %H:%M")
            except (ValueError, OSError, OverflowError):
                pass

        # 2) Data numérica precedida por until / até / ends
        num_match = _NUMERIC_DATE_RE.search(text)
        if num_match:
            cue = num_match.group("cue").lower()
            a = int(num_match.group("a"))
            b = int(num_match.group("b"))
            y = num_match.group("y")
            if y and len(y) == 2:
                y = f"20{y}"
            day, month = self._resolve_day_month(a, b, is_english=(cue in ("until", "end", "ends")))
            if day and month:
                return f"{day:02d}/{month:02d}/{y}" if y else f"{day:02d}/{month:02d}"

        # 3) Mês por extenso (ex: "until Dec 25, 2026" ou "até 25 de dezembro")
        en_match = _TEXT_MONTH_EN_RE.search(text)
        if en_match:
            month = _MONTHS.get(en_match.group("m").lower())
            day = int(en_match.group("d"))
            y = en_match.group("y")
            if month and 1 <= day <= 31:
                return f"{day:02d}/{month:02d}/{y}" if y else f"{day:02d}/{month:02d}"

        dm_match = _TEXT_MONTH_DM_RE.search(text)
        if dm_match:
            month = _MONTHS.get(dm_match.group("m").lower())
            day = int(dm_match.group("d"))
            y = dm_match.group("y")
            if month and 1 <= day <= 31:
                return f"{day:02d}/{month:02d}/{y}" if y else f"{day:02d}/{month:02d}"

        # 4) Fallback: qualquer data DD/MM/YYYY ou MM/DD/YYYY no embed
        bare = _BARE_DATE_RE.search(text)
        if bare:
            a, b, y = int(bare.group("a")), int(bare.group("b")), bare.group("y")
            is_english = "until" in text.lower() and "até" not in text.lower()
            day, month = self._resolve_day_month(a, b, is_english=is_english)
            if day and month:
                return f"{day:02d}/{month:02d}/{y}"

        return None

    def _resolve_day_month(self, a: int, b: int, is_english: bool) -> Tuple[Optional[int], Optional[int]]:
        if b > 12 and 1 <= a <= 12:
            return b, a
        if a > 12 and 1 <= b <= 12:
            return a, b
        if 1 <= a <= 12 and 1 <= b <= 12:
            return (b, a) if is_english else (a, b)
        return None, None

    def _format_offer_status(self, offer_type: str, deadline: Optional[str]) -> Tuple[str, str, int, str]:
        """Retorna (texto_status, linguagem_codeblock, cor_embed, prefixo_mensagem)."""
        if offer_type == "play":
            status = (
                f"Gratuito para JOGAR até {deadline}."
                if deadline
                else "Gratuito para JOGAR (tempo limitado)."
            )
            return status, "fix", COLOR_TEMPORARY, "⏳ Gratuito para jogar"

        if offer_type == "keep":
            status = (
                f"Gratuito para resgate PERMANENTE até {deadline}."
                if deadline
                else "Gratuito para resgate PERMANENTE (tempo limitado)."
            )
            return f"+ {status}", "diff", COLOR_PERMANENT, "🎁 Resgate permanente"

        status = f"Gratuito até {deadline}." if deadline else "Gratuito."
        return f"+ {status}", "diff", COLOR_PERMANENT, "🎮 Jogo gratuito"

    # ─── STEAM API (PT-BR NATIVO) ───

    async def _fetch_steam(self, app_id: str) -> Optional[dict]:
        if not self.session:
            return None

        url = f"https://store.steampowered.com/api/appdetails?appids={app_id}&l=brazilian&cc=br"
        for attempt in range(2):
            try:
                async with self.session.get(url) as resp:
                    if resp.status != 200:
                        if attempt == 0:
                            await asyncio.sleep(1.5)
                            continue
                        return None

                    data = await resp.json()
                    app_data = data.get(str(app_id), {})
                    if not app_data.get("success"):
                        return None

                    game = app_data.get("data", {})
                    desc = self._clean_text(game.get("short_description", ""))
                    if len(desc) > 420:
                        desc = desc[:417].rstrip() + "..."

                    return {
                        "name": game.get("name", "")[:100],
                        "description": desc,
                        "image": game.get("header_image", ""),
                        "genres": [g["description"] for g in game.get("genres", []) if g.get("description")],
                    }
            except Exception as e:
                self._log(f"Erro Steam API ({app_id}): {e}")
                if attempt == 0:
                    await asyncio.sleep(1.5)
        return None

    async def _search_steam(self, name: str) -> Optional[dict]:
        if not self.session or len(name) < 3:
            return None

        try:
            url = "https://store.steampowered.com/api/storesearch/"
            params = {"term": name[:60], "l": "brazilian", "cc": "br"}
            async with self.session.get(url, params=params) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
                items = data.get("items", [])
                if not items:
                    return None

                target_norm = self._normalize_name(name)
                best_item = None
                best_ratio = 0.0
                for item in items[:5]:
                    candidate_norm = self._normalize_name(item.get("name", ""))
                    if not candidate_norm:
                        continue
                    ratio = difflib.SequenceMatcher(None, target_norm, candidate_norm).ratio()
                    if ratio > best_ratio:
                        best_ratio = ratio
                        best_item = item

                # Trava para evitar pegar um jogo parecido por engano (ex: exclusivos Epic/GOG)
                if not best_item or best_ratio < 0.72:
                    self._log(f"Busca Steam ignorada (similaridade {best_ratio:.2f}) para '{name}'")
                    return None

                app_id = str(best_item.get("id", ""))
                if app_id:
                    return await self._fetch_steam(app_id)
        except Exception as e:
            self._log(f"Erro na busca Steam por nome ({name}): {e}")
        return None

    # ─── TRADUÇÃO LEVE EM CASCATA COM MÁSCARA DE NOME ───

    def _looks_portuguese(self, text: str) -> bool:
        if not text:
            return True
        words = re.findall(r"[A-Za-zÀ-ÿ]+", text.lower())
        if not words:
            return True
        pt_hits = sum(1 for w in words if w in _PT_STOPWORDS)
        en_hits = sum(1 for w in words if w in _EN_STOPWORDS)
        has_pt_accents = bool(re.search(r"[ãõçâêôáéíóúà]", text.lower()))
        if en_hits >= 3 and pt_hits == 0:
            return False
        return (pt_hits >= 2 and pt_hits >= en_hits) or (has_pt_accents and pt_hits >= 1 and en_hits <= 1)

    def _mask_game_name(self, text: str, game_name: str) -> Tuple[str, dict[str, str]]:
        """Substitui o nome do jogo por marcador neutro para o tradutor não alterá-lo."""
        candidates = []
        clean_name = game_name.strip()
        if len(clean_name) >= 4:
            candidates.append(clean_name)

        # Se tiver subtítulo (ex: "Counter-Strike: Global Offensive"), protege a base também
        for sep in (":", " - ", " — "):
            if sep in clean_name:
                base = clean_name.split(sep, 1)[0].strip()
                if len(base) >= 5 and base not in candidates:
                    candidates.append(base)
                break

        candidates.sort(key=len, reverse=True)
        masked = text
        mapping: dict[str, str] = {}

        for idx, term in enumerate(candidates):
            token = f"ZXGAME{idx}ZX"
            pattern = re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)
            if pattern.search(masked):
                masked = pattern.sub(token, masked)
                mapping[token] = term

        return masked, mapping

    def _unmask_game_name(self, text: str, mapping: dict[str, str]) -> str:
        result = text
        for token, original in mapping.items():
            # Tolera eventuais espaços/caixa alterados pelo tradutor
            inner = r"\s*".join(re.escape(ch) for ch in token)
            result = re.sub(inner, lambda _: original, result, flags=re.IGNORECASE)
        return result

    def _truncate_utf8(self, text: str, max_bytes: int = 490) -> str:
        encoded = text.encode("utf-8")
        if len(encoded) <= max_bytes:
            return text
        cut = encoded[:max_bytes].decode("utf-8", errors="ignore")
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        return cut.strip()

    async def _translate_google_http(self, text: str) -> Optional[Tuple[str, Optional[str]]]:
        if not self.session:
            return None
        url = "https://translate.googleapis.com/translate_a/single"
        params = {
            "client": "gtx",
            "sl": "auto",
            "tl": "pt-BR",
            "dt": "t",
            "ie": "UTF-8",
            "oe": "UTF-8",
            "q": text,
        }
        try:
            async with self.session.get(url, params=params) as resp:
                if resp.status != 200:
                    self._log(f"Google Translate HTTP status {resp.status}")
                    return None
                data = await resp.json(content_type=None)
                if not isinstance(data, list) or not data or not isinstance(data[0], list):
                    return None
                translated = "".join(
                    part[0] for part in data[0] if isinstance(part, list) and part and isinstance(part[0], str)
                ).strip()
                detected = data[2] if len(data) > 2 and isinstance(data[2], str) else None
                return (translated, detected) if translated else None
        except Exception as e:
            self._log(f"Falha no Google Translate HTTP: {e}")
            return None

    async def _translate_mymemory(self, text: str) -> Optional[str]:
        if not self.session:
            return None
        chunk = self._truncate_utf8(text, 490)
        params = {"q": chunk, "langpair": "en|pt-BR"}
        if MYMEMORY_EMAIL:
            params["de"] = MYMEMORY_EMAIL
        try:
            async with self.session.get("https://api.mymemory.translated.net/get", params=params) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
                if data.get("quotaFinished") or data.get("responseStatus") != 200:
                    return None
                translated = (data.get("responseData") or {}).get("translatedText", "").strip()
                return translated or None
        except Exception as e:
            self._log(f"Falha no MyMemory: {e}")
            return None

    async def _translate_gemini_fallback(self, text: str, game_name: str) -> Optional[str]:
        # Lazy import: não consome RAM nem tempo no startup se nunca for usado
        if not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")):
            return None
        try:
            from google import genai
            from google.genai import types

            prompt = (
                "Traduza a descrição abaixo para português do Brasil de forma natural. "
                f"NÃO traduza o nome do jogo ('{game_name}'), outros nomes próprios ou siglas gamers. "
                "Responda apenas com o texto traduzido:\n\n"
                f"{text}"
            )
            async with genai.Client().aio as aclient:
                resp = await aclient.models.generate_content(
                    model=GEMINI_FALLBACK_MODEL,
                    contents=prompt,
                    config=types.GenerateContentConfig(temperature=0.1),
                )
            result = (resp.text or "").strip()
            return result or None
        except Exception as e:
            self._log(f"Falha no fallback Gemini: {e}")
            return None

    async def _ensure_ptbr_description(self, desc: str, game_name: str) -> str:
        desc = self._clean_text(desc)
        if not desc or self._looks_portuguese(desc):
            return desc

        masked, mapping = self._mask_game_name(desc, game_name)

        # 1) Google Translate HTTP (principal)
        google_res = await self._translate_google_http(masked)
        if google_res:
            translated, detected = google_res
            if detected and detected.lower().startswith("pt"):
                return desc
            return self._unmask_game_name(translated, mapping)

        # 2) MyMemory API (reserva gratuita via HTTP)
        mm_res = await self._translate_mymemory(masked)
        if mm_res:
            return self._unmask_game_name(mm_res, mapping)

        # 3) Gemini (último recurso)
        gem_res = await self._translate_gemini_fallback(desc, game_name)
        if gem_res:
            return gem_res

        return desc

    # ─── FORMATAÇÃO ───

    def _get_store_config(self, key: str) -> dict:
        return STORES_CONFIG.get(key, DEFAULT_STORES_CONFIG["steam"])

    def _get_logo_path(self, key: str) -> Optional[Path]:
        for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
            path = self.logos_dir / f"{key}{ext}"
            if path.exists():
                return path
        return None

    def _format_genres(self, genres: List[str]) -> List[str]:
        cleaned: List[str] = []
        for g in genres:
            g_clean = g.strip()
            g_lower = g_clean.lower()
            if not g_clean or any(skip in g_lower for skip in _SKIP_GENRES):
                continue
            if g_lower in GENRE_MAP:
                g_clean = GENRE_MAP[g_lower]
            if g_clean not in cleaned:
                cleaned.append(g_clean)

        main = [g for g in cleaned if any(m in g.lower() for m in MAIN_GENRES)]
        secondary = [g for g in cleaned if g not in main]
        return (main + secondary)[:3]

    # ─── LISTENER PRINCIPAL ───

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.guild.id != SOURCE_GUILD_ID:
            return
        if message.channel.id != SOURCE_CHANNEL_ID:
            return
        if message.author.id != FREESTUFF_BOT_ID:
            return
        if not message.embeds:
            return
        if message.id in self._seen_messages:
            return
        self._seen_messages.append(message.id)

        for embed in message.embeds:
            try:
                await self._process_embed(message, embed)
            except Exception as e:
                self._log(f"Erro ao processar embed ({message.id}): {e}")

    async def _process_embed(self, message: discord.Message, embed: discord.Embed):
        urls = self._extract_urls(message, embed)
        full_text = self._collect_embed_text(embed)
        store_key, store_url = self._detect_store_and_url(message, embed)
        game_name = self._extract_game_name(embed)
        app_id = self._extract_appid(urls, full_text)
        skip_cache: bool = False

        cache_key = f"{store_key}:{self._normalize_name(game_name)}"
        if self._is_cached(cache_key):
            self._log(f"Ignorado (cache): {cache_key}")
            return

        steam_data = await self._fetch_steam(app_id) if app_id else await self._search_steam(game_name)

        # Título original nunca passa pelo tradutor
        title = (steam_data["name"] if steam_data and steam_data.get("name") else game_name)[:100]

        raw_desc = (
            steam_data["description"]
            if steam_data and steam_data.get("description")
            else self._extract_fallback_description(embed)
        )
        desc = await self._ensure_ptbr_description(raw_desc, title)
        if len(desc) > 420:
            desc = desc[:417].rstrip() + "..."

        genres = self._format_genres(steam_data["genres"] if steam_data else [])
        offer_type = self._detect_offer_type(embed)
        deadline = self._extract_deadline(embed)

        image = None
        if steam_data and steam_data.get("image"):
            image = steam_data["image"]
        elif embed.image and embed.image.url:
            image = embed.image.url
        elif embed.thumbnail and embed.thumbnail.url:
            image = embed.thumbnail.url

        sent = await self._broadcast_embed(
            store_key=store_key,
            url=store_url,
            title=title,
            desc=desc,
            genres=genres,
            offer_type=offer_type,
            deadline=deadline,
            image=image,
        )
        if sent:
            self._add_to_cache(cache_key)

    async def _broadcast_embed(
        self,
        store_key: str,
        url: str,
        title: str,
        desc: str,
        genres: List[str],
        offer_type: str,
        deadline: Optional[str],
        image: Optional[str],
    ) -> bool:
        store_cfg = self._get_store_config(store_key)
        store_name = store_cfg.get("name", "Loja")
        status_line, code_lang, color, header_prefix = self._format_offer_status(offer_type, deadline)
        logo_path = self._get_logo_path(store_key)

        sent_count = 0
        for guild in self.bot.guilds:
            cfg = get_guild_config(guild.id)
            dest_channel_id = cfg.get("free_games_channel") or cfg.get("free_games_channel_id")
            if not dest_channel_id:
                continue

            try:
                dest_channel_id = int(dest_channel_id)
                channel = guild.get_channel(dest_channel_id) or await self.bot.fetch_channel(dest_channel_id)
            except Exception as e:
                self._log(f"Canal inválido ({dest_channel_id}) em '{guild.name}': {e}")
                continue

            if not isinstance(channel, discord.TextChannel):
                continue

            embed_kwargs = {"title": title, "color": color}
            if url.startswith(("http://", "https://")):
                embed_kwargs["url"] = url
            embed = discord.Embed(**embed_kwargs)

            embed.add_field(name="📝 DESCRIÇÃO:", value=f"```{desc}```", inline=False)

            if genres:
                genres_text = "\n".join(f"• {g}" for g in genres)
                embed.add_field(name="🎮 GÊNERO:", value=f"```{genres_text}```", inline=False)

            embed.add_field(name="💰 PREÇO:", value=f"```{code_lang}\n{status_line}\n```", inline=False)

            if image:
                embed.set_image(url=image)

            file = None
            if logo_path:
                filename = f"{store_key}{logo_path.suffix}"
                file = discord.File(logo_path, filename=filename)
                embed.set_thumbnail(url=f"attachment://{filename}")

            embed.set_footer(text=f"Loja: {store_name}")
            content = f"{header_prefix} na **{store_name}**"

            try:
                if file:
                    await channel.send(content=content, embed=embed, file=file)
                else:
                    await channel.send(content=content, embed=embed)
                sent_count += 1
                self._log(f"Enviado '{title}' em '{guild.name}' (#{channel.name})")
            except Exception as e:
                self._log(f"Erro ao enviar em '{guild.name}': {e}")

        return sent_count > 0

    # ─── COMANDO ÚNICO: /garimpo ───

    @app_commands.command(
        name="garimpo",
        description="Define o canal onde o bot vai enviar os jogos grátis.",
    )
    @app_commands.describe(canal="Canal de texto destino dos jogos grátis")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(administrator=True)
    async def garimpo(self, interaction: discord.Interaction, canal: discord.TextChannel):
        guild_id = interaction.guild_id
        cfg = get_guild_config(guild_id)

        # Mantém compatibilidade com os dois nomes de coluna no SQLite
        key = "free_games_channel" if "free_games_channel" in cfg else (
            "free_games_channel_id" if "free_games_channel_id" in cfg else "free_games_channel"
        )
        update_guild_setting(guild_id, key, canal.id)

        perms = canal.permissions_for(interaction.guild.me)
        missing = [
            label
            for attr, label in (
                ("send_messages", "Enviar Mensagens"),
                ("embed_links", "Inserir Links"),
                ("attach_files", "Anexar Arquivos"),
            )
            if not getattr(perms, attr, False)
        ]

        msg = f"✅ Canal do **/garimpo** configurado para {canal.mention}."
        if missing:
            msg += f"\n⚠️ Faltam permissões nesse canal: **{', '.join(missing)}**."

        await interaction.response.send_message(msg, ephemeral=True)

    @garimpo.error
    async def garimpo_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message(
                "❌ Você precisa de permissão de **Administrador** para usar o `/garimpo`.",
                ephemeral=True,
            )
        else:
            self._log(f"Erro no comando /garimpo: {error}")
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "❌ Não foi possível configurar o canal agora.", ephemeral=True
                )
    # ─── COMANDO TEMPORÁRIO DE TESTE (REMOVER DEPOIS) ───

    @commands.command(name="garimpo")
    async def garimpo_test(self, ctx: commands.Context, message_id: int):
        try:
            from utils import OWNER_ID
        except ImportError:
            OWNER_ID = None

        if OWNER_ID and ctx.author.id != OWNER_ID:
            return

        source_channel = self.bot.get_channel(SOURCE_CHANNEL_ID)
        if not isinstance(source_channel, discord.TextChannel):
            await ctx.send("❌ Não consegui acessar o canal fonte.")
            return

        try:
            msg = await source_channel.fetch_message(message_id)
        except discord.NotFound:
            await ctx.send("❌ Mensagem não encontrada nesse canal fonte.")
            return
        except discord.Forbidden:
            await ctx.send("❌ Sem permissão para ler mensagens do canal fonte.")
            return

        if not msg.embeds:
            await ctx.send("⚠️ Essa mensagem não tem embed.")
            return

        await ctx.send(f"🧪 Testando mensagem `{msg.id}`...")
        for embed in msg.embeds:
            await self._process_embed(msg, embed, skip_cache=True)
        await ctx.send("✅ Teste concluído (sem salvar no cache).")


async def setup(bot: commands.Bot):
    await bot.add_cog(FreeGamesMonitor(bot))

async def setup(bot: commands.Bot):
    await bot.add_cog(FreeGamesMonitor(bot))