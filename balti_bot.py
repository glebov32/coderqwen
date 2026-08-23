import os
import time
import logging
import asyncio
import re
import json
from datetime import datetime
from typing import List, Dict, Optional

# Библиотеки для парсинга и запросов
import requests
from bs4 import BeautifulSoup
from fake_useragent import UserAgent

# Telegram Bot API
from telegram import Update, Bot
from telegram.ext import Application, CommandHandler, ContextTypes

# --- КОНФИГУРАЦИЯ ---
TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")  # ID канала или чата
CHECK_INTERVAL = 600  # Проверка каждые 10 минут (600 сек)

# Файл для хранения последних ссылок (чтобы не дублировать)
DB_FILE = "posted_links.txt"

# Настройка логирования
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

ua = UserAgent()

class NewsSource:
    def __init__(self, name: str, base_url: str):
        self.name = name
        self.base_url = base_url

    def get_headers(self):
        return {
            "User-Agent": ua.random,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": self.base_url
        }

class PointMDSource(NewsSource):
    """Point.md - основной источник новостей Молдовы и Бельц"""
    def __init__(self):
        super().__init__(
            name="Point.md",
            base_url="https://point.md"
        )
        self.list_url = "https://point.md/ru/novosti/"
        self.balti_story_url = "https://point.md/ru/novosti/story/beljci/"

    async def fetch_news(self) -> List[Dict]:
        news_list = []
        try:
            logger.info(f"Парсинг {self.name}...")
            response = requests.get(self.list_url, headers=self.get_headers(), timeout=15)
            response.raise_for_status()
            
            html_text = response.text
            
            # Паттерн для href ссылок на новости (работает для Point.md)
            link_pattern = r'href="(/ru/novosti/[^/]+/[^/"]+/[^"]+)"'
            links = re.findall(link_pattern, html_text)
            
            # Паттерн для заголовков в span
            title_pattern = r'<span class="[^"]*Title-sc[^"]*"[^>]*>([^<]+)</span>'
            titles = re.findall(title_pattern, html_text)
            
            # Также ищем заголовки в h3 тегах
            h3_pattern = r'<h3 class="[^"]*Title-sc[^"]*"[^>]*>([^<]+)</h3>'
            h3_titles = re.findall(h3_pattern, html_text)
            all_titles = titles + h3_titles
            
            seen_urls = set()
            for i, link in enumerate(links[:20]):
                if link in seen_urls or 'story/' in link or link.count('/') < 3:
                    continue
                seen_urls.add(link)
                
                title = all_titles[i] if i < len(all_titles) else "Без названия"
                url = f"https://point.md{link}"
                news_list.append({"title": title.strip(), "url": url, "source": self.name})
            
            # Дедупликация
            unique_news = []
            seen = set()
            for item in news_list:
                if item['url'] not in seen:
                    seen.add(item['url'])
                    unique_news.append(item)
            news_list = unique_news
            
        except Exception as e:
            logger.error(f"Ошибка при парсинге {self.name}: {e}")
        
        return news_list[:10]

    async def get_full_text(self, url: str) -> Optional[str]:
        try:
            response = requests.get(url, headers=self.get_headers(), timeout=15)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, 'html.parser')
            
            # Удаляем скрипты и стили
            for tag in soup(["script", "style", "nav", "footer", "header"]):
                tag.decompose()
            
            # Ищем основной контент
            article = soup.find("article") or soup.find("div", class_="ArticleContent")
            if not article:
                # Пробуем найти по классам контента
                article = soup.find("div", string=re.compile(r"intro"))
            
            # Извлекаем текст из параграфов
            paragraphs = soup.find_all("p")
            text_parts = []
            for p in paragraphs:
                txt = p.get_text(strip=True)
                if len(txt) > 30:  # Фильтруем короткие строки
                    text_parts.append(txt)
            
            full_text = "\n\n".join(text_parts)
            
            # Если не нашли через параграфы, берем весь текст статьи
            if not full_text and article:
                full_text = article.get_text(separator="\n", strip=True)
            
            return full_text[:4000] if full_text else None
        except Exception as e:
            logger.error(f"Ошибка загрузки текста {url}: {e}")
            return None

