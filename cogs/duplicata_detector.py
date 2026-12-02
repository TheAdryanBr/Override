"""
Detector de duplicatas em fóruns por categoria.
APIs para mainstream + lógica local para conteúdo BR/não catalogado.
"""
import re
import sqlite3
import asyncio
import difflib
import aiohttp
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Tuple, Set, Any
from dataclasses import dataclass

import discord
from discord.ext import commands

from utils import (
    FORUM_CHANNELS_IDS,
    ADMIN_ROLE_ID,
)

# ==================== CONFIGURAÇÃO POR CANAL ====================

# Mapeia canal -> categoria -> arquivo DB
CANAL_CONFIG = {
    # Animes - ID real do seu fórum de animes
    1444823374386827326: {
        'categoria': 'animes',
        'db': 'animes.db',
        'api': 'anilist',
        'api_url': 'https://graphql.anilist.co',
    },
    # Jogos - substitua pelo ID real
    1234567890123456789: {
        'categoria': 'jogos',
        'db': 'jogos.db',
        'api': 'igdb',
        'api_url': 'https://api.igdb.com/v4',
    },
    # Filmes/Séries - substitua pelo ID real
    1234567890123456789: {
        'categoria': 'filmes_series',
        'db': 'filmes_series.db',
        'api': 'tmdb',
        'api_url': 'https://api.themoviedb.org/3',
    },
    # Músicas - substitua pelo ID real
    1234567890123456789: {
        'categoria': 'musicas',
        'db': 'musicas.db',
        'api': 'musicbrainz',
        'api_url': 'https://musicbrainz.org/ws/2',
    },
}

# Palavras de continuação (universal)
CONTINUACAO_INDICATORS = [
    'parte 2', 'parte 3', 'parte 4', 'season 2', 'season 3',
    'temporada 2', 'temporada 3', '2ª temporada', '3ª temporada',
    'segunda temporada', 'terceira temporada', 'sequel', 'prequel',
    'spin-off', 'spin off', 'ova', 'ova 2', 'filme', 'the movie',
    'reboot', 'remake', 'continuação', 'continuacao', 'adaptação',
    'adaptacao', 'side story', 'alternative', 'alternativo',
]

# Stop words para normalização
STOP_WORDS = {
    'o', 'a', 'os', 'as', 'um', 'uma', 'uns', 'umas',
    'de', 'do', 'da', 'dos', 'das', 'em', 'no', 'na', 'nos', 'nas',
    'por', 'para', 'com', 'sem', 'sobre', 'sob', 'ante', 'apos', 'após',
    'e', 'ou', 'mas', 'porem', 'porém', 'entao', 'então', 'que', 'se',
    'the', 'a', 'an', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for',
    'of', 'with', 'by', 'from', 'as', 'is', 'was', 'are', 'were', 'be',
    'recomendo', 'recomendação', 'indico', 'sugiro', 'sugestão', 'review',
    'análise', 'analise', 'opinião', 'opiniao', 'vale a pena', 'assistir',
    'jogar', 'ouvir', 'ver', 'top', 'melhor', 'pior', 'bom', 'ruim',
    'excelente', 'horrível', 'sinopse', 'dublado', 'legendado',
    'trailer', 'opening', 'ending', 'completo', 'completa',
}

@dataclass
class ConteudoAnalisado:
    titulo_original: str
    titulo_norm: str
    api_id: Optional[str]
    api_data: Dict[str, Any]
    eh_continuacao: bool
    keywords: Set[str]
    categoria: str
    sinonimos: List[str]


