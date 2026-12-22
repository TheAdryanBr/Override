# cogs/gep/_core.py
"""
Núcleo compartilhado entre free_games.py e promo.py.
Leve para hardware limitado (sem browser/BeautifulSoup/googletrans).
"""
from __future__ import annotations

import asyncio
import difflib
import html
import json
import os
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Optional, Tuple, Union
from urllib.parse import quote_plus, urlparse

import aiohttp
import discord

try:
    from zoneinfo import ZoneInfo
    BR_TZ = ZoneInfo("America/Sao_Paulo")
except Exception:
    BR_TZ = timezone(timedelta(hours=-3))

try:
    from data.guilds.guild_manager import get_guild_config, update_guild_setting
    HAS_GUILD_MANAGER = True
except ImportError:
    HAS_GUILD_MANAGER = False

    def get_guild_config(guild_id: int) -> dict:
        return {}

    def update_guild_setting(guild_id: int, key: str, value: Any) -> None:
        return None

try:
    import utils as _utils
except ImportError:
    _utils = None


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


# ─── CONSTANTES DO PROJETO ───
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_STORE_ICONS_DIR = PROJECT_ROOT / "data" / "stores"
LEGACY_STORE_ICONS_DIR = PROJECT_ROOT / "data" / "gep" / "store_icons"

OWNER_ID: int = _safe_int(getattr(_utils, "OWNER_ID", None) or os.getenv("OWNER_ID"))
GUILD_ID: int = _safe_int(getattr(_utils, "GUILD_ID", None) or os.getenv("GUILD_ID"))
PROMO_CHANNEL_ID: int = _safe_int(getattr(_utils, "PROMO_CHANNEL_ID", None))
PROMO_PING_ROLE_ID: int = _safe_int(getattr(_utils, "PROMO_PING_ROLE_ID", None))

FREE_GAMES_CACHE_HOURS: int = _safe_int(getattr(_utils, "FREE_GAMES_CACHE_HOURS", 24), 24)
HTTP_TIMEOUT: int = _safe_int(getattr(_utils, "FREE_GAMES_TIMEOUT", 12), 12)
FREE_GAMES_DATA_PATH: Path = Path(
    getattr(_utils, "FREE_GAMES_DATA_PATH", PROJECT_ROOT / "data" / "free_games")
)

DEFAULT_STORES_CONFIG: dict[str, dict[str, Any]] = {
    "steam": {"name": "Steam", "color": 0x1B2838},
    "epic": {"name": "Epic Games", "color": 0x2A2A2A},
    "gog": {"name": "GOG.com", "color": 0x86328A},
    "nuuvem": {"name": "Nuuvem", "color": 0x228B22},
    "humble": {"name": "Humble Bundle", "color": 0xCC2929},
    "gmg": {"name": "Green Man Gaming", "color": 0x4CB944},
    "gamersgate": {"name": "GamersGate", "color": 0xE67E22},
    "prime": {"name": "Prime Gaming", "color": 0x00A8E8},
    "ubisoft": {"name": "Ubisoft Store", "color": 0x0070FF},
    "xbox": {"name": "Xbox", "color": 0x107C10},
    "rsi": {"name": "Roberts Space Industries", "color": 0x1F4E79},
    "playstation": {"name": "PlayStation", "color": 0x003791},
}

RAW_STORES_CONFIG: dict[str, dict[str, Any]] = getattr(_utils, "STORES_CONFIG", {}) or {}
STORE_DOMAINS: dict[str, str] = {
    "store.steampowered.com": "steam",
    "steampowered.com": "steam",
    "store.epicgames.com": "epic",
    "epicgames.com": "epic",
    "gog.com": "gog",
    "nuuvem.com": "nuuvem",
    "humblebundle.com": "humble",
    "greenmangaming.com": "gmg",
    "gamersgate.com": "gamersgate",
    "gaming.amazon.com": "prime",
    "primegaming.com": "prime",
    "luna.amazon.com": "prime",
    "store.ubisoft.com": "ubisoft",
    "ubisoft.com": "ubisoft",
    "xbox.com": "xbox",
    "microsoft.com": "xbox",
    "robertsspaceindustries.com": "rsi",
    "store.playstation.com": "playstation",
    "playstation.com": "playstation",
}

STORE_ALIASES: dict[str, str] = {
    "steam": "steam",
    "epic": "epic",
    "epic games": "epic",
    "epicgames": "epic",
    "gog": "gog",
    "gog.com": "gog",
    "nuuvem": "nuuvem",
    "humble": "humble",
    "humble bundle": "humble",
    "gmg": "gmg",
    "green man gaming": "gmg",
    "gamersgate": "gamersgate",
    "prime": "prime",
    "prime gaming": "prime",
    "amazon": "prime",
    "ubisoft": "ubisoft",
    "xbox": "xbox",
    "rsi": "rsi",
    "star citizen": "rsi",
    "playstation": "playstation",
    "ps store": "playstation",
}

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
    "fighting": "Luta", "mmo": "MMO", "massively multiplayer": "MMO",
    "early access": "Acesso Antecipado",
    "mystery": "Mistério", "logic": "Lógica",
    "walking simulator": "Simulador de Caminhada",
}

SKIP_GENRES = {
    "grátis", "gratis", "free", "free to play", "gratuito para jogar",
    "gratuito p/ jogar", "early access", "acesso antecipado",
    "single-player", "multi-player", "online", "co-op",
    "steam achievements", "compat. total c/ comando",
    "proezas steam", "um jogador",
}

EN_STOPWORDS = {
    "the", "and", "you", "your", "with", "for", "this", "that", "have",
    "from", "into", "will", "play", "game", "world", "explore", "fight",
    "build", "story", "through", "where", "their", "while", "more",
}
PT_STOPWORDS = {
    "você", "voce", "com", "para", "uma", "seu", "sua", "seus", "suas",
    "dos", "das", "nos", "nas", "pelo", "pela", "mais", "como", "sobre",
    "entre", "este", "esta", "esse", "essa", "isso", "mundo", "jogo",
    "jogue", "explore", "descubra", "lute", "construa", "história", "não",
}

COLOR_FREE_PERMANENT = 0x2ECC71
COLOR_FREE_PLAY = 0xF39C12

MODE_FREE_PERMANENT = "free_permanent"
MODE_FREE_PLAY = "free_play"
MODE_PROMO = "promo"

MODE_LABELS = {
    MODE_FREE_PERMANENT: "Gratuito Permanente",
    MODE_FREE_PLAY: "Gratuito p/ Jogar",
    MODE_PROMO: "Promoção (Premium)",
}

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}

