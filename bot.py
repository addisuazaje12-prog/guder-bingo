import json
import logging
import os
import re
import urllib.error
import urllib.parse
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
WEBAPP_URL = os.environ.get(
    "WEBAPP_URL", "https://web-production-65e06d25.up.railway.app"
).strip()
API_BASE_URL = os.environ.get("API_BASE_URL", WEBAPP_URL).strip().rstrip("/")
BOT_API_SECRET = os.environ.get("BOT_API_SECRET", "").strip()
TELEBIRR_NUMBER = os.environ.get("TELEBIRR_NUMBER", "0913706670").strip()


def main_keyboard():
    return ReplyKeyboardMarkup(
        [
            [
                KeyboardButton(
                    "🎮 Play Guder Bingo | ጨዋታ ጀምር",
                    web_app=WebAppInfo(url=WEBAPP_URL),
                )
            ],
            [
                KeyboardButton("💰 Deposit | ገንዘብ አስገባ"),
                KeyboardButton("💳 Balance | ሂሳብ"),
            ],
            [
                KeyboardButton("👥 Invite Link | የመጋበዣ ሊንክ"),
                KeyboardButton("ℹ Help | እርዳታ"),
            ],
        ],
        resize_keyboard=True,
    )


def _api_headers(extra=None):
    headers = {"Content-Type": "application/json"}
    if BOT_API_SECRET:
        headers["X-Bot-Secret"] = BOT_API_SECRET
    if extra:
        headers.update(extra)
    return headers


