#!/usr/bin/env python3
"""
Telegram Bot "Balti Info" - Новости города Бельцы, Молдова
Собирает новости из открытых источников и публикует краткую выжимку.
"""

import os
import re
import logging
import asyncio
from datetime import datetime, timedelta
from typing import List, Dict, Optional

import requests
from bs4 import BeautifulSoup
from telegram import Update, Bot
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
)

# --- Конфигурация ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")  # Для автоматической публикации
CHECK_INTERVAL_MINUTES = int(os.getenv("CHECK_INTERVAL_MINUTES", "60"))

# Настройка логирования
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# --- Источники новостей (Бельцы, Молдова) ---
NEWS_SOURCES = [
    {
        "name": "Point.md (Бельцы)",
        "url": "https://point.md/ru/novosti/story/beljci/",
        "article_link_pattern": r"/ru/novosti/(obschestvo|proisshestviya|politika|ekonomika)/[a-z0-9_-]+/",
        "content_selector": "article, div.article-content, div.news-content",
        "title_selector": "h1, h2.title",
        "date_selector": "time, span.date",
        "language": "ru",
    },
]

# Хранилище уже опубликованных ссылок
published_links: set = set()


def extract_text_from_html(html_content: str) -> str:
    """Извлекает чистый текст из HTML."""
    if not html_content:
        return ""
    soup = BeautifulSoup(html_content, "lxml")
    # Удаляем скрипты и стили
    for tag in soup(["script", "style", "iframe", "noscript"]):
        tag.decompose()
    text = soup.get_text(separator=" ", strip=True)
    # Очищаем от лишних пробелов
    text = re.sub(r"\s+", " ", text)
    return text


def summarize_text(text: str, max_length: int = 800) -> str:
    """
    Создает краткую выжимку текста.
    В реальной системе здесь можно подключить AI (например, GPT),
    но для базовой версии используем экстрактивное суммирование.
    """
    if not text:
        return ""

    # Разбиваем на предложения
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    
    # Фильтруем слишком короткие предложения и мусор
    meaningful_sentences = []
    for s in sentences:
        # Пропускаем слишком короткие (< 20 символов)
        if len(s) < 20:
            continue
        # Пропускаем строки с метаданными сайта
        if any(x in s.lower() for x in ['скопировать ссылку', 'facebook', 'telegram', 'twitter', 'vk.com']):
            continue
        meaningful_sentences.append(s)
    
    if not meaningful_sentences:
        meaningful_sentences = sentences[:5]
    
    # Берем первые 3-5 значимых предложений как выжимку
    summary_sentences = meaningful_sentences[:5]
    summary = " ".join(summary_sentences)
    
    # Очищаем от лишних слов в начале (метаданные)
    summary = re.sub(r'^\w+\s+\d{1,2}\s+\w+\s+\d{4},\s+\d{2}:\d{2}\s+\d+\s+\d+', '', summary).strip()
    summary = re.sub(r'^Скопировать ссылку\s*', '', summary).strip()
    
    # Обрезаем если все еще слишком длинно
    if len(summary) > max_length:
        summary = summary[:max_length - 100].rsplit(" ", 1)[0] + "..."
    
    return summary


def parse_date(date_str: str) -> Optional[datetime]:
    """Парсит дату из строки."""
    if not date_str:
        return None
    
    date_formats = [
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%d.%m.%Y %H:%M",
        "%d.%m.%Y",
        "%d/%m/%Y",
        "%Y/%m/%d",
    ]
    
    for fmt in date_formats:
        try:
            return datetime.strptime(date_str.strip(), fmt)
        except ValueError:
            continue
    
    return None


