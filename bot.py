import os
import re
import logging
import asyncio
import html
import requests

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    WebAppInfo,
    BotCommand,
)

from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# ============================================================
# CONFIGURATION
# ============================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
APP_URL = os.getenv(
    "APP_URL",
    "https://web-production-65e06d25.up.railway.app"
).strip().rstrip("/")

BACKEND_URL = os.getenv("BACKEND_URL", APP_URL).strip().rstrip("/")
BOT_API_SECRET = os.getenv("BOT_API_SECRET", "").strip()

TELEBIRR_NUMBER = os.getenv("TELEBIRR_NUMBER", "0913706670").strip()
SUPPORT_NUMBER = os.getenv("SUPPORT_NUMBER", "0913706670").strip()

REQUEST_TIMEOUT = 30

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)

logger = logging.getLogger("guder-bingo-bot")


# ============================================================
# KEYBOARDS
# ============================================================

def main_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "🎮 Play a Game | ጨዋታ ይጫወቱ",
                web_app=WebAppInfo(url=APP_URL)
            )
        ],
        [
            InlineKeyboardButton(
                "💳 Deposit | ገንዘብ ያስገቡ",
                callback_data="deposit"
            ),
            InlineKeyboardButton(
                "💰 Balance | ቀሪ ሂሳብ",
                callback_data="balance"
            ),
        ],
        [
            InlineKeyboardButton(
                "💸 Withdraw | ገንዘብ ያውጡ",
                callback_data="withdraw"
            ),
            InlineKeyboardButton(
                "🏆 History | የድል ታሪክ",
                callback_data="history"
            ),
        ],
        [
            InlineKeyboardButton(
                "👥 Invite Friends | ጓደኞችን ይጋብዙ",
                callback_data="invite"
            )
        ],
        [
            InlineKeyboardButton(
                "📖 Instructions | መመሪያ",
                callback_data="instructions"
            ),
            InlineKeyboardButton(
                "☎️ Support | ድጋፍ",
                callback_data="support"
            ),
        ],
    ])


