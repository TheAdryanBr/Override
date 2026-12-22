# data/guilds/guild_manager.py

import os
import shutil
import sqlite3
import logging
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Horário de Brasília (funciona mesmo sem tzdata instalado)
try:
    from zoneinfo import ZoneInfo
    _BR_TZ = ZoneInfo("America/Sao_Paulo")
except Exception:
    _BR_TZ = timezone(timedelta(hours=-3))

# Diretórios e Caminhos
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "guilds.db")
BACKUP_DIR = os.path.join(BASE_DIR, "backup")

# ─────────────────────────────────────────────────────────────
# LISTA MESTRA DE CONFIGURAÇÕES (SCHEMA DA TABELA guilds)
# Ordem das colunas no banco:
#   id | guild | premium | premium_until | admin | mod | boosters | vips | added_at
#
# Para adicionar uma coluna nova no futuro, basta colocá-la aqui:
# o init_guild_db() cria backup e adiciona automaticamente.
# Colunas extras já existentes no .db NÃO são apagadas sozinhas
# (apenas gera um aviso no log para evitar perda acidental).
# ─────────────────────────────────────────────────────────────
GUILD_CONFIG_SCHEMA: dict[str, tuple[str, Any]] = {
    # Status do Servidor
    # premium: 0 = Grátis | 1 = Premium Padrão (Dono + vips) | 2 = Premium Aberto (Todos)
    "premium": ("INTEGER NOT NULL DEFAULT 0", 0),
    "premium_until": ("TEXT DEFAULT NULL", None),

    # Cargos Globais / Compartilhados
    "admin": ("INTEGER DEFAULT NULL", None),     # Cargo de administrador no bot
    "mod": ("INTEGER DEFAULT NULL", None),       # Cargo de moderador no bot
    "boosters": ("INTEGER DEFAULT NULL", None),  # Exclusivo para o ranking de boosters
    "vips": ("INTEGER DEFAULT NULL", None),      # Cargo VIP reutilizável em todo o bot
}

VALID_PREMIUM_TIERS = (0, 1, 2)
FIXED_COLUMNS = ("id", "guild", "added_at")


def _now_str() -> str:
    """Data/hora legível no formato brasileiro (DD-MM-YYYY HH:MM:SS)."""
    return datetime.now(_BR_TZ).strftime("%d-%m-%Y %H:%M:%S")


def _today_br() -> date:
    """Data atual no fuso de Brasília."""
    return datetime.now(_BR_TZ).date()


def _default_config(guild_id: int) -> dict[str, Any]:
    """Retorna os valores padrão em memória (sem gravar nada no banco)."""
    cfg: dict[str, Any] = {"id": None, "guild": int(guild_id)}
    for col, (_, default_val) in GUILD_CONFIG_SCHEMA.items():
        cfg[col] = default_val
    cfg["added_at"] = None
    return cfg


def _is_default_value(key: str, value: Any) -> bool:
    """Indica se o valor informado é igual ao valor padrão da coluna."""
    return value == GUILD_CONFIG_SCHEMA[key][1]


def _validate_setting(key: str, value: Any) -> Any:
    """Valida nome da coluna e normaliza o valor antes de gravar no SQLite."""
    if key not in GUILD_CONFIG_SCHEMA:
        valid = ", ".join(GUILD_CONFIG_SCHEMA.keys())
        raise ValueError(f"Coluna inválida '{key}'. Colunas válidas: {valid}")

    if key == "premium":
        tier = 0 if value is None else int(value)
        if tier not in VALID_PREMIUM_TIERS:
            raise ValueError(f"Valor de 'premium' inválido ({value}). Use 0, 1 ou 2.")
        return tier

    if key == "premium_until":
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    # Colunas de cargo (admin, mod, boosters, vips)
    if value is None:
        return None
    return int(value)


def _parse_date(date_str: str) -> Optional[date]:
    """Aceita YYYY-MM-DD ou DD-MM-YYYY (com '-' ou '/')."""
    raw = str(date_str).strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


@contextmanager
def get_connection(db_path: Optional[str] = None):
    """
    Abre uma conexão SQLite com commit/rollback automático e fechamento garantido.
    Mantém o journal mode padrão (DELETE) para não gerar arquivos .db-wal/.db-shm
    soltos ao parar o bot ou editar manualmente no DB Browser for SQLite.
    """
    target = db_path or DB_PATH
    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    conn = sqlite3.connect(target, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def create_backup(db_path: Optional[str] = None, backup_dir: Optional[str] = None) -> Optional[str]:
    """Cria cópia de segurança com data/hora antes de alterar a estrutura."""
    target = db_path or DB_PATH
    if not os.path.exists(target):
        return None

    bdir = backup_dir or BACKUP_DIR
    os.makedirs(bdir, exist_ok=True)
    timestamp = datetime.now(_BR_TZ).strftime("%d-%m-%Y_%H-%M-%S")
    backup_file = os.path.join(bdir, f"guilds ({timestamp}).db")
    shutil.copy2(target, backup_file)
    logger.info("Backup de segurança criado em: %s", backup_file)
    return backup_file


def init_guild_db(db_path: Optional[str] = None) -> None:
    """
    Garante que a tabela 'guilds' exista e adiciona novas colunas do GUILD_CONFIG_SCHEMA.
    - Ordem de chegada garantida via 'id INTEGER PRIMARY KEY AUTOINCREMENT'
      (o SQLite nunca reordena linhas por causa do número do ID do servidor).
    - Não importa nem cria registros automáticos para nenhum servidor.
    - Não apaga colunas extras automaticamente (apenas avisa no log).
    """
    target = db_path or DB_PATH
    schema_cols_sql = ",\n                ".join(
        f"{col} {col_def}" for col, (col_def, _) in GUILD_CONFIG_SCHEMA.items()
    )

    with get_connection(target) as conn:
        cursor = conn.cursor()

        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS guilds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild INTEGER UNIQUE NOT NULL,
                {schema_cols_sql},
                added_at TEXT DEFAULT NULL
            )
        """)

        cursor.execute("PRAGMA table_info(guilds)")
        existing_cols = {row["name"] for row in cursor.fetchall()}

        cols_to_add = [col for col in GUILD_CONFIG_SCHEMA if col not in existing_cols]
        if "added_at" not in existing_cols:
            cols_to_add.append("added_at")

        extra_cols = [
            col for col in existing_cols
            if col not in GUILD_CONFIG_SCHEMA and col not in FIXED_COLUMNS
        ]

        if cols_to_add:
            create_backup(target)
            for col_name in cols_to_add:
                if col_name == "added_at":
                    col_def = "TEXT DEFAULT NULL"
                else:
                    col_def = GUILD_CONFIG_SCHEMA[col_name][0]
                cursor.execute(f"ALTER TABLE guilds ADD COLUMN {col_name} {col_def}")
                logger.info("Nova coluna adicionada em guilds: %s", col_name)

        if extra_cols:
            logger.warning(
                "Colunas extras encontradas na tabela 'guilds' (não removidas automaticamente): %s",
                ", ".join(extra_cols),
            )


def guild_exists(guild_id: int, db_path: Optional[str] = None) -> bool:
    """Retorna True somente se o servidor já tiver sido configurado e salvo no banco."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM guilds WHERE guild = ?",
            (int(guild_id),),
        ).fetchone()
        return row is not None


