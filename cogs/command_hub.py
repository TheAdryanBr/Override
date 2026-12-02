# cogs/command_hub.py - Centralizador de Comandos e Permissões

from typing import Union, List
import discord
from discord import app_commands
from discord.ext import commands

# Imports das lógicas de cada cog/módulo
# (Certifique-se de que a função existe no arquivo original)
try:
    from cogs.promo import run_promo_command
except ImportError:
    async def run_promo_command(interaction: discord.Interaction, codigo: str):
        await interaction.response.send_message(f"🎉 Lógica de Promo: {codigo}", ephemeral=True)

# Tenta carregar o gerenciador de configurações por servidor
try:
    from data.guilds.guild_manager import get_guild_config
    HAS_GUILD_MANAGER = True
except ImportError:
    HAS_GUILD_MANAGER = False

# ID Fixo do seu servidor principal (Spawnpoint)
SPAWNPOINT_GUILD_ID = 1505491227150127115


# ==================== VERIFICADOR DE PERMISSÕES ====================

def check_permission(
    role_keys: Union[str, List[str]] = None, 
    spawnpoint_only: bool = False
):
    """
    Check customizado flexível:
    - role_keys: Aceita 'admin_role' ou ['admin_role', 'mod_role']
    - spawnpoint_only: Se True, restringe o comando APENAS ao Spawnpoint
    """
    if isinstance(role_keys, str):
        role_keys = [role_keys]

    async def predicate(interaction: discord.Interaction) -> bool:
        guild = interaction.guild
        if not guild:
            return False

        # 1. Trava do Spawnpoint
        if spawnpoint_only and guild.id != SPAWNPOINT_GUILD_ID:
            await interaction.response.send_message(
                "❌ Este comando é exclusivo do servidor **Spawnpoint**.", 
                ephemeral=True
            )
            return False

        # 2. Dono do Bot ou Administrador NATIVO do Discord (passa direto)
        if interaction.user.guild_permissions.administrator or await interaction.client.is_owner(interaction.user):
            return True

        # 3. Validação de cargos configurados no guild_manager
        if role_keys and HAS_GUILD_MANAGER:
            config = get_guild_config(guild.id)
            user_role_ids = {r.id for r in interaction.user.roles}

            for key in role_keys:
                required_role_id = config.get(key)
                if required_role_id and int(required_role_id) in user_role_ids:
                    return True

        await interaction.response.send_message(
            "🚫 Você não tem a permissão necessária para executar este comando.", 
            ephemeral=True
        )
        return False

    return app_commands.check(predicate)


# ==================== HUB DE COMANDOS ====================

class CommandHubCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    # -------------------------------------------------------------
    # COMANDO: /promo
    # Configuração: Exclusivo Spawnpoint + Permissão 'admin_role' ou 'mod_role'
    # -------------------------------------------------------------
    @app_commands.command(name="promo", description="[STAFF] Gerenciar códigos de promoção.")
    @check_permission(role_keys=["admin_role", "mod_role"], spawnpoint_only=True)
    async def promo_slash(self, interaction: discord.Interaction, codigo: str):
        await run_promo_command(interaction, codigo)

    # -------------------------------------------------------------
    # COMANDO: /clear (Exemplo de comando liberado pra outros servidores)
    # -------------------------------------------------------------
    @app_commands.command(name="clear", description="[STAFF] Limpar mensagens do canal.")
    @check_permission(role_keys=["admin_role", "mod_role"], spawnpoint_only=False)
    async def clear_slash(self, interaction: discord.Interaction, quantidade: int):
        if quantidade < 1 or quantidade > 100:
            await interaction.response.send_message("❌ Informe um número entre 1 e 100.", ephemeral=True)
            return
            
        await interaction.response.defer(ephemeral=True)
        deleted = await interaction.channel.purge(limit=quantidade)
        await interaction.followup.send(f"🧹 `{len(deleted)}` mensagens apagadas.", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(CommandHubCog(bot))