def fetch_news_from_source(source: Dict) -> List[Dict]:
    """Парсит новости с одного источника."""
    news_items = []
    
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        response = requests.get(source["url"], headers=headers, timeout=15)
        response.raise_for_status()
        
        soup = BeautifulSoup(response.text, "lxml")
        
        # Ищем ссылки в HTML и в JSON-данных страницы
        all_links = set()
        
        # 1. Ищем обычные ссылки в HTML
        links = soup.find_all("a", href=True)
        for link in links:
            href = link.get("href", "")
            if re.search(source["article_link_pattern"], href):
                all_links.add(href)
        
        # 2. Ищем ссылки в скриптах (для современных сайтов на React/Next.js)
        scripts = soup.find_all("script")
        for script in scripts:
            if script.string:
                # Ищем URL статей в формате /ru/novosti/category/article-name/
                found = re.findall(r'href=["\']?(/ru/novosti/(?:obschestvo|proisshestviya|politika|ekonomika)/[a-z0-9_-]+/)', script.string)
                all_links.update(found)
        
        seen_urls = set()
        
        for href in all_links:
            # Пропускаем категории и story
            if re.search(r'/ru/novosti/(category|story|add|poisk)/', href):
                continue
                
            # Делаем ссылку абсолютной
            if href.startswith("/"):
                base_url = "https://point.md"
                href = f"{base_url}{href}"
            elif not href.startswith("http"):
                continue
            
            if href in seen_urls or href in published_links:
                continue
            
            seen_urls.add(href)
            
            # Пытаемся получить заголовок из страницы
            title = ""
            date_str = ""
            
            # Для Point.md пробуем найти данные в JSON-like структуре
            json_match = re.search(rf'"title":{{"short":"([^"]+)".*?"url":"{re.escape(href.rstrip("/").split("/")[-1])}"', response.text)
            if json_match:
                title = json_match.group(1).replace("\\u0026", "&").replace("\\", "")
            
            if not title:
                # Ищем в DOM
                link_tag = soup.find("a", href=lambda x: x and href.split('/')[-2] in x if x else False)
                if link_tag:
                    title_tag = link_tag.find(["h1", "h2", "h3"]) or link_tag
                    title = title_tag.get_text(strip=True)
            
            if not title or len(title) < 10:
                # Используем часть URL как заголовок
                title = href.split('/')[-2].replace('-', ' ').title()
            
            news_items.append({
                "source": source["name"],
                "title": title,
                "url": href,
                "date_str": date_str,
                "language": source.get("language", "ru"),
            })
            
    except Exception as e:
        logger.error(f"Ошибка при парсинге {source['name']}: {e}")
    
    return news_items


def get_article_content(url: str, source: Dict) -> str:
    """Загружает полное содержимое статьи."""
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }
        response = requests.get(url, headers=headers, timeout=15)
        response.raise_for_status()
        
        soup = BeautifulSoup(response.text, "lxml")
        
        # Пытаемся найти основной контент
        content_selector = source.get("content_selector", "article")
        content_elem = soup.select_one(content_selector)
        
        if content_elem:
            return extract_text_from_html(str(content_elem))
        else:
            # Если не нашли по селектору, берем основной текст
            main = soup.find("main") or soup.find("article") or soup.find("div", class_=re.compile(r"content|article|post"))
            if main:
                return extract_text_from_html(str(main))
        
        return extract_text_from_html(response.text)
        
    except Exception as e:
        logger.error(f"Ошибка при загрузке статьи {url}: {e}")
        return ""


def process_news(news_items: List[Dict]) -> List[Dict]:
    """Обрабатывает новости: загружает контент и создает выжимку."""
    processed = []
    
    for item in news_items[:10]:  # Ограничиваем количество для обработки
        logger.info(f"Обработка новости: {item['title'][:50]}...")
        
        # Загружаем полный контент статьи
        full_content = get_article_content(item["url"], next((s for s in NEWS_SOURCES if s["name"] == item["source"]), {}))
        
        if not full_content:
            # Если не удалось загрузить контент, используем заголовок
            summary = item["title"]
        else:
            # Создаем выжимку
            summary = summarize_text(full_content)
        
        processed.append({
            "title": item["title"],
            "summary": summary,
            "url": item["url"],
            "source": item["source"],
            "date_str": item["date_str"],
        })
        
    return processed


async def send_news_to_telegram(bot: Bot, news_items: List[Dict]):
    """Отправляет новости в Telegram канал/чат."""
    if not TELEGRAM_CHAT_ID:
        logger.warning("TELEGRAM_CHAT_ID не установлен. Новости не будут отправлены.")
        return
    
    for item in news_items:
        message = f"""
🏙️ **{item['source']}**

📰 **{item['title']}**

{item['summary']}

🔗 [Читать полностью]({item['url']})

#Бельцы #Balti #Новости #Молдова
"""
        try:
            await bot.send_message(
                chat_id=TELEGRAM_CHAT_ID,
                text=message,
                parse_mode="Markdown",
                disable_web_page_preview=False,
            )
            published_links.add(item["url"])
            logger.info(f"Отправлена новость: {item['title'][:50]}...")
            await asyncio.sleep(2)  # Пауза между сообщениями
        except Exception as e:
            logger.error(f"Ошибка при отправке новости: {e}")