class APIManager:
    """Gerencia chamadas às APIs com cache e rate limit."""
    
    def __init__(self):
        self.cache: Dict[str, Dict] = {}  # titulo_norm -> dados
        self.last_call: Dict[str, float] = {}  # API -> timestamp
        self.rate_limits = {
            'anilist': 1.0,      # 1 req/segundo
            'tmdb': 0.25,        # 4 req/segundo
            'igdb': 1.0,         # 1 req/segundo
            'musicbrainz': 1.5,  # ~0.6 req/segundo (política conservadora)
        }
        self.session: Optional[aiohttp.ClientSession] = None
    
    async def _get_session(self) -> aiohttp.ClientSession:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession()
        return self.session
    
    async def _rate_limit(self, api_name: str):
        """Respeita rate limit entre chamadas."""
        agora = asyncio.get_event_loop().time()
        ultimo = self.last_call.get(api_name, 0)
        espera = self.rate_limits.get(api_name, 1.0) - (agora - ultimo)
        
        if espera > 0:
            await asyncio.sleep(espera)
        
        self.last_call[api_name] = asyncio.get_event_loop().time()
    
    async def buscar_anilist(self, titulo: str) -> Optional[Dict]:
        """Busca anime na AniList GraphQL API."""
        await self._rate_limit('anilist')
        
        query = '''
        query ($search: String) {
            Media(search: $search, type: ANIME) {
                id
                idMal
                title {
                    romaji
                    english
                    native
                }
                synonyms
                format
                status
            }
        }
        '''
        
        try:
            session = await self._get_session()
            async with session.post(
                'https://graphql.anilist.co',
                json={'query': query, 'variables': {'search': titulo}},
                timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    media = data.get('data', {}).get('Media')
                    if media:
                        return {
                            'id': str(media['id']),
                            'titulos': [
                                media['title']['romaji'],
                                media['title']['english'],
                                media['title']['native'],
                                *media.get('synonyms', [])
                            ],
                            'formato': media.get('format'),
                            'status': media.get('status'),
                            'fonte': 'anilist'
                        }
        except Exception as e:
            print(f"[AniList Error] {e}")
        
        return None
    
    async def buscar_tmdb(self, titulo: str, api_key: Optional[str] = None) -> Optional[Dict]:
        """Busca filme/série na TMDb."""
        if not api_key:
            return None  # TMDb precisa de API key
            
        await self._rate_limit('tmdb')
        
        try:
            session = await self._get_session()
            url = f'https://api.themoviedb.org/3/search/multi'
            params = {
                'api_key': api_key,
                'query': titulo,
                'language': 'pt-BR',
                'page': 1
            }
            
            async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    results = data.get('results', [])
                    if results:
                        item = results[0]  # Melhor match
                        return {
                            'id': str(item['id']),
                            'titulos': [
                                item.get('title') or item.get('name'),
                                item.get('original_title') or item.get('original_name'),
                            ],
                            'tipo': item.get('media_type'),  # movie, tv, person
                            'ano': item.get('release_date', '')[:4] or item.get('first_air_date', '')[:4],
                            'fonte': 'tmdb'
                        }
        except Exception as e:
            print(f"[TMDb Error] {e}")
        
        return None
    
    async def buscar_igdb(self, titulo: str, client_id: Optional[str] = None, 
                         access_token: Optional[str] = None) -> Optional[Dict]:
        """Busca jogo na IGDB (requer auth)."""
        if not client_id or not access_token:
            return None
            
        await self._rate_limit('igdb')
        
        try:
            session = await self._get_session()
            url = 'https://api.igdb.com/v4/games'
            headers = {
                'Client-ID': client_id,
                'Authorization': f'Bearer {access_token}',
            }
            body = f'search "{titulo}"; fields name, alternative_names.name; limit 1;'
            
            async with session.post(url, headers=headers, data=body, 
                                   timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if data:
                        game = data[0]
                        titulos = [game['name']]
                        for alt in game.get('alternative_names', []):
                            titulos.append(alt['name'])
                        
                        return {
                            'id': str(game['id']),
                            'titulos': titulos,
                            'fonte': 'igdb'
                        }
        except Exception as e:
            print(f"[IGDB Error] {e}")
        
        return None
    
    async def buscar_musicbrainz(self, titulo: str, artista: Optional[str] = None) -> Optional[Dict]:
        """Busca música no MusicBrainz (limitado)."""
        await self._rate_limit('musicbrainz')
        
        try:
            session = await self._get_session()
            query = titulo
            if artista:
                query += f' AND artist:{artista}'
            
            url = f'https://musicbrainz.org/ws/2/recording/'
            params = {
                'query': query,
                'fmt': 'json',
                'limit': 1
            }
            headers = {'User-Agent': 'OverrideBot/1.0 (discord bot)'}
            
            async with session.get(url, params=params, headers=headers,
                                   timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    recordings = data.get('recordings', [])
                    if recordings:
                        rec = recordings[0]
                        artist_name = rec.get('artist-credit', [{}])[0].get('name', 'Unknown')
                        return {
                            'id': rec['id'],
                            'titulos': [rec['title']],
                            'artista': artist_name,
                            'fonte': 'musicbrainz'
                        }
        except Exception as e:
            print(f"[MusicBrainz Error] {e}")
        
        return None
    
    async def buscar(self, titulo: str, categoria: str, config: Dict) -> Optional[Dict]:
        """Busca na API apropriada com cache."""
        titulo_norm = self._normalizar_cache(titulo)
        
        # Check cache
        if titulo_norm in self.cache:
            return self.cache[titulo_norm]
        
        resultado = None
        api = config.get('api')
        
        if categoria == 'animes' and api == 'anilist':
            resultado = await self.buscar_anilist(titulo)
        elif categoria == 'filmes_series' and api == 'tmdb':
            # Precisa configurar TMDB_API_KEY no utils.py
            from utils import TMDB_API_KEY
            resultado = await self.buscar_tmdb(titulo, TMDB_API_KEY)
        elif categoria == 'jogos' and api == 'igdb':
            # Precisa configurar IGDB_CLIENT_ID e IGDB_ACCESS_TOKEN
            from utils import IGDB_CLIENT_ID, IGDB_ACCESS_TOKEN
            resultado = await self.buscar_igdb(titulo, IGDB_CLIENT_ID, IGDB_ACCESS_TOKEN)
        elif categoria == 'musicas' and api == 'musicbrainz':
            resultado = await self.buscar_musicbrainz(titulo)
        
        if resultado:
            self.cache[titulo_norm] = resultado
        
        return resultado
    
    def _normalizar_cache(self, titulo: str) -> str:
        """Normaliza para chave de cache."""
        return re.sub(r'[^\w]', '', titulo.lower())
    
    async def close(self):
        if self.session and not self.session.closed:
            await self.session.close()


class DuplicataDetector(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.api_manager = APIManager()
        self.db_path = Path("data/duplicatas")
        self.db_path.mkdir(parents=True, exist_ok=True)
        
        # Cache de cooldown por usuário
        self._ultimo_aviso: Dict[int, datetime] = {}
        self._cooldown = timedelta(minutes=5)
        
        # Inicializa DBs por categoria
        self._init_dbs()
    
    def _init_dbs(self):
        """Inicializa bancos SQLite separados por categoria."""
        schemas = {
            'animes': 'animes.db',
            'jogos': 'jogos.db',
            'filmes_series': 'filmes_series.db',
            'musicas': 'musicas.db',
            'geral': 'geral.db'
        }
        
        for categoria, arquivo in schemas.items():
            db_file = self.db_path / arquivo
            with sqlite3.connect(db_file) as conn:
                conn.execute('''
                    CREATE TABLE IF NOT EXISTS conteudos (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        thread_id INTEGER NOT NULL UNIQUE,
                        channel_id INTEGER NOT NULL,
                        author_id INTEGER NOT NULL,
                        titulo_original TEXT NOT NULL,
                        titulo_norm TEXT NOT NULL,
                        api_id TEXT,
                        api_data TEXT,
                        eh_continuacao INTEGER DEFAULT 0,
                        keywords TEXT,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                ''')
                conn.execute('''
                    CREATE INDEX IF NOT EXISTS idx_api_id ON conteudos(api_id)
                ''')
                conn.execute('''
                    CREATE INDEX IF NOT EXISTS idx_titulo_norm ON conteudos(titulo_norm)
                ''')
                conn.commit()
    
    def _normalizar_titulo(self, titulo: str) -> Tuple[str, Set[str]]:
        """Normaliza título e extrai keywords."""
        texto = titulo.lower()
        texto = re.sub(r'[^\w\s]', ' ', texto)
        
        palavras = [p for p in texto.split() if len(p) > 2 and p not in STOP_WORDS]
        palavras = [p for p in palavras if not (p.isdigit() and int(p) < 100)]
        
        titulo_norm = ' '.join(sorted(set(palavras)))
        return titulo_norm, set(palavras)
    
    def _detectar_continuacao(self, titulo: str) -> bool:
        """Detecta se é continuação/sequal."""
        titulo_lower = titulo.lower()
        return any(ind in titulo_lower for ind in CONTINUACAO_INDICATORS)
    
    def _extrair_artista(self, texto: str) -> Optional[str]:
        """Tenta extrair nome do artista do texto (para músicas)."""
        # Padrões comuns: "Artista - Música", "Música (Artista)", "Música by Artista"
        padroes = [
            r'^([^-\n]+)\s*[-–]\s*',  # Artista - Música
            r'\(([^)]+)\)$',           # Música (Artista)
            r'by\s+(.+)$',             # Música by Artista
        ]
        
        for padrao in padroes:
            match = re.search(padrao, texto, re.IGNORECASE)
            if match:
                return match.group(1).strip()
        
        return None
    
    async def _analisar_conteudo(self, titulo: str, conteudo_msg: str, 
                                  config: Dict) -> ConteudoAnalisado:
        """Analisa conteúdo usando API + lógica local."""
        titulo_norm, keywords = self._normalizar_titulo(titulo)
        eh_continuacao = self._detectar_continuacao(titulo)
        categoria = config['categoria']
        
        # Tenta API primeiro (se for categoria com API)
        api_data = await self.api_manager.buscar(titulo, categoria, config)
        
        api_id = None
        sinonimos = []
        
        if api_data:
            api_id = api_data.get('id')
            # Extrai todos os títulos alternativos da API
            sinonimos = [t for t in api_data.get('titulos', []) if t and t.lower() != titulo.lower()]
        else:
            # Fallback: lógica local para conteúdo BR/não catalogado
            if categoria == 'musicas':
                artista = self._extrair_artista(titulo) or self._extrair_artista(conteudo_msg)
                api_data = {'artista_detectado': artista, 'fonte': 'local'}
                if artista:
                    keywords.add(artista.lower())
        
        return ConteudoAnalisado(
            titulo_original=titulo,
            titulo_norm=titulo_norm,
            api_id=api_id,
            api_data=api_data or {},
            eh_continuacao=eh_continuacao,
            keywords=keywords,
            categoria=categoria,
            sinonimos=sinonimos
        )
    
    def _buscar_duplicatas(self, analise: ConteudoAnalisado, 
                           channel_id: int, thread_id: int) -> List[Dict]:
        """Busca duplicatas no banco específico da categoria."""
        db_file = self.db_path / f"{analise.categoria}.db"
        duplicatas = []
        
        with sqlite3.connect(db_file) as conn:
            cursor = conn.execute(
                '''SELECT thread_id, author_id, titulo_original, api_id, titulo_norm, keywords 
                   FROM conteudos 
                   WHERE channel_id = ? AND thread_id != ?
                   ORDER BY created_at DESC 
                   LIMIT 50''',
                (channel_id, thread_id)
            )
            
            for row in cursor.fetchall():
                existing = {
                    'thread_id': row[0],
                    'author_id': row[1],
                    'titulo': row[2],
                    'api_id': row[3],
                    'titulo_norm': row[4],
                    'keywords': set(row[5].split()) if row[5] else set()
                }
                
                score = 0.0
                tipo = 'desconhecido'
                
                # Match 1: Mesmo ID da API (confiança 100%)
                if analise.api_id and existing['api_id'] and analise.api_id == existing['api_id']:
                    score = 1.0
                    tipo = 'api_id'
                
                # Match 2: Sinônimos da API
                elif analise.sinonimos:
                    existing_titulos = [existing['titulo'].lower()] + [existing['titulo_norm']]
                    if any(sin.lower() in existing_titulos for sin in analise.sinonimos):
                        score = 0.95
                        tipo = 'sinonimo_api'
                
                # Match 3: Similaridade de texto (fallback local)
                else:
                    text_sim = difflib.SequenceMatcher(None, analise.titulo_norm, existing['titulo_norm']).ratio()
                    
                    # Jaccard de keywords
                    inter = analise.keywords & existing['keywords']
                    uniao = analise.keywords | existing['keywords']
                    jaccard = len(inter) / len(uniao) if uniao else 0
                    
                    score = (text_sim * 0.3) + (jaccard * 0.7)
                    tipo = 'similaridade'
                
                if score >= 0.85:
                    duplicatas.append({
                        **existing,
                        'score': score,
                        'tipo': tipo
                    })
        
        # Ordena por score e retorna top 3
        duplicatas.sort(key=lambda x: x['score'], reverse=True)
        return duplicatas[:3]
    
    def _salvar_conteudo(self, thread: discord.Thread, analise: ConteudoAnalisado):
        """Salva conteúdo no banco apropriado."""
        db_file = self.db_path / f"{analise.categoria}.db"
        
        import json
        with sqlite3.connect(db_file) as conn:
            conn.execute(
                '''INSERT OR REPLACE INTO conteudos 
                   (thread_id, channel_id, author_id, titulo_original, titulo_norm, 
                    api_id, api_data, eh_continuacao, keywords)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                (
                    thread.id,
                    thread.parent_id,
                    thread.owner_id or 0,
                    analise.titulo_original,
                    analise.titulo_norm,
                    analise.api_id,
                    json.dumps(analise.api_data, ensure_ascii=False),
                    int(analise.eh_continuacao),
                    ' '.join(analise.keywords)
                )
            )
            conn.commit()
    
    async def _notificar_similar(self, thread: discord.Thread, 
                                  autor: discord.Member, 
                                  similares: List[Dict]):
        """Notifica usuário sobre conteúdos similares (não bloqueia)."""
        agora = datetime.now()
        
        # Cooldown
        if autor.id in self._ultimo_aviso:
            if (agora - self._ultimo_aviso[autor.id]) < self._cooldown:
                return
        
        self._ultimo_aviso[autor.id] = agora
        
        # Monta embed informativo
        descricao = f"**Seu tópico:** {thread.mention}\n\n"
        descricao += "**Encontramos estes tópicos similares:**\n"
        
        for item in similares:
            emoji = "🟢" if item['tipo'] == 'api_id' else "🟡" if item['tipo'] == 'sinonimo_api' else "⚪"
            confianca = f"{item['score']:.0%}" if item['tipo'] == 'similaridade' else "API"
            descricao += f"{emoji} <#{item['thread_id']}> - {item['titulo'][:50]} ({confianca})\n"
        
        descricao += "\n*Se for conteúdo diferente, pode ignorar. Se for o mesmo, talvez queira conferir as outras recomendações antes.*"
        
        embed = discord.Embed(
            title="🔍 Conteúdos similares encontrados",
            description=descricao,
            color=discord.Color.blue(),
            timestamp=agora
        )
        
        # Tenta DM primeiro
        try:
            await autor.send(embed=embed)
        except discord.Forbidden:
            # Fallback: mensagem na thread que se auto-deleta
            await thread.send(
                f"{autor.mention} Encontrei tópicos similares. Verifique sua DM ou ignore se for conteúdo diferente.",
                delete_after=60
            )
        
        # Notifica ADMs apenas se for match 100% da API (duplicata óbvia)
        api_matches = [s for s in similares if s['tipo'] == 'api_id']
        if api_matches and ADMIN_ROLE_ID:
            await thread.send(
                f"<@&{ADMIN_ROLE_ID}> Possível duplicata exata detectada (match API).",
                delete_after=300
            )
    
    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread):
        """Processa novos tópicos em fóruns monitorados."""
        if thread.parent_id not in CANAL_CONFIG:
            return
        
        if thread.owner and thread.owner.bot:
            return
        
        config = CANAL_CONFIG[thread.parent_id]
        
        # Aguarda conteúdo inicial
        await asyncio.sleep(2)
        
        # Pega mensagem inicial
        conteudo_msg = ""
        try:
            async for msg in thread.history(limit=1, oldest_first=True):
                conteudo_msg = msg.content[:500]  # Primeiros 500 chars
                break
        except:
            pass
        
        # Analisa conteúdo
        analise = await self._analisar_conteudo(thread.name, conteudo_msg, config)
        
        # Se for continuação, só registra sem alertar
        if analise.eh_continuacao:
            self._salvar_conteudo(thread, analise)
            return
        
        # Busca duplicatas
        similares = self._buscar_duplicatas(analise, thread.parent_id, thread.id)
        
        if similares:
            await self._notificar_similar(thread, thread.owner or thread.guild.me, similares)
        
        # Sempre salva
        self._salvar_conteudo(thread, analise)
    
    # ==================== COMANDOS ADMIN ====================
    
    @commands.command(name="catalogar")
    @commands.has_permissions(administrator=True)
    async def catalogar_historico(self, ctx: commands.Context, channel: discord.ForumChannel = None):
        """
        [ADMIN] Cataloga tópicos existentes no fórum.
        Útil para popular o banco com conteúdo antigo.
        """
        if not channel:
            channel = ctx.channel
        
        if channel.id not in CANAL_CONFIG:
            await ctx.send("❌ Este canal não está configurado para monitoramento.")
            return
        
        config = CANAL_CONFIG[channel.id]
        await ctx.send(f"🔍 Catalogando tópicos de {channel.name}... Isso pode demorar.")
        
        catalogados = 0
        erros = 0
        
        async with ctx.typing():
            for thread in channel.threads:
                try:
                    # Pega mensagem inicial
                    conteudo = ""
                    async for msg in thread.history(limit=1, oldest_first=True):
                        conteudo = msg.content[:500]
                        break
                    
                    # Analisa e salva
                    analise = await self._analisar_conteudo(thread.name, conteudo, config)
                    self._salvar_conteudo(thread, analise)
                    catalogados += 1
                    
                    # Rate limit respeitado automaticamente pelo APIManager
                    await asyncio.sleep(1.5)  # Extra safety para não sobrecarregar
                    
                except Exception as e:
                    erros += 1
                    print(f"[Catalogar Erro] {thread.name}: {e}")
                    continue
        
        await ctx.send(f"✅ Catalogados: {catalogados} | ❌ Erros: {erros}")
    
    @commands.command(name="verificar")
    @commands.has_permissions(administrator=True)
    async def verificar_duplicata(self, ctx: commands.Context, *, titulo: str):
        """[ADMIN] Verifica manualmente se título existe no banco."""
        if ctx.channel.id not in CANAL_CONFIG:
            await ctx.send("Canal não configurado.")
            return
        
        config = CANAL_CONFIG[ctx.channel.id]
        
        # Analisa
        analise = await self._analisar_conteudo(titulo, "", config)
        
        # Busca
        similares = self._buscar_duplicatas(analise, ctx.channel.id, 0)
        
        if not similares:
            await ctx.send("Nenhum conteúdo similar encontrado.")
            return
        
        embed = discord.Embed(title=f"🔍 Resultados para: {titulo[:50]}", color=discord.Color.blue())
        
        for item in similares[:5]:
            embed.add_field(
                name=f"{item['titulo'][:40]} ({item['score']:.0%} - {item['tipo']})",
                value=f"<#{item['thread_id']}> por <@{item['author_id']}>",
                inline=False
            )
        
        await ctx.send(embed=embed)
    
    @commands.command(name="statsdup")
    @commands.has_permissions(administrator=True)
    async def estatisticas(self, ctx: commands.Context):
        """[ADMIN] Mostra estatísticas dos bancos de duplicatas."""
        stats = []
        
        for arquivo in self.db_path.glob("*.db"):
            try:
                with sqlite3.connect(arquivo) as conn:
                    cursor = conn.execute("SELECT COUNT(*), COUNT(DISTINCT api_id) FROM conteudos")
                    total, com_api = cursor.fetchone()
                    stats.append(f"**{arquivo.stem}**: {total} registros ({com_api} com API ID)")
            except:
                stats.append(f"**{arquivo.stem}**: Erro ao ler")
        
        embed = discord.Embed(
            title="📊 Estatísticas de Duplicatas",
            description="\n".join(stats) or "Nenhum dado",
            color=discord.Color.green()
        )
        await ctx.send(embed=embed)
    
    async def cog_unload(self):
        await self.api_manager.close()


async def setup(bot: commands.Bot):
    await bot.add_cog(DuplicataDetector(bot))
    print("[DuplicataDetector] Cog carregado.")