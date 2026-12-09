import os
import io
import sqlite3
import logging
import numpy as np
from PIL import Image
import easyocr

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    KeyboardButton,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    ConversationHandler,
    filters,
)

# -----------------------------------------------------------------------------
# LOGGING CONFIGURATION
# -----------------------------------------------------------------------------
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("DX_P2P_BOT")

# AI OCR Reader Initialization
logger.info("Initializing AI OCR Engine...")
try:
    ocr_reader = easyocr.Reader(["en"], gpu=False)
except Exception as e:
    logger.error(f"Failed to initialize EasyOCR: {e}")

    class DummyReader:
        def readtext(self, image):
            return []

    ocr_reader = DummyReader()

# -----------------------------------------------------------------------------
# CONFIGURATION
# -----------------------------------------------------------------------------
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
ADMIN_ID = 7798227927
DEFAULT_RATE = 202.0
TELEBIRR_NUMBER = "0900253321"
ADMIN_NAME = "Bereket"

# Daily Limits ($18 - $180)
MIN_USD = 18.0
MAX_USD = 180.0

ORDER_TIMEOUT_SECONDS = 30 * 60  # 30 minutes
CLEANUP_INTERVAL_SECONDS = 24 * 60 * 60  # Run daily

# -----------------------------------------------------------------------------
# CONVERSATION STATES
# -----------------------------------------------------------------------------
(
    LANG,
    HOME_MENU,
    NETWORK_CHOICE,
    AMOUNT,
    SUMMARY_CONFIRM,
    SCREENSHOT,
    PAYOUT_DETAILS,
    SUPPORT_MSG,
) = range(8)

# -----------------------------------------------------------------------------
# DATABASE MANAGEMENT
# -----------------------------------------------------------------------------
DB_FILE = "bot_data.db"


def init_db() -> None:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value REAL
                )
                """
            )
            cursor.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES ('rate', ?)",
                (DEFAULT_RATE,),
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    lang TEXT DEFAULT 'en',
                    joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            # Ensure lang column exists on older DBs
            cursor.execute("PRAGMA table_info(users)")
            cols = [row[1] for row in cursor.fetchall()]
            if "lang" not in cols:
                cursor.execute("ALTER TABLE users ADD COLUMN lang TEXT DEFAULT 'en'")

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    trade_type TEXT,
                    network_or_method TEXT,
                    amount_usd REAL,
                    total_birr REAL,
                    status TEXT DEFAULT 'PENDING',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.commit()
    except Exception as e:
        logger.error(f"Error initializing DB: {e}")


init_db()


def db_get_rate() -> float:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT value FROM settings WHERE key = 'rate'")
            row = cursor.fetchone()
            return float(row[0]) if row else DEFAULT_RATE
    except Exception as e:
        logger.error(f"Error fetching rate: {e}")
        return DEFAULT_RATE


def db_set_rate(new_rate: float) -> bool:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('rate', ?)",
                (new_rate,),
            )
            conn.commit()
            return True
    except Exception as e:
        logger.error(f"Error setting rate: {e}")
        return False


def record_user(user_id: int, username: str) -> None:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR IGNORE INTO users (user_id, username) VALUES (?, ?)",
                (user_id, username),
            )
            conn.commit()
    except Exception as e:
        logger.error(f"Error recording user: {e}")


def set_user_lang(user_id: int, lang: str) -> None:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE users SET lang = ? WHERE user_id = ?",
                (lang, user_id),
            )
            conn.commit()
    except Exception as e:
        logger.error(f"Error updating user lang: {e}")


def get_user_lang(user_id: int) -> str:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT lang FROM users WHERE user_id = ?", (user_id,))
            row = cursor.fetchone()
            if row and row[0] in ("am", "om", "en"):
                return row[0]
    except Exception as e:
        logger.error(f"Error reading user lang: {e}")
    return "en"


def record_order(
    user_id: int,
    trade_type: str,
    network_or_method: str,
    amount_usd: float,
    total_birr: float,
) -> int | None:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO orders (user_id, trade_type, network_or_method, amount_usd, total_birr)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, trade_type, network_or_method, amount_usd, total_birr),
            )
            conn.commit()
            return cursor.lastrowid
    except Exception as e:
        logger.error(f"Error recording order: {e}")
        return None


def update_order_status(order_id: int, status: str) -> None:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE orders SET status = ? WHERE id = ?",
                (status, order_id),
            )
            conn.commit()
    except Exception as e:
        logger.error(f"Error updating order status: {e}")


def get_user_orders(user_id: int) -> list:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT id, trade_type, network_or_method, amount_usd, total_birr, status
                FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT 5
                """,
                (user_id,),
            )
            return cursor.fetchall()
    except Exception as e:
        logger.error(f"Error fetching user orders: {e}")
        return []


def get_stats() -> dict:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM users")
            total_users = cursor.fetchone()[0]
            cursor.execute("SELECT COUNT(*), SUM(total_birr) FROM orders")
            row = cursor.fetchone()
            return {
                "users": total_users,
                "orders": row[0] or 0,
                "volume": row[1] or 0.0,
            }
    except Exception as e:
        logger.error(f"Error fetching stats: {e}")
        return {"users": 0, "orders": 0, "volume": 0.0}


def perform_database_cleanup() -> None:
    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM orders WHERE created_at < datetime('now', '-30 days')")
            deleted_count = cursor.rowcount
            conn.commit()
        with sqlite3.connect(DB_FILE) as conn:
            conn.execute("VACUUM")
        logger.info(f"Database cleanup completed. Removed {deleted_count} old orders and vacuumed.")
    except Exception as e:
        logger.error(f"Error during database cleanup: {e}")


async def database_cleanup_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    perform_database_cleanup()


# -----------------------------------------------------------------------------
# AI SCREENSHOT VERIFIER (OCR LOGIC)
# -----------------------------------------------------------------------------
async def verify_screenshot_ai(photo_bytes: bytes, expected_amount: float) -> tuple[bool, str]:
    try:
        image = Image.open(io.BytesIO(photo_bytes))
        image_np = np.array(image)
        results = ocr_reader.readtext(image_np)
        extracted_text = " ".join([text for (_, text, _) in results])
        logger.info(f"AI Extracted Text: {extracted_text}")

        formatted_1 = f"{expected_amount:.2f}"
        formatted_2 = (
            f"{int(expected_amount)}"
            if float(expected_amount).is_integer()
            else f"{expected_amount:.2f}"
        )

        if formatted_1 in extracted_text or formatted_2 in extracted_text:
            return True, "✅ <b>AI Verification:</b> Amount Matched in Screenshot!"
        return (
            False,
            "⚠️ <b>AI Verification Warning:</b> Expected amount NOT clearly detected. Verify manually!",
        )
    except Exception as e:
        logger.error(f"AI Verification Error: {e}")
        return (
            False,
            "⚠️ <b>AI Verification Warning:</b> Could not read image properly. Verify manually.",
        )


