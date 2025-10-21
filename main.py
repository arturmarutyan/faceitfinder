from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import requests
import os
import redis
from typing import Optional, Dict, Any
import json
from datetime import datetime, timedelta

app = FastAPI(title="Faceit Stats Service")

# Конфигурация
FACEIT_API_KEY = os.environ.get("FACEIT_API_KEY")
FACEIT_API_URL = "https://open.faceit.com/data/v4"
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = os.getenv("REDIS_PORT", 6379)
CACHE_TTL = 1800

# Настройка статических файлов и шаблонов
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

def get_redis_client():
    try:
        return redis.Redis(
            host=REDIS_HOST,
            port=REDIS_PORT,
            db=0,
            decode_responses=True,
            socket_connect_timeout=3,
            socket_timeout=3
        )
    except redis.ConnectionError:
        print("Redis connection failed. Using in-memory cache fallback.")
        return None

redis_client = get_redis_client()

class CacheManager:
    def __init__(self, redis_client: Optional[redis.Redis] = None):
        self.redis = redis_client
        self.memory_cache: Dict[str, Dict[str, Any]] = {}
    
    def get(self, key: str) -> Optional[Dict[str, Any]]:
        """Получить данные из кэша"""
        if self.redis:
            try:
                cached_data = self.redis.get(key)
                if cached_data:
                    return json.loads(cached_data)
            except redis.RedisError:
                # Fallback to memory cache if Redis fails
                return self.memory_cache.get(key)
        else:
            return self.memory_cache.get(key)
        
        return None
    
    def set(self, key: str, data: Dict[str, Any], ttl: int = CACHE_TTL) -> None:
        """Сохранить данные в кэш"""
        if self.redis:
            try:
                self.redis.setex(key, ttl, json.dumps(data))
            except redis.RedisError:
                # Fallback to memory cache if Redis fails
                self.memory_cache[key] = data
        else:
            self.memory_cache[key] = data
    
    def clear(self, key: str) -> None:
        """Удалить данные из кэша"""
        if self.redis:
            try:
                self.redis.delete(key)
            except redis.RedisError:
                self.memory_cache.pop(key, None)
        else:
            self.memory_cache.pop(key, None)

cache_manager = CacheManager(redis_client)

class FaceitAPI:
    def __init__(self, api_key: str):
        self.api_key = api_key
        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
    
    def get_player_stats(self, nickname: str) -> Optional[dict]:
        """Получить статистику игрока по никнейму"""
        cache_key = f"faceit_stats:{nickname.lower()}"
        
        # Проверяем кэш
        cached_data = cache_manager.get(cache_key)
        if cached_data:
            cached_data["cached"] = True
            cached_data["cache_timestamp"] = datetime.now().isoformat()
            return cached_data
        
        try:
            # Поиск игрока по никнейму
            search_url = f"{FACEIT_API_URL}/search/players"
            params = {"nickname": nickname, "limit": 1}
            
            response = requests.get(search_url, headers=self.headers, params=params)
            response.raise_for_status()
            
            players = response.json().get("items", [])
            if not players:
                return None
            
            player = players[0]
            
            player_id = players[0]["player_id"]
            
            # Получение детальной информации об игроке
            player_url = f"{FACEIT_API_URL}/players/{player_id}"
            player_response = requests.get(player_url, headers=self.headers)
            player_response.raise_for_status()
            player_data = player_response.json()

            elo = player_data['games']['cs2']['faceit_elo']
            
            # Получение статистики CS2
            stats_url = f"{FACEIT_API_URL}/players/{player_id}/stats/cs2"
            stats_response = requests.get(stats_url, headers=self.headers)
            stats_data = stats_response.json() if stats_response.status_code == 200 else {}
            total_kills = sum(int(segment['stats']['Kills']) for segment in stats_data['segments'])
            total_deaths = sum(int(segment['stats']['Deaths']) for segment in stats_data['segments'])
            ratio = round(total_kills / total_deaths, 2) if total_deaths else total_kills
            matches = sum(int(segment['stats']['Matches']) for segment in stats_data['segments'])
            avg = round(total_kills / matches, 2)
            result = {
                "stats": stats_data,
                "player": player,
                "elo": elo,
                "kd": ratio,
                "avg": avg,
                "cached": False,
                "cache_timestamp": datetime.now().isoformat()
            }
            cache_manager.set(cache_key, result)

            return result
            
        except requests.exceptions.RequestException as e:
            print(f"API Error: {e}")
            return None

# Инициализация API клиента
faceit_api = FaceitAPI(FACEIT_API_KEY)

@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    """Главная страница с формой ввода"""
    return templates.TemplateResponse("index.html", {"request": request})

@app.post("/search", response_class=HTMLResponse)
async def search_player(request: Request, nickname: str = Form(...)):
    """Обработка формы поиска игрока"""
    out = faceit_api.get_player_stats(nickname)
    
    if not out:
        return templates.TemplateResponse(
            "index.html", 
            {
                "request": request, 
                "error": f"Игрок с ником '{nickname}' не найден"
            }
        )
    stats = out['stats']
    player = out['player']
    elo = out['elo']
    kd = out['kd']
    avg = out['avg']
    return templates.TemplateResponse(
        "stats.html", 
        {
            "request": request, 
            "stats": stats,
            "player": player,
            "elo": elo,
            "kd": kd,
            "avg": avg
        }
    )

@app.get("/player/{nickname}", response_class=HTMLResponse)
async def get_player_stats(request: Request, nickname: str):
    """Прямой доступ к статистике игрока через GET"""
    out = faceit_api.get_player_stats(nickname)
    
    if not out:
        raise HTTPException(status_code=404, detail="Player not found")
    
    stats = out['stats']
    player = out['player']
    elo = out['elo']

    return templates.TemplateResponse(
        "stats.html", 
        {
            "request": request, 
            "stats": stats,
            "player": player,
            "elo": elo
        }
    )

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)