def _get_json(path, params=None):
    if not API_BASE_URL:
        return None
    query = ""
    if params:
        qs = urllib.parse.urlencode(
            {k: v for k, v in params.items() if v is not None and v != ""}
        )
        if qs:
            query = f"?{qs}"
    url = f"{API_BASE_URL}{path}{query}"
    req = urllib.request.Request(url, headers=_api_headers(), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            err_raw = e.read().decode("utf-8")
            return (
                json.loads(err_raw)
                if err_raw
                else {"success": False, "error": f"HTTP {e.code}"}
            )
        except Exception:
            return {"success": False, "error": f"HTTP {e.code}"}
    except Exception:
        log.exception("Bot API GET request failed for %s", path)
        return None


def _post_api(path, payload):
    if not API_BASE_URL:
        return None
    url = f"{API_BASE_URL}{path}"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=_api_headers(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            err_raw = e.read().decode("utf-8")
            return (
                json.loads(err_raw)
                if err_raw
                else {"success": False, "error": f"HTTP {e.code}"}
            )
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
    cleaned_for_amount = re.sub(
        r"(?i)\b(?:your\s+)?(?:current\s+|available\s+|new\s+)?balance(?:\s+is)?\s*[:=\-]?\s*(?:ETB|BIRR|ብር)?\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?(?:\s*(?:ETB|BIRR|ብር))?",
        " ",
        text,
    )

    directional = re.search(
        r"(?is)\b(?:received|sent|transferred|paid|credited|debited)\s+"
        r"(?:an?\s+amount\s+of\s+)?(?:ETB|BIRR|ብር)\s*"
        r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        cleaned_for_amount,
    )
    amount = _parse_float(directional.group(1)) if directional else None

    if amount is None:
        amount_match = re.search(
            r"(?im)\b(?:transferred\s*amount|transaction\s*amount|payment\s*amount|amount\s*paid|paid\s*amount|amount|total)\s*[:=\-]?\s*(?:ETB|BIRR|ብር)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)|"
            r"(?:ETB|BIRR)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)|"
            r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*(?:ETB|Birr|ብር)\b",
            cleaned_for_amount,
            flags=re.IGNORECASE,
        )
        if amount_match:
            raw_amt = next((g for g in amount_match.groups() if g), None)
            amount = _parse_float(raw_amt)

    ref_match = re.search(
        r"(?i)(?:(?:transactioninfo\.ethiotelecom\.et/receipt/|/receipt/)([A-Z0-9\-]{3,50})|"
        r"(?:transaction\s*(?:id|no\.?|number|reference)?|reference\s*(?:id|no\.?|number)?|txn\s*(?:id|no\.?|number)?|receipt\s*(?:id|no\.?|number)?|ref\s*(?:no\.?|number)?|የግብይት\s*(?:ቁጥር|መለያ)|የደረሰኝ\s*ቁጥር)\s*(?:number\s*)?(?:is\s*)?[:#=\-]?\s*([A-Z0-9][A-Z0-9_./-]{2,49}))",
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


def _normalize_phone(raw_text):
    digits = re.sub(r"\D", "", raw_text or "")
    if digits.startswith("251") and len(digits) == 12:
        return "+" + digits
    if digits.startswith("09") and len(digits) == 10:
        return "+251" + digits[1:]
    if digits.startswith("9") and len(digits) == 9:
        return "+251" + digits
    if len(digits) >= 9:
        return digits
    return ""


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
                "telegram_id": str(user.id),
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
    await update.message.reply_text(
        msg, reply_markup=main_keyboard(), parse_mode="Markdown"
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "How to play Guder Bingo:\n"
        "1. Transfer via TeleBirr to " + TELEBIRR_NUMBER + ".\n"
        "2. Paste your receipt text here, then enter your Telebirr phone number.\n"
        "3. Open the Mini App, choose a cartela (1–800), and press BINGO when you complete a line.",
        reply_markup=main_keyboard(),
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    text = update.message.text.strip()
    user = update.effective_user
    log.info("Incoming text from %s: %s", getattr(user, "id", None), text[:80])

    pending_receipt = context.user_data.get("pending_receipt")

    # Step 2: Player is entering their Telebirr phone number after sending receipt
    if pending_receipt and user:
        normalized_phone = _normalize_phone(text)
        if not normalized_phone:
            await update.message.reply_text(
                "Please enter a valid Telebirr phone number (e.g., `0913706670` or `+251913706670`).\n"
                "እባክዎ ትክክለኛ የቴሌብር ስልክ ቁጥር ያስገቡ (ለምሳሌ `0913706670`)።",
                reply_markup=main_keyboard(),
                parse_mode="Markdown",
            )
            return

        receipt_text = pending_receipt.get("receipt_text", "")
        amount = pending_receipt.get("amount")
        reference = pending_receipt.get("reference") or ""

        res = _post_api(
            "/api/bot/deposit",
            {
                "telegram_id": str(user.id),
                "user_id": str(user.id),
                "first_name": user.first_name or "Player",
                "username": user.username or "",
                "phone_number": normalized_phone,
                "receipt_text": receipt_text,
                "receipt": receipt_text,
                "amount": amount,
                "payer_reference": reference,
            },
        )
        context.user_data.pop("pending_receipt", None)

        if res and res.get("success"):
            credited_amt = float(
                res.get("amount_credited", res.get("amount", amount or 0.0))
            )
            credited_ref = res.get("reference") or reference or "VERIFIED"
            bal = float(res.get("balance", 0.0))
            await update.message.reply_text(
                f"✅ *Deposit Credited & Game Unlocked | ገንዘብ ተጨምሯል*\n"
                f"Phone: `{normalized_phone}`\n"
                f"Amount: *{credited_amt:.2f} ETB*\n"
                f"Reference: `{credited_ref}`\n"
                f"New Balance: *{bal:.2f} ETB*\n\n"
                "Tap *🎮 Play Guder Bingo | ጨዋታ ጀምር* below to play now!",
                reply_markup=main_keyboard(),
                parse_mode="Markdown",
            )
            return

        err_msg = (
            (res or {}).get("error_am")
            or (res or {}).get("error")
            or "Could not process deposit right now. Please try again."
        )
        await update.message.reply_text(
            f"⚠️ {err_msg}",
            reply_markup=main_keyboard(),
        )
        return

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
                bal_msg = (
                    f"💳 *Wallet Balance | የኪስ ቦርሳ ሂሳብ*\n\n"
                    f"Current Balance: *{bal:.2f} ETB*"
                )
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

    # Step 1: Receipt received -> save in user_data and ask for Telebirr phone number
    amount, reference = _extract_amount_and_ref(text)
    if user and (amount is not None or _looks_like_receipt_attempt(text)):
        context.user_data["pending_receipt"] = {
            "receipt_text": text,
            "amount": amount,
            "reference": reference or "",
        }
        await update.message.reply_text(
            "📩 *Receipt Received | ደረሰኝ ደርሷል*\n\n"
            "Now please write your *TeleBirr account phone number* (e.g., `0913706670`) to save it and automatically unlock the game.\n"
            "እባክዎ የ*ቴሌብር አካውንት ስልክ ቁጥርዎን* ይጻፉ (ለምሳሌ `0913706670`)።",
            reply_markup=main_keyboard(),
            parse_mode="Markdown",
        )
        return

    await update.message.reply_text(
        "Use *Play Guder Bingo* to join the live round, or paste a TeleBirr receipt text to start a deposit.",
        reply_markup=main_keyboard(),
        parse_mode="Markdown",
    )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.exception("Unhandled bot error: %s", context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "⚠️ Something went wrong while handling your message. Please try again.",
                reply_markup=main_keyboard(),
            )
        except Exception:
            pass


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is required.")

    tg_app = Application.builder().token(BOT_TOKEN).build()
    tg_app.add_handler(CommandHandler("start", start_cmd))
    tg_app.add_handler(CommandHandler("help", help_cmd))
    tg_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    tg_app.add_error_handler(error_handler)

    log.info("Starting Guder Bingo bot...")
    tg_app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
