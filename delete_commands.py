# delete_commands.py - Script para limpar comandos manualmente
import os
import asyncio
import aiohttp
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
APPLICATION_ID = os.getenv("APPLICATION_ID")  # ID do seu bot (não do servidor)
GUILD_ID = os.getenv("GUILD_ID")  # ID do seu servidor de teste

HEADERS = {
    "Authorization": f"Bot {TOKEN}",
    "Content-Type": "application/json"
}

async def list_global_commands(session: aiohttp.ClientSession):
    """Lista comandos globais."""
    url = f"https://discord.com/api/v10/applications/{APPLICATION_ID}/commands"
    async with session.get(url, headers=HEADERS) as resp:
        if resp.status == 200:
            return await resp.json()
        print(f"Erro ao listar globais: {resp.status}")
        return []

async def list_guild_commands(session: aiohttp.ClientSession):
    """Lista comandos do guild."""
    url = f"https://discord.com/api/v10/applications/{APPLICATION_ID}/guilds/{GUILD_ID}/commands"
    async with session.get(url, headers=HEADERS) as resp:
        if resp.status == 200:
            return await resp.json()
        print(f"Erro ao listar guild: {resp.status}")
        return []

async def delete_global_command(session: aiohttp.ClientSession, command_id: str):
    """Deleta comando global."""
    url = f"https://discord.com/api/v10/applications/{APPLICATION_ID}/commands/{command_id}"
    async with session.delete(url, headers=HEADERS) as resp:
        return resp.status == 204

async def delete_guild_command(session: aiohttp.ClientSession, command_id: str):
    """Deleta comando do guild."""
    url = f"https://discord.com/api/v10/applications/{APPLICATION_ID}/guilds/{GUILD_ID}/commands/{command_id}"
    async with session.delete(url, headers=HEADERS) as resp:
        return resp.status == 204

async def main():
    print("🔍 Listando comandos...")
    
    async with aiohttp.ClientSession() as session:
        # Lista comandos
        global_cmds = await list_global_commands(session)
        guild_cmds = await list_guild_commands(session)
        
        print(f"\n🌍 Comandos globais: {len(global_cmds)}")
        for cmd in global_cmds:
            print(f"  - {cmd['name']} (ID: {cmd['id']})")
        
        print(f"\n🏠 Comandos do guild: {len(guild_cmds)}")
        for cmd in guild_cmds:
            print(f"  - {cmd['name']} (ID: {cmd['id']})")
        
        # Pergunta antes de deletar
        print("\n⚠️  DELETAR TODOS? (digite 'sim' para confirmar)")
        confirm = input("> ")
        
        if confirm.lower() != "sim":
            print("❌ Cancelado.")
            return
        
        # Deleta globais
        print("\n🗑️  Deletando comandos globais...")
        for cmd in global_cmds:
            success = await delete_global_command(session, cmd['id'])
            status = "✅" if success else "❌"
            print(f"  {status} {cmd['name']}")
        
        # Deleta guild
        print("\n🗑️  Deletando comandos do guild...")
        for cmd in guild_cmds:
            success = await delete_guild_command(session, cmd['id'])
            status = "✅" if success else "❌"
            print(f"  {status} {cmd['name']}")
        
        print("\n✅ Feito! Reinicie o bot e use !sync guild")

if __name__ == "__main__":
    asyncio.run(main())