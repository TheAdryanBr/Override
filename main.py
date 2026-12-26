# main.py

import os
import asyncio
import logging
import traceback

import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

from utils import OWNER_ID, GUILD_ID
from data.guilds.guild_manager import init_guild_db

# ─────────────────────────────
# CONFIGURAÇÕES GERAIS
# ─────────────────────────────
DEBUG = False

# Cogs pausados de propósito (nome do arquivo sem .py ou caminho "cogs.nome")
IGNORED_COGS = {
    "lives",
    "duplicata_detector",
}


def debug_log(msg: str) -> None:
    if DEBUG:
        print(f"[DEBUG] {msg}")


# ─────────────────────────────
# LOGS
# ─────────────────────────────
logging.basicConfig(
    level=logging.DEBUG if DEBUG else logging.INFO,
    format="%(levelname)s:%(name)s:%(message)s",
)
# Silencia ruído de reconexão/DNS (ex.: queda diária das 03:41), mantendo erros reais
logging.getLogger("discord.http").setLevel(logging.ERROR)
logging.getLogger("discord.client").setLevel(logging.ERROR)
logging.getLogger("discord.gateway").setLevel(logging.ERROR)

# ─────────────────────────────
# TOKEN
# ─────────────────────────────
TOKEN = os.getenv("DISCORD_TOKEN") or os.getenv("TOKEN")
if not TOKEN:
    raise RuntimeError("❌ DISCORD_TOKEN não encontrado no .env ou nas variáveis de ambiente")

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
intents.typing = False  # Não precisa receber eventos de "digitando..."

# ─────────────────────────────
# WELCOME BRIDGE (opcional — depende de cogs/ai_chat)
# ─────────────────────────────
welcome_bridge = None
if "ai_chat" not in IGNORED_COGS:
    try:
        from cogs.ai_chat.welcome_bridge import WelcomeBridge
        welcome_bridge = WelcomeBridge()
    except Exception as e:
        print(f"[AVISO] WelcomeBridge indisponível ({type(e).__name__}: {e})")


# ─────────────────────────────
# BOT CLASS
# ─────────────────────────────
class OverrideBot(commands.Bot):
    def _discover_cogs(self) -> list[str]:
        """Lista os módulos de cogs em ./cogs e ./cogs/gep."""
        cogs_dir = "./cogs"
        cog_files: list[str] = []

        # Cogs soltos em cogs/
        if os.path.isdir(cogs_dir):
            for file in sorted(os.listdir(cogs_dir)):
                if file.endswith(".py") and not file.startswith(("_", ".")):
                    cog_files.append(f"cogs.{file[:-3]}")

        # Cogs agrupados na subpasta cogs/gep/
        gep_dir = os.path.join(cogs_dir, "gep")
        if os.path.isdir(gep_dir):
            for file in sorted(os.listdir(gep_dir)):
                if file.endswith(".py") and not file.startswith(("_", ".")):
                    cog_files.append(f"cogs.gep.{file[:-3]}")

        return cog_files

    async def setup_hook(self) -> None:
        # 1) Garante a tabela do banco de servidores (data/guilds/guilds.db)
        init_guild_db()

        # 2) Carrega os cogs dinamicamente
        print("\n📦 Cogs")
        COLOR_GREEN = "\033[92m"
        COLOR_YELLOW = "\033[93m"
        COLOR_RED = "\033[91m"
        COLOR_RESET = "\033[0m"

        for cog in self._discover_cogs():
            cog_module_name = cog.split(".")[-1]

            if cog_module_name in IGNORED_COGS or cog in IGNORED_COGS:
                print(f" - {cog_module_name}\n   {COLOR_YELLOW}[PAUSADO]{COLOR_RESET}")
                continue

            try:
                await self.load_extension(cog)
                ext_mod = self.extensions.get(cog)
                loaded_cog_name = next(
                    (
                        c_name
                        for c_name, c_inst in self.cogs.items()
                        if ext_mod and c_inst.__module__ == ext_mod.__name__
                    ),
                    cog_module_name,
                )
                print(f" - {loaded_cog_name}\n   {COLOR_GREEN}[OK]{COLOR_RESET}")
            except Exception as e:
                print(f" - {cog_module_name}\n   {COLOR_RED}[ERRO]: {e}{COLOR_RESET}")
                if DEBUG:
                    traceback.print_exc()


bot = OverrideBot(command_prefix="!", intents=intents)


# ─────────────────────────────
# EVENTS
# ─────────────────────────────
@bot.event
async def on_ready():
    print(f"\n✅ [LOGADO] {bot.user} está online")