# -----------------------------------------------------------------------------
# 30-MINUTE TIMEOUT JOB
# -----------------------------------------------------------------------------
async def order_timeout_callback(context: ContextTypes.DEFAULT_TYPE) -> None:
    job = context.job
    chat_id = job.data["chat_id"]
    message_id = job.data.get("message_id")
    lang = job.data.get("lang") or get_user_lang(chat_id)
    txt = TEXTS.get(lang, TEXTS["en"])

    if message_id:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
        except Exception as e:
            logger.warning(f"Could not delete timed-out message {message_id}: {e}")

    await context.bot.send_message(
        chat_id=chat_id,
        text=txt["timeout_msg"],
        parse_mode="HTML",
    )


def cancel_existing_timer(context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.job_queue:
        for job in context.job_queue.get_jobs_by_name("order_timer"):
            job.schedule_removal()


# -----------------------------------------------------------------------------
# KEYBOARDS & MULTILINGUAL TEXTS
# -----------------------------------------------------------------------------
PERMANENT_KEYBOARD = ReplyKeyboardMarkup(
    [[KeyboardButton("🔄 Main Menu / Restart")]],
    resize_keyboard=True,
)

TEXTS = {
    "am": {
        "welcome": (
            "እንኳን በደህና መጡ 👋 <b>𝕯𝖃 𝕯𝕽𝕴𝕱𝕿</b>\n\n"
            "💵 <b>USD ይግዙ እና ይሽጡ</b>\n"
            "⚡ ፈጣን እና አስተማማኝ ⇄ ቴሌብር ↔ USD\n\n"
            "📈 <b>ተመን:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "🌐 <b>ቻናሎች:</b> <code>TRC20 | Mastercard</code>\n"
            "💳 <b>የብር ክፍያ:</b> <code>ቴሌብር (Telebirr)</code>\n"
            "📊 <b>የቀን ገደብ:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n"
            "🟢 <b>ሁኔታ:</b> ክፍት\n\n"
            "ከታች ያሉትን አማራጮች ይምረጡ፦"
        ),
        "choose_network_buy": (
            "🌐 <b>የመቀበያ ቻናል ይምረጡ (Buy USD)</b>\n"
            "ክፍያ በቴሌብር ብቻ፤ ዶላሩን የሚቀበሉበትን ይምረጡ፦\n"
            "• <b>TRC20</b>\n"
            "• <b>Mastercard</b>"
        ),
        "choose_network_sell": (
            "🌐 <b>የመላኪያ መንገድ ይምረጡ (Sell USD)</b>\n"
            "ዶላሩን የሚልኩበትን ይምረጡ (ክፍያ በቴሌብር ይደርስዎታል)፦\n"
            "• <b>TRC20</b>\n"
            "• <b>Mastercard</b>"
        ),
        "enter_amount_buy": (
            "🟢 <b>USD ይግዙ (ክፍያ በቴሌብር ብቻ)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🌐 <b>የተመረጠ ቻናል:</b> <code>{method}</code>\n"
            "📈 <b>ተመን:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "📊 <b>የቀን ገደብ:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n\n"
            "✍️ <i>የሚገዙትን የ USD መጠን በቁጥር ያስገቡ፦</i>"
        ),
        "enter_amount_sell": (
            "🟠 <b>USD ይሽጡ (ክፍያ በቴሌብር ይደርስዎታል)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🌐 <b>የተመረጠ ቻናል:</b> <code>{method}</code>\n"
            "📈 <b>ተመን:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "📊 <b>የቀን ገደብ:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n\n"
            "✍️ <i>የሚሸጡትን የ USD መጠን በቁጥር ያስገቡ፦</i>"
        ),
        "invalid_num": (
            "⚠️ <b>የተሳሳተ መጠን!</b>\n"
            "እባክዎን ከ <b>${min:,.2f}</b> እስከ <b>${max:,.2f} USD</b> ባለው የቀን ገደብ ውስጥ ያስገቡ፦"
        ),
        "summary_buy": (
            "🧾 <b>የግዢ ትዕዛዝ ማጠቃለያ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💵 <b>የ USD መጠን:</b> <code>${usd:,.2f} USD</code>\n"
            "📈 <b>ተመን:</b> <code>{rate:,.2f} ETB</code>\n"
            "💰 <b>የሚከፈል ጠቅላላ ብር (ቴሌብር):</b> <code>{birr:,.2f} ETB</code>\n"
            "🌐 <b>የመቀበያ ቻናል:</b> <code>{method}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "ለመቀጠል ከታች ያለውን አዝራር ይጫኑ፦"
        ),
        "summary_sell": (
            "🧾 <b>የሽያጭ ትዕዛዝ ማጠቃለያ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💵 <b>የሚሸጥ USD:</b> <code>${usd:,.2f} USD</code>\n"
            "📈 <b>ተመን:</b> <code>{rate:,.2f} ETB</code>\n"
            "💰 <b>የሚቀበሉት ብር (ቴሌብር):</b> <code>{birr:,.2f} ETB</code>\n"
            "🌐 <b>የመላኪያ ቻናል:</b> <code>{method}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "ለመቀጠል ከታች ያለውን አዝራር ይጫኑ፦"
        ),
        "pay_instruct_buy": (
            "⏳ <b>የ 30 ደቂቃ ቆጠራ ጀምሯል!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💳 <b>የክፍያ መንገድ:</b> <code>ቴሌብር (Telebirr)</code>\n"
            "🌐 <b>የመቀበያ ቻናል:</b> <code>{method}</code>\n"
            "👉 <b>የቴሌብር ቁጥር:</b> <code>{num}</code>\n"
            "👤 <b>ስም:</b> <code>{name}</code>\n"
            "💵 <b>ትክክለኛ መጠን:</b> <code>{birr:,.2f} ETB</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ <i>በ 30 ደቂቃ ውስጥ ካልከፈሉ ትዕዛዙ በራስ-ሰር ይሰረዛል።</i>\n"
            "ክፍያውን ፈጽመው የደረሰኙን <b>Screenshot</b> እዚህ ይላኩ፦"
        ),
        "pay_instruct_sell": (
            "⏳ <b>የ 30 ደቂቃ ቆጠራ ጀምሯል!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🌐 <b>የመላኪያ ቻናል:</b> <code>{method}</code>\n"
            "💵 <b>የሚልኩት USD:</b> <code>${usd:,.2f} USD</code>\n"
            "💰 <b>የሚደርስዎት ብር (ቴሌብር):</b> <code>{birr:,.2f} ETB</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ <i>በ 30 ደቂቃ ውስጥ ካልላኩ ትዕዛዙ በራስ-ሰር ይሰረዛል።</i>\n"
            "ዶላሩን ልከው የደረሰኙን <b>Screenshot</b> እዚህ ይላኩ፦"
        ),
        "got_ss_buy": (
            "✅ <b>ደረሰኝዎ ደርሶናል!</b>\n\n"
            "🎯 አሁን ዶላሩን የሚቀበሉበትን <b>TRC20 Wallet Address</b> ወይም <b>Mastercard</b> ዝርዝር ጽፈው ይላኩልን፦"
        ),
        "got_ss_sell": (
            "✅ <b>ደረሰኝዎ ደርሶናል!</b>\n\n"
            "🎯 አሁን ብሩን የሚቀበሉበትን የ <b>Telebirr ስልክ ቁጥር እና ስም</b> ጽፈው ይላኩልን፦"
        ),
        "complete": (
            "🎉 <b>ትዕዛዝዎ በስኬት ተልኳል!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⏳ መረጃዎ በመረጋገጥ ላይ ነው። ሲጠናቀቅ ማሳወቂያ ይደርስዎታል።"
        ),
        "support_prompt": (
            "💬 <b>ድጋፍ / ጥያቄ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "ጥያቄዎን ወይም መልእክትዎን እዚህ ይጻፉ፦"
        ),
        "support_sent": "✅ መልእክትዎ ተልኳል!",
        "timeout_msg": (
            "⏰ <b>የ 30 ደቂቃ ጊዜዎ አብቅቷል!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "ትዕዛዝዎ በራስ-ሰር ተሰርዟል። እንደገና ለመጀመር /start ይበሉ።"
        ),
        "cancelled_msg": "❌ <b>ተሰርዟል።</b>\nእንደገና ለመጀመር /start ይላኩ።",
        "approved_msg": "🎉 <b>ትዕዛዝዎ ተቀባይነት አግኝቶ ጸድቋል!</b>",
        "rejected_msg": "❌ <b>ትዕዛዝዎ ውድቅ ተደርጓል።</b>",
        "proof_msg": "🎉 <b>ትዕዛዝዎ ጸድቆ ተጠናቅቋል! የክፍያ ማስረጃ ተያይዟል።</b>",
        "btn_back": "◀ ተመለስ",
        "btn_cancel": "⊗ ሰርዝ",
        "btn_proceed": "✅ ቀጥል",
    },
    "om": {
        "welcome": (
            "Baga Nagaan Dhuftan 👋 <b>𝕯𝖃 𝕯𝕽𝕴𝕱𝕿</b>\n\n"
            "💵 <b>USD Bittaa fi Gurgurtaa</b>\n"
            "⚡ Saffisaa fi Amanamaa ⇄ Telebirr ↔ USD\n\n"
            "📈 <b>Gatiii Jijjiirraa:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "🌐 <b>Karaawwan:</b> <code>TRC20 | Mastercard</code>\n"
            "💳 <b>Kaffaltii Birrii:</b> <code>Telebirr</code>\n"
            "📊 <b>Daangaa Guyyaa:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n"
            "🟢 <b>Gabaa:</b> Banaa\n\n"
            "Filannoo armaan gadii keessaa filadhaa:"
        ),
        "choose_network_buy": (
            "🌐 <b>Karaa ittiin fudhattan filadhaa (Buy USD)</b>\n"
            "Kaffaltii Telebirr qofaan; karaa USD ittiin fudhattan filadhaa:\n"
            "• <b>TRC20</b>\n"
            "• <b>Mastercard</b>"
        ),
        "choose_network_sell": (
            "🌐 <b>Karaa ittiin ergitan filadhaa (Sell USD)</b>\n"
            "Karaa USD ittiin ergitan filadhaa (qarshiin Telebirriin isiniif gala):\n"
            "• <b>TRC20</b>\n"
            "• <b>Mastercard</b>"
        ),
        "enter_amount_buy": (
            "🟢 <b>USD Bittaa (Kaffaltii Telebirr Qofaan)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🌐 <b>Karaa Filatame:</b> <code>{method}</code>\n"
            "📈 <b>Gatiii:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "📊 <b>Daangaa Guyyaa:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n\n"
            "✍️ <i>Hanga USD bitachuu barbaaddan lakkoofsaan galchaa፦</i>"
        ),
        "enter_amount_sell": (
            "🟠 <b>USD Gurgurtaa (Kaffaltii Telebirr)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🌐 <b>Karaa Filatame:</b> <code>{method}</code>\n"
            "📈 <b>Gatiii:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "📊 <b>Daangaa Guyyaa:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n\n"
            "✍️ <i>Hanga USD gurguruu barbaaddan lakkoofsaan galchaa፦</i>"
        ),
        "invalid_num": (
            "⚠️ <b>Hanga Dogoggoraa!</b>\n"
            "Maaloo <b>${min:,.2f}</b> hanga <b>${max:,.2f} USD</b> jiddutti galchaa፦"
        ),
        "summary_buy": (
            "🧾 <b>CUUNFAA AJAAJAA BITAA</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💵 <b>Hanga USD:</b> <code>${usd:,.2f} USD</code>\n"
            "📈 <b>Gatiii:</b> <code>{rate:,.2f} ETB</code>\n"
            "💰 <b>Waliigala Kaffaltii (Telebirr):</b> <code>{birr:,.2f} ETB</code>\n"
            "🌐 <b>Karaa Fudhannaa:</b> <code>{method}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "Itti fufuuf qabduu armaan gadii cuqaasaa፦"
        ),
        "summary_sell": (
            "🧾 <b>CUUNFAA AJAAJAA GURGURTAA</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💵 <b>Hanga Gurguramu:</b> <code>${usd:,.2f} USD</code>\n"
            "📈 <b>Gatiii:</b> <code>{rate:,.2f} ETB</code>\n"
            "💰 <b>Kan Fudhattan (Telebirr):</b> <code>{birr:,.2f} ETB</code>\n"
            "🌐 <b>Karaa Ergaa:</b> <code>{method}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "Itti fufuuf qabduu armaan gadii cuqaasaa፦"
        ),
        "pay_instruct_buy": (
            "⏳ <b>Yeroon Daqiiqaa 30 Jalqabeera!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💳 <b>Mala Kaffaltii:</b> <code>Telebirr</code>\n"
            "🌐 <b>Karaa Fudhannaa:</b> <code>{method}</code>\n"
            "👉 <b>Lakkoofsa Telebirr:</b> <code>{num}</code>\n"
            "👤 <b>Maqaa:</b> <code>{name}</code>\n"
            "💵 <b>Hanga Sirrii:</b> <code>{birr:,.2f} ETB</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ <i>Daqiiqaa 30 keessatti yoo hin kaffalle ajajni ofumaan haqama.</i>\n"
            "Kaffaltii ergitanii <b>Screenshot</b> asitti ergaa፦"
        ),
        "pay_instruct_sell": (
            "⏳ <b>Yeroon Daqiiqaa 30 Jalqabeera!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🌐 <b>Karaa Ergaa:</b> <code>{method}</code>\n"
            "💵 <b>Hanga Ergamu:</b> <code>${usd:,.2f} USD</code>\n"
            "💰 <b>Kaffaltii Fudhattan (Telebirr):</b> <code>{birr:,.2f} ETB</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ <i>Daqiiqaa 30 keessatti yoo hin ergine ajajni ofumaan haqama.</i>\n"
            "USD ergitanii <b>Screenshot</b> asitti ergaa፦"
        ),
        "got_ss_buy": (
            "✅ <b>Nagaheen keessan nu gaheera!</b>\n\n"
            "🎯 Amma <b>TRC20 Wallet Address</b> ykn <b>Mastercard</b> keessan barreessitanii ergaa፦"
        ),
        "got_ss_sell": (
            "✅ <b>Nagaheen keessan nu gaheera!</b>\n\n"
            "🎯 Amma <b>Lakkoofsa Telebirr fi Maqaa</b> qarshii ittiin fudhattan barreessitanii ergaa፦"
        ),
        "complete": (
            "🎉 <b>Ajajni keessan milkaa'inaan ergameera!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⏳ Odeeffannoon keessan mirkanaa'aa jira. Yeroo xumuramu beeksifni isiniif ergama."
        ),
        "support_prompt": (
            "💬 <b>Deeggarsa / Gaaffii</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "Gaaffii ykn ergaa keessan asitti barreessaa፦"
        ),
        "support_sent": "✅ Ergaan keessan ergameera!",
        "timeout_msg": (
            "⏰ <b>Yeroon Daqiiqaa 30 Keessanii Xumurameera!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "Ajajni keessan ofumaan haqameera. Irra deebi'anii jalqabuuf /start ergaa."
        ),
        "cancelled_msg": "❌ <b>Haqameera.</b>\nIrra deebi'anii jalqabuuf /start ergaa.",
        "approved_msg": "🎉 <b>Ajajni keessan mirkanaa'ee fudhatameera!</b>",
        "rejected_msg": "❌ <b>Ajajni keessan kufaa ta'eera (Rejected).</b>",
        "proof_msg": "🎉 <b>Ajajni keessan mirkanaa'ee xumurameera! Nagaheen kaffaltii maxxanfameera.</b>",
        "btn_back": "◀ Duubatti",
        "btn_cancel": "⊗ Haqi",
        "btn_proceed": "✅ Itti Fufi",
    },
    "en": {
        "welcome": (
            "Welcome 👋 <b>𝕯𝖃 𝕯𝕽𝕴𝕱𝕿</b>\n\n"
            "💵 <b>Buy & Sell USD</b>\n"
            "⚡ Fast & Secure ⇄ Telebirr ↔ USD\n\n"
            "📈 <b>Rate:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "🌐 <b>Channels:</b> <code>TRC20 | Mastercard</code>\n"
            "💳 <b>ETB Method:</b> <code>Telebirr</code>\n"
            "📊 <b>Daily Limits:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n"
            "🟢 <b>Market:</b> Open\n\n"
            "Choose an option below:"
        ),
        "choose_network_buy": (
            "🌐 <b>Choose a receive channel (Buy USD)</b>\n"
            "Pay via Telebirr; choose where to receive USD:\n"
            "• <b>TRC20</b>\n"
            "• <b>Mastercard</b>"
        ),
        "choose_network_sell": (
            "🌐 <b>Choose a channel (Sell USD)</b>\n"
            "Send USD via TRC20 or Mastercard; receive ETB via Telebirr:\n"
            "• <b>TRC20</b>\n"
            "• <b>Mastercard</b>"
        ),
        "enter_amount_buy": (
            "🟢 <b>Buy USD (Telebirr Only)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🌐 <b>Selected Channel:</b> <code>{method}</code>\n"
            "📈 <b>Rate:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "📊 <b>Daily Limits:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n\n"
            "✍️ <i>Enter the amount in USD (numbers only):</i>"
        ),
        "enter_amount_sell": (
            "🟠 <b>Sell USD (Telebirr Payout)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🌐 <b>Selected Channel:</b> <code>{method}</code>\n"
            "📈 <b>Rate:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "📊 <b>Daily Limits:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n\n"
            "✍️ <i>Enter the amount in USD to sell (numbers only):</i>"
        ),
        "invalid_num": (
            "⚠️ <b>Invalid Amount!</b>\n"
            "Enter an amount between <b>${min:,.2f}</b> and <b>${max:,.2f} USD</b>:"
        ),
        "summary_buy": (
            "🧾 <b>BUY ORDER SUMMARY</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💵 <b>Amount:</b> <code>${usd:,.2f} USD</code>\n"
            "📈 <b>Rate:</b> <code>{rate:,.2f} ETB</code>\n"
            "💰 <b>Total Payable (Telebirr):</b> <code>{birr:,.2f} ETB</code>\n"
            "🌐 <b>Receive Channel:</b> <code>{method}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "Click below to proceed:"
        ),
        "summary_sell": (
            "🧾 <b>SELL ORDER SUMMARY</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💵 <b>Amount to Sell:</b> <code>${usd:,.2f} USD</code>\n"
            "📈 <b>Rate:</b> <code>{rate:,.2f} ETB</code>\n"
            "💰 <b>You Receive (Telebirr):</b> <code>{birr:,.2f} ETB</code>\n"
            "🌐 <b>Send Channel:</b> <code>{method}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "Click below to proceed:"
        ),
        "pay_instruct_buy": (
            "⏳ <b>30 Minutes Timer Started!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💳 <b>ETB Payment Method:</b> <code>Telebirr</code>\n"
            "🌐 <b>Receive Channel:</b> <code>{method}</code>\n"
            "👉 <b>Telebirr Number:</b> <code>{num}</code>\n"
            "👤 <b>Name:</b> <code>{name}</code>\n"
            "💵 <b>Exact Amount:</b> <code>{birr:,.2f} ETB</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ <i>If payment is not sent within 30 mins, this order auto-clears.</i>\n"
            "Send your payment <b>Screenshot</b> here:"
        ),
        "pay_instruct_sell": (
            "⏳ <b>30 Minutes Timer Started!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🌐 <b>Send Channel:</b> <code>{method}</code>\n"
            "💵 <b>Amount to Send:</b> <code>${usd:,.2f} USD</code>\n"
            "💰 <b>Payout (Telebirr):</b> <code>{birr:,.2f} ETB</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ <i>If transfer is not sent within 30 mins, this order auto-clears.</i>\n"
            "Send your transfer <b>Screenshot</b> here:"
        ),
        "got_ss_buy": (
            "✅ <b>Screenshot received!</b>\n\n"
            "🎯 Now send your <b>TRC20 Wallet Address</b> or <b>Mastercard Details</b>:"
        ),
        "got_ss_sell": (
            "✅ <b>Screenshot received!</b>\n\n"
            "🎯 Now send your <b>Telebirr Number & Name</b> to receive ETB:"
        ),
        "complete": (
            "🎉 <b>Your order has been submitted!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⏳ Your order is being verified. You will receive an update shortly."
        ),
        "support_prompt": (
            "💬 <b>Support</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "Type your message or question below:"
        ),
        "support_sent": "✅ Your message has been sent!",
        "timeout_msg": (
            "⏰ <b>30 Minutes Expired!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "Your order has been automatically cancelled. Send /start to begin again."
        ),
        "cancelled_msg": "❌ <b>Cancelled.</b>\nSend /start to begin again.",
        "approved_msg": "🎉 <b>Your order has been APPROVED / ACCEPTED!</b>",
        "rejected_msg": "❌ <b>Your order has been REJECTED.</b>",
        "proof_msg": "🎉 <b>Order Approved & Completed! Payment proof attached.</b>",
        "btn_back": "◀ Back",
        "btn_cancel": "⊗ Cancel",
        "btn_proceed": "✅ Proceed",
    },
}


def get_txt(context: ContextTypes.DEFAULT_TYPE, user_id: int | None = None) -> dict:
    lang = context.user_data.get("lang")
    if not lang and user_id:
        lang = get_user_lang(user_id)
        context.user_data["lang"] = lang
    lang = lang or "en"
    return TEXTS.get(lang, TEXTS["en"])


def build_home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("💵 Buy USD", callback_data="trade_buy"),
                InlineKeyboardButton("💸 Sell USD", callback_data="trade_sell"),
            ],
            [
                InlineKeyboardButton("📄 My Orders", callback_data="menu_orders"),
                InlineKeyboardButton("📈 Live Rate", callback_data="menu_rate"),
            ],
            [
                InlineKeyboardButton("💳 Telebirr Pay", callback_data="menu_telebirr"),
                InlineKeyboardButton("❓ Help", callback_data="menu_help"),
            ],
            [
                InlineKeyboardButton("💬 Support", callback_data="bot_support"),
            ],
        ]
    )


