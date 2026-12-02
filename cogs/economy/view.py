import discord
from discord.ui import Button, View, Select
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .cog import EconomiaCog

class InventarioView(View):
    """View principal do inventário - navegação entre abas"""
    
    def __init__(self, cog: 'EconomiaCog', user_id: int):
        super().__init__(timeout=300)  # 5 min timeout
        self.cog = cog
        self.user_id = user_id
        self.current_aba = "home"  # home, itens, backgrounds, cartas, cores
        
        # Adiciona botões iniciais
        self._setup_home_buttons()
    
    def _setup_home_buttons(self):
        """Tela inicial: [Itens] [Backgrounds] [Cartas] [Cores] [Cofre]"""
        self.clear_items()
        
        self.add_item(NavButton("🎒 Itens", "itens", discord.ButtonStyle.primary))
        self.add_item(NavButton("🖼️ Backgrounds", "backgrounds", discord.ButtonStyle.secondary))
        self.add_item(NavButton("🃏 Cartas", "cartas", discord.ButtonStyle.secondary))
        self.add_item(NavButton("🎨 Cores", "cores", discord.ButtonStyle.secondary))
        self.add_item(NavButton("🏦 Cofre", "cofre", discord.ButtonStyle.success))
    
    async def update_view(self, interaction: discord.Interaction, nova_aba: str):
        """Atualiza a mensagem efêmera ao clicar em botão"""
        self.current_aba = nova_aba
        
        # Muda os botões para mostrar qual está selecionado
        self._update_button_styles(nova_aba)
        
        # Carrega imagem correspondente (pré-fabricada)
        image_key = f"aba_{nova_aba}" if nova_aba != "home" else "home"
        image_path = self.cog.ui_images.get(image_key, self.cog.ui_images["home"])
        
        # Monta nova view específica da aba
        if nova_aba == "itens":
            content = "Selecione uma categoria de itens:"
            # Aqui entraria uma sub-view ou alteração dos botões
        elif nova_aba == "backgrounds":
            content = "Seus backgrounds:"
        else:
            content = "Inventário"
        
        # Edita a mensagem existente (não cria nova)
        embed = discord.Embed(description=content, color=0x2F3136)
        embed.set_image(url=f"attachment://{image_key}.png")
        
        await interaction.response.edit_message(
            embed=embed,
            view=self,
            attachments=[discord.File(image_path)]
        )
    
    def _update_button_styles(self, active: str):
        """Destaca o botão ativo (verde/azul) e apaga os outros"""
        for item in self.children:
            if isinstance(item, NavButton):
                if item.aba_id == active:
                    item.style = discord.ButtonStyle.success  # Verde = ativo
                else:
                    item.style = discord.ButtonStyle.secondary  # Cinza = inativo

class NavButton(Button):
    """Botão de navegação entre abas"""
    def __init__(self, label: str, aba_id: str, style: discord.ButtonStyle):
        super().__init__(label=label, style=style)
        self.aba_id = aba_id
    
    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.view.user_id:
            await interaction.response.send_message("Não é seu inventário!", ephemeral=True)
            return
        
        # Atualiza a view principal
        await self.view.update_view(interaction, self.aba_id)