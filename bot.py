import os
import re
import json
import logging
import urllib.request
import urllib.error
from telegram import (
    Update,
    ReplyKeyboardMarkup,
    KeyboardButton,
    WebAppInfo,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("guder-bingo-bot")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://web-production-65e06d25.up.railway.app").strip()
API_BASE_URL = os.environ.get("API_BASE_URL", WEBAPP_URL).strip().rstrip("/")
BOT_API_SECRET = os.environ.get("BOT_API_SECRET", "").strip()
TELEBIRR_NUMBER = os.environ.get("TELEBIRR_NUMBER", "0913706670").strip()


def main_keyboard():
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("🎮 Play Guder Bingo | ጨዋታ ጀምር", web_app=WebAppInfo(url=WEBAPP_URL))],
            [KeyboardButton("💰 Deposit | ገንዘብ አስገባ"), KeyboardButton("💳 Balance | ሂሳብ")],
            [KeyboardButton("👥 Invite Link | የመጋበዣ ሊንክ"), KeyboardButton("ℹ Help | እርዳታ")],
        ],
        resize_keyboard=True,
    )


def _post_api(path, payload):
    if not API_BASE_URL or not BOT_API_SECRET:
        return None
    url = f"{API_BASE_URL}{path}"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-Bot-Secret": BOT_API_SECRET,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            err_raw = e.read().decode("utf-8")
            return json.loads(err_raw) if err_raw else {"success": False, "error": f"HTTP {e.code}"}
        except Exception:
            return {"success": False, "error": f"HTTP {e.code}"}
    except Exception:
        log.exception("Bot API request failed for %s", path)
        return None


def _extract_amount_and_ref(text):
    amount_match = re.search(
        r"(?:transferred\s+ETB|amount|paid|birr|ETB|total)\s*[:\-]?\s*([0-9,]+(?:\.[0-9]{1,2})?)|ETB\s*([0-9,]+(?:\.[0-9]{1,2})?)|([0-9,]+(?:\.[0-9]{1,2})?)\s*(?:ETB|Birr|ብር)",
        text,
        re.I,
    )
    amount = None
    if amount_match:
        raw_amt = next((g for g in amount_match.groups() if g), None)
        if raw_amt:
            try:
                amount = float(raw_amt.replace(",", ""))
            except ValueError:
                amount = None

    ref_match = re.search(
        r"(?:transactioninfo\.ethiotelecom\.et/receipt/|/receipt/)([A-Z0-9\-]{3,50})|(?:transaction\s*(?:id|no|number|reference)?|reference|txn\s*id|receipt\s*no|የግብይት\s*(?:ቁጥር|መለያ)|የደረሰኝ\s*ቁጥር)\s*(?:number\s*)?(?:is\s*)?[:#\-]?\s*([A-Z0-9\-]{3,50})",
        text,
        re.I,
    )
    reference = None
    if ref_match:
        reference = next((g for g in ref_match.groups() if g), None)

    return amount, reference


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    start_param = "_".join(context.args).strip() if context.args else ""

    if user and start_param:
        _post_api(
            "/api/finder/track",
            {
                "event_type": "START",
                "start_param": start_param,
                "campaign_code": start_param,
                "user_id": str(user.id),
                "first_name": user.first_name or "",
                "username": user.username or "",
            },
        )

    source_note = f"\nSource / Campaign: `{start_param}`" if start_param else ""
    msg = (
        "🎱 *Welcome to Guder Bingo | እንኳን ወደ ጉደር ቢንጎ በሰላም መጡ!*"
        + source_note
        + "\n\n"
        "• Tap *Play Guder Bingo* to open the Mini App.\n"
        "• To deposit via TeleBirr, send money to *"
        + TELEBIRR_NUMBER
        + "* and paste your full receipt message here.\n"
        "• በቴሌብር ወደ *"
        + TELEBIRR_NUMBER
        + "* ገንዘብ ያስተላልፉና የደረሰኙን ሙሉ ጽሑፍ እዚህ ይላኩ።"
    )
    await update.message.reply_text(msg, reply_markup=main_keyboard(), parse_mode="Markdown")


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "How to play Guder Bingo:\n"
        "1. Transfer via TeleBirr to " + TELEBIRR_NUMBER + ".\n"
        "2. Paste your receipt text here so your wallet credits immediately.\n"
        "3. Open the Mini App, choose a cartela (1–800), and press BINGO when you complete a line.",
        reply_markup=main_keyboard(),
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    text = update.message.text.strip()
    user = update.effective_user

    if "Deposit" in text or "ገንዘብ" in text:
        await update.message.reply_text(
            f"💰 *TeleBirr Deposit | በቴሌብር ማስገቢያ*\n\n"
            f"Number / ቁጥር: `{TELEBIRR_NUMBER}`\n\n"
            "Send your payment and paste the *complete receipt text* (including amount and transaction ID/reference) in this chat.",
            reply_markup=main_keyboard(),
            parse_mode="Markdown",
        )
        return

    if "Invite" in text or "ጋብዝ" in text:
        bot_username = (context.bot.username or "guderbingo_bot").lstrip("@")
        ref_code = f"ref_{user.id}" if user else "guder_invite"
        invite_url = f"https://t.me/{bot_username}?start={ref_code}"
        await update.message.reply_text(
            f"👥 *Invite Friends | ጓደኞችን ይጋብዙ*\n\nYour referral link:\n{invite_url}",
            reply_markup=main_keyboard(),
            parse_mode="Markdown",
        )
        return

    if "Help" in text or "እርዳታ" in text:
        await help_cmd(update, context)
        return

    amount, reference = _extract_amount_and_ref(text)
    if amount is not None and reference and user:
        res = _post_api(
            "/api/bot/deposit",
            {
                "user_id": str(user.id),
                "first_name": user.first_name or "",
                "username": user.username or "",
                "receipt": text,
                "amount": amount,
                "payer_reference": reference,
            },
        )
        if res and res.get("success"):
            bal = float(res.get("balance", 0.0))
            await update.message.reply_text(
                f"✅ *Deposit Credited | ገንዘብ ተጨምሯል*\n"
                f"Amount: *{amount:.2f} ETB*\n"
                f"Reference: `{reference}`\n"
                f"New Balance: *{bal:.2f} ETB*",
                reply_markup=main_keyboard(),
                parse_mode="Markdown",
            )
            return
        if res and res.get("error"):
            await update.message.reply_text(
                f"⚠️ {res.get('error')}",
                reply_markup=main_keyboard(),
            )
            return

    await update.message.reply_text(
        "Use *Play Guder Bingo* to join the live round, or paste a TeleBirr receipt text to credit your wallet.",
        reply_markup=main_keyboard(),
        parse_mode="Markdown",
    )


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is required.")

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    log.info("Starting Guder Bingo bot...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