def build_network_keyboard(txt: dict) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🌐 TRC20", callback_data="net_TRC20"),
                InlineKeyboardButton("💳 Mastercard", callback_data="net_Mastercard"),
            ],
            [
                InlineKeyboardButton(txt["btn_back"], callback_data="back_home"),
                InlineKeyboardButton(txt["btn_cancel"], callback_data="user_cancel"),
            ],
        ]
    )


# -----------------------------------------------------------------------------
# FLOW HANDLERS
# -----------------------------------------------------------------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    cancel_existing_timer(context)
    context.user_data.clear()
    user = update.effective_user
    if user:
        record_user(user.id, user.username or "NoUsername")

    keyboard = [
        [
            InlineKeyboardButton("🇪🇹 አማርኛ", callback_data="lang_am"),
            InlineKeyboardButton("🇪🇹 Afaan Oromoo", callback_data="lang_om"),
            InlineKeyboardButton("🇬🇧 English", callback_data="lang_en"),
        ]
    ]
    if update.message:
        await update.message.reply_text(
            "🌐 <b>ቋንቋ ይምረጡ / Afaan Filadhaa / Select Language:</b>",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="HTML",
        )
        await update.message.reply_text(
            "💡 <i>Main Menu / Restart</i>",
            reply_markup=PERMANENT_KEYBOARD,
            parse_mode="HTML",
        )
    return LANG