class ProTVSource(NewsSource):
    """ProTV - новости Молдовы"""
    def __init__(self):
        super().__init__(
            name="ProTV.md",
            base_url="https://protv.md"
        )
        self.list_url = "https://protv.md/news.html"

    async def fetch_news(self) -> List[Dict]:
        news_list = []
        try:
            logger.info(f"Парсинг {self.name}...")
            response = requests.get(self.list_url, headers=self.get_headers(), timeout=15)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, 'html.parser')
            
            # Ищем ссылки на новости
            articles = soup.select("a.article-link, a.news-item, div.news-title a")
            for art in articles[:15]:
                href = art.get('href')
                if href and href.startswith('/'):
                    href = f"https://protv.md{href}"
                title = art.get_text(strip=True)
                if title and href and 'protv.md' in href:
                    news_list.append({"title": title, "url": href, "source": self.name})
                    
        except Exception as e:
            logger.error(f"Ошибка ProTV: {e}")
        
        return news_list[:10]

    async def get_full_text(self, url: str) -> Optional[str]:
        try:
            response = requests.get(url, headers=self.get_headers(), timeout=15)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, 'html.parser')
            
            for tag in soup(["script", "style"]):
                tag.decompose()
            
            content = soup.find("div", class_="article-content") or soup.find("div", id="news-text")
            if not content:
                content = soup.find("article")
            
            if content:
                paragraphs = content.find_all("p")
                text = "\n\n".join([p.get_text(strip=True) for p in paragraphs if len(p.get_text(strip=True)) > 20])
                return text[:4000] if text else content.get_text(strip=True)[:4000]
            return None
        except Exception as e:
            logger.error(f"Ошибка текста ProTV {url}: {e}")
            return None

class UnimediaSource(NewsSource):
    """Unimedia - новости Молдовы"""
    def __init__(self):
        super().__init__(
            name="Unimedia.md",
            base_url="https://unimedia.info"
        )
        self.list_url = "https://unimedia.info/ro/"

    async def fetch_news(self) -> List[Dict]:
        news_list = []
        try:
            logger.info(f"Парсинг {self.name}...")
            response = requests.get(self.list_url, headers=self.get_headers(), timeout=15)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, 'html.parser')
            
            # Ищем новости
            articles = soup.select("a.story-link, h2 a, .story-title a")
            for art in articles[:15]:
                href = art.get('href')
                if href and href.startswith('/'):
                    href = f"https://unimedia.info{href}"
                title = art.get_text(strip=True)
                if title and href and 'unimedia.info' in href and len(title) > 10:
                    news_list.append({"title": title, "url": href, "source": self.name})
                    
        except Exception as e:
            logger.error(f"Ошибка Unimedia: {e}")
        
        return news_list[:10]

    async def get_full_text(self, url: str) -> Optional[str]:
        try:
            response = requests.get(url, headers=self.get_headers(), timeout=15)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, 'html.parser')
            
            for tag in soup(["script", "style"]):
                tag.decompose()
            
            content = soup.find("div", class_="story-content") or soup.find("article")
            if content:
                paragraphs = content.find_all("p")
                text = "\n\n".join([p.get_text(strip=True) for p in paragraphs if len(p.get_text(strip=True)) > 20])
                return text[:4000] if text else content.get_text(strip=True)[:4000]
            return None
        except Exception as e:
            logger.error(f"Ошибка текста Unimedia {url}: {e}")
            return None

# --- ЛОГИКА БОТА ---

def load_posted_links() -> set:
    if os.path.exists(DB_FILE):
        with open(DB_FILE, "r", encoding="utf-8") as f:
            return set(line.strip() for line in f)
    return set()

def save_posted_link(url: str):
    with open(DB_FILE, "a", encoding="utf-8") as f:
        f.write(url + "\n")

