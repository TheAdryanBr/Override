# utils.py
import time
import discord

# ─────────────────────────────
# IDs (CENTRALIZADOS AQUI)
#   • .env fica SÓ pra segredos (DISCORD_TOKEN etc.)
# ─────────────────────────────

# ─── SERVIDOR PRINCIPAL ───
GUILD_ID = 1505443876582854818
TEST_GUILD = discord.Object(id=1505443876582854818)

# ─── OWNER / CARGOS BASE ───
OWNER_ID = 1202652590677041232
ADMIN_ROLE_ID = 1505470975758565467
MEMBER_ROLE_ID = 1505473777952358441
BOT_ROLE_ID = 1505475030757150772

# ─── CANAIS PRINCIPAIS ───
CHANNEL_MAIN = 1505626679203332117

# ─── WELCOME ───
WELCOME_CHANNEL_ID = 1505490844512157737
WELCOME_LOG_CHANNEL_ID = 0
WELCOME_RULES_CHANNEL_ID = 1505491227150127115
WELCOME_SUGGEST_CHANNEL_ID = 1505620340934709258

# ─── DENÚNCIAS ───
REPORT_CHANNEL_ID = 1505839070113304658

# ─── BOOSTERS ───
BOOSTER_RANK_CHANNEL_ID = 1505628527469396042
CUSTOM_BOOSTER_ROLE_ID = 1506054300001108078
BOOSTER_ROLE_ID = 1506054300001108078

# ─── PLATAFORMAS / MONITORAMENTO ───
PLATFORM_LIVE_CHANNEL_ID = 1505624150428094715
PLATFORM_PING_ROLE_ID = 1505477232385069108
TIKTOK_USERNAME = "theadryanbr"

# ─── PROMOÇÕES ───
PROMO_CHANNEL_ID = 1505783912629276712
PROMO_PING_ROLE_ID = 1505477379957588029
STORE_CONFIG_CHANNEL_ID = 0  # Substituir quando criar

# ─── APRESENTAÇÃO ───
APRESENTA_CHANNEL_ID = 1505626638451478589

# ─── ORIGEM/DESTINO (Reutilizável por qualquer cog) ───
# Servidor/canal/bot de onde o Override coleta dados externos
SOURCE_GUILD_ID = 1507230027341631568
SOURCE_CHANNEL_ID = 1507230028293734543
SOURCE_BOT_ID = 672822334641537041
DEST_CHANNEL_ID = 1505783876230971503

# ─── FREE GAMES (configuração específica do cog) ───
FREE_GAMES_PING_ROLE_ID = 1505477318850646128
FREE_GAMES_CACHE_HOURS = 6
FREE_GAMES_TIMEOUT = 15
FREE_GAMES_DATA_PATH = "data/gep/gratuitos"

# ─── VOICE ROOMS ───
CANAL_FIXO_CONFIG = {
    1505832996425699398: {"categoria_id": 1505832911545434202, "prefixo_nome": "🎧〢𝐋𝐨𝐛𝐛𝐲〢"},
    1505833404602519572: {"categoria_id": 1505833329423941723, "prefixo_nome": "🎧〢𝐋𝐨𝐛𝐛𝐲〢"},
    1505835514547404980: {"categoria_id": 1505833497057693827, "prefixo_nome": "♨〢𝐉𝐚𝐯𝐚〢"},
    1505835664715939892: {"categoria_id": 1505833497057693827, "prefixo_nome": "🪨〢𝐁𝐞𝐝𝐫𝐨𝐜𝐤〢"},
    1506200163990114404: {"categoria_id": 1506200092229632073, "prefixo_nome": "🎧〢𝐋𝐨𝐛𝐛𝐲〢"},
    1505835965497741322: {"categoria_id": 1505835632034058280, "prefixo_nome": "👥〢𝐃𝐮𝐨〢"},
    1505836025992450098: {"categoria_id": 1505835632034058280, "prefixo_nome": "👥〢𝐓𝐫𝐢𝐨〢"},
    1505836070388895784: {"categoria_id": 1505835632034058280, "prefixo_nome": "👥〢𝐓𝐞𝐚𝐦〢"},
    1505836213322649730: {"categoria_id": 1505836161061355681, "prefixo_nome": "👥〢𝐃𝐮𝐨〢"},
    1505836316842266625: {"categoria_id": 1505836161061355681, "prefixo_nome": "👥〢𝐓𝐫𝐢𝐨〢"},
    1505836362023047168: {"categoria_id": 1505836161061355681, "prefixo_nome": "👥〢𝐒𝐪𝐮𝐚𝐝〢"},
    1505836426162339890: {"categoria_id": 1505836396265607289, "prefixo_nome": "👥〢𝐃𝐮𝐨〢"},
    1505836453383372910: {"categoria_id": 1505836396265607289, "prefixo_nome": "👥〢𝐓𝐫𝐢𝐨〢"},
    1505836484991651891: {"categoria_id": 1505836396265607289, "prefixo_nome": "👥〢𝐒𝐪𝐮𝐚𝐝〢"},
}