async def select_language(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.data:
        return LANG
    await query.answer()
    lang_code = query.data.split("_")[1]
    context.user_data["lang"] = lang_code
    if query.from_user:
        set_user_lang(query.from_user.id, lang_code)

    txt = get_txt(context, query.from_user.id if query.from_user else None)
    rate = db_get_rate()

    if query.message:
        await query.message.edit_text(
            txt["welcome"].format(rate=rate, min=MIN_USD, max=MAX_USD),
            reply_markup=build_home_keyboard(),
            parse_mode="HTML",
        )
    return HOME_MENU


async def handle_home_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.message:
        return HOME_MENU
    await query.answer()
    txt = get_txt(context, query.from_user.id if query.from_user else None)
    rate = db_get_rate()
    data = query.data

    if data == "trade_buy":
        context.user_data["trade_type"] = "BUY"
        await query.message.edit_text(
            txt["choose_network_buy"],
            reply_markup=build_network_keyboard(txt),
            parse_mode="HTML",
        )
        return NETWORK_CHOICE

    if data == "trade_sell":
        context.user_data["trade_type"] = "SELL"
        await query.message.edit_text(
            txt["choose_network_sell"],
            reply_markup=build_network_keyboard(txt),
            parse_mode="HTML",
        )
        return NETWORK_CHOICE

    if data == "menu_rate":
        back_kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton(txt["btn_back"], callback_data="back_home")]]
        )
        await query.message.edit_text(
            f"📈 <b>Live Rate:</b> <code>1 USD = {rate:,.2f} ETB</code>\n"
            f"📊 <b>Daily Limits:</b> <code>${MIN_USD:,.2f} – ${MAX_USD:,.2f} USD</code>\n"
            f"🌐 <b>Channels:</b> <code>TRC20 | Mastercard</code>\n"
            f"💳 <b>ETB Payment:</b> <code>Telebirr</code>",
            reply_markup=back_kb,
            parse_mode="HTML",
        )
        return HOME_MENU

    if data == "menu_telebirr":
        back_kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton(txt["btn_back"], callback_data="back_home")]]
        )
        await query.message.edit_text(
            f"💳 <b>Telebirr Payment Details</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"👉 <b>Number:</b> <code>{TELEBIRR_NUMBER}</code>\n"
            f"👤 <b>Name:</b> <code>{ADMIN_NAME}</code>\n"
            f"🌐 <b>Channels:</b> <code>TRC20 | Mastercard</code>",
            reply_markup=back_kb,
            parse_mode="HTML",
        )
        return HOME_MENU

    if data == "menu_help":
        back_kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton(txt["btn_back"], callback_data="back_home")]]
        )
        await query.message.edit_text(
            f"❓ <b>How To Use</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"• <b>Buy USD:</b> Pay via Telebirr; receive via TRC20 or Mastercard\n"
            f"• <b>Sell USD:</b> Send via TRC20 or Mastercard; receive ETB via Telebirr\n"
            f"• <b>Limits:</b> ${MIN_USD:,.0f} – ${MAX_USD:,.0f} USD",
            reply_markup=back_kb,
            parse_mode="HTML",
        )
        return HOME_MENU

    if data == "menu_orders":
        user_id = update.effective_user.id if update.effective_user else 0
        orders = get_user_orders(user_id)
        back_kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton(txt["btn_back"], callback_data="back_home")]]
        )
        if not orders:
            text = "📄 <b>My Orders</b>\n\nNo orders found yet."
        else:
            lines = ["📄 <b>Recent Orders</b>\n━━━━━━━━━━━━━━━━━━━━━━"]
            for oid, ttype, net, usd, birr, status in orders:
                lines.append(
                    f"#{oid} | <b>{ttype}</b> ({net}) | <code>${usd:,.2f}</code> ({birr:,.2f} ETB) — <b>{status}</b>"
                )
            text = "\n".join(lines)
        await query.message.edit_text(text, reply_markup=back_kb, parse_mode="HTML")
        return HOME_MENU

    if data == "bot_support":
        await query.message.edit_text(txt["support_prompt"], parse_mode="HTML")
        return SUPPORT_MSG

    if data == "back_home":
        await query.message.edit_text(
            txt["welcome"].format(rate=rate, min=MIN_USD, max=MAX_USD),
            reply_markup=build_home_keyboard(),
            parse_mode="HTML",
        )
        return HOME_MENU

    return HOME_MENU


