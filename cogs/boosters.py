# cogs/boosters.py - Sistema de Ranking de Boosters (SQLite)

import os
import math
import asyncio
import sqlite3
from datetime import datetime, timezone
from typing import Optional, List, Tuple
import discord
from discord.ext import commands
from discord.ui import View, Button, button

# Tenta importar gerenciador multi-guild ou utilitários estáticos
try:
    from data.guilds.guild_manager import get_guild_config
    HAS_GUILD_MANAGER = True
except ImportError:
    HAS_GUILD_MANAGER = False

try:
    from utils import GUILD_ID, BOOSTER_ROLE_ID, CUSTOM_BOOSTER_ROLE_ID, BOOSTER_RANK_CHANNEL_ID
except ImportError:
    GUILD = None
    BOOSTER_ROLE = None
    CUSTOM_BOOSTER_ROLE = None
    BOOSTER_RANK_CHANNEL = None

# ============ CONFIGURAÇÃO DE PATH ============
BASE_DIR = os.path.dirname(os.path.dirname(__file__))
BOOSTERS_DATA_DIR = os.path.join(BASE_DIR, "data", "boosters")
os.makedirs(BOOSTERS_DATA_DIR, exist_ok=True)

DB_PATH = os.environ.get("BOOSTERS_DB_PATH", os.path.join(BOOSTERS_DATA_DIR, "boosters.db"))


# ==================== REPOSITÓRIO SQLITE ====================

