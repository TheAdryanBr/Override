# cogs/welcome.py
# Painel único /welcome com toggles, links de convite -> {platform} e embeds JSON.

import asyncio
import copy
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Optional
from urllib.parse import urlparse

import discord
from discord import app_commands
from discord.ext import commands

try:
    from data.guilds.guild_manager import get_guild_config
except ImportError:
    get_guild_config = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────
# CONSTANTES E CAMINHOS
# ─────────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data", "welcome")
DB_PATH = os.path.join(DATA_DIR, "welcome.db")

BUTTON_COOLDOWN = 1.5
JSON_UPLOAD_TIMEOUT = 120.0
MAX_JSON_BYTES = 256 * 1024  # 256 KB
MAX_PLATFORM_LEN = 40
MAX_INVITES_PER_GUILD = 25
DELETED_INVITE_TTL = 10.0  # segundos para detectar convite de uso único apagado no join

# Troque aqui se usar outro editor ou quando o site próprio estiver no ar
EMBED_BUILDER_URL = "https://discohook.org/"

DEFAULT_WELCOME_COLOR = 0xDC3C3C

DEFAULT_JOIN_PAYLOAD: dict[str, Any] = {
    "content": "{mention}",
    "embeds": [
        {
            "title": "``` {display_name} | 𝘽𝙚𝙢-𝙫𝙞𝙣𝙙𝙤(𝙖)! ao {guild}```",
            "description": (
                "```Espero que goste do lobby do {guild}.```\n"
                "📍 Entrou por: **{platform}**"
            ),
            "color": DEFAULT_WELCOME_COLOR,
            "thumbnail": {"url": "{avatar}"},
        }
    ],
}

DEFAULT_LEAVE_PAYLOAD: dict[str, Any] = {
    "content": "{mention} Iniciou uma partida e saiu do lobby. (Saiu do servidor)",
    "embeds": [],
}

_PLACEHOLDER_RE = re.compile(
    r"\{(user|display_name|mention|id|avatar|guild|guild_icon|member_count|platform|plataform)\}",
    re.IGNORECASE,
)
_PLATFORM_TOKEN_RE = re.compile(r"\{plata?form\}", re.IGNORECASE)
_INVITE_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:discord\.gg|discord(?:app)?\.com/invite)/([A-Za-z0-9-]+)(?:[/?#].*)?$",
    re.IGNORECASE,
)
_INVITE_CODE_RE = re.compile(r"^[A-Za-z0-9-]{2,32}$")
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)
_HEX_COLOR_RE = re.compile(r"^(?:#|0x)?([0-9a-fA-F]{6})$")


# ─────────────────────────────────────────────────────────────
# BANCO DE DADOS (data/welcome/welcome.db | journal_mode = delete)
# ─────────────────────────────────────────────────────────────
@contextmanager
def _get_conn(db_path: Optional[str] = None):
    target = db_path or DB_PATH
    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    conn = sqlite3.connect(target, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_welcome_db(db_path: Optional[str] = None) -> None:
    with _get_conn(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS welcome_config (
                guild INTEGER PRIMARY KEY,
                channel_join INTEGER DEFAULT NULL,
                channel_leave INTEGER DEFAULT NULL,
                join_enabled INTEGER NOT NULL DEFAULT 1,
                leave_enabled INTEGER NOT NULL DEFAULT 1,
                embed_join TEXT DEFAULT NULL,
                embed_leave TEXT DEFAULT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS welcome_invites (
                guild INTEGER NOT NULL,
                code TEXT NOT NULL,
                platform TEXT NOT NULL,
                PRIMARY KEY (guild, code)
            )
            """
        )


def _default_config(guild_id: int) -> dict[str, Any]:
    return {
        "guild": int(guild_id),
        "channel_join": None,
        "channel_leave": None,
        "join_enabled": 1,
        "leave_enabled": 1,
        "embed_join": None,
        "embed_leave": None,
    }


def get_welcome_config(guild_id: int, db_path: Optional[str] = None) -> dict[str, Any]:
    """Somente leitura: não cria linha vazia no banco."""
    gid = int(guild_id)
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM welcome_config WHERE guild = ?", (gid,)
        ).fetchone()
    if not row:
        return _default_config(gid)
    cfg = _default_config(gid)
    cfg.update(dict(row))
    return cfg


_ALLOWED_CONFIG_COLS = {
    "channel_join",
    "channel_leave",
    "join_enabled",
    "leave_enabled",
    "embed_join",
    "embed_leave",
}


def update_welcome_config(
    guild_id: int,
    updates: dict[str, Any],
    db_path: Optional[str] = None,
) -> None:
    if not updates:
        return
    for col in updates:
        if col not in _ALLOWED_CONFIG_COLS:
            raise ValueError(f"Coluna inválida em welcome_config: {col}")

    gid = int(guild_id)
    with _get_conn(db_path) as conn:
        cur = conn.cursor()
        set_sql = ", ".join(f"{col} = ?" for col in updates)
        cur.execute(
            f"UPDATE welcome_config SET {set_sql} WHERE guild = ?",
            list(updates.values()) + [gid],
        )
        if cur.rowcount == 0:
            merged = _default_config(gid)
            merged.update(updates)
            cur.execute(
                """
                INSERT INTO welcome_config (
                    guild, channel_join, channel_leave,
                    join_enabled, leave_enabled, embed_join, embed_leave
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    gid,
                    merged["channel_join"],
                    merged["channel_leave"],
                    int(bool(merged["join_enabled"])),
                    int(bool(merged["leave_enabled"])),
                    merged["embed_join"],
                    merged["embed_leave"],
                ),
            )


def list_welcome_invites(guild_id: int, db_path: Optional[str] = None) -> list[dict[str, str]]:
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT code, platform FROM welcome_invites WHERE guild = ? ORDER BY LOWER(platform) ASC, code ASC",
            (int(guild_id),),
        ).fetchall()
    return [{"code": str(r["code"]), "platform": str(r["platform"])} for r in rows]


def get_invite_platform(guild_id: int, code: str, db_path: Optional[str] = None) -> Optional[str]:
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT platform FROM welcome_invites WHERE guild = ? AND code = ?",
            (int(guild_id), str(code)),
        ).fetchone()
    return str(row["platform"]) if row else None


def upsert_welcome_invite(
    guild_id: int,
    code: str,
    platform: str,
    db_path: Optional[str] = None,
) -> tuple[bool, str]:
    gid = int(guild_id)
    with _get_conn(db_path) as conn:
        exists = conn.execute(
            "SELECT 1 FROM welcome_invites WHERE guild = ? AND code = ?",
            (gid, code),
        ).fetchone()
        if not exists:
            count = conn.execute(
                "SELECT COUNT(*) FROM welcome_invites WHERE guild = ?",
                (gid,),
            ).fetchone()[0]
            if count >= MAX_INVITES_PER_GUILD:
                return False, f"Limite de {MAX_INVITES_PER_GUILD} links por servidor atingido."
        conn.execute(
            """
            INSERT INTO welcome_invites (guild, code, platform)
            VALUES (?, ?, ?)
            ON CONFLICT(guild, code) DO UPDATE SET platform = excluded.platform
            """,
            (gid, code, platform),
        )
    return True, "atualizado" if exists else "criado"


def delete_welcome_invite(guild_id: int, code: str, db_path: Optional[str] = None) -> bool:
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM welcome_invites WHERE guild = ? AND code = ?",
            (int(guild_id), str(code)),
        )
        return cur.rowcount > 0


