import json
import logging
import os
import re
import urllib.error
import urllib.request
from telegram import (
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
    WebAppInfo,
)
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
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


def _get_json(path, params=None):
    if not API_BASE_URL or not BOT_API_SECRET:
        return None
    query = ""
    if params:
        qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None and v != ""})
        if qs:
            query = f"?{qs}"
    url = f"{API_BASE_URL}{path}{query}"
    req = urllib.request.Request(
        url,
        headers={
            "X-Bot-Secret": BOT_API_SECRET,
        },
        method="GET",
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
        log.exception("Bot API GET request failed for %s", path)
        return None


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
        log.exception("Bot API POST request failed for %s", path)
        return None


def _parse_float(raw_str):
    if not raw_str:
        return None
    try:
        val = float(str(raw_str).replace(",", "").strip())
        return round(val, 2) if 0 < val <= 100000 else None
    except ValueError:
        return None


def _extract_amount_and_ref(text):
    # Strip balance phrases first so "current balance is ETB 191.11" is not mistaken for the payment amount
    cleaned_for_amount = re.sub(
        r"(?i)\b(?:your\s+)?(?:current\s+|available\s+|new\s+)?balance(?:\s+is)?\s*[:=\-]?\s*(?:ETB|BIRR|ብር)?\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?(?:\s*(?:ETB|BIRR|ብር))?",
        " ",
        text,
    )

    # 1. Explicit directional TeleBirr phrasing ("received ETB 20.00", "transferred ETB ...", etc.)
    directional = re.search(
        r"(?is)\b(?:received|sent|transferred|paid|credited|debited)\s+"
        r"(?:an?\s+amount\s+of\s+)?(?:ETB|BIRR|ብር)\s*"
        r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        cleaned_for_amount,
    )
    amount = _parse_float(directional.group(1)) if directional else None

    # 2. Labeled amount fields or standalone ETB/Birr amounts outside balance text
    if amount is None:
        amount_match = re.search(
            r"(?im)\b(?:transferred\s*amount|transaction\s*amount|payment\s*amount|amount\s*paid|paid\s*amount|amount|total)\s*[:=\-]?\s*(?:ETB|BIRR|ብር)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)|"
            r"(?i)(?:ETB|BIRR)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)|"
            r"(?i)([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*(?:ETB|Birr|ብር)\b",
            cleaned_for_amount,
        )
        if amount_match:
            raw_amt = next((g for g in amount_match.groups() if g), None)
            amount = _parse_float(raw_amt)

    # Extract transaction/receipt reference when present
    ref_match = re.search(
        r"(?i)(?:transactioninfo\.ethiotelecom\.et/receipt/|/receipt/)([A-Z0-9\-]{3,50})|"
        r"(?i)(?:transaction\s*(?:id|no\.?|number|reference)?|reference\s*(?:id|no\.?|number)?|txn\s*(?:id|no\.?|number)?|receipt\s*(?:id|no\.?|number)?|ref\s*(?:no\.?|number)?|የግብይት\s*(?:ቁጥር|መለያ)|የደረሰኝ\s*ቁጥር)\s*(?:number\s*)?(?:is\s*)?[:#=\-]?\s*([A-Z0-9][A-Z0-9_./-]{2,49})",
        text,
    )
    reference = None
    if ref_match:
        raw_ref = next((g for g in ref_match.groups() if g), None)
        if raw_ref:
            reference = raw_ref.strip(" .,:;#")[:120]

    return amount, reference


def _looks_like_receipt_attempt(text):
    return bool(
        re.search(
            r"(?i)\b(?:received|transferred|sent|paid|telebirr|ethiotelecom|receipt|transaction|txn|reference|ref|balance|birr|etb)\b|ብር|ደረሰኝ|ግብይት|ሂሳብ",
            text,
        )
    )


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

    if "Balance" in text or "ሂሳብ" in text:
        bal_msg = "💳 Use *Play Guder Bingo* to view your live wallet balance."
        if user:
            res = _get_json("/api/wallet", {"telegram_id": str(user.id)})
            if res and res.get("success"):
                bal = float(res.get("balance", 0.0))
                bal_msg = f"💳 *Wallet Balance | የኪስ ቦርሳ ሂሳብ*\n\nCurrent Balance: *{bal:.2f} ETB*"
        await update.message.reply_text(
            bal_msg,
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
    if user and (amount is not None or _looks_like_receipt_attempt(text)):
        res = _post_api(
            "/api/bot/deposit",
            {
                "user_id": str(user.id),
                "first_name": user.first_name or "",
                "username": user.username or "",
                "receipt": text,
                "amount": amount,
                "payer_reference": reference or "",
            },
        )
        if res and res.get("success"):
            credited_amt = float(res.get("amount", amount or 0.0))
            credited_ref = res.get("reference") or reference or "VERIFIED"
            bal = float(res.get("balance", 0.0))
            await update.message.reply_text(
                f"✅ *Deposit Credited | ገንዘብ ተጨምሯል*\n"
                f"Amount: *{credited_amt:.2f} ETB*\n"
                f"Reference: `{credited_ref}`\n"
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

    tg_app = Application.builder().token(BOT_TOKEN).build()
    tg_app.add_handler(CommandHandler("start", start_cmd))
    tg_app.add_handler(CommandHandler("help", help_cmd))
    tg_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    log.info("Starting Guder Bingo bot...")
    tg_app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