async def select_network(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.message or not query.data:
        return NETWORK_CHOICE
    await query.answer()
    txt = get_txt(context, query.from_user.id if query.from_user else None)
    rate = db_get_rate()

    if query.data == "back_home":
        await query.message.edit_text(
            txt["welcome"].format(rate=rate, min=MIN_USD, max=MAX_USD),
            reply_markup=build_home_keyboard(),
            parse_mode="HTML",
        )
        return HOME_MENU

    method = query.data.split("_", 1)[1]
    context.user_data["payment_method"] = method
    trade_type = context.user_data.get("trade_type", "BUY")

    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton(txt["btn_cancel"], callback_data="user_cancel")]]
    )
    template_key = "enter_amount_sell" if trade_type == "SELL" else "enter_amount_buy"
    msg = txt[template_key].format(
        method=method, rate=rate, min=MIN_USD, max=MAX_USD
    )
    await query.message.edit_text(msg, reply_markup=kb, parse_mode="HTML")
    return AMOUNT


async def handle_support_msg(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.message and update.message.text:
        user = update.effective_user
        txt = get_txt(context, user.id if user else None)
        if user:
            admin_msg = (
                f"📩 <b>NEW SUPPORT MESSAGE</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"👤 <b>User:</b> @{user.username} (<code>{user.id}</code>)\n"
                f"📝 <b>Message:</b> {update.message.text}"
            )
            kb = InlineKeyboardMarkup(
                [[InlineKeyboardButton("💬 Reply", callback_data=f"reply_{user.id}")]]
            )
            await context.bot.send_message(
                chat_id=ADMIN_ID, text=admin_msg, reply_markup=kb, parse_mode="HTML"
            )
        await update.message.reply_text(txt["support_sent"], parse_mode="HTML")
        context.user_data.clear()
        return ConversationHandler.END
    return SUPPORT_MSG


async def get_amount(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user = update.effective_user
    txt = get_txt(context, user.id if user else None)
    if not update.message or not update.message.text:
        return AMOUNT
    try:
        usd_amount = float(update.message.text.strip())
        if usd_amount < MIN_USD or usd_amount > MAX_USD:
            await update.message.reply_text(
                txt["invalid_num"].format(min=MIN_USD, max=MAX_USD), parse_mode="HTML"
            )
            return AMOUNT

        rate = db_get_rate()
        total_birr = usd_amount * rate
        context.user_data["usd_amount"] = usd_amount
        context.user_data["total_birr"] = total_birr
        method = context.user_data.get("payment_method", "TRC20")
        trade_type = context.user_data.get("trade_type", "BUY")

        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(txt["btn_proceed"], callback_data="proceed_pay")],
                [InlineKeyboardButton(txt["btn_cancel"], callback_data="user_cancel")],
            ]
        )
        summary_key = "summary_sell" if trade_type == "SELL" else "summary_buy"
        msg = txt[summary_key].format(
            usd=usd_amount, rate=rate, birr=total_birr, method=method
        )
        await update.message.reply_text(msg, reply_markup=kb, parse_mode="HTML")
        return SUMMARY_CONFIRM
    except ValueError:
        await update.message.reply_text(
            txt["invalid_num"].format(min=MIN_USD, max=MAX_USD), parse_mode="HTML"
        )
        return AMOUNT