def phone_share_keyboard():
    return ReplyKeyboardMarkup(
        [
            [
                KeyboardButton(
                    "📱 Share TeleBirr Number | የቴሌብር ስልክ ቁጥር ያጋሩ",
                    request_contact=True
                )
            ]
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def _normalize_phone(raw):
    cleaned = re.sub(r"[\s\-()]", "", str(raw or "").strip())
    if re.fullmatch(r"\+251[79][0-9]{8}", cleaned):
        return "0" + cleaned[4:]
    if re.fullmatch(r"251[79][0-9]{8}", cleaned):
        return "0" + cleaned[3:]
    if re.fullmatch(r"0[79][0-9]{8}", cleaned):
        return cleaned
    if re.fullmatch(r"\+?[0-9]{9,15}", cleaned):
        return cleaned
    return ""


async def _sync_phone_to_backend(user, phone):
    if not BOT_API_SECRET or not phone:
        return False

    payload = {
        "user_id": str(user.id),
        "first_name": user.first_name or "",
        "username": user.username or "",
        "phone_number": phone,
    }
    headers = {
        "X-Bot-Secret": BOT_API_SECRET,
        "Content-Type": "application/json",
    }

    try:
        response = await asyncio.to_thread(
            requests.post,
            f"{BACKEND_URL}/api/bot/phone",
            json=payload,
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
        return response.status_code == 200
    except requests.RequestException:
        logger.exception("Failed to sync phone to backend for user %s", user.id)
        return False


# ============================================================
# START
# ============================================================

async def start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    context.user_data["waiting_for_receipt"] = False

    message = (
        "🎉 Welcome to Guder Bingo!\n"
        "🎉 ወደ ጉደር ቢንጎ እንኳን በደህና መጡ!\n\n"
        "💳 Deposit money to your account to select a cartela.\n"
        "💳 ካርቴላ ለመምረጥ ወደ ሂሳብዎ ገንዘብ ያስገቡ።\n\n"
        "👀 You can watch the live game without a balance.\n"
        "👀 ቀሪ ሂሳብ ሳይኖርዎትም የቀጥታ ጨዋታውን ማየት ይችላሉ።\n\n"
        "🎮 You can play immediately after your deposit is credited.\n"
        "🎮 ገንዘቡ እንደገባ ወዲያውኑ መጫወት ይችላሉ።"
    )

    await update.effective_message.reply_text(
        message,
        reply_markup=main_keyboard()
    )


# ============================================================
# OPEN APP
# ============================================================

async def open_app(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    context.user_data["waiting_for_receipt"] = False

    await update.effective_message.reply_text(
        "🎮 Open Guder Bingo | ጉደር ቢንጎን ይክፈቱ",
        reply_markup=main_keyboard()
    )


# ============================================================
# DEPOSIT INSTRUCTIONS (COPYABLE TELEBIRR NUMBER)
# ============================================================

async def deposit_instructions(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    context.user_data["waiting_for_receipt"] = True

    safe_num = html.escape(TELEBIRR_NUMBER)
    saved_phone = context.user_data.get("phone_number", "")
    phone_line = (
        f"📱 <b>Recorded TeleBirr Phone:</b> <code>{html.escape(saved_phone)}</code>\n\n"
        if saved_phone
        else "📱 <b>Please share your TeleBirr phone number</b> so prizes can be sent to you immediately if you win.\n📱 <b>ቢያሸንፉ ሽልማቱ ወዲያውኑ እንዲላክልዎ የቴሌብር ስልክ ቁጥርዎን ያጋሩ።</b>\n\n"
    )

    message = (
        "💳 <b>DEPOSIT | ገንዘብ ማስገባት</b>\n\n"
        f"🟢 <b>TeleBirr Number (Tap to copy):</b> <code>{safe_num}</code>\n"
        "👤 Account Name: Guder Bingo\n\n"
        f"{phone_line}"
        "1. Transfer money using TeleBirr.\n"
        "1. በቴሌብር ገንዘብ ያስተላልፉ።\n\n"
        "2. Send the complete payment receipt here as a text message.\n"
        "2. የክፍያ ደረሰኙን ሙሉ መረጃ በጽሑፍ ይላኩ።\n\n"
        "3. Your deposit is credited immediately upon submission (no manager wait).\n"
        "3. ደረሰኙን ሲልኩ ገንዘቡ ወዲያውኑ ወደ ሂሳብዎ ይገባል (የአስተዳዳሪ መጠበቅ የለም)።\n\n"
        "4. Open the game and select your cartela right away.\n"
        "4. ጨዋታውን ከፍተው ወዲያውኑ ካርቴላ ይምረጡ።\n\n"
        "Send your receipt text now.\n"
        "አሁን የደረሰኝዎን ጽሑፍ ይላኩ።\n\n"
        "Use /cancel to cancel.\n"
        "/cancel በመጠቀም ሂደቱን ማቋረጥ ይችላሉ።"
    )

    await update.effective_message.reply_text(
        message,
        parse_mode="HTML",
        reply_markup=phone_share_keyboard() if not saved_phone else main_keyboard(),
    )


# ============================================================
# CONTACT HANDLER (IMMEDIATE TELEBIRR PHONE RECORDING)
# ============================================================

async def receive_contact(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    contact = update.effective_message.contact
    user = update.effective_user
    if not contact or not user:
        return

    phone = _normalize_phone(contact.phone_number)
    if not phone:
        await update.effective_message.reply_text(
            "Please share a valid phone number.\n"
            "እባክዎ ትክክለኛ ስልክ ቁጥር ያጋሩ።",
            reply_markup=phone_share_keyboard(),
        )
        return

    context.user_data["phone_number"] = phone
    await _sync_phone_to_backend(user, phone)

    await update.effective_message.reply_text(
        f"✅ TeleBirr number recorded: {phone}\n"
        f"✅ የቴሌብር ስልክ ቁጥር ተመዝግቧል: {phone}",
        reply_markup=ReplyKeyboardRemove(),
    )
    await update.effective_message.reply_text(
        "Continue with the menu below.\n"
        "ከታች ባሉት አዝራሮች ይቀጥሉ።",
        reply_markup=main_keyboard(),
    )


# ============================================================
# CANCEL DEPOSIT
# ============================================================

async def cancel(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    context.user_data["waiting_for_receipt"] = False

    await update.effective_message.reply_text(
        "Deposit submission cancelled.\n"
        "የገንዘብ ማስገባት ሂደቱ ተሰርዟል።",
        reply_markup=ReplyKeyboardRemove(),
    )
    await update.effective_message.reply_text(
        "Main menu | ዋና ሜኑ",
        reply_markup=main_keyboard()
    )


# ============================================================
# RECEIVE PAYMENT RECEIPT
# ============================================================

async def receive_receipt(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    if not context.user_data.get("waiting_for_receipt"):
        await update.effective_message.reply_text(
            "Please use the menu buttons below.\n"
            "እባክዎ ከስር ያሉትን ሜኑ በተኖች ይጠቀሙ።",
            reply_markup=main_keyboard()
        )
        return

    user = update.effective_user
    receipt = (update.effective_message.text or "").strip()

    invitation_markers = (
        "https://t.me/guderbingo_bot",
        "ከጓደኞች ጋር ቢንጎ ይጫወቱ",
        "በጉደር ቢንጎ ይጫወቱ እና ይዝናኑ",
    )

    if any(marker in receipt for marker in invitation_markers):
        await update.effective_message.reply_text(
            "This is an invitation message, not a payment receipt.\n"
            "ይህ የግብዣ መልዕክት ነው፤ የክፍያ ደረሰኝ አይደለም።\n\n"
            "Please send your complete TeleBirr receipt, or use /cancel.\n"
            "እባክዎ ሙሉ የቴሌብር ደረሰኝዎን ይላኩ ወይም /cancel ይጠቀሙ።"
        )
        return

    if not receipt or len(receipt) < 10 or len(receipt) > 5000:
        await update.effective_message.reply_text(
            "Please send the complete receipt text.\n"
            "እባክዎ የደረሰኙን ሙሉ ጽሑፍ ይላኩ።"
        )
        return

    if not BOT_API_SECRET:
        logger.error("BOT_API_SECRET is not configured.")
        await update.effective_message.reply_text(
            "Deposit service is temporarily unavailable. Please contact support.\n"
            "የገንዘብ ማስገቢያ አገልግሎት ለጊዜው አይሰራም።"
        )
        return

    saved_phone = context.user_data.get("phone_number", "")

    payload = {
        "user_id": str(user.id),
        "first_name": user.first_name or "",
        "last_name": user.last_name or "",
        "username": user.username or "",
        "phone_number": saved_phone,
        "receipt": receipt,
    }

    headers = {
        "X-Bot-Secret": BOT_API_SECRET,
        "Content-Type": "application/json",
    }

    await update.effective_message.reply_text(
        "⏳ Submitting your receipt...\n"
        "⏳ ደረሰኙ እየተላከ ነው..."
    )

    try:
        response = await asyncio.to_thread(
            requests.post,
            f"{BACKEND_URL}/api/bot/deposit",
            json=payload,
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )

        try:
            data = response.json()
        except ValueError:
            data = {}

        if response.status_code == 200 and data.get("success"):
            context.user_data["waiting_for_receipt"] = False

            amount = data.get("amount", 0)
            balance = data.get("balance", 0)
            reference = data.get("reference", "")
            backend_phone = data.get("phone_number") or saved_phone
            if backend_phone:
                context.user_data["phone_number"] = backend_phone

            phone_note = (
                f"📱 TeleBirr Phone: {backend_phone}\n\n"
                if backend_phone
                else "📱 Please share your TeleBirr phone number so prizes can be sent to you immediately if you win.\n📱 ቢያሸንፉ ሽልማቱ ወዲያውኑ እንዲላክልዎ የቴሌብር ስልክ ቁጥርዎን ያጋሩ።\n\n"
            )

            await update.effective_message.reply_text(
                "✅ DEPOSIT CREDITED IMMEDIATELY!\n"
                "✅ ገንዘቡ ወዲያውኑ ወደ ሂሳብዎ ገብቷል!\n\n"
                f"💰 Deposited: ETB {amount}\n"
                f"💰 የገባው ገንዘብ: {amount} ብር\n\n"
                f"💳 Available Balance: ETB {balance}\n"
                f"💳 ያለው ቀሪ ሂሳብ: {balance} ብር\n\n"
                f"{phone_note}"
                f"🔖 Reference: {reference}\n\n"
                "🎮 You can now open Guder Bingo, select a cartela, and play immediately.\n"
                "🎮 አሁን ጉደር ቢንጎን ከፍተው ካርቴላ ይምረጡና ወዲያውኑ ይጫወቱ።",
                reply_markup=phone_share_keyboard() if not backend_phone else main_keyboard(),
            )
            return

        error = data.get("error") or data.get("message") or "Receipt submission failed."

        await update.effective_message.reply_text(
            f"❌ {error}\n\n"
            "Please check your receipt and contact support if the problem continues.\n"
            "እባክዎ ደረሰኙን ያረጋግጡ፤ ችግሩ ከቀጠለ ድጋፍን ያነጋግሩ።"
        )

    except requests.Timeout:
        logger.warning("Deposit request timed out for Telegram user %s", user.id)

        context.user_data["waiting_for_receipt"] = False

        await update.effective_message.reply_text(
            "⚠️ The request timed out. Your receipt may already have been processed.\n"
            "⚠️ የጥያቄው ጊዜ አልቋል። ደረሰኙ ቀድሞ ተሰርቶ ሊሆን ይችላል።\n\n"
            "Please open the game and check your Wallet before sending the receipt again.\n"
            "ደረሰኙን እንደገና ከመላክዎ በፊት ጨዋታውን ከፍተው የቀሪ ሂሳብዎን ይመልከቱ።",
            reply_markup=main_keyboard()
        )

    except requests.RequestException:
        logger.exception("Deposit request failed")

        await update.effective_message.reply_text(
            "❌ Unable to connect to the deposit service. Please try again later.\n"
            "❌ ከገንዘብ ማስገቢያ አገልግሎት ጋር መገናኘት አልተቻለም።"
        )


# ============================================================
# MENU BUTTONS
# ============================================================

async def button_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    query = update.callback_query
    await query.answer()

    action = query.data

    if action == "deposit":
        await deposit_instructions(update, context)

    elif action == "balance":
        await query.message.reply_text(
            "💰 Open the Guder Bingo Mini App and select Wallet to see your latest balance.\n"
            "💰 የቅርብ ጊዜ ቀሪ ሂሳብዎን ለማየት ጉደር ቢንጎን ከፍተው Wallet ይምረጡ።",
            reply_markup=main_keyboard()
        )

    elif action == "withdraw":
        saved_phone = context.user_data.get("phone_number", "")
        phone_prompt = (
            f"\n📱 Recorded TeleBirr Number: {saved_phone}"
            if saved_phone
            else "\n📱 Share your TeleBirr phone number below so prizes/payouts can be sent immediately."
        )
        await query.message.reply_text(
            "💸 Withdrawals are handled by the Guder Bingo manager.\n"
            "💸 የገንዘብ ማውጣት ጥያቄዎች በጉደር ቢንጎ አስተዳዳሪ ይከናወናሉ።\n"
            f"{phone_prompt}\n\n"
            f"☎️ Support: {SUPPORT_NUMBER}",
            reply_markup=phone_share_keyboard() if not saved_phone else main_keyboard(),
        )

    elif action == "history":
        await query.message.reply_text(
            "🏆 Open the Mini App and select History to see game results.\n"
            "🏆 የጨዋታ ውጤቶችን ለማየት Mini App ከፍተው History ይምረጡ።",
            reply_markup=main_keyboard()
        )

    elif action == "invite":
        bot_username = context.bot.username or "guderbingo_bot"
        invite_link = f"https://t.me/{bot_username}?start=invite"

        await query.message.reply_text(
            "👥 Invite your friends to Guder Bingo!\n"
            "👥 ጓደኞችዎን ወደ ጉደር ቢንጎ ይጋብዙ!\n\n"
            f"{invite_link}",
            reply_markup=main_keyboard()
        )

    elif action == "instructions":
        await query.message.reply_text(
            "📖 HOW TO PLAY | እንዴት መጫወት ይቻላል?\n\n"
            "1. Deposit money using TeleBirr.\n"
            "1. በቴሌብር ገንዘብ ያስገቡ።\n\n"
            "2. Submit your receipt in this bot.\n"
            "2. ደረሰኙን በዚህ ቦት ይላኩ።\n\n"
            "3. Your balance is credited immediately upon submission.\n"
            "3. ደረሰኙ እንደተላከ ሂሳብዎ ወዲያውኑ ይጨመራል።\n\n"
            "4. Select a cartela when your balance covers the stake.\n"
            "4. ቀሪ ሂሳብዎ የካርቴላ ዋጋን ሲሸፍን ካርቴላ ይምረጡ።\n\n"
            "5. Complete a horizontal, vertical, or diagonal line and press BINGO!\n"
            "5. አግድም፣ አቀባዊ ወይም ሰያፍ መስመር ሲሞላ BINGO ይጫኑ!",
            reply_markup=main_keyboard()
        )

    elif action == "support":
        await query.message.reply_text(
            "☎️ Guder Bingo Support | የጉደር ቢንጎ ድጋፍ\n\n"
            f"📱 {SUPPORT_NUMBER}",
            reply_markup=main_keyboard()
        )


# ============================================================
# BOT COMMANDS
# ============================================================

async def post_init(application: Application):
    await application.bot.set_my_commands([
        BotCommand("start", "Start Guder Bingo"),
        BotCommand("app", "Open Guder Bingo"),
        BotCommand("cancel", "Cancel current action"),
    ])


# ============================================================
# MAIN
# ============================================================

def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing.")

    if not BOT_API_SECRET:
        raise RuntimeError("BOT_API_SECRET is missing.")

    if not APP_URL.startswith("https://"):
        raise RuntimeError("APP_URL must use HTTPS.")

    if not BACKEND_URL.startswith("https://"):
        raise RuntimeError("BACKEND_URL must use HTTPS.")

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("app", open_app))
    application.add_handler(CommandHandler("cancel", cancel))

    application.add_handler(
        MessageHandler(
            filters.CONTACT,
            receive_contact
        )
    )

    application.add_handler(
        CallbackQueryHandler(button_handler)
    )

    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            receive_receipt
        )
    )

    logger.info("Guder Bingo bot is starting...")

    application.run_polling(
        allowed_updates=Update.ALL_TYPES
    )


if __name__ == "__main__":
    main()