class BoosterRepository:
    """Persistência dos boosters e dos dados da mensagem fixa."""
    
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._init_db()
    
    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS boosters (
                    user_id TEXT PRIMARY KEY,
                    start_time TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS fixed_messages (
                    guild_id TEXT PRIMARY KEY,
                    channel_id TEXT NOT NULL,
                    message_id TEXT NOT NULL
                )
            """)
            conn.commit()
    
    def get_all(self) -> dict:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute("SELECT user_id, start_time FROM boosters")
            return {row[0]: row[1] for row in cursor.fetchall()}
    
    def set(self, user_id: str, start_time: str):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO boosters (user_id, start_time) VALUES (?, ?)",
                (user_id, start_time)
            )
            conn.commit()
    
    def delete(self, user_id: str):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM boosters WHERE user_id = ?", (user_id,))
            conn.commit()
            
    def save_fixed_message(self, guild_id: int, channel_id: str, message_id: str):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO fixed_messages (guild_id, channel_id, message_id) VALUES (?, ?, ?)",
                (str(guild_id), str(channel_id), str(message_id))
            )
            conn.commit()

    def get_fixed_message(self, guild_id: int) -> Optional[Tuple[str, str]]:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute("SELECT channel_id, message_id FROM fixed_messages WHERE guild_id = ?", (str(guild_id),))
            row = cursor.fetchone()
            return (row[0], row[1]) if row else None


# ==================== UTILITÁRIOS E EMBEDS ====================

def format_relative_time(start_time: datetime) -> str:
    """Formata o tempo relativo de impulso."""
    if start_time.tzinfo is None:
        start_time = start_time.replace(tzinfo=timezone.utc)
        
    now = datetime.now(timezone.utc)
    diff = now - start_time
    
    days = diff.days
    hours = diff.seconds // 3600
    minutes = (diff.seconds % 3600) // 60
    
    parts = []
    if days > 0:
        parts.append(f"{days} dia{'s' if days > 1 else ''}")
    if hours > 0:
        parts.append(f"{hours} hora{'s' if hours > 1 else ''}")
    if minutes > 0 and days == 0:
        parts.append(f"{minutes} min")
    
    if not parts:
        return "há poucos segundos"
    
    if len(parts) == 1:
        return f"há {parts[0]}"
    return f"há {', '.join(parts[:-1])} e {parts[-1]}"


def build_boosters_embeds(boosters: List[Tuple], page: int = 0, per_page: int = 10) -> List[discord.Embed]:
    """Cria múltiplos embeds simétricos e idênticos (um para cada membro) com foto individual."""
    if not boosters:
        embed = discord.Embed(
            title="🚀 Ranking de Impulsionadores (Boosters)",
            description="*Nenhum booster ativo no momento neste servidor.*",
            color=discord.Color.from_rgb(244, 127, 255)
        )
        return [embed]

    start = page * per_page
    end = min(start + per_page, len(boosters))
    total_pages = max(1, math.ceil(len(boosters) / per_page))
    page_num = page + 1
    
    slice_boosters = boosters[start:end]
    embeds = []
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}

    for idx, (member, start_time) in enumerate(slice_boosters, start=start + 1):
        name = getattr(member, "display_name", getattr(member, "name", f"Usuário ({member.id})"))
        time_str = format_relative_time(start_time) if start_time else "tempo desconhecido"
        prefix = medals.get(idx, f"#{idx}")

        embed = discord.Embed(
            title=f"{prefix} {name}",
            description=f"🕒 Boostando desde **{time_str}**",
            color=discord.Color.from_rgb(244, 127, 255)
        )

        avatar = getattr(member, "display_avatar", None) or getattr(member, "avatar", None)
        if avatar:
            embed.set_thumbnail(url=avatar.url)

        if idx == end:
            embed.set_footer(text=f"Exibindo {start + 1}-{end} de {len(boosters)} boosters • Página {page_num}/{total_pages}")

        embeds.append(embed)

    return embeds


# ==================== INTERFACES (VIEWS) ====================

class BoosterModalView(View):
    """Página privada com botões de navegação ao clicar no botão."""
    
    def __init__(self, cog: "BoosterCog", guild: discord.Guild, boosters: List[Tuple], page: int = 0):
        super().__init__(timeout=180)
        self.cog = cog
        self.guild = guild
        self.boosters = boosters
        self.page = page
        self.per_page = 10
        self._update_buttons()

    def _update_buttons(self):
        total_pages = max(1, math.ceil(len(self.boosters) / self.per_page)) if self.boosters else 1
        max_page = total_pages - 1

        for child in self.children:
            if isinstance(child, Button):
                if child.custom_id == "prev":
                    child.disabled = self.page <= 0
                elif child.custom_id == "next":
                    child.disabled = self.page >= max_page

    async def _respond(self, interaction: discord.Interaction):
        self._update_buttons()
        embeds = build_boosters_embeds(self.boosters, self.page, self.per_page)
        await interaction.response.edit_message(embeds=embeds, view=self)

    @button(label="⬅ Voltar", style=discord.ButtonStyle.secondary, custom_id="prev")
    async def prev_button(self, interaction: discord.Interaction, btn: Button):
        self.page = max(0, self.page - 1)
        await self._respond(interaction)

    @button(label="➡ Avançar", style=discord.ButtonStyle.secondary, custom_id="next")
    async def next_button(self, interaction: discord.Interaction, btn: Button):
        total_pages = max(1, math.ceil(len(self.boosters) / self.per_page))
        self.page = min(total_pages - 1, self.page + 1)
        await self._respond(interaction)


class FixedMessageView(View):
    """Apenas o botão público principal no chat."""
    
    def __init__(self, cog: "BoosterCog"):
        super().__init__(timeout=None)
        self.cog = cog

    @button(label="📋 Ver Ranking Completo", style=discord.ButtonStyle.primary, custom_id="open_ranking")
    async def open_ranking(self, interaction: discord.Interaction, btn: Button):
        await interaction.response.defer(ephemeral=True)
        
        guild = interaction.guild
        if not guild:
            await interaction.followup.send("❌ Erro: servidor não encontrado.", ephemeral=True)
            return

        boosters = await self.cog._get_boosters_list(guild)
        if boosters is None:
            boosters = []

        embeds = build_boosters_embeds(boosters, page=0, per_page=10)
        
        kwargs = {"embeds": embeds, "ephemeral": True}
        if len(boosters) > 10:
            kwargs["view"] = BoosterModalView(self.cog, guild, boosters, page=0)

        await interaction.followup.send(**kwargs)


# ==================== COG PRINCIPAL ====================

class BoosterCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.repo = BoosterRepository()
        self.update_task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()

    async def cog_load(self):
        self.bot.add_view(FixedMessageView(self))

    @commands.Cog.listener()
    async def on_ready(self):
        if self.update_task is None:
            self.update_task = self.bot.loop.create_task(self._update_loop())

    def _get_guild_settings(self, guild: discord.Guild) -> Tuple[Optional[discord.TextChannel], Optional[discord.Role]]:
        channel = None
        role = None

        if HAS_GUILD_MANAGER:
            config = get_guild_config(guild.id)
            # 💡 Atualizado para buscar as chaves simplificadas (sem _id)
            c_id = config.get("boosters_channel")
            r_id = config.get("booster_role")
            if c_id:
                channel = guild.get_channel(int(c_id))
            if r_id:
                role = guild.get_role(int(r_id))

        if not channel and BOOSTER_RANK_CHANNEL_ID:
            if GUILD_ID is None or str(guild.id) == str(GUILD_ID):
                channel = self.bot.get_channel(BOOSTER_RANK_CHANNEL_ID)

        if not role:
            if GUILD_ID is None or str(guild.id) == str(GUILD_ID):
                role = guild.get_role(BOOSTER_ROLE_ID) if BOOSTER_ROLE_ID else guild.premium_subscriber_role

        return channel, role

    async def _get_boosters_list(self, guild: discord.Guild) -> Optional[List[Tuple[discord.Member, datetime]]]:
        _, role = self._get_guild_settings(guild)
        
        try:
            if not guild.chunked:
                await guild.chunk()
        except Exception:
            pass

        if len(guild.members) < guild.member_count:
            try:
                async for _ in guild.fetch_members(limit=None):
                    pass
            except Exception as e:
                print(f"[BOOSTERS] Aviso ao carregar membros via API na guilda {guild.name}: {e}")

        target_roles = []
        if role:
            target_roles.append(role)
        if guild.premium_subscriber_role and guild.premium_subscriber_role not in target_roles:
            target_roles.append(guild.premium_subscriber_role)

        if not target_roles:
            return []

        booster_members = set()
        for r in target_roles:
            booster_members.update(r.members)

        if not booster_members and getattr(guild, "premium_subscription_count", 0) > 0:
            print(f"[BOOSTERS BANCO] Falha temporária ao ler cache de boosters em '{guild.name}'. Mantendo dados anteriores.")
            return None

        db_data = self.repo.get_all()
        boosters = []

        for member in booster_members:
            user_id = str(member.id)
            start_time = None

            saved = db_data.get(user_id)
            if saved:
                try:
                    start_time = datetime.fromisoformat(saved)
                except Exception:
                    pass

            if not start_time:
                start_time = getattr(member, "premium_since", None)
                if start_time:
                    self.repo.set(user_id, start_time.isoformat())

            if not start_time:
                start_time = datetime.now(timezone.utc)

            boosters.append((member, start_time))

        boosters.sort(key=lambda x: x[1])
        return boosters

    async def refresh_guild(self, guild: discord.Guild) -> bool:
        """Garante a edição da mensagem atual ou envia uma única nova mensagem limpa."""
        async with self._lock:
            channel, _ = self._get_guild_settings(guild)
            
            if not channel:
                return False

            boosters = await self._get_boosters_list(guild)
            
            if boosters is None:
                return False

            if not boosters:
                return False

            embeds = build_boosters_embeds(boosters, page=0, per_page=10)
            view = FixedMessageView(self)
            
            saved = self.repo.get_fixed_message(guild.id)
            msg = None

            if saved and saved[0] == str(channel.id):
                try:
                    msg = await channel.fetch_message(int(saved[1]))
                except (discord.NotFound, discord.HTTPException):
                    msg = None

            if msg:
                try:
                    await msg.edit(content=None, embeds=embeds, view=view)
                    return True
                except Exception as e:
                    print(f"[BOOSTERS] Erro ao editar mensagem em {guild.name}: {e}")
                    msg = None

            if not msg:
                try:
                    async for old_msg in channel.history(limit=15):
                        if old_msg.author.id == self.bot.user.id:
                            try:
                                await old_msg.delete()
                            except Exception:
                                pass
                except Exception:
                    pass

                try:
                    new_msg = await channel.send(embeds=embeds, view=view)
                    self.repo.save_fixed_message(guild.id, str(channel.id), str(new_msg.id))
                    print(f"[BOOSTERS] Mensagem fixa enviada em '{guild.name}' (ID: {new_msg.id})")
                    return True
                except Exception as e:
                    print(f"[BOOSTERS] Erro ao criar mensagem em {guild.name}: {e}")
                    return False

    async def _update_loop(self):
        """Loop de fundo para atualização contínua a cada 1 hora."""
        await self.bot.wait_until_ready()
        while True:
            try:
                for guild in self.bot.guilds:
                    await self.refresh_guild(guild)
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"[BOOSTERS] Erro no loop: {e}")
                await asyncio.sleep(60)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        _, booster_role = self._get_guild_settings(after.guild)
        if not booster_role:
            return

        user_id = str(after.id)
        had = booster_role in before.roles
        has = booster_role in after.roles

        if not had and has:
            start_time = getattr(after, "premium_since", None) or datetime.now(timezone.utc)
            self.repo.set(user_id, start_time.isoformat())
            await self.refresh_guild(after.guild)

        elif had and not has:
            self.repo.delete(user_id)
            await self.refresh_guild(after.guild)


async def setup(bot: commands.Bot):
    await bot.add_cog(BoosterCog(bot))