async def confirm_summary(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.message:
        return SUMMARY_CONFIRM
    await query.answer()
    user_id = query.from_user.id if query.from_user else None
    txt = get_txt(context, user_id)
    lang = context.user_data.get("lang") or (get_user_lang(user_id) if user_id else "en")

    usd_amount = context.user_data.get("usd_amount", 0.0)
    total_birr = context.user_data.get("total_birr", 0.0)
    method = context.user_data.get("payment_method", "TRC20")
    trade_type = context.user_data.get("trade_type", "BUY")

    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton(txt["btn_cancel"], callback_data="user_cancel")]]
    )
    if trade_type == "SELL":
        msg = txt["pay_instruct_sell"].format(
            method=method, usd=usd_amount, birr=total_birr
        )
    else:
        msg = txt["pay_instruct_buy"].format(
            method=method, birr=total_birr, num=TELEBIRR_NUMBER, name=ADMIN_NAME
        )
    sent_msg = await query.message.edit_text(msg, reply_markup=kb, parse_mode="HTML")
    if context.job_queue and update.effective_chat:
        context.job_queue.run_once(
            order_timeout_callback,
            when=ORDER_TIMEOUT_SECONDS,
            data={
                "chat_id": update.effective_chat.id,
                "message_id": sent_msg.message_id,
                "lang": lang,
            },
            name="order_timer",
        )
    return SCREENSHOT


