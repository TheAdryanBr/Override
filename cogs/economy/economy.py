import discord
from discord import app_commands
from discord.ext import commands
from pathlib import Path

from .views import InventarioView, LojaView  # Views importadas
from .database import DatabaseManager
from .services import InventoryService

class EconomiaCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.data_path = Path("data/economia")
        
        # Managers (inicializados lazy ou aqui)
        self.db = DatabaseManager(self.data_path / "database" / "economy.db")
        self.service = InventoryService(self.db, self.data_path)
        
        # Cache de imagens UI (carregado uma vez na RAM)
        self.ui_images = self._load_ui_images()
    
    def _load_ui_images(self) -> dict:
        """Carrega caminhos das imagens UI na inicialização"""
        ui_path = self.data_path / "imagens" / "ui"
        return {
            "home": ui_path / "home.png",
            "aba_itens": ui_path / "aba_itens.png",
            "aba_backgrounds": ui_path / "aba_backgrounds.png",
            "aba_cartas": ui_path / "aba_cartas.png",
            "aba_cores": ui_path / "aba_cores.png",
            "cofre": ui_path / "cofre.png",
        }
    
    @app_commands.command(name="inventario", description="Abre seu inventário")
    @app_commands.checks.cooldown(1, 5.0)  # Anti-spam
    async def inventario(self, interaction: discord.Interaction):
        """Comando principal - entry point"""
        view = InventarioView(self, interaction.user.id)
        
        # Envia mensagem efêmera com imagem home
        embed = discord.Embed(title="Inventário", color=0x2F3136)
        embed.set_image(url="attachment://home.png")
        
        await interaction.response.send_message(
            embed=embed,
            view=view,
            ephemeral=True,
            file=discord.File(self.ui_images["home"])
        )

    # Outros comandos: /loja, /cofre, etc.