_STEAM_URL_RE = re.compile(r"store\.steampowered\.com/(app|sub|bundle)/(\d+)", re.I)
_DISCORD_TS_RE = re.compile(r"<t:(\d+)(?::[tTdDfFR])?>")
_MDY_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_LD_JSON_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.I | re.S,
)
_META_PROP_FIRST_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\']([^"\']+)["\'][^>]+content=["\']([^"\']*)["\']',
    re.I,
)
_META_CONTENT_FIRST_RE = re.compile(
    r'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']([^"\']+)["\']',
    re.I,
)
_TITLE_TAG_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_BRL_RE = re.compile(r"R\$\s*([\d.]+,\d{2}|\d+(?:\.\d{2})?)", re.I)
_OFF_PCT_RE = re.compile(r"-\s*(\d{1,2})\s*%|\b(\d{1,2})\s*%\s*(?:off|de\s+desconto)", re.I)

_TITLE_JUNK_SPLIT_RE = re.compile(
    r"\s*(?:[-|–—:]\s*(?:compre|buy|pc\s*[-|–—]\s*compre|steam(?:\s+key)?|"
    r"epic(?:\s+games?)?|gog(?:\.com)?|nuuvem|green\s+man\s+gaming|gmg|"
    r"gamersgate|humble(?:\s+bundle)?|ubisoft(?:\s+store)?|prime\s+gaming|"
    r"xbox|microsoft\s+store|rsi)\b).*$",
    re.I,
)
_TITLE_LEADING_JUNK_RE = re.compile(r"^(?:compre|buy)\s+", re.I)
_TITLE_PAREN_JUNK_RE = re.compile(
    r"\s*[\(\[]\s*(?:pc|steam|epic|gog|key|global|latam|br|windows|mac|linux|digital)\s*[\)\]]",
    re.I,
)
_TITLE_TAIL_TAG_RE = re.compile(
    r"\s*[-|–—]\s*(?:pc|mac|linux|windows|digital|global|latam|br|key)\s*$",
    re.I,
)
_SLUG_TAIL_TAG_RE = re.compile(
    r"\s+(?:pc|mac|linux|windows|steam|epic|gog|key|global|latam|br|digital)$",
    re.I,
)
_SLUG_SKIP_PARTS = {
    "product", "products", "item", "game", "games", "store", "buy",
    "app", "sub", "bundle", "p", "br-pt", "pt-br", "en-us", "en", "pt",
}


# ─── DATACLASSES ───
@dataclass
class StoreProfile:
    key: str
    display_name: str
    color: int
    logo_path: Optional[Path]


@dataclass
class GameOffer:
    store_key: str
    url: str
    title: str
    description: str
    image_url: Optional[str] = None
    genres: list[str] = field(default_factory=list)
    mode: str = MODE_PROMO
    currency: str = "BRL"
    initial_price: Optional[Decimal] = None
    final_price: Optional[Decimal] = None
    store_discount_pct: Optional[int] = None
    manual_price_text: Optional[str] = None
    deadline_text: Optional[str] = None
    coupon_code: Optional[str] = None
    coupon_pct: Optional[Decimal] = None
    price_source: str = "none"  # steam_api | scraped | manual | freestuff | none
    warnings: list[str] = field(default_factory=list)


# ─── LOJAS E ÍCONES ───
def _candidate_icon_dirs() -> list[Path]:
    dirs: list[Path] = []
    configured = getattr(_utils, "STORE_LOGOS_PATH", None)
    if configured:
        cfg_path = Path(configured)
        if not cfg_path.is_absolute():
            cfg_path = (PROJECT_ROOT / cfg_path).resolve()
        dirs.append(cfg_path)
    for fallback in (DEFAULT_STORE_ICONS_DIR, LEGACY_STORE_ICONS_DIR):
        if fallback not in dirs:
            dirs.append(fallback)
    return dirs


def get_store_profile(store_key: str) -> StoreProfile:
    key = (store_key or "steam").strip().lower()
    base = DEFAULT_STORES_CONFIG.get(key, DEFAULT_STORES_CONFIG["steam"])
    override = RAW_STORES_CONFIG.get(key, {})

    search_dirs = _candidate_icon_dirs()
    logo_path: Optional[Path] = None
    for directory in search_dirs:
        if not directory.is_dir():
            continue
        for ext in (".png", ".webp", ".jpg", ".jpeg", ".gif"):
            candidate = directory / f"{key}{ext}"
            if candidate.is_file():
                logo_path = candidate
                break
        if logo_path:
            break

    if not logo_path:
        print(f"[GEP] AVISO: ícone não encontrado para loja='{key}' em {[str(d) for d in search_dirs]}")

    return StoreProfile(
        key=key,
        display_name=override.get("name") or base["name"],
        color=override.get("color") if isinstance(override.get("color"), int) else base["color"],
        logo_path=logo_path,
    )


def detect_store(text_or_url: str, *, fallback_text: str = "") -> str:
    combined_url = (text_or_url or "").lower()
    for domain, key in STORE_DOMAINS.items():
        if domain in combined_url:
            return key

    haystack = f"{text_or_url} {fallback_text}".lower()
    for alias, key in STORE_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", haystack):
            return key
    return "steam"


def extract_steam_id(text_or_url: str) -> Tuple[Optional[str], Optional[int]]:
    """Retorna (tipo, id) onde tipo é 'app', 'sub' ou 'bundle'."""
    if not text_or_url:
        return None, None
    m = _STEAM_URL_RE.search(text_or_url)
    if not m:
        return None, None
    return m.group(1).lower(), int(m.group(2))


def is_valid_http_url(url: Optional[str]) -> bool:
    if not url:
        return False
    try:
        parsed = urlparse(url.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


# ─── TEXTO, TÍTULOS, GÊNEROS E DATAS ───
def clean_html_text(text: Optional[str]) -> str:
    if not text:
        return ""
    cleaned = html.unescape(text)
    cleaned = re.sub(r"<br\s*/?>", " ", cleaned, flags=re.I)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def clean_store_title(title: str) -> str:
    cleaned = clean_html_text(title)
    cleaned = _TITLE_LEADING_JUNK_RE.sub("", cleaned)
    cleaned = _TITLE_JUNK_SPLIT_RE.sub("", cleaned)
    cleaned = _TITLE_PAREN_JUNK_RE.sub(" ", cleaned)
    for _ in range(2):
        cleaned = _TITLE_TAIL_TAG_RE.sub("", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip(" -|–—:")


def _clean_steam_page_title(title: str) -> str:
    s = html.unescape(title or "").strip()
    s = re.sub(r"^(?:save\s+\d+%\s+on|economize\s+\d+%\s+em)\s+", "", s, flags=re.I)
    s = re.sub(r"\s+(?:on|no)\s+steam\s*$", "", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip()


def _strict_key(text: str) -> str:
    s = _clean_steam_page_title(text)
    s = s.replace("™", "").replace("®", "").replace("©", "")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = s.lower().replace("&", " and ")
    s = re.sub(r"\bgoty\b", "game of the year", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s.startswith("the ") and len(s.split()) >= 2:
        s = s[4:]
    return s


def is_strict_title_match(query: str, candidate: str) -> bool:
    q = _strict_key(clean_store_title(query))
    c = _strict_key(candidate)
    return bool(q and c and q == c)


def extract_slug_title(url: str) -> Optional[str]:
    parts = [p for p in urlparse(url).path.split("/") if p]
    for seg in reversed(parts):
        if seg.isdigit() or seg.lower() in _SLUG_SKIP_PARTS:
            continue
        raw = re.sub(r"[-_]+", " ", seg).strip()
        raw = clean_store_title(raw)
        for _ in range(2):
            raw = _SLUG_TAIL_TAG_RE.sub("", raw).strip()
        if len(raw) >= 2:
            return raw
    return None


def _extract_meta_content(page_html: str, name: str) -> Optional[str]:
    escaped = re.escape(name)
    m = re.search(
        rf'<meta[^>]+(?:property|name)=["\']{escaped}["\'][^>]+content=["\']([^"\']+)["\']',
        page_html,
        re.I,
    )
    if not m:
        m = re.search(
            rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{escaped}["\']',
            page_html,
            re.I,
        )
    return html.unescape(m.group(1)).strip() if m else None


def safe_codeblock(text: str, max_len: int = 300) -> str:
    cleaned = (text or "").replace("```", "'''").strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3].rstrip() + "..."
    return cleaned


def ensure_3_genres(genres: list[str]) -> list[str]:
    cleaned: list[str] = []
    for g in genres or []:
        g_clean = clean_html_text(g).replace("```", "")
        g_lower = g_clean.lower()
        if not g_clean or g_lower in SKIP_GENRES:
            continue
        if any(skip in g_lower for skip in ("steam achievements", "compat. total", "proezas steam")):
            continue
        if g_lower in GENRE_MAP:
            g_clean = GENRE_MAP[g_lower]
        if g_clean not in cleaned:
            cleaned.append(g_clean)

    main = [g for g in cleaned if any(m in g.lower() for m in MAIN_GENRES)]
    secondary = [g for g in cleaned if g not in main]
    result = main + secondary

    if not result:
        return ["Não informado"]
    return result[:3]


def format_discord_timestamp(ts: int) -> str:
    dt = datetime.fromtimestamp(ts, tz=BR_TZ)
    return dt.strftime("%d/%m/%Y às %H:%M")


def parse_deadline(text: str) -> Optional[str]:
    if not text:
        return None

    m_ts = _DISCORD_TS_RE.search(text)
    if m_ts:
        try:
            return format_discord_timestamp(int(m_ts.group(1)))
        except (ValueError, OSError):
            pass

    m_iso = _ISO_DATE_RE.search(text)
    if m_iso:
        year, month, day = m_iso.group(1), m_iso.group(2), m_iso.group(3)
        return f"{day}/{month}/{year}"

    # FreeStuff em inglês usa MM/DD/YYYY
    m_mdy = _MDY_DATE_RE.search(text)
    if m_mdy:
        a, b, year = int(m_mdy.group(1)), int(m_mdy.group(2)), m_mdy.group(3)
        if a <= 12 and b > 12:
            return f"{b:02d}/{a:02d}/{year}"
        if a > 12 and b <= 12:
            return f"{a:02d}/{b:02d}/{year}"
        lower = text.lower()
        if any(w in lower for w in ("until", "free", "keep", "weekend", "ends")):
            return f"{b:02d}/{a:02d}/{year}"
        return f"{a:02d}/{b:02d}/{year}"

    return None


def detect_free_kind(text: str) -> str:
    lower = (text or "").lower()
    play_markers = (
        "free weekend", "weekend", "fim de semana", "final de semana",
        "play for free", "só para jogar", "so para jogar", "para jogar",
        "gratis para jogar", "grátis para jogar", "trial", "free to play until",
        "play until", "temporário", "temporario",
    )
    if any(marker in lower for marker in play_markers):
        return MODE_FREE_PLAY
    return MODE_FREE_PERMANENT


def normalize_title(title: str) -> str:
    cleaned = clean_store_title(title)
    cleaned = re.sub(r"[^\w\s]", " ", cleaned.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


# ─── PREÇO E CUPOM (DECIMAL) ───
def parse_price_decimal(raw: Any) -> Optional[Decimal]:
    if raw is None:
        return None
    if isinstance(raw, Decimal):
        return raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if raw >= 0 else None
    if isinstance(raw, (int, float)):
        try:
            d = Decimal(str(raw))
            return d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if d >= 0 else None
        except InvalidOperation:
            return None

    text = str(raw).strip()
    if not text:
        return None
    lower = text.lower()
    if lower in ("grátis", "gratis", "free", "gratuito", "0"):
        return Decimal("0.00")

    m = re.search(r"\d[\d.,]*", text)
    if not m:
        return None
    num = m.group(0)

    if "," in num and "." in num:
        if num.rfind(",") > num.rfind("."):
            num = num.replace(".", "").replace(",", ".")
        else:
            num = num.replace(",", "")
    elif "," in num:
        parts = num.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            num = num.replace(",", ".")
        else:
            num = num.replace(",", "")
    elif "." in num:
        parts = num.split(".")
        if not (len(parts) == 2 and len(parts[1]) in (1, 2)):
            num = num.replace(".", "")

    try:
        value = Decimal(num)
        return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if value >= 0 else None
    except InvalidOperation:
        return None


def parse_percent(raw: Optional[str]) -> Optional[Decimal]:
    if not raw:
        return None
    text = str(raw).strip().replace("%", "").replace(",", ".").replace(" ", "")
    try:
        pct = Decimal(text)
    except InvalidOperation:
        return None
    if pct <= 0 or pct > 100:
        return None
    return pct


def format_money(value: Decimal, currency: str = "BRL") -> str:
    formatted = f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    if currency.upper() == "BRL":
        return f"R$ {formatted}"
    if currency.upper() == "USD":
        return f"US$ {formatted}"
    if currency.upper() == "EUR":
        return f"€ {formatted}"
    return f"{currency.upper()} {formatted}"


def compute_coupon_price(
    initial_price: Optional[Decimal],
    final_price: Decimal,
    coupon_pct: Decimal,
) -> tuple[Decimal, int]:
    """Desconto multiplicativo sobre o preço atual da loja."""
    discounted = (
        final_price * (Decimal("100") - coupon_pct) / Decimal("100")
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    if initial_price and initial_price > 0:
        total_pct = int(
            ((initial_price - discounted) / initial_price * Decimal("100")).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
    else:
        total_pct = int(coupon_pct.quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    return discounted, max(0, min(100, total_pct))


def _extract_balanced_json_object(text: str, start_brace: int) -> Optional[str]:
    depth = 0
    in_str = False
    escape = False
    for idx in range(start_brace, len(text)):
        ch = text[idx]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start_brace : idx + 1]
    return None


def _parse_json_ld_offer(page_html: str) -> tuple[Optional[Decimal], str]:
    for match in _LD_JSON_RE.finditer(page_html):
        raw_json = match.group(1).strip()
        if not raw_json:
            continue
        try:
            payload = json.loads(raw_json)
        except Exception:
            continue

        nodes = payload if isinstance(payload, list) else [payload]
        expanded: list[dict] = []
        for node in nodes:
            if isinstance(node, dict):
                expanded.append(node)
                graph = node.get("@graph")
                if isinstance(graph, list):
                    expanded.extend(item for item in graph if isinstance(item, dict))

        for node in expanded:
            offers = node.get("offers")
            if not offers:
                continue
            offer_list = offers if isinstance(offers, list) else [offers]
            for offer in offer_list:
                if not isinstance(offer, dict):
                    continue
                raw_price = offer.get("price")
                if raw_price is None:
                    raw_price = offer.get("lowPrice")
                price = parse_price_decimal(raw_price)
                if price is not None:
                    currency = str(offer.get("priceCurrency") or "BRL").upper()
                    return price, currency
    return None, "BRL"


def _parse_meta_tags(page_html: str) -> dict[str, str]:
    metas: dict[str, str] = {}
    for prop, content in _META_PROP_FIRST_RE.findall(page_html):
        metas[prop.lower()] = html.unescape(content.strip())
    for content, prop in _META_CONTENT_FIRST_RE.findall(page_html):
        metas.setdefault(prop.lower(), html.unescape(content.strip()))
    return metas


def _parse_store_price_from_html(
    page_html: str,
    store_key: str,
    metas: dict[str, str],
) -> tuple[Optional[Decimal], Optional[Decimal], Optional[int], str]:
    """Retorna (initial_price, final_price, discount_pct, currency)."""
    currency = "BRL"

    # 1) Epic JSON embutido (chaves balanceadas)
    if store_key == "epic":
        for marker in ('"totalPrice":{', '"price":{'):
            pos = page_html.find(marker)
            if pos == -1:
                continue
            brace = page_html.find("{", pos)
            raw_obj = _extract_balanced_json_object(page_html, brace)
            if not raw_obj:
                continue
            try:
                obj = json.loads(raw_obj)
            except Exception:
                continue
            cur = str(obj.get("currencyCode") or "BRL").upper()
            orig = obj.get("originalPrice")
            disc = obj.get("discountPrice")
            if disc is None:
                disc = obj.get("finalPrice")
            if isinstance(disc, (int, float)):
                final_d = (Decimal(str(disc)) / Decimal("100")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                init_d = (
                    (Decimal(str(orig)) / Decimal("100")).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    if isinstance(orig, (int, float)) and orig > disc
                    else None
                )
                pct = None
                if init_d and init_d > 0:
                    pct = int(
                        ((init_d - final_d) / init_d * Decimal("100")).quantize(
                            Decimal("1"), ROUND_HALF_UP
                        )
                    )
                elif isinstance(obj.get("discountPercentage"), (int, float)):
                    pct = int(obj["discountPercentage"])
                return init_d, final_d, pct, cur

    # 2) JSON-LD (mais confiável em Nuuvem, GOG, GMG, etc.)
    ld_price, ld_currency = _parse_json_ld_offer(page_html)
    if ld_price is not None:
        discount_pct = None
        m_off = _OFF_PCT_RE.search(page_html)
        if m_off:
            val = m_off.group(1) or m_off.group(2)
            discount_pct = int(val) if val else None
        return None, ld_price, discount_pct, ld_currency

    # 3) Meta tags OpenGraph / Schema de produto
    meta_price = metas.get("product:price:amount") or metas.get("og:price:amount")
    if meta_price:
        p = parse_price_decimal(meta_price)
        if p is not None:
            cur = (
                metas.get("product:price:currency")
                or metas.get("og:price:currency")
                or "BRL"
            ).upper()
            return None, p, None, cur

    # 4) Fallback leve específico por loja
    patterns_by_store = {
        "nuuvem": [
            r'data-price=["\']([^"\']+)["\']',
            r'class=["\'][^"\']*product-price[^"\']*["\'][^>]*>([^<]+)<',
        ],
        "gamersgate": [r'class=["\'][^"\']*current-price[^"\']*["\'][^>]*>([^<]+)<'],
        "gmg": [r'data-product-price=["\']([^"\']+)["\']'],
    }
    for pat in patterns_by_store.get(store_key, []):
        m = re.search(pat, page_html, re.I)
        if m:
            p = parse_price_decimal(m.group(1))
            if p is not None:
                m_off = _OFF_PCT_RE.search(page_html)
                pct = int(m_off.group(1) or m_off.group(2)) if m_off else None
                return None, p, pct, currency

    # 5) Último recurso: primeiro valor em R$
    m_brl = _BRL_RE.search(page_html)
    if m_brl:
        p = parse_price_decimal(m_brl.group(1))
        if p is not None:
            m_off = _OFF_PCT_RE.search(page_html)
            pct = int(m_off.group(1) or m_off.group(2)) if m_off else None
            return None, p, pct, "BRL"

    return None, None, None, currency


# ─── CLIENTE HTTP (STEAM + LEITURA LEVE + TRADUÇÃO EM CASCATA) ───
class GepClient:
    def __init__(self) -> None:
        self._session: Optional[aiohttp.ClientSession] = None
        self._translation_cache: dict[str, str] = {}

    async def get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers=DEFAULT_HEADERS,
                timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT),
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _http_get_text(self, url: str, *, cookies: Optional[dict] = None) -> Optional[str]:
        session = await self.get_session()
        try:
            async with session.get(
                url,
                headers=DEFAULT_HEADERS,
                cookies=cookies,
                timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT),
            ) as resp:
                if resp.status != 200:
                    return None
                return await resp.text(errors="ignore")
        except Exception as e:
            print(f"[GEP] Erro HTTP em {url}: {e}")
            return None

    async def _http_get_json(self, url: str) -> Optional[dict]:
        raw = await self._http_get_text(url)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return None

    async def fetch_steam_app(self, appid: Union[int, str]) -> Optional[dict[str, Any]]:
        appid_str = str(appid).strip()
        url = f"https://store.steampowered.com/api/appdetails?appids={appid_str}&l=brazilian&cc=br"
        data = await self._http_get_json(url)
        if not data:
            return None

        entry = data.get(appid_str, {})
        if not entry.get("success"):
            return None

        game = entry.get("data") or {}
        is_free = bool(game.get("is_free", False))
        po = game.get("price_overview") if not is_free else None

        initial_price: Optional[Decimal] = None
        final_price: Optional[Decimal] = None
        discount_pct: Optional[int] = None
        currency = "BRL"

        if is_free:
            final_price = Decimal("0.00")
            discount_pct = 0
        elif isinstance(po, dict):
            currency = str(po.get("currency") or "BRL").upper()
            final_cents = po.get("final")
            initial_cents = po.get("initial")
            discount_pct = _safe_int(po.get("discount_percent"), 0)

            if isinstance(initial_cents, (int, float)) and initial_cents > 0 and discount_pct > 0:
                initial_price = (Decimal(str(initial_cents)) / Decimal("100")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )

            if isinstance(final_cents, (int, float)):
                final_price = (Decimal(str(final_cents)) / Decimal("100")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            elif po.get("final_formatted"):
                final_price = parse_price_decimal(po.get("final_formatted"))

            # Proteção caso a Steam devolva final=0 com desconto < 100%
            if (
                final_price == Decimal("0.00")
                and discount_pct < 100
                and isinstance(initial_cents, (int, float))
                and initial_cents > 0
            ):
                parsed_fmt = parse_price_decimal(po.get("final_formatted"))
                if parsed_fmt and parsed_fmt > Decimal("0.00"):
                    final_price = parsed_fmt
                else:
                    base_init = (Decimal(str(initial_cents)) / Decimal("100")).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    final_price = (
                        base_init * (Decimal("100") - Decimal(discount_pct)) / Decimal("100")
                    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        print(
            f"[GEP] Steam ({appid_str}): is_free={is_free} po={po} -> "
            f"init={initial_price} final={final_price} disc={discount_pct}%"
        )

        desc = clean_html_text(game.get("short_description"))
        genres = [
            g["description"]
            for g in game.get("genres", [])
            if isinstance(g, dict) and g.get("description")
        ]

        return {
            "appid": int(appid_str) if appid_str.isdigit() else appid_str,
            "title": clean_html_text(game.get("name")) or "Jogo",
            "description": desc,
            "image": game.get("header_image") or None,
            "genres": genres,
            "is_free": is_free,
            "initial_price": initial_price,
            "final_price": final_price,
            "discount_pct": discount_pct,
            "currency": currency,
        }

    async def fetch_steam_package(self, package_id: Union[int, str]) -> Optional[dict[str, Any]]:
        pkg_str = str(package_id).strip()
        url = f"https://store.steampowered.com/api/packagedetails?packageids={pkg_str}&l=brazilian&cc=br"
        payload = await self._http_get_json(url)
        entry = (payload or {}).get(pkg_str)
        if not entry or not entry.get("success") or not isinstance(entry.get("data"), dict):
            return None

        data = entry["data"]
        title = _clean_steam_page_title(data.get("name") or "")
        image = data.get("header_image") or data.get("page_image") or data.get("small_logo")
        if not is_valid_http_url(image):
            image = None
        apps = data.get("apps") or []

        genres: list[str] = []
        first_desc: Optional[str] = None
        for app in apps[:3]:
            app_id = app.get("id")
            if not app_id:
                continue
            app_data = await self.fetch_steam_app(app_id)
            if not app_data:
                continue
            if not first_desc and app_data.get("description"):
                first_desc = app_data["description"]
            if not image and is_valid_http_url(app_data.get("image")):
                image = app_data["image"]
            for g in app_data.get("genres") or []:
                if g not in genres:
                    genres.append(g)
            if len(genres) >= 3 and first_desc and image:
                break

        if len(apps) >= 2:
            names = [str(a.get("name", "")).strip() for a in apps if a.get("name")][:6]
            desc = "Pacote na Steam com: " + ", ".join(names) + ("…" if len(apps) > 6 else ".")
        else:
            desc = first_desc or "Sem descrição disponível na Steam."

        price = data.get("price") if isinstance(data.get("price"), dict) else None
        currency = str((price or {}).get("currency") or "BRL").upper()
        initial_price: Optional[Decimal] = None
        final_price: Optional[Decimal] = None
        discount_pct = 0
        if price:
            discount_pct = _safe_int(price.get("discount_percent"), 0)
            init_c = price.get("initial")
            fin_c = price.get("final")
            if isinstance(init_c, (int, float)) and init_c > 0 and discount_pct > 0:
                initial_price = (Decimal(str(init_c)) / Decimal("100")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            if isinstance(fin_c, (int, float)):
                final_price = (Decimal(str(fin_c)) / Decimal("100")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )

        return {
            "title": title or "Pacote",
            "description": desc,
            "image": image,
            "genres": genres[:3],
            "is_free": final_price == Decimal("0.00") if final_price is not None else False,
            "currency": currency,
            "initial_price": initial_price,
            "final_price": final_price,
            "discount_pct": discount_pct,
        }

    async def fetch_steam_bundle(self, bundle_id: Union[int, str]) -> Optional[dict[str, Any]]:
        b_str = str(bundle_id).strip()
        url = f"https://store.steampowered.com/bundle/{b_str}/?l=brazilian&cc=br"
        cookies = {
            "birthtime": "568022401",
            "lastagecheckage": "1-January-1988",
            "wants_mature_content": "1",
        }
        page_html = await self._http_get_text(url, cookies=cookies)
        if not page_html:
            return None

        raw_title = _extract_meta_content(page_html, "og:title")
        if not raw_title:
            return None
        title = _clean_steam_page_title(raw_title)
        image = _extract_meta_content(page_html, "og:image")
        if not is_valid_http_url(image):
            image = None
        desc = _extract_meta_content(page_html, "og:description")

        seen: set[str] = set()
        app_ids: list[str] = []
        for raw_ids in re.findall(r'data-ds-appid="([\d,]+)"', page_html):
            for aid in raw_ids.split(","):
                aid = aid.strip()
                if aid and aid not in seen:
                    seen.add(aid)
                    app_ids.append(aid)
                if len(app_ids) >= 3:
                    break
            if len(app_ids) >= 3:
                break

        genres: list[str] = []
        for aid in app_ids:
            app_data = await self.fetch_steam_app(aid)
            if not app_data:
                continue
            if not desc and app_data.get("description"):
                desc = app_data["description"]
            if not image and is_valid_http_url(app_data.get("image")):
                image = app_data["image"]
            for g in app_data.get("genres") or []:
                if g not in genres:
                    genres.append(g)
            if len(genres) >= 3 and desc and image:
                break

        return {
            "title": title,
            "description": desc or "Sem descrição disponível na Steam.",
            "image": image,
            "genres": genres[:3],
            "is_free": False,
            "currency": "BRL",
            "initial_price": None,
            "final_price": None,
            "discount_pct": 0,
        }

    async def fetch_steam_by_id(self, kind: str, steam_id: Union[int, str]) -> Optional[dict[str, Any]]:
        if kind == "app":
            return await self.fetch_steam_app(steam_id)
        if kind == "sub":
            return await self.fetch_steam_package(steam_id)
        if kind == "bundle":
            return await self.fetch_steam_bundle(steam_id)
        return None

    async def search_steam_app(self, title: str, min_ratio: float = 0.72) -> Optional[dict[str, Any]]:
        """Busca tolerante usada pelo free_games.py (FreeStuff)."""
        norm_target = normalize_title(title)
        if len(norm_target) < 3:
            return None

        session = await self.get_session()
        url = "https://store.steampowered.com/api/storesearch/"
        params = {"term": norm_target[:60], "l": "brazilian", "cc": "br"}
        try:
            async with session.get(url, params=params) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
        except Exception as e:
            print(f"[GEP] Erro Steam storesearch ('{title}'): {e}")
            return None

        best_id: Optional[int] = None
        best_ratio = 0.0
        for item in data.get("items", [])[:5]:
            cand_norm = normalize_title(item.get("name", ""))
            if not cand_norm:
                continue
            ratio = difflib.SequenceMatcher(None, norm_target, cand_norm).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_id = item.get("id")

        if best_id and best_ratio >= min_ratio:
            return await self.fetch_steam_app(int(best_id))
        return None

    async def search_steam_strict(self, candidates: list[str]) -> Optional[dict[str, Any]]:
        """Busca exata na Steam (app, sub e bundle) para promo.py — evita jogo errado."""
        cleaned_terms: list[str] = []
        seen_keys: set[str] = set()
        for raw in candidates:
            term = clean_store_title(raw)
            key = _strict_key(term)
            if term and key and key not in seen_keys:
                seen_keys.add(key)
                cleaned_terms.append(term)

        for term in cleaned_terms:
            # 1) Busca JSON rápida (/app/)
            api_url = (
                f"https://store.steampowered.com/api/storesearch/"
                f"?term={quote_plus(term)}&l=brazilian&cc=br"
            )
            data = await self._http_get_json(api_url)
            for item in (data or {}).get("items") or []:
                name = str(item.get("name") or "")
                if is_strict_title_match(term, name):
                    res = await self.fetch_steam_app(item["id"])
                    if res and is_strict_title_match(term, res.get("title", "")):
                        return res

            # 2) Autocomplete leve da Steam (encontra também /sub/ e /bundle/)
            suggest_url = (
                f"https://store.steampowered.com/search/suggest"
                f"?term={quote_plus(term)}&cc=BR&realm=1&l=brazilian"
            )
            html_snip = await self._http_get_text(suggest_url)
            if not html_snip:
                continue

            for block in re.findall(
                r'<a\b[^>]*class="[^"]*\bmatch\b[^"]*"[^>]*>.*?</a>',
                html_snip,
                re.S,
            ):
                m_name = re.search(r'class="match_name"[^>]*>(.*?)</div>', block, re.S)
                m_href = re.search(r'href="([^"]+)"', block)
                if not m_name or not m_href:
                    continue
                cand_name = html.unescape(re.sub(r"<[^>]+>", "", m_name.group(1))).strip()
                if not is_strict_title_match(term, cand_name):
                    continue
                href = html.unescape(m_href.group(1))
                m_id = re.search(r"/(app|sub|bundle)/(\d+)", href)
                if not m_id:
                    continue
                res = await self.fetch_steam_by_id(m_id.group(1), m_id.group(2))
                if res and is_strict_title_match(term, res.get("title", "")):
                    return res

        return None

    async def fetch_store_page(self, url: str, store_key: str) -> dict[str, Any]:
        """Único GET na loja externa: extrai título limpo (para busca) e preço."""
        result: dict[str, Any] = {
            "og_title": None,
            "og_desc": None,
            "og_image": None,
            "initial_price": None,
            "final_price": None,
            "discount_pct": None,
            "currency": "BRL",
        }
        if not is_valid_http_url(url) or store_key == "steam":
            return result

        session = await self.get_session()
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    return result
                page_html = await resp.text(errors="ignore")
        except Exception as e:
            print(f"[GEP] Falha ao ler página {store_key}: {e}")
            return result

        metas = _parse_meta_tags(page_html)
        og_title = metas.get("og:title") or metas.get("twitter:title")
        if not og_title:
            m_title = _TITLE_TAG_RE.search(page_html)
            if m_title:
                og_title = clean_html_text(m_title.group(1))

        cleaned_title = clean_store_title(og_title) if og_title else ""
        og_desc = clean_html_text(metas.get("og:description") or metas.get("description"))
        og_image = metas.get("og:image") or metas.get("twitter:image")

        init_p, final_p, disc_pct, cur = _parse_store_price_from_html(page_html, store_key, metas)
        result.update(
            {
                "og_title": cleaned_title or None,
                "og_desc": og_desc or None,
                "og_image": og_image if is_valid_http_url(og_image) else None,
                "initial_price": init_p,
                "final_price": final_p,
                "discount_pct": disc_pct,
                "currency": cur,
            }
        )
        return result

    # ─── TRADUÇÃO EM CASCATA ───
    @staticmethod
    def _needs_translation(text: str) -> bool:
        if not text or len(text.strip()) < 12:
            return False
        if re.search(r"[ãõçêâôáéíóúà]", text, re.I):
            return False
        words = re.findall(r"[a-zA-ZÀ-ÿ]+", text.lower())
        en_hits = sum(1 for w in words if w in EN_STOPWORDS)
        pt_hits = sum(1 for w in words if w in PT_STOPWORDS)
        return en_hits >= 2 and en_hits > pt_hits

    @staticmethod
    def _mask_title(text: str, game_title: str) -> tuple[str, dict[str, str]]:
        placeholders: dict[str, str] = {}
        masked = text
        terms: list[str] = []

        if game_title and len(game_title.strip()) >= 3:
            terms.append(game_title.strip())
            if ":" in game_title:
                prefix = game_title.split(":", 1)[0].strip()
                if len(prefix) >= 4:
                    terms.append(prefix)

        for term in sorted(set(terms), key=len, reverse=True):
            pat = re.compile(re.escape(term), re.I)

            def _repl(match: re.Match) -> str:
                token = f"ZXGAME{len(placeholders)}ZX"
                placeholders[token] = match.group(0)
                return token

            masked = pat.sub(_repl, masked)
        return masked, placeholders

    @staticmethod
    def _unmask_title(text: str, placeholders: dict[str, str]) -> str:
        result = text
        for token, original in placeholders.items():
            num = token[6:-2]
            pat = re.compile(rf"Z\s*X\s*G\s*A\s*M\s*E\s*{num}\s*Z\s*X", re.I)
            result = pat.sub(lambda _: original, result)
        return result

    async def _translate_google_http(self, text: str) -> Optional[str]:
        session = await self.get_session()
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
            async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
            if not isinstance(data, list) or not data or not isinstance(data[0], list):
                return None
            detected_lang = str(data[2]).lower() if len(data) > 2 and data[2] else ""
            if detected_lang.startswith("pt"):
                return text
            translated = "".join(chunk[0] for chunk in data[0] if chunk and chunk[0])
            return translated.strip() or None
        except Exception as e:
            print(f"[GEP] Google Translate HTTP falhou: {e}")
            return None

    async def _translate_mymemory(self, text: str) -> Optional[str]:
        words = text.split(" ")
        chunks: list[str] = []
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if len(candidate.encode("utf-8")) <= 480:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                current = word
        if current:
            chunks.append(current)

        session = await self.get_session()
        translated_parts: list[str] = []
        try:
            for chunk in chunks[:3]:
                if len(chunk.encode("utf-8")) > 480:
                    chunk = chunk.encode("utf-8")[:480].decode("utf-8", errors="ignore")
                params = {"q": chunk, "langpair": "en|pt-BR"}
                async with session.get(
                    "https://api.mymemory.translated.net/get",
                    params=params,
                    timeout=aiohttp.ClientTimeout(total=8),
                ) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.json()
                part = (data.get("responseData") or {}).get("translatedText")
                if not part:
                    return None
                translated_parts.append(html.unescape(part).strip())
            return " ".join(translated_parts).strip() or None
        except Exception as e:
            print(f"[GEP] MyMemory falhou: {e}")
            return None

    async def _translate_gemini(self, text: str, game_title: str) -> Optional[str]:
        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not api_key:
            return None
        model_name = os.getenv("FREE_GAMES_GEMINI_MODEL", "gemini-3.5-flash-lite")

        def _sync_call() -> Optional[str]:
            try:
                from google import genai  # lazy import para economizar RAM
            except ImportError:
                return None
            client = genai.Client(api_key=api_key)
            prompt = (
                "Traduza a descrição de jogo abaixo para português do Brasil de forma natural e concisa. "
                f"Mantenha o nome do jogo '{game_title}' e outros nomes próprios sem traduzir. "
                "Responda apenas com o texto traduzido:\n\n"
                f"{text}"
            )
            resp = client.models.generate_content(model=model_name, contents=prompt)
            return (resp.text or "").strip() or None

        try:
            return await asyncio.to_thread(_sync_call)
        except Exception as e:
            print(f"[GEP] Gemini fallback falhou: {e}")
            return None

    async def translate_pt_br(self, text: str, game_title: str = "") -> str:
        clean = clean_html_text(text)
        if not clean or not self._needs_translation(clean):
            return clean

        cache_key = f"{game_title[:40]}::{clean[:120]}"
        if cache_key in self._translation_cache:
            return self._translation_cache[cache_key]

        masked, placeholders = self._mask_title(clean, game_title)

        translated = await self._translate_google_http(masked)
        if not translated:
            translated = await self._translate_mymemory(masked)
        if not translated:
            gem = await self._translate_gemini(clean, game_title)
            if gem:
                translated = gem
                placeholders = {}

        if translated:
            final_text = self._unmask_title(translated, placeholders)
            if len(self._translation_cache) > 100:
                self._translation_cache.clear()
            self._translation_cache[cache_key] = final_text
            return final_text

        return clean


# ─── FORMATAÇÃO DO PREÇO E EMBED ───
def format_price_block(offer: GameOffer) -> tuple[str, Optional[str]]:
    """Retorna (texto_campo_preco, aviso_opcional)."""
    warning: Optional[str] = None
    deadline_suffix = f" até {offer.deadline_text}" if offer.deadline_text else ""

    if offer.mode in (MODE_FREE_PLAY, MODE_FREE_PERMANENT):
        msgs: list[str] = []
        if offer.final_price is not None and offer.final_price > Decimal("0.00"):
            msgs.append(
                f"A loja informou preço pago ({format_money(offer.final_price, offer.currency)}), "
                "mas o destino está como Gratuito."
            )
        if offer.coupon_code:
            msgs.append("Jogo gratuito — cálculo de cupom ignorado.")
        warning = " | ".join(msgs) if msgs else None

        if offer.mode == MODE_FREE_PLAY:
            return f"```fix\nGratuito para JOGAR{deadline_suffix}.\n```", warning

        lines = []
        if offer.initial_price and offer.initial_price > 0:
            lines.append(f"- De {format_money(offer.initial_price, offer.currency)}")
        lines.append(f"+ Gratuito para resgate PERMANENTE{deadline_suffix}.")
        return "```diff\n" + "\n".join(lines) + "\n```", warning

    # MODE_PROMO
    lines = []
    if offer.final_price is not None:
        base_final = offer.final_price
        if offer.coupon_pct is not None and base_final > 0:
            after_coupon, total_pct = compute_coupon_price(
                offer.initial_price, base_final, offer.coupon_pct
            )
            if offer.initial_price and offer.initial_price > base_final:
                store_pct = offer.store_discount_pct or int(
                    ((offer.initial_price - base_final) / offer.initial_price * Decimal("100")).quantize(
                        Decimal("1"), ROUND_HALF_UP
                    )
                )
                lines.append(
                    f"- De {format_money(offer.initial_price, offer.currency)} "
                    f"(loja: {format_money(base_final, offer.currency)}, {store_pct}% OFF)"
                )
            else:
                lines.append(f"- De {format_money(base_final, offer.currency)}")

            if after_coupon == 0:
                lines.append("+ Grátis com cupom (100% OFF)")
            else:
                suffix = f" ({total_pct}% OFF total)" if offer.initial_price else f" ({total_pct}% OFF)"
                lines.append(f"+ {format_money(after_coupon, offer.currency)} com cupom{suffix}")
        else:
            if offer.initial_price and offer.initial_price > base_final:
                pct = offer.store_discount_pct or int(
                    ((offer.initial_price - base_final) / offer.initial_price * Decimal("100")).quantize(
                        Decimal("1"), ROUND_HALF_UP
                    )
                )
                lines.append(f"- De {format_money(offer.initial_price, offer.currency)}")
                lines.append(f"+ {format_money(base_final, offer.currency)} ({pct}% OFF)")
            elif offer.store_discount_pct and offer.store_discount_pct > 0:
                lines.append(
                    f"+ {format_money(base_final, offer.currency)} ({offer.store_discount_pct}% OFF)"
                )
            else:
                lines.append(f"+ {format_money(base_final, offer.currency)}")
    elif offer.manual_price_text:
        lines.append(f"+ {offer.manual_price_text}")
    else:
        lines.append("+ Consultar no site")

    if offer.deadline_text:
        lines.append(f"+ Oferta válida até {offer.deadline_text}")

    return "```diff\n" + "\n".join(lines) + "\n```", warning


def build_offer_embed(store: StoreProfile, offer: GameOffer) -> tuple[discord.Embed, Optional[Path], Optional[str], list[str]]:
    """Monta embed padrão do Override e retorna (embed, logo_path, attachment_name, avisos)."""
    if offer.mode == MODE_FREE_PERMANENT:
        color = COLOR_FREE_PERMANENT
    elif offer.mode == MODE_FREE_PLAY:
        color = COLOR_FREE_PLAY
    else:
        color = store.color

    embed_url = offer.url if is_valid_http_url(offer.url) else "https://store.steampowered.com"
    embed = discord.Embed(
        title=(offer.title or "Jogo")[:250],
        url=embed_url,
        color=color,
    )

    desc = safe_codeblock(offer.description or "Clique no link para ver mais detalhes.", max_len=320)
    embed.add_field(name="📝 DESCRIÇÃO:", value=f"```{desc}```", inline=False)

    genres = ensure_3_genres(offer.genres)
    genres_text = "\n".join(f"• {g}" for g in genres)
    embed.add_field(name="🎮 GÊNERO:", value=f"```{safe_codeblock(genres_text, 200)}```", inline=False)

    price_block, price_warning = format_price_block(offer)
    embed.add_field(name="💰 PREÇO:", value=price_block, inline=False)

    warnings = list(offer.warnings)
    if price_warning and price_warning not in warnings:
        warnings.append(price_warning)

    if offer.coupon_code and offer.mode == MODE_PROMO:
        coupon_text = safe_codeblock(offer.coupon_code, 80)
        if offer.coupon_pct is not None:
            pct_str = f"{offer.coupon_pct.normalize():f}".replace(".", ",")
            coupon_text += f" ({pct_str}% OFF)"
        embed.add_field(name="🎟️ CUPOM:", value=f"```{coupon_text}```", inline=False)

    if is_valid_http_url(offer.image_url):
        embed.set_image(url=offer.image_url)

    attachment_name: Optional[str] = None
    logo_path = store.logo_path
    if logo_path and logo_path.is_file():
        attachment_name = f"{store.key.lower()}-logo{logo_path.suffix.lower()}"
        embed.set_thumbnail(url=f"attachment://{attachment_name}")

    return embed, logo_path, attachment_name, warnings


# ─── CONFIGURAÇÃO / PERMISSÕES / BROADCAST MULTI-GUILD ───
def get_free_games_channel_id(cfg: dict) -> int:
    return _safe_int(
        cfg.get("free_games_channel")
        or cfg.get("free_games_channel_id")
        or cfg.get("games_channel")
    )


def get_free_games_role_id(cfg: dict) -> int:
    return _safe_int(cfg.get("free_games_role") or cfg.get("free_games_role_id"))


def is_guild_promo_eligible(guild_id: int, cfg: dict) -> bool:
    """Reaproveita is_premium (0 = grátis, 1 = padrão, 2 = aberto/amigos)."""
    if _safe_int(cfg.get("is_premium")) in (1, 2):
        return True
    if GUILD_ID and int(guild_id) == int(GUILD_ID):
        return True
    return False


def get_promo_channel_id(guild_id: int, cfg: dict) -> int:
    cid = _safe_int(cfg.get("promo_channel") or cfg.get("promo_channel_id"))
    if cid:
        return cid
    if GUILD_ID and int(guild_id) == int(GUILD_ID) and PROMO_CHANNEL_ID:
        return PROMO_CHANNEL_ID
    return 0


def get_promo_role_id(guild_id: int, cfg: dict) -> int:
    rid = _safe_int(cfg.get("promo_role") or cfg.get("promo_role_id"))
    if rid:
        return rid
    if GUILD_ID and int(guild_id) == int(GUILD_ID) and PROMO_PING_ROLE_ID:
        return PROMO_PING_ROLE_ID
    return 0


def save_guild_channel(guild_id: int, preferred_key: str, fallback_key: str, value: Optional[int]) -> str:
    """Salva em preferred_key; se o SQLite antigo ainda usar _id, faz fallback."""
    if not HAS_GUILD_MANAGER:
        raise RuntimeError("guild_manager não disponível.")
    try:
        update_guild_setting(guild_id, preferred_key, value)
        return preferred_key
    except sqlite3.OperationalError:
        update_guild_setting(guild_id, fallback_key, value)
        return fallback_key


def can_manage_guild_config(interaction: discord.Interaction) -> bool:
    """Permite Dono do bot, Admin nativo, Dono do servidor ou admin_role do guild_config."""
    if OWNER_ID and interaction.user.id == OWNER_ID:
        return True
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return False
    if interaction.user.id == interaction.guild.owner_id:
        return True
    if interaction.user.guild_permissions.administrator:
        return True
    cfg = get_guild_config(interaction.guild.id)
    admin_role_raw = cfg.get("admin_role") or cfg.get("admin_role_id")
    if admin_role_raw:
        allowed_ids = {_safe_int(x) for x in str(admin_role_raw).split(",") if _safe_int(x)}
        if any(role.id in allowed_ids for role in interaction.user.roles):
            return True
    return False


def missing_send_permissions(channel: discord.abc.GuildChannel, guild: discord.Guild) -> list[str]:
    me = guild.me
    if not me:
        return []
    perms = channel.permissions_for(me)
    needed = {
        "Ver Canal": perms.view_channel,
        "Enviar Mensagens": perms.send_messages,
        "Inserir Links/Embeds": perms.embed_links,
        "Anexar Arquivos": perms.attach_files,
    }
    return [label for label, ok in needed.items() if not ok]


def count_eligible_targets(bot: discord.Client, mode: str) -> int:
    count = 0
    for guild in bot.guilds:
        cfg = get_guild_config(guild.id)
        if mode == MODE_PROMO:
            if not is_guild_promo_eligible(guild.id, cfg):
                continue
            if get_promo_channel_id(guild.id, cfg):
                count += 1
        else:
            if get_free_games_channel_id(cfg):
                count += 1
    return count


async def broadcast_offer(
    bot: discord.Client,
    store: StoreProfile,
    offer: GameOffer,
) -> tuple[int, int, int, list[str]]:
    """
    Dispara o embed para todos os servidores elegíveis.
    Retorna (enviados, ignorados_sem_permissao, falhas, linhas_de_log).
    """
    embed, logo_path, attachment_name, _ = build_offer_embed(store, offer)
    is_promo = offer.mode == MODE_PROMO

    sent = 0
    skipped = 0
    failed = 0
    logs: list[str] = []

    for guild in bot.guilds:
        cfg = get_guild_config(guild.id)

        if is_promo:
            if not is_guild_promo_eligible(guild.id, cfg):
                continue
            channel_id = get_promo_channel_id(guild.id, cfg)
            role_id = get_promo_role_id(guild.id, cfg)
            content = f"🔔 Promoção na **{store.display_name}**"
        else:
            channel_id = get_free_games_channel_id(cfg)
            role_id = get_free_games_role_id(cfg)
            content = f"🎮 Jogo gratuito na **{store.display_name}**"

        if not channel_id:
            continue

        if role_id:
            content += f" <@&{role_id}>"

        try:
            channel = guild.get_channel(channel_id)
            if not channel:
                channel = await bot.fetch_channel(channel_id)
        except Exception as e:
            failed += 1
            logs.append(f"❌ {guild.name}: canal `{channel_id}` inacessível ({e})")
            continue

        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            skipped += 1
            logs.append(f"⚠️ {guild.name}: destino `{channel_id}` não é canal de texto.")
            continue

        missing = missing_send_permissions(channel, guild)
        if missing:
            skipped += 1
            logs.append(f"⚠️ {guild.name} (#{channel.name}): faltando {', '.join(missing)}")
            continue

        try:
            if logo_path and attachment_name:
                # Novo File a cada servidor (evita stream fechado no 2º envio)
                file = discord.File(logo_path, filename=attachment_name)
                await channel.send(content=content, embed=embed, file=file)
            else:
                await channel.send(content=content, embed=embed)
            sent += 1
            logs.append(f"✅ {guild.name} (#{channel.name})")
        except Exception as e:
            failed += 1
            logs.append(f"❌ {guild.name} (#{channel.name}): {e}")

    return sent, skipped, failed, logs