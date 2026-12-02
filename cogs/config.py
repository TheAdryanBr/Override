import discord
from discord import app_commands
from discord.ext import commands

# Importação do gerenciador de banco de dados
from data.guilds.guild_manager import get_guild_config, update_guild_setting, get_connection

class ConfigCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    config_group = app_commands.Group(
        name="config",
        description="Gerencia as configurações do bot no servidor"
    )

    # ─── SUBCOMANDO: /config freegames ───
    @config_group.command(name="freegames", description="Configura o canal e cargo para jogos grátis")
    @app_commands.checks.has_permissions(administrator=True)
    async def config_freegames(
        self,
        interaction: discord.Interaction,
        canal: discord.TextChannel = None,
        cargo: discord.Role = None
    ):
        """Define o canal e o cargo de notificação de jogos grátis."""
        guild_id = interaction.guild_id
        changes = []

        if canal:
            update_guild_setting(guild_id, "free_games_channel", canal.id)
            changes.append(f"• **Canal de Jogos Grátis:** {canal.mention}")

        if cargo:
            update_guild_setting(guild_id, "free_games_role", cargo.id)
            changes.append(f"• **Cargo de Menção:** {cargo.mention}")

        if not changes:
            return await interaction.response.send_message(
                "❌ Selecione pelo menos uma opção para alterar!", ephemeral=True
            )

        embed = discord.Embed(
            title="⚙️ Configurações de Jogos Grátis Atualizadas",
            description="\n".join(changes),
            color=discord.Color.green()
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ─── SUBCOMANDO: /config boosters ───
    @config_group.command(name="boosters", description="Configura o canal e cargos do sistema de Boosters")
    @app_commands.checks.has_permissions(administrator=True)
    async def config_boosters(
        self,
        interaction: discord.Interaction,
        canal: discord.TextChannel = None,
        cargo_booster: discord.Role = None,
        cargo_customizado: discord.Role = None
    ):
        guild_id = interaction.guild_id
        changes = []

        if canal:
            update_guild_setting(guild_id, "boosters_channel", canal.id)
            changes.append(f"• **Canal do Ranking:** {canal.mention}")

        if cargo_booster:
            update_guild_setting(guild_id, "booster_role", cargo_booster.id)
            changes.append(f"• **Cargo de Booster Oficial:** {cargo_booster.mention}")

        if cargo_customizado:
            update_guild_setting(guild_id, "custom_booster_role", cargo_customizado.id)
            changes.append(f"• **Cargo Recompensa/Customizado:** {cargo_customizado.mention}")

        if not changes:
            return await interaction.response.send_message(
                "❌ Selecione pelo menos uma opção para alterar!", ephemeral=True
            )

        embed = discord.Embed(
            title="⚙️ Configurações do Módulo de Boosters Atualizadas",
            description="\n".join(changes),
            color=discord.Color.green()
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ─── SUBCOMANDO: /config dvr ───
    @config_group.command(name="dvr", description="Configura um canal gatilho e o delay de criação")
    @app_commands.checks.has_permissions(administrator=True)
    async def config_dvr(
        self,
        interaction: discord.Interaction,
        canal_gatilho: discord.VoiceChannel,
        nome_predefinido: str = "𝐋𝐨𝐛𝐛𝐲 {number}",
        delay: int = 3
    ):
        """Vincula um canal fixo e define o delay em segundos para evitar spam."""
        guild_id = interaction.guild_id
        categoria = canal_gatilho.category

        if not categoria:
            return await interaction.response.send_message(
                "❌ O canal de voz escolhido **não está em nenhuma categoria**! Mova-o para uma categoria antes.",
                ephemeral=True
            )

        # Garante limites aceitáveis para o delay anti-spam
        delay = max(1, min(delay, 60))

        with get_connection() as conn:
            cursor = conn.cursor()
            
            # 1. Salva ou atualiza a categoria na tabela dvr_categories
            cursor.execute("""
                INSERT INTO dvr_categories (category_id, guild_id, template_name)
                VALUES (?, ?, ?)
                ON CONFLICT(category_id) DO UPDATE SET template_name = excluded.template_name
            """, (categoria.id, guild_id, nome_predefinido))

            # 2. Registra o canal gatilho associando-o à categoria detectada e ao cooldown
            cursor.execute("""
                INSERT INTO dvr_triggers (trigger_id, category_id, guild_id, cooldown)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(trigger_id) DO UPDATE SET category_id = excluded.category_id, cooldown = excluded.cooldown
            """, (canal_gatilho.id, categoria.id, guild_id, delay))

            conn.commit()

        embed = discord.Embed(
            title="⚙️ Configuração do DVR Atualizada",
            description=(
                f"• **Canal Gatilho (Fixo):** {canal_gatilho.mention}\n"
                f"• **Categoria Detectada:** `{categoria.name}`\n"
                f"• **Formato do Nome:** `{nome_predefinido}`\n"
                f"• **Delay de Criação:** `{delay}s`"
            ),
            color=discord.Color.green()
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ─── SUBCOMANDO: /config status ───
    @config_group.command(name="status", description="Exibe as configurações atuais do servidor")
    @app_commands.checks.has_permissions(administrator=True)
    async def config_status(self, interaction: discord.Interaction):
        """Mostra o que já está configurado no servidor atual."""
        config = get_guild_config(interaction.guild_id)

        # Módulo Boosters
        b_channel = interaction.guild.get_channel(config.get("boosters_channel") or 0)
        b_role = interaction.guild.get_role(config.get("booster_role") or 0)
        c_role = interaction.guild.get_role(config.get("custom_booster_role") or 0)

        # Módulo Free Games
        fg_channel = interaction.guild.get_channel(config.get("free_games_channel") or 0)
        fg_role = interaction.guild.get_role(config.get("free_games_role") or 0)

        # Módulo DVR (Busca os gatilhos cadastrados)
        dvr_info = []
        with get_connection() as conn:
            rows = conn.execute("""
                SELECT t.trigger_id, c.template_name, t.cooldown
                FROM dvr_triggers t
                JOIN dvr_categories c ON t.category_id = c.category_id
                WHERE t.guild_id = ?
            """, (interaction.guild_id,)).fetchall()
            
            for row in rows:
                vc = interaction.guild.get_channel(row["trigger_id"])
                if vc:
                    cooldown = row.get("cooldown", 3)
                    dvr_info.append(f"• {vc.mention} → `{row['template_name']}` (Delay: {cooldown}s)")

        embed = discord.Embed(
            title=f"📋 Painel de Configurações — {interaction.guild.name}",
            color=discord.Color.blue()
        )

        embed.add_field(
            name="🚀 Sistema de Boosters",
            value=(
                f"**Canal:** {b_channel.mention if b_channel else '`Não configurado`'}\n"
                f"**Cargo Booster:** {b_role.mention if b_role else '`Não configurado`'}\n"
                f"**Cargo Recompensa:** {c_role.mention if c_role else '`Não configurado`'}"
            ),
            inline=False
        )

        embed.add_field(
            name="🎮 Jogos Grátis",
            value=(
                f"**Canal:** {fg_channel.mention if fg_channel else '`Não configurado`'}\n"
                f"**Cargo de Menção:** {fg_role.mention if fg_role else '`Não configurado`'}"
            ),
            inline=False
        )

        embed.add_field(
            name="🎙️ Módulo DVR",
            value="\n".join(dvr_info) if dvr_info else "`Nenhum canal gatilho configurado`",
            inline=False
        )

        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(ConfigCog(bot))