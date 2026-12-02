import sqlite3
import os
import shutil
import logging
from datetime import datetime

# Importação segura das constantes do utils.py para migração do servidor principal
try:
    from utils import GUILD_ID, BOOSTER_ROLE_ID, CUSTOM_BOOSTER_ROLE_ID, BOOSTER_RANK_CHANNEL_ID
except ImportError:
    GUILD_ID = None
    BOOSTER_ROLE_ID = None
    CUSTOM_BOOSTER_ROLE_ID = None
    BOOSTER_RANK_CHANNEL_ID = None

# Diretórios e Caminhos
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "guild_settings.db")
BACKUP_DIR = os.path.join(BASE_DIR, "backup")

# ─────────────────────────────────────────────────────────────
# 📋 LISTA MESTRA DE CONFIGURAÇÕES (SCHEMA DA TABELA PRINCIPAL)
# ─────────────────────────────────────────────────────────────
GUILD_CONFIG_SCHEMA = {
    # 👑 Metadados e Status do Servidor
    "is_premium": "INTEGER DEFAULT 0",
    "premium_until": "TEXT DEFAULT NULL",
    
    # 📢 Canais e Categorias
    "welcome_channel": "INTEGER DEFAULT NULL",
    "logs_channel": "INTEGER DEFAULT NULL",
    "reports_channel": "INTEGER DEFAULT NULL",
    "free_games_channel": "INTEGER DEFAULT NULL",
    "promo_channel": "INTEGER DEFAULT NULL",
    "boosters_channel": "INTEGER DEFAULT NULL",
    "counter_category": "INTEGER DEFAULT NULL",
    
    # 🎭 Cargos e Permissões
    "mod_role": "INTEGER DEFAULT NULL",
    "admin_role": "INTEGER DEFAULT NULL",
    "autorole": "INTEGER DEFAULT NULL",
    "booster_role": "INTEGER DEFAULT NULL",
    "custom_booster_role": "INTEGER DEFAULT NULL",
    "free_games_role": "INTEGER DEFAULT NULL",
    
    # ⚙️ Módulos e Switches (1 = Ativo, 0 = Inativo)
    "duplicata_detector_enabled": "INTEGER DEFAULT 1"
}