@bot.event
async def on_member_join(member: discord.Member):
    if welcome_bridge is None:
        return
    try:
        welcome_bridge.notify_join(member)
    except Exception:
        traceback.print_exc()


@bot.event
async def on_guild_join(guild: discord.Guild):
    print(f"[NOVO SERVIDOR] Entrou em: {guild.name} (ID: {guild.id})")


# ─────────────────────────────
# SYNC COMMANDS (APENAS OWNER)
# ─────────────────────────────
def _is_bot_owner(ctx: commands.Context) -> bool:
    return ctx.author.id == int(OWNER_ID)


def _fmt_mem_cmds(cmds) -> str:
    if not cmds:
        return "*(nenhum)*"
    items = []
    for c in sorted(cmds, key=lambda x: x.name):
        if isinstance(c, discord.app_commands.Group):
            subs = ", ".join(sorted(s.name for s in c.commands))
            items.append(f"`/{c.name}` ({subs})" if subs else f"`/{c.name}`")
        else:
            items.append(f"`/{c.name}`")
    return ", ".join(items)


def _fmt_api_cmds(cmds) -> str:
    if not cmds:
        return "*(nenhum)*"
    return ", ".join(f"`/{c.name}`" for c in sorted(cmds, key=lambda x: x.name))


async def _send_chunks(ctx: commands.Context, text: str) -> None:
    if len(text) <= 1950:
        await ctx.send(text)
        return
    for i in range(0, len(text), 1950):
        await ctx.send(text[i:i + 1950])


def _resolve_target_guild(ctx: commands.Context, guild_id: int | None):
    if guild_id is not None:
        return bot.get_guild(guild_id) or discord.Object(id=guild_id)
    return ctx.guild


@bot.group(name="sync", invoke_without_command=True)
async def sync_group(ctx: commands.Context):
    if not _is_bot_owner(ctx):
        return
    await ctx.send(
        "**Comandos de sincronização (Owner):**\n"
        "• `!sync status [guild_id]` — mostra comandos em memória, API global e API local\n"
        "• `!sync local [guild_id]` — copia globais para esta guilda (teste instantâneo)\n"
        "• `!sync clear [guild_id]` — apaga todos os comandos locais presos nesta guilda\n"
        "• `!sync exclusivos [guild_id]` — sincroniza só comandos exclusivos da guilda (ex.: `/oferta`)\n"
        "• `!sync global` — publica a árvore global e remove comandos globais antigos"
    )


@sync_group.command(name="status")
async def sync_status(ctx: commands.Context, guild_id: int | None = None):
    if not _is_bot_owner(ctx):
        return

    target = _resolve_target_guild(ctx, guild_id)
    try:
        mem_global = bot.tree.get_commands()
        api_global = await bot.tree.fetch_commands()

        lines = [
            f"📦 **Memória Global ({len(mem_global)}):** {_fmt_mem_cmds(mem_global)}",
            f"🌐 **API Global ({len(api_global)}):** {_fmt_api_cmds(api_global)}",
        ]

        if target:
            gname = getattr(target, "name", f"ID {target.id}")
            mem_guild = bot.tree.get_commands(guild=target)
            api_guild = await bot.tree.fetch_commands(guild=target)
            lines.append(f"🧪 **Memória Local — {gname} ({len(mem_guild)}):** {_fmt_mem_cmds(mem_guild)}")
            lines.append(f"📌 **API Local — {gname} ({len(api_guild)}):** {_fmt_api_cmds(api_guild)}")

        await _send_chunks(ctx, "\n".join(lines))
    except Exception as e:
        await ctx.send(f"❌ Falha ao consultar status: `{type(e).__name__}: {e}`")
        traceback.print_exc()


@sync_group.command(name="local")
async def sync_local(ctx: commands.Context, guild_id: int | None = None):
    if not _is_bot_owner(ctx):
        return

    target = _resolve_target_guild(ctx, guild_id)
    if not target:
        return await ctx.send("❌ Rode dentro de um servidor ou informe o ID: `!sync local <guild_id>`.")

    gname = getattr(target, "name", f"ID {target.id}")
    try:
        bot.tree.copy_global_to(guild=target)
        synced = await bot.tree.sync(guild=target)
        await _send_chunks(
            ctx,
            f"✅ **Sync LOCAL ok** em **{gname}** ({len(synced)}): {_fmt_api_cmds(synced)}\n"
            f"ℹ️ *Quando terminar os testes, rode `!sync clear` nessa guilda para não duplicar com o global.*"
        )
    except Exception as e:
        await ctx.send(f"❌ Falha no sync local: `{type(e).__name__}: {e}`")
        traceback.print_exc()


