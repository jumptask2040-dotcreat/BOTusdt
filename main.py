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
ocr_reader = easyocr.Reader(["en"], gpu=False)

# -----------------------------------------------------------------------------
# CONFIGURATION
# -----------------------------------------------------------------------------
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
ADMIN_ID = 7798227927
DEFAULT_RATE = 202.0
TELEBIRR_NUMBER = "0900253321"
ADMIN_NAME = "Bereket"

# Daily Limits ($15 - $300)
MIN_USD = 15.0
MAX_USD = 300.0

ORDER_TIMEOUT_SECONDS = 30 * 60  # 30 minutes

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
                    joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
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


def record_order(
    user_id: int,
    trade_type: str,
    network_or_method: str,
    amount_usd: float,
    total_birr: float,
) -> None:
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
    except Exception as e:
        logger.error(f"Error recording order: {e}")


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

    if message_id:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
        except Exception as e:
            logger.warning(f"Could not delete timed-out message {message_id}: {e}")

    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            "⏰ <b>የ 30 ደቂቃ ጊዜዎ አብቅቷል! / 30 Minutes Expired!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "ትዕዛዝዎ አውቶማቲክ ተሰርዟል። እንደገና ለመጀመር /start ይበሉ።"
        ),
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
            "Welcome 👋 <b>𝕯𝖃 𝕯𝕽𝕴𝕱𝕿</b>\n\n"
            "💵 <b>Buy USD Only (መግዛት ብቻ)</b>\n"
            "⚡ Fast & Secure ⇄ Telebirr → USD\n\n"
            "📈 <b>Rate:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "🌐 <b>Receive Channels:</b> <code>TRC20 | TON | Mastercard</code>\n"
            "💳 <b>ETB Pay With:</b> <code>Telebirr</code>\n"
            "📊 <b>Daily Limits:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n"
            "🟢 <b>Market:</b> Open\n\n"
            "Choose an option below:"
        ),
        "choose_network": (
            "🌐 <b>የመቀበያ ቻናል / Network ይምረጡ</b>\n"
            "ዶላሩን ወይም ክፍያውን መቀበል የሚፈልጉበትን ይምረጡ:\n"
            "• <b>TRC20</b>\n"
            "• <b>TON</b>\n"
            "• <b>Mastercard</b>"
        ),
        "enter_amount_buy": (
            "🟢 <b>Buy USD (ክፍያ በ Telebirr ብቻ)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🌐 <b>Selected Channel:</b> <code>{method}</code>\n"
            "📈 <b>Rate:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "📊 <b>Daily Limits:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n\n"
            "✍️ <i>የሚገዙትን የ USD መጠን በቁጥር ያስገቡ፦</i>"
        ),
        "invalid_num": (
            "⚠️ <b>የተሳሳተ መጠን!</b>\n"
            "እባክዎን ከ <b>${min:,.2f}</b> እስከ <b>${max:,.2f} USD</b> ባለው የቀን ገደብ ውስጥ ያስገቡ፦"
        ),
        "summary_buy": (
            "🧾 <b>BUY ORDER SUMMARY</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💵 <b>Amount:</b> <code>${usd:,.2f} USD</code>\n"
            "📈 <b>Rate:</b> <code>{rate:,.2f} ETB</code>\n"
            "💰 <b>Total Payable (Telebirr):</b> <code>{birr:,.2f} ETB</code>\n"
            "🌐 <b>Receive Channel:</b> <code>{method}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "ለመቀጠል ከታች ያለውን አዝራር ይጫኑ፦"
        ),
        "pay_instruct_buy": (
            "⏳ <b>የ 30 ደቂቃ ቆጠራ ጀምሯል!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💳 <b>ETB Payment Method:</b> <code>Telebirr</code>\n"
            "🌐 <b>Receive Channel:</b> <code>{method}</code>\n"
            "👉 <b>Telebirr Number:</b> <code>{num}</code>\n"
            "👤 <b>Name:</b> <code>{name}</code>\n"
            "💵 <b>Exact Amount:</b> <code>{birr:,.2f} ETB</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ <i>በ 30 ደቂቃ ውስጥ ካልከፈሉ ትዕዛዙ አውቶማቲክ ይጸዳል።</i>\n"
            "ክፍያውን ፈጽመው የደረሰኙን <b>Screenshot</b> እዚህ ይላኩ፦"
        ),
        "got_ss_buy": (
            "✅ <b>ደረሰኝዎ ደርሶናል!</b>\n\n"
            "🎯 አሁን የመቀበያ ዝርዝርዎን (<b>TRC20 Wallet Address / TON Address / Mastercard Info</b>) ጽፈው ይላኩልን፦"
        ),
        "complete": (
            "🎉 <b>የግዢ ትዕዛዝዎ በስኬት ተልኳል!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⏳ አድሚኑ መረጃዎን በማረጋገጥ ላይ ነው። ሲጠናቀቅ ማሳወቂያ ይደርስዎታል።"
        ),
        "support_prompt": (
            "💬 <b>Support / ጥያቄ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "ጥያቄዎን ወይም መልእክትዎን እዚህ ይጻፉ፦"
        ),
        "support_sent": "✅ መልእክትዎ ለአድሚን ተልኳል!",
        "btn_back": "◀ Back",
        "btn_cancel": "⊗ Cancel",
    },
    "om": {
        "welcome": (
            "Welcome 👋 <b>𝕯𝖃 𝕯𝕽𝕴𝕱𝕿</b>\n\n"
            "💵 <b>Buy USD Only (Bittaa Qofa)</b>\n"
            "⚡ Fast & Secure ⇄ Telebirr → USD\n\n"
            "📈 <b>Rate:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "🌐 <b>Receive Channels:</b> <code>TRC20 | TON | Mastercard</code>\n"
            "💳 <b>ETB Pay With:</b> <code>Telebirr</code>\n"
            "📊 <b>Daily Limits:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n"
            "🟢 <b>Market:</b> Open\n\n"
            "Filannoo armaan gadii keessaa filadhaa:"
        ),
        "choose_network": (
            "🌐 <b>Karaa / Network ittiin fudhattan filadhaa</b>\n"
            "Filannoo armaan gadii keessaa filadhaa:\n"
            "• <b>TRC20</b>\n"
            "• <b>TON</b>\n"
            "• <b>Mastercard</b>"
        ),
        "enter_amount_buy": (
            "🟢 <b>Buy USD (Kaffaltii Telebirr Qofaan)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "🌐 <b>Filatame:</b> <code>{method}</code>\n"
            "📈 <b>Rate:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "📊 <b>Daily Limits:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n\n"
            "✍️ <i>Hanga USD bitachuu barbaaddan lakkoofsaan galchaa፦</i>"
        ),
        "invalid_num": (
            "⚠️ <b>Hanga Dogoggoraa!</b>\n"
            "Maaloo <b>${min:,.2f}</b> hanga <b>${max:,.2f} USD</b> jiddutti galchaa፦"
        ),
        "summary_buy": (
            "🧾 <b>BUY ORDER SUMMARY</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💵 <b>Amount:</b> <code>${usd:,.2f} USD</code>\n"
            "📈 <b>Rate:</b> <code>{rate:,.2f} ETB</code>\n"
            "💰 <b>Total Payable (Telebirr):</b> <code>{birr:,.2f} ETB</code>\n"
            "🌐 <b>Receive Channel:</b> <code>{method}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "Itti fufuuf button gadii cuqaasaa፦"
        ),
        "pay_instruct_buy": (
            "⏳ <b>Yeroon Daqiiqaa 30 Jalqabeera!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "💳 <b>ETB Payment:</b> <code>Telebirr</code>\n"
            "🌐 <b>Receive Channel:</b> <code>{method}</code>\n"
            "👉 <b>Telebirr:</b> <code>{num}</code>\n"
            "👤 <b>Name:</b> <code>{name}</code>\n"
            "💵 <b>Exact Amount:</b> <code>{birr:,.2f} ETB</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⚠️ <i>Daqiiqaa 30 keessatti yoo hin kaffalle ajajni ni haqama.</i>\n"
            "Kaffaltii ergitanii <b>Screenshot</b> asitti ergaa፦"
        ),
        "got_ss_buy": (
            "✅ <b>Nagaheen keessan nu gaheera!</b>\n\n"
            "🎯 Amma <b>TRC20 Wallet / TON Address / Mastercard</b> keessan barreessitanii ergaa፦"
        ),
        "complete": (
            "🎉 <b>Ajajni bittaa keessan milkaa'inaan ergameera!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⏳ Adminiin mirkaneessaa jira. Erga xumuramee odeeffannoon isiniif ergama."
        ),
        "support_prompt": (
            "💬 <b>Support / Deeggarsa</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "Gaaffii ykn ergaa keessan asitti barreessaa፦"
        ),
        "support_sent": "✅ Ergaan keessan Adminif ergameera!",
        "btn_back": "◀ Back",
        "btn_cancel": "⊗ Cancel",
    },
    "en": {
        "welcome": (
            "Welcome 👋 <b>𝕯𝖃 𝕯𝕽𝕴𝕱𝕿</b>\n\n"
            "💵 <b>Buy USD Only</b>\n"
            "⚡ Fast & Secure ⇄ Telebirr → USD\n\n"
            "📈 <b>Rate:</b> <code>{rate:,.2f} ETB / USD</code>\n"
            "🌐 <b>Receive Channels:</b> <code>TRC20 | TON | Mastercard</code>\n"
            "💳 <b>ETB Pay With:</b> <code>Telebirr</code>\n"
            "📊 <b>Daily Limits:</b> <code>${min:,.2f} – ${max:,.2f} USD</code>\n"
            "🟢 <b>Market:</b> Open\n\n"
            "Choose an option below:"
        ),
        "choose_network": (
            "🌐 <b>Choose a receive channel / network</b>\n"
            "Select where you want to receive your order:\n"
            "• <b>TRC20</b>\n"
            "• <b>TON</b>\n"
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
        "got_ss_buy": (
            "✅ <b>Screenshot received!</b>\n\n"
            "🎯 Now send your <b>TRC20 Wallet Address / TON Address / Mastercard Details</b>:"
        ),
        "complete": (
            "🎉 <b>Your buy order has been submitted!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "⏳ Admin is verifying your order. You will receive an update shortly."
        ),
        "support_prompt": (
            "💬 <b>Support</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "Type your message or question below:"
        ),
        "support_sent": "✅ Your message has been sent to Admin!",
        "btn_back": "◀ Back",
        "btn_cancel": "⊗ Cancel",
    },
}