# ─── FÓRUNS (Detector de Duplicatas) ───
FORUM_ANIME_ID = 1505799011502919760
FORUM_JOGOS_ID = 1505799224812634223
FORUM_FILMES_ID = 1505799105320980599
FORUM_SERIES_ID = 1505799064434774096
FORUM_MUSICAS_ID = 1505799188976373853
FORUM_GERAL_ID = 0  # Substituir quando criar

FORUM_CHANNELS_IDS = [
    FORUM_ANIME_ID,
    FORUM_JOGOS_ID,
    FORUM_FILMES_ID,
    FORUM_SERIES_ID,
    FORUM_MUSICAS_ID,
    # FORUM_GERAL_ID,  # Descomente quando tiver ID real
]

FORUM_CONFIG = {
    FORUM_ANIME_ID: {
        'categoria': 'animes',
        'db': 'animes.db',
        'api': 'anilist',
        'emoji': '✨',
        'nome': 'Animes',
    },
    FORUM_JOGOS_ID: {
        'categoria': 'jogos',
        'db': 'jogos.db',
        'api': 'igdb',
        'emoji': '🎮',
        'nome': 'Jogos',
    },
    FORUM_FILMES_ID: {
        'categoria': 'filmes',
        'db': 'filmes.db',
        'api': 'tmdb',
        'emoji': '🍿',
        'nome': 'Filmes',
    },
    FORUM_SERIES_ID: {
        'categoria': 'series',
        'db': 'series.db',
        'api': 'tvdb',
        'emoji': '📺',
        'nome': 'Séries',
    },
    FORUM_MUSICAS_ID: {
        'categoria': 'musicas',
        'db': 'musicas.db',
        'api': 'musicbrainz',
        'emoji': '🎧',
        'nome': 'Músicas',
    },
    FORUM_GERAL_ID: {
        'categoria': 'geral',
        'db': 'geral.db',
        'api': None,
        'emoji': '📌',
        'nome': 'Geral',
    },
}

# ─── COGS PROTEGIDOS ───
PROTECTED_COGS = {
    "cogs.ai_chat",
}

# ─── LOJAS (compartilhado: free_games + promo) ───
STORE_LOGOS_PATH = "data/gep/store_icons"
STORES_CONFIG = {
    "steam":    {"color": 0x0a00fa, "name": "Steam"},
    "epic":     {"color": 0x252527, "name": "Epic Games"},
    "gog":      {"color": 0xa52aeb, "name": "GOG"},
    "nuuvem":   {"color": 0x4dbde0, "name": "Nuuvem"},
    "humble":   {"color": 0xc73800, "name": "Humble Bundle"},
    "xbox":     {"color": 0x157b14, "name": "Xbox"},
    "prime":    {"color": 0x4740ff, "name": "Prime Gaming"},
    "ubisoft":  {"color": 0x05a8c7, "name": "Ubisoft"},
    "gamersgate": {"color": 0x2b6fd4, "name": "Gamersgate"},
    "gmg":      {"color": 0x04ff00, "name": "Green Man Gaming"},
    "rsi":      {"color": 0x616161, "name": "Roberts Space Industries"},
}

# ─── API KEYS ───
TMDB_API_KEY = None
TVDB_API_KEY = None
IGDB_CLIENT_ID = None
IGDB_ACCESS_TOKEN = None
# AniList e MusicBrainz: GRÁTIS, sem key necessária

# ─── TEMPO ───
def now_ts() -> float:
    return time.time()

# ─── PERMISSÕES ───
def is_admin_member(member: discord.Member) -> bool:
    if member.guild_permissions.administrator:
        return True
    if member.guild.owner_id == member.id:
        return True
    return False