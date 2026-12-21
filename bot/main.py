import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo, Update
from telegram.ext import Application, CommandHandler, ContextTypes

# Load the project's root .env, regardless of the directory used to start the bot.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ourworld.bot")
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
WEBAPP_URL = os.environ.get("TELEGRAM_WEBAPP_URL", "")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text("Welcome to OurWorld. Access is invitation-only. Use /desktop to open your workspace.")


async def desktop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None:
        return
    if not WEBAPP_URL.startswith("https://"):
        await update.message.reply_text("Mini App HTTPS URL is not configured. Set TELEGRAM_WEBAPP_URL in the root .env file.")
        return
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("Open OurWorld", web_app=WebAppInfo(url=WEBAPP_URL))]])
    await update.message.reply_text("Open your private desktop:", reply_markup=keyboard)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text("/start — welcome\n/desktop — open the Mini App\n/help — commands")


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required. Add it to the project's root .env file.")
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("desktop", desktop))
    app.add_handler(CommandHandler("help", help_command))
    logger.info("Starting OurWorld Telegram bot")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