def get_txt(context: ContextTypes.DEFAULT_TYPE) -> dict:
    lang = context.user_data.get("lang", "en")
    return TEXTS.get(lang, TEXTS["en"])


def build_home_keyboard(txt: dict) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("💵 Buy USD", callback_data="trade_buy"),
                InlineKeyboardButton("📄 My Orders", callback_data="menu_orders"),
            ],
            [
                InlineKeyboardButton("📈 Live Rate", callback_data="menu_rate"),
                InlineKeyboardButton("💳 Telebirr Pay", callback_data="menu_telebirr"),
            ],
            [
                InlineKeyboardButton("❓ Help", callback_data="menu_help"),
                InlineKeyboardButton("💬 Support", callback_data="bot_support"),
            ],
        ]
    )


def build_network_keyboard(txt: dict) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🌐 TRC20", callback_data="net_TRC20"),
                InlineKeyboardButton("💎 TON", callback_data="net_TON"),
            ],
            [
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
    txt = get_txt(context)
    rate = db_get_rate()

    if query.message:
        await query.message.edit_text(
            txt["welcome"].format(rate=rate, min=MIN_USD, max=MAX_USD),
            reply_markup=build_home_keyboard(txt),
            parse_mode="HTML",
        )
    return HOME_MENU


async def handle_home_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.message:
        return HOME_MENU
    await query.answer()
    txt = get_txt(context)
    rate = db_get_rate()
    data = query.data

    if data == "trade_buy":
        context.user_data["trade_type"] = "buy"
        await query.message.edit_text(
            txt["choose_network"],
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
            f"🌐 <b>Receive Channels:</b> <code>TRC20 | TON | Mastercard</code>",
            reply_markup=back_kb,
            parse_mode="HTML",
        )
        return HOME_MENU

    if data == "menu_help":
        back_kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton(txt["btn_back"], callback_data="back_home")]]
        )
        await query.message.edit_text(
            f"❓ <b>How To Buy</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"1. Tap Buy USD\n"
            f"2. Choose TRC20, TON, or Mastercard\n"
            f"3. Enter amount (${MIN_USD:,.0f} – ${MAX_USD:,.0f} USD)\n"
            f"4. Pay via Telebirr within 30 minutes & send screenshot",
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
            reply_markup=build_home_keyboard(txt),
            parse_mode="HTML",
        )
        return HOME_MENU

    return HOME_MENU