def get_guild_config(guild_id: int, db_path: Optional[str] = None) -> dict[str, Any]:
    """
    Lê as configurações do servidor.
    SOMENTE LEITURA: nunca cria linha nova no banco se o servidor não estiver configurado.
    """
    gid = int(guild_id)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM guilds WHERE guild = ?",
            (gid,),
        ).fetchone()

    if not row:
        return _default_config(gid)

    data = _default_config(gid)
    data.update(dict(row))
    return data


def update_guild_setting(
    guild_id: int,
    key: str,
    value: Any,
    db_path: Optional[str] = None,
) -> bool:
    """
    Atualiza uma única configuração do servidor.
    Se o servidor ainda não estiver no banco e o valor for o padrão (ex.: None ou 0),
    não cria uma linha vazia à toa (retorna False).
    Retorna True se gravou/alterou algo no banco.
    """
    return update_guild_settings(guild_id, {key: value}, db_path=db_path)


def update_guild_settings(
    guild_id: int,
    settings: dict[str, Any],
    db_path: Optional[str] = None,
) -> bool:
    """
    Atualiza uma ou mais configurações do servidor em uma única transação atômica.
    - Faz UPDATE primeiro para nunca pular números de 'id' (AUTOINCREMENT).
    - Se o servidor ainda não existir, só insere se houver pelo menos um valor
      diferente do padrão (impede linhas em branco no banco).
    """
    if not settings:
        return False

    gid = int(guild_id)
    cleaned = {k: _validate_setting(k, v) for k, v in settings.items()}

    with get_connection(db_path) as conn:
        cursor = conn.cursor()

        set_clause = ", ".join(f"{col} = ?" for col in cleaned)
        params = list(cleaned.values()) + [gid]
        cursor.execute(f"UPDATE guilds SET {set_clause} WHERE guild = ?", params)

        if cursor.rowcount > 0:
            return True

        # Servidor ainda não existe: só cria a linha se algo real estiver sendo configurado
        if all(_is_default_value(k, v) for k, v in cleaned.items()):
            return False

        cols = ["guild"] + list(cleaned.keys()) + ["added_at"]
        placeholders = ", ".join("?" for _ in cols)
        values = [gid] + list(cleaned.values()) + [_now_str()]
        cursor.execute(
            f"INSERT INTO guilds ({', '.join(cols)}) VALUES ({placeholders})",
            values,
        )
        return True


def delete_guild_config(guild_id: int, db_path: Optional[str] = None) -> bool:
    """Remove o registro completo de um servidor do banco. Retorna True se removeu."""
    with get_connection(db_path) as conn:
        cursor = conn.execute("DELETE FROM guilds WHERE guild = ?", (int(guild_id),))
        return cursor.rowcount > 0


def list_guilds(db_path: Optional[str] = None) -> list[dict[str, Any]]:
    """Lista todos os servidores cadastrados em ordem de chegada (id ASC)."""
    with get_connection(db_path) as conn:
        rows = conn.execute("SELECT * FROM guilds ORDER BY id ASC").fetchall()
    return [dict(r) for r in rows]


def get_guild_premium_tier(guild_id: int, db_path: Optional[str] = None) -> int:
    """
    Retorna o nível Premium ativo do servidor:
      0 = Grátis
      1 = Premium Padrão (Dono + cargo vips)
      2 = Premium Aberto / Amigos (todos os membros)

    Se 'premium_until' estiver preenchido com uma data válida e já vencida,
    retorna 0 sem apagar o registro do banco.
    """
    cfg = get_guild_config(guild_id, db_path=db_path)
    tier = int(cfg.get("premium") or 0)
    if tier <= 0:
        return 0

    until_raw = cfg.get("premium_until")
    if until_raw:
        until_date = _parse_date(until_raw)
        if until_date and _today_br() > until_date:
            return 0

    return tier


def is_guild_premium(guild_id: int, db_path: Optional[str] = None) -> bool:
    """Retorna True se o servidor possuir Premium ativo (nível 1 ou 2)."""
    return get_guild_premium_tier(guild_id, db_path=db_path) > 0