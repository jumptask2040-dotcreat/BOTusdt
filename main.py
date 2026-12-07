import os
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
  if update.message:
    await update.message.reply_text("ሰላም! ቦቱ በትክክል እየሰራ ነው።")


def main() -> None:
  token = os.environ.get("TELEGRAM_BOT_TOKEN")
  if not token:
    raise ValueError("TELEGRAM_BOT_TOKEN environment variable is not set!")

  app = ApplicationBuilder().token(token).build()
  app.add_handler(CommandHandler("start", start))

  print("Bot is running...")
  app.run_polling()


if __name__ == "__main__":
  main()