async def select_network(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.message or not query.data:
        return NETWORK_CHOICE
    await query.answer()
    txt = get_txt(context)
    rate = db_get_rate()

    if query.data == "back_home":
        await query.message.edit_text(
            txt["welcome"].format(rate=rate, min=MIN_USD, max=MAX_USD),
            reply_markup=build_home_keyboard(txt),
            parse_mode="HTML",
        )
        return HOME_MENU

    method = query.data.split("_", 1)[1]
    context.user_data["payment_method"] = method

    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton(txt["btn_cancel"], callback_data="user_cancel")]]
    )
    msg = txt["enter_amount_buy"].format(
        method=method, rate=rate, min=MIN_USD, max=MAX_USD
    )
    await query.message.edit_text(msg, reply_markup=kb, parse_mode="HTML")
    return AMOUNT


async def handle_support_msg(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.message and update.message.text:
        user = update.effective_user
        txt = get_txt(context)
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
    txt = get_txt(context)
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

        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("✅ Proceed / ቀጥል", callback_data="proceed_pay")],
                [InlineKeyboardButton(txt["btn_cancel"], callback_data="user_cancel")],
            ]
        )
        msg = txt["summary_buy"].format(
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
    txt = get_txt(context)

    total_birr = context.user_data.get("total_birr", 0.0)
    method = context.user_data.get("payment_method", "TRC20")

    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton(txt["btn_cancel"], callback_data="user_cancel")]]
    )
    msg = txt["pay_instruct_buy"].format(
        method=method, birr=total_birr, num=TELEBIRR_NUMBER, name=ADMIN_NAME
    )
    sent_msg = await query.message.edit_text(msg, reply_markup=kb, parse_mode="HTML")
    if context.job_queue and update.effective_chat:
        context.job_queue.run_once(
            order_timeout_callback,
            when=ORDER_TIMEOUT_SECONDS,
            data={"chat_id": update.effective_chat.id, "message_id": sent_msg.message_id},
            name="order_timer",
        )
    return SCREENSHOT