# ─────────────────────────────────────────────────────────────
# PERMISSÕES E UTILITÁRIOS
# ─────────────────────────────────────────────────────────────
def _is_admin(member: discord.Member) -> bool:
    guild = member.guild
    if member.id == guild.owner_id:
        return True
    if member.guild_permissions.administrator:
        return True
    if get_guild_config is not None:
        try:
            gcfg = get_guild_config(guild.id)
            admin_role_id = gcfg.get("admin")
            if admin_role_id and any(r.id == int(admin_role_id) for r in member.roles):
                return True
        except Exception:
            logger.exception("Falha ao consultar cargo admin em guilds.db (guild=%s)", guild.id)
    return False


def extract_invite_code(raw: str) -> Optional[str]:
    """Aceita https://discord.gg/AbC123, discord.com/invite/AbC123 ou só AbC123 (case-sensitive)."""
    text = (raw or "").strip()
    if not text:
        return None
    m = _INVITE_URL_RE.match(text)
    if m:
        return m.group(1)
    if _INVITE_CODE_RE.match(text):
        return text
    return None


def _is_valid_http_url(url: Any) -> bool:
    if not isinstance(url, str):
        return False
    u = url.strip()
    if not u:
        return False
    parsed = urlparse(u)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _normalize_color(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return max(0, min(0xFFFFFF, val))
    if isinstance(val, str):
        m = _HEX_COLOR_RE.match(val.strip())
        if m:
            return int(m.group(1), 16)
    return None


def _clean_embed_dict_inplace(d: dict[str, Any]) -> dict[str, Any]:
    """Remove campos nulos/vazios/inválidos que derrubariam discord.Embed.from_dict()."""
    if "color" in d:
        norm_color = _normalize_color(d.get("color"))
        if norm_color is None:
            d.pop("color", None)
        else:
            d["color"] = norm_color

    if "url" in d and not _is_valid_http_url(d["url"]):
        d.pop("url", None)

    for media_key in ("image", "thumbnail"):
        val = d.get(media_key)
        if not isinstance(val, dict) or not _is_valid_http_url(val.get("url")):
            d.pop(media_key, None)
        else:
            d[media_key] = {"url": val["url"].strip()}

    if "author" in d:
        author = d["author"]
        if isinstance(author, dict) and isinstance(author.get("name"), str) and author["name"].strip():
            clean_author: dict[str, Any] = {"name": author["name"].strip()}
            if _is_valid_http_url(author.get("url")):
                clean_author["url"] = author["url"].strip()
            if _is_valid_http_url(author.get("icon_url")):
                clean_author["icon_url"] = author["icon_url"].strip()
            d["author"] = clean_author
        else:
            d.pop("author", None)

    if "footer" in d:
        footer = d["footer"]
        if isinstance(footer, dict) and isinstance(footer.get("text"), str) and footer["text"].strip():
            clean_footer: dict[str, Any] = {"text": footer["text"].strip()}
            if _is_valid_http_url(footer.get("icon_url")):
                clean_footer["icon_url"] = footer["icon_url"].strip()
            d["footer"] = clean_footer
        else:
            d.pop("footer", None)

    if "fields" in d:
        if isinstance(d["fields"], list):
            clean_fields = []
            for f in d["fields"]:
                if not isinstance(f, dict):
                    continue
                name = str(f.get("name") or "").strip()
                value = str(f.get("value") or "").strip()
                if not name or not value:
                    continue
                clean_fields.append(
                    {
                        "name": name,
                        "value": value,
                        "inline": bool(f.get("inline", False)),
                    }
                )
            if clean_fields:
                d["fields"] = clean_fields
            else:
                d.pop("fields", None)
        else:
            d.pop("fields", None)

    for str_key in ("title", "description"):
        if str_key in d:
            if not isinstance(d[str_key], str) or not d[str_key].strip():
                d.pop(str_key, None)

    if "timestamp" in d:
        ts = d.get("timestamp")
        if not isinstance(ts, str) or not ts.strip():
            d.pop("timestamp", None)

    return d


def _render_text(text: str, values: dict[str, str], drop_line_if_no_platform: bool) -> str:
    """
    Substitui placeholders em passada única (seguro contra aspas/chaves no nick).
    Quando platform está vazio e drop_line_if_no_platform=True, remove a linha
    inteira que contenha {platform} / {plataform}.
    """
    platform = values.get("platform", "")

    if not platform and _PLATFORM_TOKEN_RE.search(text):
        lines = text.split("\n")
        if drop_line_if_no_platform or len(lines) > 1:
            kept = [ln for ln in lines if not _PLATFORM_TOKEN_RE.search(ln)]
            text = "\n".join(kept)

    def _repl(match: re.Match[str]) -> str:
        key = match.group(1).lower()
        if key == "plataform":
            key = "platform"
        return values.get(key, "")

    rendered = _PLACEHOLDER_RE.sub(_repl, text)

    if not platform and not drop_line_if_no_platform:
        rendered = re.sub(r"[ \t]{2,}", " ", rendered).strip()

    return rendered


def _make_placeholder_values(member: discord.Member, platform: Optional[str]) -> dict[str, str]:
    avatar_asset = member.display_avatar
    guild_icon_asset = member.guild.icon
    return {
        "user": member.name,
        "display_name": member.display_name,
        "mention": member.mention,
        "id": str(member.id),
        "avatar": avatar_asset.url if avatar_asset else "",
        "guild": member.guild.name,
        "guild_icon": guild_icon_asset.url if guild_icon_asset else "",
        "member_count": str(member.guild.member_count or len(member.guild.members)),
        "platform": (platform or "").strip(),
    }


def parse_embed_json(raw_text: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """
    Aceita:
      - JSON de payload estilo Discohook/webhook: {"content": "...", "embeds": [{...}]}
      - JSON de um único embed: {"title": "...", "description": "..."}
      - Lista de embeds: [{...}, ...]
    Retorna (payload_normalizado, erro).
    """
    text = (raw_text or "").lstrip("\ufeff").strip()
    if not text:
        return None, "JSON vazio."

    fence = _CODE_FENCE_RE.match(text)
    if fence:
        text = fence.group(1).strip()

    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        return None, f"JSON inválido na linha {e.lineno}, coluna {e.colno}: {e.msg}"

    content: Optional[str] = None
    embeds_raw: list[Any] = []

    if isinstance(data, list):
        embeds_raw = data
    elif isinstance(data, dict):
        if "embeds" in data or "content" in data:
            raw_content = data.get("content")
            if raw_content is not None:
                if not isinstance(raw_content, str):
                    return None, "O campo `content` precisa ser um texto."
                content = raw_content if raw_content.strip() else None
            raw_emb = data.get("embeds")
            if raw_emb is None:
                embeds_raw = []
            elif isinstance(raw_emb, list):
                embeds_raw = raw_emb
            else:
                return None, "O campo `embeds` precisa ser uma lista `[ ... ]`."
        elif "embed" in data and isinstance(data["embed"], dict):
            embeds_raw = [data["embed"]]
        else:
            embeds_raw = [data]
    else:
        return None, "O JSON precisa ser um objeto `{ ... }` ou uma lista `[ ... ]`."

    if len(embeds_raw) > 10:
        return None, "O Discord permite no máximo 10 embeds por mensagem."

    embeds_clean: list[dict[str, Any]] = []
    allowed_keys = {
        "title", "description", "url", "timestamp", "color",
        "footer", "image", "thumbnail", "author", "fields", "type",
    }
    for i, item in enumerate(embeds_raw, start=1):
        if not isinstance(item, dict):
            return None, f"O embed #{i} não é um objeto JSON válido."
        filtered = {k: v for k, v in item.items() if k in allowed_keys}
        embeds_clean.append(filtered)

    if not content and not embeds_clean:
        return None, "A mensagem precisa ter pelo menos um `content` ou um embed."

    if content and len(content) > 2000:
        return None, f"`content` excede o limite de 2000 caracteres ({len(content)})."

    return {"content": content, "embeds": embeds_clean}, None


def render_payload(
    raw_json: Optional[str],
    default_payload: dict[str, Any],
    member: discord.Member,
    platform: Optional[str] = None,
) -> tuple[Optional[str], list[discord.Embed]]:
    """
    Monta (content, embeds) a partir do JSON salvo no banco (ou do padrão embutido),
    substituindo variáveis com segurança após o json.loads().
    """
    payload: Optional[dict[str, Any]] = None
    if raw_json:
        try:
            loaded = json.loads(raw_json)
            if isinstance(loaded, dict):
                payload = loaded
        except Exception:
            logger.exception("JSON corrompido em welcome_config; usando padrão (guild=%s)", member.guild.id)

    if payload is None:
        payload = copy.deepcopy(default_payload)

    values = _make_placeholder_values(member, platform)

    content: Optional[str] = None
    raw_content = payload.get("content")
    if isinstance(raw_content, str) and raw_content.strip():
        rendered_content = _render_text(raw_content, values, drop_line_if_no_platform=True).strip()
        if rendered_content:
            content = rendered_content[:2000]

    embeds: list[discord.Embed] = []
    for item in payload.get("embeds") or []:
        if not isinstance(item, dict):
            continue
        emb_dict = copy.deepcopy(item)

        if isinstance(emb_dict.get("title"), str):
            emb_dict["title"] = _render_text(emb_dict["title"], values, drop_line_if_no_platform=False)
        if isinstance(emb_dict.get("description"), str):
            emb_dict["description"] = _render_text(emb_dict["description"], values, drop_line_if_no_platform=True)
        if isinstance(emb_dict.get("url"), str):
            emb_dict["url"] = _render_text(emb_dict["url"], values, drop_line_if_no_platform=False)

        for media_key in ("image", "thumbnail"):
            if isinstance(emb_dict.get(media_key), dict) and isinstance(emb_dict[media_key].get("url"), str):
                emb_dict[media_key]["url"] = _render_text(
                    emb_dict[media_key]["url"], values, drop_line_if_no_platform=False
                )

        if isinstance(emb_dict.get("author"), dict):
            au = emb_dict["author"]
            if isinstance(au.get("name"), str):
                au["name"] = _render_text(au["name"], values, drop_line_if_no_platform=False)
            if isinstance(au.get("url"), str):
                au["url"] = _render_text(au["url"], values, drop_line_if_no_platform=False)
            if isinstance(au.get("icon_url"), str):
                au["icon_url"] = _render_text(au["icon_url"], values, drop_line_if_no_platform=False)

        if isinstance(emb_dict.get("footer"), dict):
            ft = emb_dict["footer"]
            if isinstance(ft.get("text"), str):
                ft["text"] = _render_text(ft["text"], values, drop_line_if_no_platform=False)
            if isinstance(ft.get("icon_url"), str):
                ft["icon_url"] = _render_text(ft["icon_url"], values, drop_line_if_no_platform=False)

        if isinstance(emb_dict.get("fields"), list):
            new_fields = []
            for f in emb_dict["fields"]:
                if not isinstance(f, dict):
                    continue
                raw_name = str(f.get("name") or "")
                raw_val = str(f.get("value") or "")
                if not values["platform"] and _PLATFORM_TOKEN_RE.search(raw_name):
                    continue
                new_name = _render_text(raw_name, values, drop_line_if_no_platform=False)
                new_val = _render_text(raw_val, values, drop_line_if_no_platform=True).strip()
                if not new_name.strip() or not new_val:
                    continue
                new_fields.append(
                    {"name": new_name, "value": new_val, "inline": bool(f.get("inline", False))}
                )
            emb_dict["fields"] = new_fields

        emb_dict = _clean_embed_dict_inplace(emb_dict)
        if not any(k in emb_dict for k in ("title", "description", "fields", "image", "thumbnail", "author", "footer")):
            continue
        embeds.append(discord.Embed.from_dict(emb_dict))

    return content, embeds


def validate_rendered_payload(
    payload: dict[str, Any],
    member: discord.Member,
) -> tuple[bool, Optional[str]]:
    """Valida limites do Discord simulando com plataforma preenchida e vazia."""
    raw = json.dumps(payload, ensure_ascii=False)
    for sample_platform in ("YouTube", ""):
        content, embeds = render_payload(raw, payload, member, platform=sample_platform)
        if not content and not embeds:
            return False, "Após remover linhas vazias, a mensagem ficou sem texto e sem embed."
        total_len = 0
        for i, emb in enumerate(embeds, start=1):
            if emb.title and len(emb.title) > 256:
                return False, f"Título do embed #{i} excede 256 caracteres."
            if emb.description and len(emb.description) > 4096:
                return False, f"Descrição do embed #{i} excede 4096 caracteres."
            if len(emb.fields) > 25:
                return False, f"Embed #{i} tem mais de 25 campos (máximo do Discord)."
            for f in emb.fields:
                if len(f.name) > 256:
                    return False, f"Nome de campo no embed #{i} excede 256 caracteres."
                if len(f.value) > 1024:
                    return False, f"Valor de campo no embed #{i} excede 1024 caracteres."
            if emb.footer.text and len(emb.footer.text) > 2048:
                return False, f"Footer do embed #{i} excede 2048 caracteres."
            if emb.author.name and len(emb.author.name) > 256:
                return False, f"Author do embed #{i} excede 256 caracteres."
            total_len += len(emb)
        if total_len > 6000:
            return False, f"Os embeds somam {total_len} caracteres (máximo total do Discord: 6000)."
    return True, None


def _build_guide_embed() -> discord.Embed:
    embed = discord.Embed(
        title="📖 Guia de Personalização — Welcome",
        description=(
            "Monte seu embed visualmente no editor externo (link abaixo), "
            "copie o JSON e clique em **Enviar Embed** para colar no chat ou enviar um arquivo `.json`.\n\n"
            "**Como usar `{platform}`:**\n"
            "Associe um convite do servidor a uma palavra em **Plataformas** (ex.: `discord.gg/AbC123` → `YouTube`). "
            "Quando alguém entrar por um link **sem** palavra cadastrada, a **linha inteira** (ou o campo inteiro) "
            "que contiver `{platform}` é removida automaticamente — assim você só precisa de 1 embed."
        ),
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="🏷️ Variáveis disponíveis",
        value=(
            "`{mention}` — Menção do membro (`@Usuario`)\n"
            "`{user}` — Nome de usuário\n"
            "`{display_name}` — Apelido / nome exibido\n"
            "`{id}` — ID numérico do membro\n"
            "`{avatar}` — URL da foto do membro (para `thumbnail` ou `image`)\n"
            "`{guild}` — Nome do servidor\n"
            "`{guild_icon}` — URL do ícone do servidor\n"
            "`{member_count}` — Total de membros do servidor\n"
            "`{platform}` — Palavra associada ao convite usado *(aceita `{plataform}`)*"
        ),
        inline=False,
    )
    embed.add_field(
        name="💡 Passo a passo rápido",
        value=(
            "1. Clique no botão **Editor de Embed** abaixo.\n"
            "2. Monte sua mensagem/embed e copie o JSON (aceita formato Discohook completo ou só o embed).\n"
            "3. Volte no `/welcome` → **Enviar Embed** → **JSON Entrada** ou **JSON Saída**.\n"
            "4. Envie o arquivo `.json` ou cole o texto no chat (o bot tenta apagar sua mensagem depois)."
        ),
        inline=False,
    )
    embed.set_footer(text="Dica: {mention} no content pinga quem entrou; dentro do embed não pinga.")
    return embed


# ─────────────────────────────────────────────────────────────
# MODAIS E VIEWS DO PAINEL /welcome
# ─────────────────────────────────────────────────────────────
class InviteLinkModal(discord.ui.Modal, title="Associar Link a Plataforma"):
    invite_input = discord.ui.TextInput(
        label="Link ou código do convite",
        placeholder="Ex.: https://discord.gg/AbC123 ou AbC123",
        max_length=120,
        required=True,
    )
    platform_input = discord.ui.TextInput(
        label="Palavra / Plataforma ({platform})",
        placeholder="Ex.: YouTube, Twitch, TikTok, Instagram",
        max_length=MAX_PLATFORM_LEN,
        required=True,
    )

    def __init__(self, panel: "WelcomePanelView"):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        code = extract_invite_code(self.invite_input.value)
        if not code:
            await self.panel._safe_respond_edit(
                interaction,
                notice="❌ Link ou código de convite inválido. Use algo como `https://discord.gg/AbC123` ou `AbC123`.",
            )
            return

        platform = self.platform_input.value.strip()
        if not platform:
            await self.panel._safe_respond_edit(
                interaction,
                notice="❌ Informe a palavra que vai substituir `{platform}`.",
            )
            return

        ok, info = upsert_welcome_invite(self.panel.guild.id, code, platform)
        if not ok:
            await self.panel._safe_respond_edit(interaction, notice=f"❌ {info}")
            return

        cached = self.panel.cog.get_cached_invites(self.panel.guild.id)
        if cached is not None and code not in cached:
            notice = (
                f"✅ Convite `{code}` → **{platform}** ({info}), mas ele não apareceu nos convites ativos agora. "
                "Confira maiúsculas/minúsculas ou se o bot tem **Gerenciar Servidor**."
            )
        else:
            notice = f"✅ Convite `{code}` → **{platform}** ({info})!"

        await self.panel._safe_respond_edit(interaction, notice=notice)


class GuideLinkView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=180)
        self.add_item(
            discord.ui.Button(
                label="Editor de Embed (Discohook)",
                style=discord.ButtonStyle.link,
                url=EMBED_BUILDER_URL,
                emoji="🎨",
            )
        )


class WelcomePanelView(discord.ui.View):
    def __init__(self, cog: "WelcomeCog", guild: discord.Guild, author: discord.Member, channel_id: int):
        super().__init__(timeout=300)
        self.cog = cog
        self.guild = guild
        self.author = author
        self.channel_id = channel_id
        self.mode: str = "main"
        self.awaiting_target: Optional[str] = None
        self.notice: Optional[str] = None
        self._interaction: Optional[discord.Interaction] = None
        self._last_click: float = 0.0
        self._rebuild_items()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            try:
                await interaction.response.send_message(
                    "❌ Este painel pertence a outra pessoa. Use `/welcome` para abrir o seu.",
                    ephemeral=True,
                    delete_after=4,
                )
            except discord.HTTPException:
                pass
            return False
        return True

    def _on_cooldown(self) -> bool:
        now = time.monotonic()
        if (now - self._last_click) < BUTTON_COOLDOWN:
            return True
        self._last_click = now
        return False

    async def _guard_cooldown(self, interaction: discord.Interaction) -> bool:
        if self._on_cooldown():
            try:
                await interaction.response.send_message(
                    "⏳ Aguarde um instante antes de clicar novamente.",
                    ephemeral=True,
                    delete_after=2,
                )
            except discord.HTTPException:
                pass
            return True
        return False

    def _cancel_upload_task(self) -> None:
        self.cog.cancel_upload_task(self.guild.id, self.author.id)
        self.awaiting_target = None

    def _build_embed(self) -> discord.Embed:
        cfg = get_welcome_config(self.guild.id)
        invites = list_welcome_invites(self.guild.id)
        me = self.guild.me

        ch_join = self.guild.get_channel(int(cfg["channel_join"])) if cfg["channel_join"] else None
        ch_leave = self.guild.get_channel(int(cfg["channel_leave"])) if cfg["channel_leave"] else None

        join_on = bool(cfg["join_enabled"])
        leave_on = bool(cfg["leave_enabled"])

        def _fmt_channel(ch: Any, raw_id: Any) -> str:
            if ch is not None:
                return ch.mention
            if raw_id:
                return f"`(canal removido: {raw_id})`"
            return "*Não definido*"

        warnings: list[str] = []
        if me is None or not me.guild_permissions.manage_guild:
            warnings.append("⚠️ Sem permissão **Gerenciar Servidor** — o `{platform}` ficará vazio.")
        if me is not None:
            if join_on and isinstance(ch_join, discord.TextChannel):
                perms = ch_join.permissions_for(me)
                if not perms.send_messages or not perms.embed_links:
                    warnings.append(f"⚠️ Sem permissão de enviar mensagens/embeds em {ch_join.mention}.")
            if leave_on and isinstance(ch_leave, discord.TextChannel) and ch_leave != ch_join:
                perms = ch_leave.permissions_for(me)
                if not perms.send_messages or not perms.embed_links:
                    warnings.append(f"⚠️ Sem permissão de enviar mensagens/embeds em {ch_leave.mention}.")

        if self.mode == "invites":
            if invites:
                cached = self.cog.get_cached_invites(self.guild.id)
                lines = []
                for item in invites:
                    c, p = item["code"], item["platform"]
                    status = " *(não ativo)*" if (cached is not None and c not in cached) else ""
                    lines.append(f"• `discord.gg/{c}` → **{p}**{status}")
                desc = "\n".join(lines)
            else:
                desc = "*Nenhum convite associado ainda.*\nClique em **Criar / Editar** para mapear um link a uma palavra."
            embed = discord.Embed(
                title="🔗 Welcome — Links e Plataformas ({platform})",
                description=desc,
                color=discord.Color.from_rgb(88, 101, 242),
            )
            embed.set_footer(text="Códigos de convite diferenciam maiúsculas de minúsculas • Máx.: 25 links")
        elif self.mode == "embeds":
            j_type = "Personalizado (JSON)" if cfg["embed_join"] else "Padrão"
            l_type = "Personalizado (JSON)" if cfg["embed_leave"] else "Padrão"
            embed = discord.Embed(
                title="🧩 Welcome — Embeds e JSON",
                description=(
                    f"• **Entrada:** `{j_type}`\n"
                    f"• **Saída:** `{l_type}`\n\n"
                    "Clique em **JSON Entrada** ou **JSON Saída** para colar o texto JSON ou enviar um arquivo `.json` no chat. "
                    "Aceita formato Discohook completo (`content` + `embeds`) ou apenas o objeto do embed."
                ),
                color=discord.Color.from_rgb(88, 101, 242),
            )
            embed.set_footer(text="Dica: use {platform} — se não houver convite mapeado, a linha/campo é removida.")
        elif self.mode == "awaiting":
            target_label = "Entrada" if self.awaiting_target == "join" else "Saída"
            embed = discord.Embed(
                title=f"📨 Aguardando JSON — {target_label}",
                description=(
                    "Envie agora **neste canal**:\n"
                    "• um arquivo `.json` (ou `.txt`), **ou**\n"
                    "• o texto JSON colado diretamente na mensagem.\n\n"
                    "O bot tentará apagar sua mensagem logo após ler. "
                    f"Tempo limite: **{int(JSON_UPLOAD_TIMEOUT)}s** (digite `cancelar` ou clique em **Cancelar**)."
                ),
                color=discord.Color.gold(),
            )
        elif self.mode == "ch_join":
            embed = discord.Embed(
                title="📥 Welcome — Canal de Entrada",
                description=f"Atual: {_fmt_channel(ch_join, cfg['channel_join'])}\nSelecione o canal de texto abaixo.",
                color=discord.Color.from_rgb(88, 101, 242),
            )
        elif self.mode == "ch_leave":
            embed = discord.Embed(
                title="📤 Welcome — Canal de Saída",
                description=f"Atual: {_fmt_channel(ch_leave, cfg['channel_leave'])}\nSelecione um canal abaixo ou use o mesmo da Entrada.",
                color=discord.Color.from_rgb(88, 101, 242),
            )
        else:
            embed = discord.Embed(
                title=f"👋 Painel Welcome — {self.guild.name}",
                color=discord.Color(DEFAULT_WELCOME_COLOR),
            )
            embed.add_field(
                name=f"📥 Entrada • {'🟢 ON' if join_on else '🔴 OFF'}",
                value=(
                    f"Canal: {_fmt_channel(ch_join, cfg['channel_join'])}\n"
                    f"Embed: `{'Personalizado' if cfg['embed_join'] else 'Padrão'}`"
                ),
                inline=True,
            )
            embed.add_field(
                name=f"📤 Saída • {'🟢 ON' if leave_on else '🔴 OFF'}",
                value=(
                    f"Canal: {_fmt_channel(ch_leave, cfg['channel_leave'])}\n"
                    f"Embed: `{'Personalizado' if cfg['embed_leave'] else 'Padrão'}`"
                ),
                inline=True,
            )
            if invites:
                preview_items = [f"`{i['code']}` → **{i['platform']}**" for i in invites[:8]]
                extra = f"\n*... e mais {len(invites) - 8} link(s)*" if len(invites) > 8 else ""
                inv_text = " • ".join(preview_items) + extra
            else:
                inv_text = "*Nenhum link configurado*"
            embed.add_field(name=f"🔗 Plataformas ({len(invites)})", value=inv_text, inline=False)
            embed.set_footer(text="Tudo em um único painel • Dúvidas? Clique em Guide.")

        if warnings and self.mode in ("main", "invites"):
            embed.add_field(name="Avisos", value="\n".join(warnings), inline=False)

        if self.notice:
            embed.description = (f"{self.notice}\n\n" + (embed.description or "")).strip()

        return embed

    def _rebuild_items(self) -> None:
        self.clear_items()
        cfg = get_welcome_config(self.guild.id)

        if self.mode == "main":
            join_on = bool(cfg["join_enabled"])
            leave_on = bool(cfg["leave_enabled"])

            btn_ch_join = discord.ui.Button(label="Canal Entrada", emoji="📥", style=discord.ButtonStyle.secondary, row=0)
            btn_ch_join.callback = self._on_open_ch_join
            self.add_item(btn_ch_join)

            btn_tog_join = discord.ui.Button(
                label=f"Entrada: {'ON' if join_on else 'OFF'}",
                emoji="🟢" if join_on else "🔴",
                style=discord.ButtonStyle.success if join_on else discord.ButtonStyle.danger,
                row=0,
            )
            btn_tog_join.callback = self._on_toggle_join
            self.add_item(btn_tog_join)

            btn_ch_leave = discord.ui.Button(label="Canal Saída", emoji="📤", style=discord.ButtonStyle.secondary, row=0)
            btn_ch_leave.callback = self._on_open_ch_leave
            self.add_item(btn_ch_leave)

            btn_tog_leave = discord.ui.Button(
                label=f"Saída: {'ON' if leave_on else 'OFF'}",
                emoji="🟢" if leave_on else "🔴",
                style=discord.ButtonStyle.success if leave_on else discord.ButtonStyle.danger,
                row=0,
            )
            btn_tog_leave.callback = self._on_toggle_leave
            self.add_item(btn_tog_leave)

            btn_invites = discord.ui.Button(label="Plataformas", emoji="🔗", style=discord.ButtonStyle.primary, row=1)
            btn_invites.callback = self._on_open_invites
            self.add_item(btn_invites)

            btn_embeds = discord.ui.Button(label="Enviar Embed", emoji="🧩", style=discord.ButtonStyle.primary, row=1)
            btn_embeds.callback = self._on_open_embeds
            self.add_item(btn_embeds)

            btn_test = discord.ui.Button(label="Testar", emoji="🧪", style=discord.ButtonStyle.secondary, row=1)
            btn_test.callback = self._on_test
            self.add_item(btn_test)

            btn_guide = discord.ui.Button(label="Guide", emoji="📖", style=discord.ButtonStyle.secondary, row=1)
            btn_guide.callback = self._on_guide
            self.add_item(btn_guide)

            btn_close = discord.ui.Button(label="Fechar", emoji="✖️", style=discord.ButtonStyle.secondary, row=1)
            btn_close.callback = self._on_close
            self.add_item(btn_close)

        elif self.mode == "ch_join":
            sel = discord.ui.ChannelSelect(
                placeholder="Selecione o canal de boas-vindas...",
                channel_types=[discord.ChannelType.text],
                min_values=1,
                max_values=1,
                row=0,
            )
            sel.callback = self._on_select_ch_join
            self.add_item(sel)

            btn_back = discord.ui.Button(label="Voltar", emoji="⬅️", style=discord.ButtonStyle.secondary, row=1)
            btn_back.callback = self._on_back_main
            self.add_item(btn_back)

        elif self.mode == "ch_leave":
            sel = discord.ui.ChannelSelect(
                placeholder="Selecione o canal de saída...",
                channel_types=[discord.ChannelType.text],
                min_values=1,
                max_values=1,
                row=0,
            )
            sel.callback = self._on_select_ch_leave
            self.add_item(sel)

            btn_same = discord.ui.Button(
                label="Usar mesmo da Entrada",
                emoji="📥",
                style=discord.ButtonStyle.primary,
                disabled=not bool(cfg["channel_join"]),
                row=1,
            )
            btn_same.callback = self._on_same_as_join
            self.add_item(btn_same)

            btn_back = discord.ui.Button(label="Voltar", emoji="⬅️", style=discord.ButtonStyle.secondary, row=1)
            btn_back.callback = self._on_back_main
            self.add_item(btn_back)

        elif self.mode == "invites":
            invites = list_welcome_invites(self.guild.id)

            btn_add = discord.ui.Button(label="Criar / Editar", emoji="➕", style=discord.ButtonStyle.success, row=0)
            btn_add.callback = self._on_invite_modal
            self.add_item(btn_add)

            btn_back = discord.ui.Button(label="Voltar", emoji="⬅️", style=discord.ButtonStyle.secondary, row=0)
            btn_back.callback = self._on_back_main
            self.add_item(btn_back)

            if invites:
                options = [
                    discord.SelectOption(
                        label=f"{i['platform']}"[:100],
                        description=f"discord.gg/{i['code']}"[:100],
                        value=i["code"],
                        emoji="🗑️",
                    )
                    for i in invites[:25]
                ]
                rem_sel = discord.ui.Select(
                    placeholder="Remover um link associado...",
                    options=options,
                    min_values=1,
                    max_values=1,
                    row=1,
                )
                rem_sel.callback = self._on_remove_invite
                self.add_item(rem_sel)

        elif self.mode == "embeds":
            btn_j = discord.ui.Button(label="JSON Entrada", emoji="📥", style=discord.ButtonStyle.primary, row=0)
            btn_j.callback = self._on_upload_join
            self.add_item(btn_j)

            btn_l = discord.ui.Button(label="JSON Saída", emoji="📤", style=discord.ButtonStyle.primary, row=0)
            btn_l.callback = self._on_upload_leave
            self.add_item(btn_l)

            btn_rj = discord.ui.Button(
                label="Padrão Entrada",
                emoji="♻️",
                style=discord.ButtonStyle.secondary,
                disabled=not bool(cfg["embed_join"]),
                row=0,
            )
            btn_rj.callback = self._on_reset_join
            self.add_item(btn_rj)

            btn_rl = discord.ui.Button(
                label="Padrão Saída",
                emoji="♻️",
                style=discord.ButtonStyle.secondary,
                disabled=not bool(cfg["embed_leave"]),
                row=0,
            )
            btn_rl.callback = self._on_reset_leave
            self.add_item(btn_rl)

            self.add_item(
                discord.ui.Button(
                    label="Editor de Embed (Discohook)",
                    style=discord.ButtonStyle.link,
                    url=EMBED_BUILDER_URL,
                    emoji="🎨",
                    row=1,
                )
            )

            btn_back = discord.ui.Button(label="Voltar", emoji="⬅️", style=discord.ButtonStyle.secondary, row=1)
            btn_back.callback = self._on_back_main
            self.add_item(btn_back)

        elif self.mode == "awaiting":
            btn_cancel = discord.ui.Button(label="Cancelar", emoji="✖️", style=discord.ButtonStyle.danger, row=0)
            btn_cancel.callback = self._on_cancel_upload
            self.add_item(btn_cancel)

            self.add_item(
                discord.ui.Button(
                    label="Editor de Embed (Discohook)",
                    style=discord.ButtonStyle.link,
                    url=EMBED_BUILDER_URL,
                    emoji="🎨",
                    row=0,
                )
            )

    async def _safe_respond_edit(
        self,
        interaction: discord.Interaction,
        notice: Optional[str] = None,
    ) -> None:
        self.notice = notice
        self._rebuild_items()
        embed = self._build_embed()
        try:
            if not interaction.response.is_done():
                await interaction.response.edit_message(embed=embed, view=self)
            else:
                await interaction.edit_original_response(embed=embed, view=self)
        except (discord.NotFound, discord.HTTPException):
            pass

    async def refresh_after_upload(self, notice: str) -> None:
        self.mode = "embeds"
        self.awaiting_target = None
        self.notice = notice
        self._rebuild_items()
        if self._interaction is not None:
            try:
                await self._interaction.edit_original_response(embed=self._build_embed(), view=self)
            except (discord.NotFound, discord.HTTPException):
                pass

    # ── Callbacks ──
    async def _on_back_main(self, interaction: discord.Interaction):
        self._cancel_upload_task()
        self.mode = "main"
        await self._safe_respond_edit(interaction, notice=None)

    async def _on_open_ch_join(self, interaction: discord.Interaction):
        self.mode = "ch_join"
        await self._safe_respond_edit(interaction, notice=None)

    async def _on_open_ch_leave(self, interaction: discord.Interaction):
        self.mode = "ch_leave"
        await self._safe_respond_edit(interaction, notice=None)

    async def _on_open_invites(self, interaction: discord.Interaction):
        self.mode = "invites"
        await self._safe_respond_edit(interaction, notice=None)

    async def _on_open_embeds(self, interaction: discord.Interaction):
        self.mode = "embeds"
        await self._safe_respond_edit(interaction, notice=None)

    async def _on_toggle_join(self, interaction: discord.Interaction):
        if await self._guard_cooldown(interaction):
            return
        cfg = get_welcome_config(self.guild.id)
        new_val = 0 if cfg["join_enabled"] else 1
        update_welcome_config(self.guild.id, {"join_enabled": new_val})
        msg = "🟢 Boas-vindas **ativadas**." if new_val else "🔴 Boas-vindas **desativadas**."
        await self._safe_respond_edit(interaction, notice=msg)

    async def _on_toggle_leave(self, interaction: discord.Interaction):
        if await self._guard_cooldown(interaction):
            return
        cfg = get_welcome_config(self.guild.id)
        new_val = 0 if cfg["leave_enabled"] else 1
        update_welcome_config(self.guild.id, {"leave_enabled": new_val})
        msg = "🟢 Mensagem de saída **ativada**." if new_val else "🔴 Mensagem de saída **desativada**."
        await self._safe_respond_edit(interaction, notice=msg)

    async def _on_select_ch_join(self, interaction: discord.Interaction):
        chosen_id = int(interaction.data["values"][0])  # type: ignore[index]
        update_welcome_config(self.guild.id, {"channel_join": chosen_id})
        self.mode = "main"
        await self._safe_respond_edit(interaction, notice=f"✅ Canal de entrada definido para <#{chosen_id}>.")

    async def _on_select_ch_leave(self, interaction: discord.Interaction):
        chosen_id = int(interaction.data["values"][0])  # type: ignore[index]
        update_welcome_config(self.guild.id, {"channel_leave": chosen_id})
        self.mode = "main"
        await self._safe_respond_edit(interaction, notice=f"✅ Canal de saída definido para <#{chosen_id}>.")

    async def _on_same_as_join(self, interaction: discord.Interaction):
        if await self._guard_cooldown(interaction):
            return
        cfg = get_welcome_config(self.guild.id)
        if not cfg["channel_join"]:
            await self._safe_respond_edit(interaction, notice="❌ Defina primeiro o canal de entrada.")
            return
        update_welcome_config(self.guild.id, {"channel_leave": int(cfg["channel_join"])})
        self.mode = "main"
        await self._safe_respond_edit(
            interaction,
            notice=f"✅ Canal de saída igualado ao de entrada (<#{cfg['channel_join']}>).",
        )

    async def _on_invite_modal(self, interaction: discord.Interaction):
        await interaction.response.send_modal(InviteLinkModal(self))

    async def _on_remove_invite(self, interaction: discord.Interaction):
        if await self._guard_cooldown(interaction):
            return
        code = str(interaction.data["values"][0])  # type: ignore[index]
        removed = delete_welcome_invite(self.guild.id, code)
        notice = f"🗑️ Link `{code}` removido." if removed else f"⚠️ Link `{code}` não encontrado."
        await self._safe_respond_edit(interaction, notice=notice)

    async def _on_upload_join(self, interaction: discord.Interaction):
        await self._start_upload(interaction, "join")

    async def _on_upload_leave(self, interaction: discord.Interaction):
        await self._start_upload(interaction, "leave")

    async def _start_upload(self, interaction: discord.Interaction, target: str) -> None:
        if await self._guard_cooldown(interaction):
            return
        self._cancel_upload_task()
        self.mode = "awaiting"
        self.awaiting_target = target
        self._interaction = interaction
        await self._safe_respond_edit(interaction, notice=None)
        self.cog.start_upload_task(self, target)

    async def _on_cancel_upload(self, interaction: discord.Interaction):
        self._cancel_upload_task()
        self.mode = "embeds"
        await self._safe_respond_edit(interaction, notice="ℹ️ Envio de JSON cancelado.")

    async def _on_reset_join(self, interaction: discord.Interaction):
        if await self._guard_cooldown(interaction):
            return
        update_welcome_config(self.guild.id, {"embed_join": None})
        await self._safe_respond_edit(interaction, notice="♻️ Embed de **Entrada** restaurado para o padrão.")

    async def _on_reset_leave(self, interaction: discord.Interaction):
        if await self._guard_cooldown(interaction):
            return
        update_welcome_config(self.guild.id, {"embed_leave": None})
        await self._safe_respond_edit(interaction, notice="♻️ Embed de **Saída** restaurado para o padrão.")

    async def _on_test(self, interaction: discord.Interaction):
        if await self._guard_cooldown(interaction):
            return
        cfg = get_welcome_config(self.guild.id)
        invites = list_welcome_invites(self.guild.id)
        sample_platform = invites[0]["platform"] if invites else "YouTube"

        sections = [
            (f"🧪 **Prévia — Entrada (com `{sample_platform}`):**",
             *render_payload(cfg["embed_join"], DEFAULT_JOIN_PAYLOAD, self.author, sample_platform)),
            ("🧪 **Prévia — Entrada (sem plataforma):**",
             *render_payload(cfg["embed_join"], DEFAULT_JOIN_PAYLOAD, self.author, None)),
            ("🧪 **Prévia — Saída:**",
             *render_payload(cfg["embed_leave"], DEFAULT_LEAVE_PAYLOAD, self.author, None)),
        ]

        try:
            await interaction.response.defer(ephemeral=True)
            for label, txt, embs in sections:
                body = f"{label}\n{txt}" if txt else label
                await interaction.followup.send(
                    content=body[:2000],
                    embeds=embs[:10],
                    ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
        except discord.HTTPException as e:
            try:
                await interaction.followup.send(
                    f"❌ Não foi possível renderizar a prévia: `{e}`",
                    ephemeral=True,
                )
            except discord.HTTPException:
                pass

    async def _on_guide(self, interaction: discord.Interaction):
        try:
            await interaction.response.send_message(
                embed=_build_guide_embed(),
                view=GuideLinkView(),
                ephemeral=True,
            )
        except discord.HTTPException:
            pass

    async def _on_close(self, interaction: discord.Interaction):
        self._cancel_upload_task()
        self.stop()
        try:
            await interaction.response.edit_message(
                content="Painel `/welcome` fechado.",
                embed=None,
                view=None,
            )
        except (discord.NotFound, discord.HTTPException):
            pass

    async def on_timeout(self) -> None:
        self._cancel_upload_task()
        if self._interaction is not None:
            try:
                await self._interaction.edit_original_response(view=None)
            except (discord.NotFound, discord.HTTPException):
                pass


# ─────────────────────────────────────────────────────────────
# COG PRINCIPAL
# ─────────────────────────────────────────────────────────────
class WelcomeCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        init_welcome_db()
        # guild_id -> {code: (uses, max_uses)}
        self._invite_cache: dict[int, dict[str, tuple[int, int]]] = {}
        # guild_id -> {code: monotonic_timestamp} (somente max_uses == 1)
        self._deleted_single_use: dict[int, dict[str, float]] = {}
        self._invite_locks: dict[int, asyncio.Lock] = {}
        self._upload_tasks: dict[tuple[int, int], asyncio.Task[Any]] = {}
        self._cache_task: Optional[asyncio.Task[Any]] = None

    async def cog_load(self) -> None:
        self._cache_task = asyncio.create_task(self._warm_all_invites())

    def cog_unload(self) -> None:
        if self._cache_task and not self._cache_task.done():
            self._cache_task.cancel()
        for task in list(self._upload_tasks.values()):
            if not task.done():
                task.cancel()
        self._upload_tasks.clear()

    def _get_lock(self, guild_id: int) -> asyncio.Lock:
        lock = self._invite_locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._invite_locks[guild_id] = lock
        return lock

    def get_cached_invites(self, guild_id: int) -> Optional[dict[str, tuple[int, int]]]:
        return self._invite_cache.get(guild_id)

    async def _warm_all_invites(self) -> None:
        try:
            await self.bot.wait_until_ready()
            for guild in list(self.bot.guilds):
                await self._sync_guild_invites(guild)
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception("Erro ao inicializar cache de convites")

    async def _sync_guild_invites(self, guild: discord.Guild) -> None:
        me = guild.me
        if me is None or not me.guild_permissions.manage_guild:
            self._invite_cache.pop(guild.id, None)
            return
        try:
            invites = await guild.invites()
            self._invite_cache[guild.id] = {
                inv.code: (inv.uses or 0, inv.max_uses or 0) for inv in invites
            }
        except (discord.Forbidden, discord.HTTPException):
            self._invite_cache.pop(guild.id, None)

    async def _detect_invite_platform(self, guild: discord.Guild, db_path: Optional[str] = None) -> Optional[str]:
        me = guild.me
        if me is None or not me.guild_permissions.manage_guild:
            return None

        async with self._get_lock(guild.id):
            old = self._invite_cache.get(guild.id)
            try:
                current_invites = await guild.invites()
            except (discord.Forbidden, discord.HTTPException):
                self._invite_cache.pop(guild.id, None)
                return None

            new_map = {inv.code: (inv.uses or 0, inv.max_uses or 0) for inv in current_invites}
            self._invite_cache[guild.id] = new_map

            if old is None:
                return None

            # 1) Convites ainda ativos cujo contador subiu
            increased = [
                code
                for code, (new_uses, _) in new_map.items()
                if new_uses > old.get(code, (0, 0))[0]
            ]
            matched_code: Optional[str] = None
            if len(increased) == 1:
                matched_code = increased[0]
            elif len(increased) == 0:
                # 2) Convite de uso único (max_uses == 1) expirado/removido no exato join
                now = time.monotonic()
                recent_deleted = self._deleted_single_use.get(guild.id, {})
                recent_deleted = {c: ts for c, ts in recent_deleted.items() if (now - ts) <= DELETED_INVITE_TTL}
                self._deleted_single_use[guild.id] = recent_deleted

                vanished_single = {
                    code
                    for code, (_, max_u) in old.items()
                    if code not in new_map and max_u == 1
                }
                vanished_single.update(c for c in recent_deleted if c not in new_map)
                if len(vanished_single) == 1:
                    matched_code = next(iter(vanished_single))
                    recent_deleted.pop(matched_code, None)

            if not matched_code:
                return None

            return get_invite_platform(guild.id, matched_code, db_path=db_path)

    # ── Gestão da espera de JSON no chat ──
    def cancel_upload_task(self, guild_id: int, user_id: int) -> None:
        key = (guild_id, user_id)
        task = self._upload_tasks.pop(key, None)
        if task and not task.done():
            task.cancel()

    def start_upload_task(self, panel: WelcomePanelView, target: str) -> None:
        key = (panel.guild.id, panel.author.id)
        self.cancel_upload_task(panel.guild.id, panel.author.id)
        task = asyncio.create_task(self._await_json_message(panel, target))
        self._upload_tasks[key] = task

    async def _await_json_message(self, panel: WelcomePanelView, target: str) -> None:
        key = (panel.guild.id, panel.author.id)
        col = "embed_join" if target == "join" else "embed_leave"
        label = "Entrada" if target == "join" else "Saída"

        def _check(msg: discord.Message) -> bool:
            return (
                msg.guild is not None
                and msg.guild.id == panel.guild.id
                and msg.channel.id == panel.channel_id
                and msg.author.id == panel.author.id
            )

        try:
            while True:
                msg = await self.bot.wait_for("message", check=_check, timeout=JSON_UPLOAD_TIMEOUT)

                raw_text = ""
                if msg.attachments:
                    att = next(
                        (a for a in msg.attachments if a.filename.lower().endswith((".json", ".txt"))),
                        None,
                    )
                    if att is None:
                        try:
                            await msg.delete()
                        except (discord.Forbidden, discord.HTTPException):
                            pass
                        panel.notice = "⚠️ Envie um arquivo `.json` ou `.txt`, ou cole o JSON como texto."
                        if panel._interaction:
                            try:
                                await panel._interaction.edit_original_response(embed=panel._build_embed(), view=panel)
                            except (discord.NotFound, discord.HTTPException):
                                pass
                        continue
                    if att.size > MAX_JSON_BYTES:
                        try:
                            await msg.delete()
                        except (discord.Forbidden, discord.HTTPException):
                            pass
                        panel.notice = "⚠️ Arquivo muito grande (limite: 256 KB)."
                        if panel._interaction:
                            try:
                                await panel._interaction.edit_original_response(embed=panel._build_embed(), view=panel)
                            except (discord.NotFound, discord.HTTPException):
                                pass
                        continue
                    try:
                        data_bytes = await att.read()
                        raw_text = data_bytes.decode("utf-8-sig")
                    except Exception:
                        raw_text = ""
                else:
                    raw_text = (msg.content or "").strip()

                try:
                    await msg.delete()
                except (discord.Forbidden, discord.HTTPException):
                    pass

                if raw_text.lower() == "cancelar":
                    await panel.refresh_after_upload("ℹ️ Envio de JSON cancelado.")
                    return

                payload, err = parse_embed_json(raw_text)
                if err or payload is None:
                    panel.notice = f"❌ {err or 'JSON inválido.'}\nTente novamente ou clique em **Cancelar**."
                    if panel._interaction:
                        try:
                            await panel._interaction.edit_original_response(embed=panel._build_embed(), view=panel)
                        except (discord.NotFound, discord.HTTPException):
                            pass
                    continue

                valid, v_err = validate_rendered_payload(payload, panel.author)
                if not valid:
                    panel.notice = f"❌ {v_err}\nAjuste o JSON e envie novamente."
                    if panel._interaction:
                        try:
                            await panel._interaction.edit_original_response(embed=panel._build_embed(), view=panel)
                        except (discord.NotFound, discord.HTTPException):
                            pass
                    continue

                update_welcome_config(panel.guild.id, {col: json.dumps(payload, ensure_ascii=False)})
                await panel.refresh_after_upload(
                    f"✅ Embed de **{label}** salvo com sucesso! Use **Testar** para ver a prévia."
                )
                return

        except asyncio.TimeoutError:
            await panel.refresh_after_upload("⌛ Tempo esgotado aguardando o JSON. Clique novamente quando quiser enviar.")
        except asyncio.CancelledError:
            return
        finally:
            if self._upload_tasks.get(key) is asyncio.current_task():
                self._upload_tasks.pop(key, None)

    # ── Listeners de convites ──
    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild):
        await self._sync_guild_invites(guild)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        self._invite_cache.pop(guild.id, None)
        self._deleted_single_use.pop(guild.id, None)
        self._invite_locks.pop(guild.id, None)

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite):
        if invite.guild is not None:
            self._invite_cache.setdefault(invite.guild.id, {})[invite.code] = (
                invite.uses or 0,
                invite.max_uses or 0,
            )

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite):
        if invite.guild is None:
            return
        guild_cache = self._invite_cache.get(invite.guild.id)
        if guild_cache and invite.code in guild_cache:
            _, max_u = guild_cache.pop(invite.code)
            if max_u == 1:
                self._deleted_single_use.setdefault(invite.guild.id, {})[invite.code] = time.monotonic()

    # ── Listeners de entrada e saída ──
    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return

        guild = member.guild
        platform = await self._detect_invite_platform(guild)

        cfg = get_welcome_config(guild.id)
        if not cfg["join_enabled"] or not cfg["channel_join"]:
            return

        channel = guild.get_channel(int(cfg["channel_join"]))
        if not isinstance(channel, discord.TextChannel):
            return

        content, embeds = render_payload(cfg["embed_join"], DEFAULT_JOIN_PAYLOAD, member, platform)
        if not content and not embeds:
            return

        try:
            await channel.send(
                content=content,
                embeds=embeds,
                allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
            )
        except discord.Forbidden:
            logger.warning("Sem permissão para enviar boas-vindas em #%s (%s)", channel.name, guild.id)
        except Exception:
            logger.exception("Erro ao enviar boas-vindas em '%s' (%s)", guild.name, guild.id)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if member.bot:
            return

        guild = member.guild
        cfg = get_welcome_config(guild.id)
        if not cfg["leave_enabled"] or not cfg["channel_leave"]:
            return

        channel = guild.get_channel(int(cfg["channel_leave"]))
        if not isinstance(channel, discord.TextChannel):
            return

        content, embeds = render_payload(cfg["embed_leave"], DEFAULT_LEAVE_PAYLOAD, member, None)
        if not content and not embeds:
            return

        try:
            await channel.send(
                content=content,
                embeds=embeds,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.Forbidden:
            logger.warning("Sem permissão para enviar saída em #%s (%s)", channel.name, guild.id)
        except Exception:
            logger.exception("Erro ao enviar saída em '%s' (%s)", guild.name, guild.id)

    # ── Comando único /welcome ──
    @app_commands.command(
        name="welcome",
        description="Abre o painel de boas-vindas, saída, plataformas e embeds JSON",
    )
    async def welcome_panel(self, interaction: discord.Interaction):
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "❌ Este comando só funciona dentro de um servidor.",
                ephemeral=True,
                delete_after=5,
            )
            return

        if not _is_admin(interaction.user):
            await interaction.response.send_message(
                "❌ Apenas o dono do servidor, administradores ou o cargo `admin` podem configurar o Welcome.",
                ephemeral=True,
                delete_after=5,
            )
            return

        view = WelcomePanelView(self, interaction.guild, interaction.user, interaction.channel_id or 0)
        view._interaction = interaction
        try:
            await interaction.response.send_message(
                embed=view._build_embed(),
                view=view,
                ephemeral=True,
            )
        except discord.NotFound:
            return


async def setup(bot: commands.Bot):
    await bot.add_cog(WelcomeCog(bot))