@sync_group.command(name="clear")
async def sync_clear(ctx: commands.Context, guild_id: int | None = None):
    if not _is_bot_owner(ctx):
        return

    target = _resolve_target_guild(ctx, guild_id)
    if not target:
        return await ctx.send("❌ Rode dentro de um servidor ou informe o ID: `!sync clear <guild_id>`.")

    gname = getattr(target, "name", f"ID {target.id}")
    try:
        before = await bot.tree.fetch_commands(guild=target)
        bot.tree.clear_commands(guild=target)
        await bot.tree.sync(guild=target)

        if not before:
            return await ctx.send(
                f"ℹ️ Não havia comandos locais presos em **{gname}**.\n"
                f"Se ainda aparece lixo no menu `/`, ele está na **API Global** — confira com `!sync status` e limpe com `!sync global`."
            )

        extra = ""
        if target.id == int(GUILD_ID):
            extra = "\n⚠️ *Como é o servidor principal, exclusivos (ex.: `/oferta`) também saíram. Reinicie o bot e rode `!sync exclusivos` para restaurar só eles.*"

        await _send_chunks(
            ctx,
            f"🧹 **Limpos {len(before)} comando(s) local(is)** em **{gname}**: {_fmt_api_cmds(before)}{extra}"
        )
    except Exception as e:
        await ctx.send(f"❌ Falha ao limpar comandos locais: `{type(e).__name__}: {e}`")
        traceback.print_exc()


@sync_group.command(name="exclusivos")
async def sync_exclusivos(ctx: commands.Context, guild_id: int | None = None):
    if not _is_bot_owner(ctx):
        return

    target = _resolve_target_guild(ctx, guild_id)
    if not target:
        return await ctx.send("❌ Rode dentro de um servidor ou informe o ID: `!sync exclusivos <guild_id>`.")

    gname = getattr(target, "name", f"ID {target.id}")
    global_names = {c.name for c in bot.tree.get_commands()}
    guild_cmds = bot.tree.get_commands(guild=target)
    copied = [c.name for c in guild_cmds if c.name in global_names]

    if copied:
        lista = ", ".join(f"`/{n}`" for n in sorted(copied))
        return await ctx.send(
            f"⚠️ Há cópias globais em memória para **{gname}** ({lista}) — provavelmente por um `!sync local` anterior.\n"
            f"Reinicie o bot (sem rodar `!sync local`) e depois use `!sync exclusivos` para evitar duplicatas."
        )

    try:
        synced = await bot.tree.sync(guild=target)
        await _send_chunks(
            ctx,
            f"🎯 **Sync EXCLUSIVOS ok** em **{gname}** ({len(synced)}): {_fmt_api_cmds(synced)}"
        )
    except Exception as e:
        await ctx.send(f"❌ Falha no sync de exclusivos: `{type(e).__name__}: {e}`")
        traceback.print_exc()


@sync_group.command(name="global")
async def sync_global(ctx: commands.Context):
    if not _is_bot_owner(ctx):
        return

    try:
        msg = await ctx.send("🔄 Sincronizando globalmente na API do Discord...")
        before = await bot.tree.fetch_commands()
        synced = await bot.tree.sync()

        before_names = {c.name for c in before}
        after_names = {c.name for c in synced}
        added = sorted(after_names - before_names)
        removed = sorted(before_names - after_names)

        parts = [f"🌐 **Sync GLOBAL ok ({len(synced)}):** {_fmt_api_cmds(synced)}"]
        if added:
            parts.append("➕ **Adicionados:** " + ", ".join(f"`/{n}`" for n in added))
        if removed:
            parts.append("🗑️ **Removidos:** " + ", ".join(f"`/{n}`" for n in removed))
        parts.append("ℹ️ *Pode levar alguns minutos (até ~1h) para propagar; no PC aperte `Ctrl + R`.*")

        await msg.edit(content="\n".join(parts)[:1950])
    except Exception as e:
        await ctx.send(f"❌ Falha no sync global: `{type(e).__name__}: {e}`")
        traceback.print_exc()
        
# ─────────────────────────────
# ENTRYPOINT
# ─────────────────────────────
async def main():
    async with bot:
        await bot.start(TOKEN)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Encerrando…")
    except Exception:
        traceback.print_exc()