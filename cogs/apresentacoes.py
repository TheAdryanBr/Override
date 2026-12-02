# cogs/apresentacao.py
"""
Limita 1 mensagem por pessoa no canal de apresentação.
Persistência em SQLite (data/apresentacao/apresentacoes.db)
"""
import sqlite3
import asyncio
from pathlib import Path
from datetime import datetime

import discord
from discord.ext import commands

from utils import APRESENTA_CHANNEL_ID


class Apresentacao(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db_path = Path("data/apresentacao/apresentacoes.db")
        self._lock = asyncio.Lock()
        self._init_db()

    def _init_db(self):
        """Cria pasta e tabela se não existirem."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS apresentacoes (
                    user_id INTEGER PRIMARY KEY,
                    message_id INTEGER NOT NULL,
                    timestamp TEXT NOT NULL
                )
            """)
            conn.commit()

    async def _ja_apresentou(self, user_id: int) -> tuple[bool, int | None]:
        """Verifica se usuário já tem apresentação."""
        async with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.execute(
                    "SELECT message_id FROM apresentacoes WHERE user_id = ?",
                    (user_id,)
                )
                result = cursor.fetchone()
                return (True, result[0]) if result else (False, None)

    async def _salvar_apresentacao(self, user_id: int, message_id: int):
        """Salva apresentação no banco."""
        async with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO apresentacoes (user_id, message_id, timestamp) VALUES (?, ?, ?)",
                    (user_id, message_id, datetime.now().isoformat())
                )
                conn.commit()

    async def _remover_apresentacao(self, user_id: int):
        """Remove apresentação do banco."""
        async with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("DELETE FROM apresentacoes WHERE user_id = ?", (user_id,))
                conn.commit()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """Intercepta mensagens no canal de apresentação."""
        # Ignora bots, DMs e outros canais
        if message.author.bot or not message.guild:
            return
        if message.channel.id != APRESENTA_CHANNEL_ID:
            return
        
        # Verifica no banco
        ja_tem, _ = await self._ja_apresentou(message.author.id)
        
        if ja_tem:
            await self._bloquear(message)
        else:
            # Primeira mensagem: salva no banco
            await self._salvar_apresentacao(message.author.id, message.id)

    async def _bloquear(self, message: discord.Message):
        """Deleta mensagem e envia aviso EFÊMERO."""
        try:
            # Deleta a mensagem extra imediatamente
            await message.delete()
            
            # ✅ EFÊMERO: Só o autor vê, some quando fecha
            await message.author.send(
                "⚠️ **Apenas 1 mensagem por pessoa no canal de apresentação.**\n"
                "Edite sua mensagem anterior se precisar adicionar algo."
            )
            
        except discord.Forbidden:
            # Se não conseguir DM, tenta ephemeral no canal (requer interação, não temos aqui)
            print(f"[Apresentacao] Não foi possível enviar DM para {message.author}")
        except Exception as e:
            print(f"[Apresentacao] Erro ao bloquear: {e}")

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        """Se apagar a apresentação, libera para enviar de novo."""
        if message.channel.id != APRESENTA_CHANNEL_ID:
            return
        
        ja_tem, _ = await self._ja_apresentou(message.author.id)
        if ja_tem:
            await self._remover_apresentacao(message.author.id)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        """Se sair do servidor, limpa do banco."""
        await self._remover_apresentacao(member.id)

    @commands.command(name="apresentacoes")
    @commands.has_permissions(administrator=True)
    async def listar_apresentacoes(self, ctx: commands.Context):
        """Lista quem já se apresentou (admin only)."""
        if ctx.channel.id != APRESENTA_CHANNEL_ID:
            return
        
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                "SELECT user_id, timestamp FROM apresentacoes ORDER BY timestamp DESC"
            )
            rows = cursor.fetchall()
        
        if not rows:
            await ctx.send("Ninguém se apresentou ainda.")
            return
        
        linhas = [f"• <@{uid}> - {ts[:10]}" for uid, ts in rows[:20]]
        total = len(rows)
        
        msg = f"**Apresentações:** ({total} total)\n" + "\n".join(linhas)
        if total > 20:
            msg += f"\n...e mais {total - 20}"
        
        await ctx.send(msg)

    @commands.command(name="limparapresentacao")
    @commands.has_permissions(administrator=True)
    async def limpar_apresentacao(self, ctx: commands.Context, membro: discord.Member):
        """Remove apresentação de um membro (admin only)."""
        if ctx.channel.id != APRESENTA_CHANNEL_ID:
            return
        
        await self._remover_apresentacao(membro.id)
        await ctx.send(f"✅ Apresentação de {membro.mention} removida. Ele pode enviar nova.")


async def setup(bot: commands.Bot):
    await bot.add_cog(Apresentacao(bot))
    print("[Apresentacao] Cog carregado com SQLite.")