async def check_news_periodically(context: ContextTypes.DEFAULT_TYPE):
    """Периодическая проверка новых новостей."""
    bot = context.bot
    logger.info("Начало проверки новостей...")
    
    all_news = []
    for source in NEWS_SOURCES:
        news = fetch_news_from_source(source)
        all_news.extend(news)
    
    if all_news:
        processed_news = process_news(all_news)
        if processed_news:
            await send_news_to_telegram(bot, processed_news)
    else:
        logger.info("Новых новостей не найдено.")


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик команды /start."""
    welcome_message = """
👋 Добро пожаловать в **Balti Info Bot**!

Я собираю новости города Бельцы (Молдова) и публикую краткие выжимки.

📌 Доступные команды:
/start - Показать это сообщение
/news - Проверить и показать последние новости
/help - Показать справку

#Бельцы #Balti #Новости
"""
    await update.message.reply_text(welcome_message, parse_mode="Markdown")


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик команды /help."""
    help_message = """
ℹ️ **Справка по боту Balti Info**

Этот бот автоматически собирает новости о городе Бельцы из различных источников и создает краткие выжимки.

🔹 **Команды:**
• /start - Приветственное сообщение
• /news - Принудительная проверка новостей
• /help - Эта справка

🔹 **Как это работает:**
1. Бот проверяет новостные сайты каждые 60 минут
2. Находит новые статьи о Бельцах
3. Создает краткую выжимку (основные факты)
4. Публикует в этом канале/чате

💡 Вы можете настроить интервал проверки через переменную CHECK_INTERVAL_MINUTES
"""
    await update.message.reply_text(help_message, parse_mode="Markdown")


async def news_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик команды /news - принудительная проверка."""
    await update.message.reply_text("🔄 Проверяю последние новости...")
    
    all_news = []
    for source in NEWS_SOURCES:
        news = fetch_news_from_source(source)
        all_news.extend(news)
    
    if all_news:
        processed_news = process_news(all_news)
        if processed_news:
            await send_news_to_telegram(context.bot, processed_news)
            await update.message.reply_text(f"✅ Найдено и обработано новостей: {len(processed_news)}")
        else:
            await update.message.reply_text("ℹ️ Новых новостей пока нет.")
    else:
        await update.message.reply_text("ℹ️ Новых новостей пока нет.")


async def post_initial_news(bot: Bot):
    """Отправляет начальные новости при первом запуске."""
    logger.info("Первичная загрузка новостей...")
    
    all_news = []
    for source in NEWS_SOURCES:
        news = fetch_news_from_source(source)
        all_news.extend(news)
    
    if all_news:
        processed_news = process_news(all_news[:5])  # Только первые 5
        if processed_news:
            await send_news_to_telegram(bot, processed_news)


def main():
    """Основная функция запуска бота."""
    if not TELEGRAM_BOT_TOKEN:
        logger.error("TELEGRAM_BOT_TOKEN не установлен! Установите переменную окружения.")
        print("\n⚠️  ОШИБКА: TELEGRAM_BOT_TOKEN не установлен!")
        print("Получите токен у @BotFather в Telegram и установите:")
        print("  export TELEGRAM_BOT_TOKEN='your_token_here'")
        print("  export TELEGRAM_CHAT_ID='your_chat_id'\n")
        return
    
    logger.info("Запуск бота Balti Info...")
    
    # Создаем приложение
    application = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
    
    # Добавляем обработчики команд
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("news", news_command))
    
    # Запускаем бота
    async def run_bot():
        # Отправляем начальные новости
        if TELEGRAM_CHAT_ID:
            await post_initial_news(application.bot)
        
        # Планируем периодическую проверку
        application.job_queue.run_repeating(
            check_news_periodically,
            interval=CHECK_INTERVAL_MINUTES * 60,
            first=10,  # Первая проверка через 10 секунд
        )
        
        # Запускаем поллинг
        await application.start()
        await application.updater.start_polling(allowed_updates=Update.ALL_TYPES)
        
        # Держим бота запущенным
        while True:
            await asyncio.sleep(1)
    
    try:
        asyncio.run(run_bot())
    except KeyboardInterrupt:
        logger.info("Бот остановлен пользователем")


if __name__ == "__main__":
    main()