async def receive_screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    txt = get_txt(context)
    if update.message and update.message.photo:
        photo = update.message.photo[-1]
        context.user_data["photo_file"] = photo.file_id

        photo_obj = await context.bot.get_file(photo.file_id)
        photo_bytes = await photo_obj.download_as_bytearray()
        expected_birr = context.user_data.get("total_birr", 0.0)
        _, ai_status = await verify_screenshot_ai(bytes(photo_bytes), expected_birr)
        context.user_data["ai_status"] = ai_status

        await update.message.reply_text(txt["got_ss_buy"], parse_mode="HTML")
        return PAYOUT_DETAILS
    return SCREENSHOT


async def receive_payout_details(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    txt = get_txt(context)
    if update.message and update.message.text:
        details = update.message.text.strip()
        cancel_existing_timer(context)

        user = update.effective_user
        usd = context.user_data.get("usd_amount", 0.0)
        birr = context.user_data.get("total_birr", 0.0)
        method = context.user_data.get("payment_method", "TRC20")
        ai_status = context.user_data.get("ai_status", "No AI Data")

        if user:
            record_order(user.id, "BUY", method, usd, birr)
            admin_msg = (
                f"🚨 <b>NEW BUY ORDER (Telebirr)</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"👤 <b>User:</b> @{user.username} (<code>{user.id}</code>)\n"
                f"🌐 <b>Receive Channel:</b> <code>{method}</code>\n"
                f"💵 <b>Amount:</b> <code>${usd:,.2f} USD</code>\n"
                f"💰 <b>Total Birr:</b> <code>{birr:,.2f} ETB</code>\n"
                f"📍 <b>Receive Details:</b> <code>{details}</code>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"{ai_status}"
            )
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("📸 Approve with Proof", callback_data=f"proof_{user.id}")],
                    [
                        InlineKeyboardButton("✅ Quick Approve", callback_data=f"approve_{user.id}"),
                        InlineKeyboardButton("❌ Reject", callback_data=f"reject_{user.id}"),
                    ],
                    [InlineKeyboardButton("💬 Message User", callback_data=f"reply_{user.id}")],
                ]
            )
            await context.bot.send_photo(
                chat_id=ADMIN_ID,
                photo=context.user_data["photo_file"],
                caption=admin_msg,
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
    await query.answer()
    action, target_user_id_str = query.data.split("_", 1)
    target_user_id = int(target_user_id_str)

    if action == "proof":
        context.bot_data["proof_target_id"] = target_user_id
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=f"📸 Send proof screenshot for user <code>{target_user_id}</code>:",
            parse_mode="HTML",
        )
    elif action == "approve":
        await context.bot.send_message(
            chat_id=target_user_id,
            text="🎉 <b>Your order has been APPROVED! / ትዕዛዝዎ ተረጋግጧል!</b>",
            parse_mode="HTML",
        )
        if query.message:
            await query.edit_message_caption(
                caption=(query.message.caption or "") + "\n\n✅ <b>APPROVED</b>",
                parse_mode="HTML",
            )
    elif action == "reject":
        await context.bot.send_message(
            chat_id=target_user_id,
            text="❌ <b>Your order has been REJECTED. / ትዕዛዝዎ አልፀደቀም።</b>",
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
        await context.bot.send_photo(
            chat_id=proof_target_id,
            photo=update.message.photo[-1].file_id,
            caption="🎉 <b>Order Completed! Payment proof attached.</b>",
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
    if update.callback_query and update.callback_query.message:
        await update.callback_query.answer()
        await update.callback_query.message.edit_text(
            "❌ <b>ተሰርዟል።</b>\nSend /start to begin again.",
            parse_mode="HTML",
        )
    context.user_data.clear()
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    cancel_existing_timer(context)
    if update.message:
        await update.message.reply_text(
            "❌ <b>ተሰርዟል።</b>\nSend /start to begin again.",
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

    logger.info("Bot started successfully (BUY ONLY mode)...")
    app.run_polling()


if __name__ == "__main__":
    main()
