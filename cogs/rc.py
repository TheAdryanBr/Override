# cogs/reload_cogs_single.py
import logging
from pathlib import Path
import discord
from discord import app_commands
from discord.ext import commands

from utils import OWNER_ID, PROTECTED_COGS

log = logging.getLogger("cog_loader")

def _list_cog_files() -> list[str]:
    cogs_dir = Path(__file__).parent.parent / "cogs"
    cogs = []
    if not cogs_dir.exists():
        return cogs
    for file in cogs_dir.glob("*.py"):
        if file.name.startswith("_"):
            continue
        cogs.append(f"cogs.{file.stem}")
    for folder in cogs_dir.iterdir():
        if folder.is_dir() and not folder.name.startswith("_"):
            if (folder / "__init__.py").exists():
                cogs.append(f"cogs.{folder.name}")
    return sorted(cogs)

def _is_protected(cog_name: str) -> bool:
    full_name = cog_name if cog_name.startswith("cogs.") else f"cogs.{cog_name}"
    for protected in PROTECTED_COGS:
        if full_name.startswith(protected):
            return True
    return False

class AdminReload(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._cog_cache = _list_cog_files()

    def _is_owner(self, user_id: int) -> bool:
        return int(user_id) == int(OWNER_ID)

    async def _cog_autocomplete(self, interaction: discord.Interaction, current: str):
        if not self._is_owner(interaction.user.id):
            return []
        choices = []
        for cog in self._cog_cache:
            display = cog.replace("cogs.", "")
            if current.lower() in display.lower():
                choices.append(app_commands.Choice(name=display, value=cog))
            if len(choices) >= 25:
                break
        return choices

    # único comando "cogs" com parâmetro de ação
    @app_commands.command(name="cogs", description="[OWNER] Gerenciamento de cogs do bot")
    @app_commands.describe(ação="Ação", cog="Cog alvo (quando aplicável)")
    @app_commands.choices(
        ação=[
            app_commands.Choice(name="load", value="load"),
            app_commands.Choice(name="reload", value="reload"),
            app_commands.Choice(name="unload", value="unload"),
            app_commands.Choice(name="list", value="list"),
        ]
    )
    @app_commands.autocomplete(cog=_cog_autocomplete)
    async def cogs(
        self,
        interaction: discord.Interaction,
        ação: app_commands.Choice[str],
        cog: str = None
    ):
        if not self._is_owner(interaction.user.id):
            await interaction.response.send_message("❌ Apenas o dono.", ephemeral=True)
            return

        action = ação.value

        # LIST não precisa de cog
        if action == "list":
            # atualizar cache
            self._cog_cache = _list_cog_files()
            loaded = set()
            for cog_name in self.bot.cogs.keys():
                for full_name in self._cog_cache:
                    if cog_name.lower() in full_name.lower():
                        loaded.add(full_name)
                        break
            available = set(self._cog_cache) - loaded
            protected = {c for c in self._cog_cache if _is_protected(c)}

            embed = discord.Embed(title="📦 Gerenciamento de Cogs", color=discord.Color.blue())
            loaded_lines = [f"{'🔒' if c in protected else '🟢'} `{c.replace('cogs.','')}`" for c in sorted(loaded)]
            embed.add_field(name=f"Carregados ({len(loaded)})", value="\n".join(loaded_lines) or "Nenhum", inline=False)
            avail_lines = [f"{'🔒' if c in protected else '⚪'} `{c.replace('cogs.','')}`" for c in sorted(available)]
            if avail_lines:
                embed.add_field(name=f"Disponíveis ({len(available)})", value="\n".join(avail_lines[:20]) + ("..." if len(avail_lines) > 20 else ""), inline=False)
            embed.set_footer(text="🔒 Protegido | 🟢 Carregado | ⚪ Disponível")
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        if not cog:
            await interaction.response.send_message("❌ Você precisa informar o nome do cog.", ephemeral=True)
            return

        full_name = cog if cog.startswith("cogs.") else f"cogs.{cog}"
        if _is_protected(full_name):
            await interaction.response.send_message(f"🔒 `{cog}` está protegido.", ephemeral=True)
            return

        try:
            if action == "reload":
                await self.bot.reload_extension(full_name)
                await interaction.response.send_message(f"🔄 `{cog}` recarregado.", ephemeral=True)
                log.info(f"Recarregado: {full_name}")
            elif action == "load":
                await self.bot.load_extension(full_name)
                await interaction.response.send_message(f"✅ `{cog}` carregado.", ephemeral=True)
                log.info(f"Carregado: {full_name}")
            elif action == "unload":
                await self.bot.unload_extension(full_name)
                await interaction.response.send_message(f"⏹️ `{cog}` descarregado.", ephemeral=True)
                log.info(f"Descarregado: {full_name}")
            else:
                await interaction.response.send_message("❌ Ação desconhecida.", ephemeral=True)
        except Exception as e:
            await interaction.response.send_message(f"❌ Falha: `{type(e).__name__}: {str(e)[:200]}`", ephemeral=True)
            log.exception(f"Erro na ação {action} {full_name}")

async def setup(bot: commands.Bot):
    await bot.add_cog(AdminReload(bot))