async def send_news(bot: Bot, title: str, text: str, url: str, source_name: str):
    if not CHAT_ID:
        logger.warning("CHAT_ID не установлен. Пропуск отправки.")
        return

    # Формируем сообщение
    # Если текст очень длинный, Telegram может разбить его, но мы ограничили до 4000 символов
    message = (
        f"🏙️ **{source_name}**\n\n"
        f"📰 **{title}**\n\n"
        f"{text}\n\n"
        f"🔗 [Оригинал статьи]({url})\n\n"
        f"#Бельцы #Balti #Молдова #Новости"
    )
    
    try:
        # Используем parse_mode='Markdown' для жирного текста и ссылок
        await bot.send_message(
            chat_id=CHAT_ID,
            text=message,
            parse_mode='Markdown',
            disable_web_page_preview=False # Показываем предпросмотр сайта
        )
        logger.info(f"Новость отправлена: {title}")
    except Exception as e:
        logger.error(f"Не удалось отправить сообщение: {e}")

async def check_and_publish(bot: Bot):
    sources = [PointMDSource(), ProTVSource(), UnimediaSource()]
    posted_links = load_posted_links()
    new_posts_count = 0

    logger.info("Начало проверки новостей...")
    
    for source in sources:
        try:
            news_items = await source.fetch_news()
            logger.info(f"Найдено {len(news_items)} статей в {source.name}")
            
            for item in news_items:
                url = item['url']
                
                if url in posted_links:
                    continue
                
                logger.info(f"Новая статья найдена: {item['title']}")
                
                # Получаем полный текст
                full_text = await source.get_full_text(url)
                
                if full_text:
                    await send_news(
                        bot=bot,
                        title=item['title'],
                        text=full_text,
                        url=url,
                        source_name=source.name
                    )
                    save_posted_link(url)
                    posted_links.add(url)
                    new_posts_count += 1
                    # Небольшая пауза между постами, чтобы не спамить API
                    await asyncio.sleep(2)
                else:
                    logger.warning(f"Не удалось получить текст для {url}")
                    
        except Exception as e:
            logger.error(f"Критическая ошибка в источнике {source.name}: {e}")
            
    if new_posts_count == 0:
        logger.info("Новых новостей нет.")
    else:
        logger.info(f"Опубликовано {new_posts_count} новых новостей.")

# Обработчики команд Telegram
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 Привет! Я бот **Balti Info**.\n\n"
        "Я автоматически собираю новости города Бельцы (Молдова) с популярных сайтов и публикую их здесь полностью.\n\n"
        "Команды:\n"
        "/news - Принудительно проверить новости прямо сейчас\n"
        "/help - Помощь"
    , parse_mode='Markdown')

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Бот работает в автоматическом режиме.\n"
        "Источники: Point.md, Balti.md, Nova.md\n"
        "Если новости не приходят, проверьте логи сервера."
    )

async def force_check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message and update.message.chat_id != int(CHAT_ID) if CHAT_ID.isdigit() else True:
         # Разрешаем запуск только админу или в том же чате, но для простоты разрешим всем в личке
         pass
    
    await update.message.reply_text("🔄 Запускаю проверку новостей...")
    await check_and_publish(context.bot)
    await update.message.reply_text("✅ Проверка завершена.")

def main():
    if not TELEGRAM_TOKEN:
        print("❌ ОШИБКА: Не указан TELEGRAM_BOT_TOKEN. Пожалуйста, установите переменную окружения.")
        return

    app = Application.builder().token(TELEGRAM_TOKEN).build()
    
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("news", force_check))
    
    # Запуск цикла проверки новостей
    async def post_init(application):
        logger.info("Бот запущен. Начинаю мониторинг...")
        # Первая проверка сразу после старта
        await check_and_publish(application.bot)

    app.post_init = post_init
    
    # Запускаем цикл проверки в фоне
    async def background_checker(application):
        while True:
            await asyncio.sleep(CHECK_INTERVAL)
            await check_and_publish(application.bot)

    # Более правильный способ для asyncio loop внутри telethon/ptb:
    import threading
    def run_background_loop(loop):
        asyncio.set_event_loop(loop)
        loop.run_until_complete(background_checker(app))

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=run_background_loop, args=(loop,), daemon=True)
    thread.start()

    logger.info("Запуск polling...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