def get_connection():
    """Cria e retorna uma conexão com o banco SQLite."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def create_backup():
    """Cria uma cópia de segurança com data/hora formatadas antes de alterar a estrutura."""
    if not os.path.exists(DB_PATH):
        return

    os.makedirs(BACKUP_DIR, exist_ok=True)
    timestamp = datetime.now().strftime("%d-%m-%Y_%H-%M-%S")
    backup_file = os.path.join(BACKUP_DIR, f"guild_settings ({timestamp}).db")
    
    shutil.copy2(DB_PATH, backup_file)
    logging.info(f"🛡️ Backup de segurança criado em: guild_settings ({timestamp}).db")


def init_guild_db():
    """Sincroniza a estrutura do banco SQLite com a Lista Mestra e cria as tabelas do DVR."""
    with get_connection() as conn:
        cursor = conn.cursor()
        
        # 1. Cria a tabela base caso não exista
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS guild_config (
                guild_id INTEGER PRIMARY KEY,
                prefix TEXT DEFAULT '!'
            )
        """)
        
        # ─────────────────────────────────────────────────────────────
        # 🏗️ CRIAÇÃO DAS TABELAS RELACIONAIS (DVR & PREMIUM)
        # ─────────────────────────────────────────────────────────────
        
        # Tabela de Categorias do DVR (Regras de Nomenclatura)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS dvr_categories (
                category_id INTEGER PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                template_name TEXT DEFAULT '𝐋𝐨𝐛𝐛𝐲 {number}',
                FOREIGN KEY (guild_id) REFERENCES guild_config(guild_id) ON DELETE CASCADE
            )
        """)

        # Tabela de Canais Gatilho (Onde o membro entra para criar a sala)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS dvr_triggers (
                trigger_id INTEGER PRIMARY KEY,
                category_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                FOREIGN KEY (category_id) REFERENCES dvr_categories(category_id) ON DELETE CASCADE,
                FOREIGN KEY (guild_id) REFERENCES guild_config(guild_id) ON DELETE CASCADE
            )
        """)

        # Tabela Genérica de Usuários VIP/Premium no Servidor
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS server_premium_users (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (guild_id, user_id),
                FOREIGN KEY (guild_id) REFERENCES guild_config(guild_id) ON DELETE CASCADE
            )
        """)
        conn.commit()

        # ─────────────────────────────────────────────────────────────
        # 🔄 SINCRONIZAÇÃO DE COLUNAS DA TABELA PRINCIPAL
        # ─────────────────────────────────────────────────────────────
        
        # Obtém as colunas atualmente existentes na tabela guild_config
        cursor.execute("PRAGMA table_info(guild_config)")
        existing_cols = {row["name"]: row for row in cursor.fetchall()}

        # Identifica mudanças necessárias comparando com a Lista Mestra
        cols_to_add = [col for col in GUILD_CONFIG_SCHEMA if col not in existing_cols]
        cols_to_remove = [
            col for col in existing_cols 
            if col not in GUILD_CONFIG_SCHEMA and col not in ("guild_id", "prefix")
        ]

        # Se houver alguma mudança estrutural na guild_config, gera o backup
        if cols_to_add or cols_to_remove:
            create_backup()

        # Adiciona novas colunas que entraram na Lista Mestra
        for col_name in cols_to_add:
            col_type = GUILD_CONFIG_SCHEMA[col_name]
            cursor.execute(f"ALTER TABLE guild_config ADD COLUMN {col_name} {col_type}")
            conn.commit()
            logging.info(f"➕ Nova coluna adicionada ao banco: {col_name}")

        # Remove colunas obsoletas que saíram da Lista Mestra
        for col_name in cols_to_remove:
            try:
                cursor.execute(f"ALTER TABLE guild_config DROP COLUMN {col_name}")
                conn.commit()
                logging.warning(f"🗑️ Coluna obsoleta '{col_name}' removida automaticamente.")
            except Exception as e:
                logging.error(f"⚠️ Não foi possível remover a coluna '{col_name}': {e}")

        # Migração inicial automática para o seu servidor principal existente
        if GUILD_ID:
            cursor.execute("SELECT guild_id FROM guild_config WHERE guild_id = ?", (GUILD_ID,))
            if not cursor.fetchone():
                cursor.execute("""
                    INSERT INTO guild_config (
                        guild_id, boosters_channel, booster_role, custom_booster_role
                    ) VALUES (?, ?, ?, ?)
                """, (GUILD_ID, BOOSTER_RANK_CHANNEL_ID, BOOSTER_ROLE_ID, CUSTOM_BOOSTER_ROLE_ID))
                conn.commit()
                logging.info(f"✅ Servidor principal ({GUILD_ID}) migrado com sucesso para o banco de dados!")


def get_guild_config(guild_id: int) -> dict:
    """Busca as configurações do servidor. Cadastra com valores padrão se for um servidor novo."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM guild_config WHERE guild_id = ?", (guild_id,))
        row = cursor.fetchone()
        
        if not row:
            cursor.execute("INSERT INTO guild_config (guild_id) VALUES (?)", (guild_id,))
            conn.commit()
            cursor.execute("SELECT * FROM guild_config WHERE guild_id = ?", (guild_id,))
            row = cursor.fetchone()
            
        return dict(row)


def update_guild_setting(guild_id: int, key: str, value):
    """Atualiza uma configuração específica de um servidor."""
    with get_connection() as conn:
        cursor = conn.cursor()
        get_guild_config(guild_id)
        
        query = f"UPDATE guild_config SET {key} = ? WHERE guild_id = ?"
        cursor.execute(query, (value, guild_id))
        conn.commit()

# --- Funções Auxiliares para o DVR / Premium ---

def is_guild_premium(guild_id: int) -> bool:
    """Verifica se o servidor inteiro possui status Premium."""
    config = get_guild_config(guild_id)
    return bool(config.get("is_premium", 0))

def is_user_premium_in_guild(guild_id: int, user_id: int) -> bool:
    """Verifica se o usuário tem privilégios VIP/Premium dentro daquele servidor."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM server_premium_users WHERE guild_id = ? AND user_id = ?", 
            (guild_id, user_id)
        )
        return bool(cursor.fetchone())