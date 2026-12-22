# main.py — RENDER SAFE / FUTURE PROOF

import os
import traceback
import asyncio
import logging
import threading
import webhook_server

import discord
from keep_alive import app, serve_foreground
from discord.ext import commands
from dotenv import load_dotenv
from utils import OWNER_ID, GUILD_ID

# Importação do gerenciador do banco de dados das guilds
from data.guilds.guild_manager import init_guild_db, get_guild_config

load_dotenv()

# ✅ WelcomeBridge (instância global como na estrutura original)
from cogs.ai_chat.welcome_bridge import WelcomeBridge

# ─────────────────────────────
# LOGS
# ─────────────────────────────
logging.basicConfig(level=logging.INFO)
logging.getLogger("discord.http").setLevel(logging.WARNING)

# ─────────────────────────────
# TOKEN
# ─────────────────────────────
def _read_secret_file(paths):
    for p in paths:
        try:
            if os.path.isfile(p):
                with open(p, "r") as f:
                    s = f.read().strip()
                    if s:
                        return s
        except Exception:
            pass
    return None


TOKEN = (
    os.getenv("DISCORD_TOKEN")
    or os.getenv("TOKEN")
    or _read_secret_file([
        "/etc/secrets/DISCORD_TOKEN",
        "/etc/secrets/discord_token",
        "/run/secrets/discord_token",
        "/var/run/secrets/discord_token",
        "./.env.discord",
    ])
)

if not TOKEN:
    raise RuntimeError("❌ DISCORD_TOKEN não encontrado")

TOKEN = TOKEN.strip()
if TOKEN.lower().startswith("bot "):
    TOKEN = TOKEN[4:].strip()

# ─────────────────────────────
# INTENTS
# ─────────────────────────────
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.presences = True
intents.guilds = True
intents.messages = True
intents.dm_messages = True
intents.typing = True

# Instância única da ponte do welcome
welcome_bridge = WelcomeBridge()

# ─────────────────────────────
# BOT CLASS
# ─────────────────────────────
class OverrideBot(commands.Bot):
    async def setup_hook(self) -> None:
        # 1) Inicializa o banco de dados de configurações por servidor (Multi-Guild)
        init_guild_db()

        # 2) Carrega todos os cogs dinamicamente da pasta ./cogs
        print("\n📦 Cogs")
        cogs_dir = "./cogs"
        
        cog_files = []
        if os.path.exists(cogs_dir):
            for file in sorted(os.listdir(cogs_dir)):
                # Ignora arquivos que não sejam .py ou que comecem com _ ou .
                if file.endswith(".py") and not file.startswith(("_", ".")):
                    cog_files.append(f"cogs.{file[:-3]}")
        
        cog_files = []
        if os.path.exists(cogs_dir):
            for file in sorted(os.listdir(cogs_dir)):
                # Ignora arquivos que não sejam .py ou que comecem com _ ou .
                if file.endswith(".py") and not file.startswith(("_", ".")):
                    cog_files.append(f"cogs.{file[:-3]}")

        # Cogs agrupados na subpasta cogs/gep/
        gep_dir = os.path.join(cogs_dir, "gep")
        if os.path.isdir(gep_dir):
            for file in sorted(os.listdir(gep_dir)):
                if file.endswith(".py") and not file.startswith(("_", ".")):
                    cog_files.append(f"cogs.gep.{file[:-3]}")
                    
        # Códigos de cores ANSI para o terminal
        COLOR_GREEN = "\033[92m"
        COLOR_RED = "\033[91m"
        COLOR_RESET = "\033[0m"           

        for cog in cog_files:
            cog_module_name = cog.split(".")[-1]
            try:
                await self.load_extension(cog)
                
                loaded_cog_name = cog_module_name
                for ext_name, ext_mod in self.extensions.items():
                    if ext_name == cog:
                        for c_name, c_inst in self.cogs.items():
                            if c_inst.__module__ == ext_mod.__name__:
                                loaded_cog_name = c_name
                                break
                                
                # Exibe [OK] em Verde
                print(f" - {loaded_cog_name}\n   {COLOR_GREEN}[OK]{COLOR_RESET}")
            except Exception as e:
                # Exibe [ERRO] em Vermelho
                print(f" - {cog_module_name}\n   {COLOR_RED}[ERRO]: {e}{COLOR_RESET}")

        # 3) Sync automático no servidor de testes principal
        if GUILD_ID:
            guild_obj = discord.Object(id=GUILD_ID)
            try:
                self.tree.copy_global_to(guild=guild_obj)
                synced = await self.tree.sync(guild=guild_obj)
                print(f"\n[AUTO SYNC] GUILD ok: {len(synced)} comandos no servidor principal ({GUILD_ID}).")
            except Exception:
                print("\n[AUTO SYNC] Falhou no servidor principal")
                traceback.print_exc()

bot = OverrideBot(command_prefix="!", intents=intents)

# ─────────────────────────────
# EVENTS
# ─────────────────────────────
@bot.event
async def on_ready():
    print(f"✅ [LOGADO] {bot.user} está online")

@bot.event
async def on_member_join(member: discord.Member):
    try:
        welcome_bridge.notify_join(member)
    except Exception:
        traceback.print_exc()

@bot.event
async def on_guild_join(guild: discord.Guild):
    """Sincroniza automaticamente os comandos slash ao entrar em um novo servidor."""
    print(f"[NOVO SERVIDOR] Entrou em: {guild.name} (ID: {guild.id})")
    try:
        bot.tree.copy_global_to(guild=guild)
        synced = await bot.tree.sync(guild=guild)
        print(f"[AUTO SYNC] {len(synced)} comandos sincronizados com sucesso em '{guild.name}'!")
    except Exception as e:
        print(f"[AUTO SYNC ERRO] Falha ao sincronizar em '{guild.name}': {e}")

# ─────────────────────────────
# SYNC COMMANDS
# ─────────────────────────────
@bot.command(name="sync")
async def sync_cmd(ctx: commands.Context, scope: str = "here"):
    """
    Sincroniza os comandos Slash.
    Uso:
      !sync          -> Sincroniza localmente no servidor ATUAL.
      !sync global   -> Sincroniza GLOBALMENTE em todos os servidores.
    """
    if ctx.author.id != OWNER_ID:
        return

    try:
        if scope.lower() == "global":
            synced = await bot.tree.sync()
            await ctx.send(f"🌐 **Sync GLOBAL ok:** {len(synced)} comandos sincronizados globalmente!")
            return

        # Sincroniza localmente no servidor onde o comando foi digitado
        target_guild = ctx.guild if ctx.guild else discord.Object(id=GUILD_ID)
        
        bot.tree.copy_global_to(guild=target_guild)
        synced = await bot.tree.sync(guild=target_guild)
        
        guild_name = getattr(target_guild, "name", f"ID {GUILD_ID}")
        await ctx.send(f"✅ **Sync ok:** {len(synced)} comandos sincronizados no servidor **{guild_name}**!")
    except Exception as e:
        await ctx.send(f"❌ Falha no sync: `{type(e).__name__}: {e}`")
        traceback.print_exc()

# ─────────────────────────────
# BOT MAIN
# ─────────────────────────────
async def main():
    await bot.start(TOKEN)

# ─────────────────────────────
# ENTRYPOINT
# ─────────────────────────────
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    threading.Thread(
        target=lambda: serve_foreground(app, port=port),
        daemon=True
    ).start()
    print(f"[FLASK] Servindo em porta {port}")

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Encerrando…")
    except Exception:
        traceback.print_exc()