async def receive_screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user = update.effective_user
    txt = get_txt(context, user.id if user else None)
    if update.message and update.message.photo:
        photo = update.message.photo[-1]
        context.user_data["photo_file"] = photo.file_id

        photo_obj = await context.bot.get_file(photo.file_id)
        photo_bytes = await photo_obj.download_as_bytearray()
        expected_birr = context.user_data.get("total_birr", 0.0)
        _, ai_status = await verify_screenshot_ai(bytes(photo_bytes), expected_birr)
        context.user_data["ai_status"] = ai_status

        usd = context.user_data.get("usd_amount", 0.0)
        birr = context.user_data.get("total_birr", 0.0)
        method = context.user_data.get("payment_method", "TRC20")
        trade_type = context.user_data.get("trade_type", "BUY")

        if user:
            order_id = record_order(user.id, trade_type, method, usd, birr)
            context.user_data["order_id"] = order_id
            order_tag = f"#{order_id}" if order_id else "#N/A"
            instant_caption = (
                f"📸 <b>SCREENSHOT RECEIVED ({order_tag})</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"👤 <b>User:</b> @{user.username} (<code>{user.id}</code>)\n"
                f"🔄 <b>Type:</b> <code>{trade_type}</code>\n"
                f"🌐 <b>Channel:</b> <code>{method}</code>\n"
                f"💵 <b>Amount:</b> <code>${usd:,.2f} USD</code>\n"
                f"💰 <b>Total Birr:</b> <code>{birr:,.2f} ETB</code>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"{ai_status}\n"
                f"⏳ <i>Waiting for user payout/receive details...</i>"
            )
            await context.bot.send_photo(
                chat_id=ADMIN_ID,
                photo=photo.file_id,
                caption=instant_caption,
                parse_mode="HTML",
            )

        prompt_key = "got_ss_sell" if trade_type == "SELL" else "got_ss_buy"
        await update.message.reply_text(txt[prompt_key], parse_mode="HTML")
        return PAYOUT_DETAILS
    return SCREENSHOT


async def receive_payout_details(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user = update.effective_user
    txt = get_txt(context, user.id if user else None)
    if update.message and update.message.text:
        details = update.message.text.strip()
        cancel_existing_timer(context)

        usd = context.user_data.get("usd_amount", 0.0)
        birr = context.user_data.get("total_birr", 0.0)
        method = context.user_data.get("payment_method", "TRC20")
        trade_type = context.user_data.get("trade_type", "BUY")
        ai_status = context.user_data.get("ai_status", "No AI Data")
        order_id = context.user_data.get("order_id")

        if user:
            if not order_id:
                order_id = record_order(user.id, trade_type, method, usd, birr)
            order_tag = f"#{order_id}" if order_id else "#N/A"
            detail_label = "Telebirr Payout" if trade_type == "SELL" else "Receive Details"
            admin_msg = (
                f"🚨 <b>COMPLETE {trade_type} ORDER ({order_tag})</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"👤 <b>User:</b> @{user.username} (<code>{user.id}</code>)\n"
                f"🌐 <b>Channel:</b> <code>{method}</code>\n"
                f"💵 <b>Amount:</b> <code>${usd:,.2f} USD</code>\n"
                f"💰 <b>Total Birr:</b> <code>{birr:,.2f} ETB</code>\n"
                f"📍 <b>{detail_label}:</b> <code>{details}</code>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"{ai_status}"
            )
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "✅ Approve / Accept",
                            callback_data=f"approve_{user.id}_{order_id or 0}",
                        ),
                        InlineKeyboardButton(
                            "❌ Reject",
                            callback_data=f"reject_{user.id}_{order_id or 0}",
                        ),
                    ],
                    [
                        InlineKeyboardButton(
                            "📸 Approve with Proof",
                            callback_data=f"proof_{user.id}_{order_id or 0}",
                        ),
                        InlineKeyboardButton(
                            "💬 Message User",
                            callback_data=f"reply_{user.id}_{order_id or 0}",
                        ),
                    ],
                ]
            )
            photo_to_send = context.user_data.get("photo_file")
            if photo_to_send:
                await context.bot.send_photo(
                    chat_id=ADMIN_ID,
                    photo=photo_to_send,
                    caption=admin_msg,
                    reply_markup=kb,
                    parse_mode="HTML",
                )
            else:
                await context.bot.send_message(
                    chat_id=ADMIN_ID,
                    text=admin_msg,
                    reply_markup=kb,
                    parse_mode="HTML",
                )

        await update.message.reply_text(txt["complete"], parse_mode="HTML")
        context.user_data.clear()
        return ConversationHandler.END
    return PAYOUT_DETAILS


# -----------------------------------------------------------------------------
# ADMIN COMMANDS & HANDLERS
# -----------------------------------------------------------------------------
async def admin_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.from_user or update.message.from_user.id != ADMIN_ID:
        return
    stats = get_stats()
    rate = db_get_rate()
    await update.message.reply_text(
        f"📊 <b>ADMIN PANEL</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 <b>Users:</b> <code>{stats['users']}</code>\n"
        f"📦 <b>Orders:</b> <code>{stats['orders']}</code>\n"
        f"💵 <b>Volume:</b> <code>{stats['volume']:,.2f} ETB</code>\n"
        f"📈 <b>Rate:</b> <code>1 USD = {rate:,.2f} ETB</code>\n"
        f"📊 <b>Limits:</b> <code>${MIN_USD:,.0f} – ${MAX_USD:,.0f} USD</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"💡 Change rate: <code>/setrate 202</code>",
        parse_mode="HTML",
    )


async def set_rate_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.from_user or update.message.from_user.id != ADMIN_ID:
        return
    if not context.args:
        await update.message.reply_text("Usage: <code>/setrate 202</code>", parse_mode="HTML")
        return
    try:
        new_rate = float(context.args[0])
        if db_set_rate(new_rate):
            await update.message.reply_text(
                f"✅ Rate updated to <b>1 USD = {new_rate:,.2f} ETB</b>",
                parse_mode="HTML",
            )
    except ValueError:
        await update.message.reply_text("⚠️ Enter a valid number.")


async def admin_decision_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    if query.from_user and query.from_user.id != ADMIN_ID:
        await query.answer("Admin only.", show_alert=True)
        return
    await query.answer()

    parts = query.data.split("_")
    action = parts[0]
    target_user_id = int(parts[1])
    order_id = int(parts[2]) if len(parts) > 2 else 0
    target_txt = TEXTS.get(get_user_lang(target_user_id), TEXTS["en"])

    if action == "proof":
        context.bot_data["proof_target_id"] = target_user_id
        context.bot_data["proof_order_id"] = order_id
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=f"📸 Send proof screenshot for user <code>{target_user_id}</code>:",
            parse_mode="HTML",
        )
    elif action == "approve":
        if order_id > 0:
            update_order_status(order_id, "APPROVED")
        await context.bot.send_message(
            chat_id=target_user_id,
            text=target_txt["approved_msg"],
            parse_mode="HTML",
        )
        if query.message:
            await query.edit_message_caption(
                caption=(query.message.caption or "") + "\n\n✅ <b>APPROVED / ACCEPTED</b>",
                parse_mode="HTML",
            )
    elif action == "reject":
        if order_id > 0:
            update_order_status(order_id, "REJECTED")
        await context.bot.send_message(
            chat_id=target_user_id,
            text=target_txt["rejected_msg"],
            parse_mode="HTML",
        )
        if query.message:
            await query.edit_message_caption(
                caption=(query.message.caption or "") + "\n\n❌ <b>REJECTED</b>",
                parse_mode="HTML",
            )
    elif action == "reply":
        context.bot_data["reply_target_id"] = target_user_id
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=f"✍️ Type message for user <code>{target_user_id}</code>:",
            parse_mode="HTML",
        )


async def admin_media_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.from_user or update.message.from_user.id != ADMIN_ID:
        return

    proof_target_id = context.bot_data.get("proof_target_id")
    if proof_target_id and update.message.photo:
        order_id = context.bot_data.pop("proof_order_id", 0)
        if order_id > 0:
            update_order_status(order_id, "APPROVED")
        target_txt = TEXTS.get(get_user_lang(proof_target_id), TEXTS["en"])
        await context.bot.send_photo(
            chat_id=proof_target_id,
            photo=update.message.photo[-1].file_id,
            caption=target_txt["proof_msg"],
            parse_mode="HTML",
        )
        await update.message.reply_text(
            f"✅ Proof sent to <code>{proof_target_id}</code>.", parse_mode="HTML"
        )
        context.bot_data.pop("proof_target_id", None)
        return

    reply_target_id = context.bot_data.get("reply_target_id")
    if reply_target_id and update.message.text:
        await context.bot.send_message(
            chat_id=reply_target_id,
            text=f"💬 <b>Admin Message:</b>\n{update.message.text}",
            parse_mode="HTML",
        )
        await update.message.reply_text(
            f"✅ Reply sent to <code>{reply_target_id}</code>.", parse_mode="HTML"
        )
        context.bot_data.pop("reply_target_id", None)


async def cancel_button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    cancel_existing_timer(context)
    txt = get_txt(context, update.effective_user.id if update.effective_user else None)
    if update.callback_query and update.callback_query.message:
        await update.callback_query.answer()
        await update.callback_query.message.edit_text(
            txt["cancelled_msg"],
            parse_mode="HTML",
        )
    context.user_data.clear()
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    cancel_existing_timer(context)
    txt = get_txt(context, update.effective_user.id if update.effective_user else None)
    if update.message:
        await update.message.reply_text(
            txt["cancelled_msg"],
            parse_mode="HTML",
        )
    context.user_data.clear()
    return ConversationHandler.END


# -----------------------------------------------------------------------------
# MAIN EXECUTION
# -----------------------------------------------------------------------------
def main() -> None:
    if not BOT_TOKEN:
        logger.critical("TELEGRAM_BOT_TOKEN missing.")
        return

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    job_queue = app.job_queue
    if job_queue:
        job_queue.run_repeating(
            database_cleanup_job,
            interval=CLEANUP_INTERVAL_SECONDS,
            first=10,
            name="db_cleanup_job",
        )
        logger.info("Database cleanup job scheduled.")

    restart_handler = MessageHandler(filters.Regex("^🔄 Main Menu / Restart$"), start)

    conv_handler = ConversationHandler(
        entry_points=[CommandHandler("start", start), restart_handler],
        states={
            LANG: [CallbackQueryHandler(select_language, pattern="^lang_")],
            HOME_MENU: [
                CallbackQueryHandler(
                    handle_home_menu,
                    pattern="^(trade_|menu_|bot_support|back_home)",
                )
            ],
            NETWORK_CHOICE: [
                CallbackQueryHandler(select_network, pattern="^(net_|back_home)")
            ],
            SUPPORT_MSG: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & ~filters.Regex("^🔄 Main Menu / Restart$"),
                    handle_support_msg,
                )
            ],
            AMOUNT: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & ~filters.Regex("^🔄 Main Menu / Restart$"),
                    get_amount,
                )
            ],
            SUMMARY_CONFIRM: [
                CallbackQueryHandler(confirm_summary, pattern="^proceed_pay$")
            ],
            SCREENSHOT: [MessageHandler(filters.PHOTO, receive_screenshot)],
            PAYOUT_DETAILS: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND & ~filters.Regex("^🔄 Main Menu / Restart$"),
                    receive_payout_details,
                )
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            CallbackQueryHandler(cancel_button_handler, pattern="^user_cancel$"),
            restart_handler,
        ],
    )

    app.add_handler(CommandHandler("admin", admin_dashboard))
    app.add_handler(CommandHandler("setrate", set_rate_command))
    app.add_handler(conv_handler)
    app.add_handler(
        CallbackQueryHandler(
            admin_decision_handler, pattern="^(proof_|approve_|reject_|reply_)"
        )
    )
    app.add_handler(
        MessageHandler(filters.PHOTO | (filters.TEXT & ~filters.COMMAND), admin_media_handler)
    )

    logger.info("Bot started successfully with automated maintenance...")
    app.run_polling()


if __name__ == "__main__":
    main()
