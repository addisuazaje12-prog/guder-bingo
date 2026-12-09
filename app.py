import os
import re
import json
import time
import hmac
import hashlib
import sqlite3
import logging
import threading
import random
from urllib.parse import parse_qsl
from contextlib import contextmanager

from flask import Flask, request, jsonify, send_from_directory, abort
from flask_cors import CORS


# ============================================================
# CONFIGURATION
# ============================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DB_PATH = os.environ.get(
    "GUDER_DB_PATH",
    os.path.join(BASE_DIR, "guder_bingo.db")
)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
BOT_API_SECRET = os.environ.get("BOT_API_SECRET", "").strip()

APP_ENV = os.environ.get("APP_ENV", "production").strip().lower()

ADMIN_PIN = os.environ.get(
    "ADMIN_PIN",
    "191919" if APP_ENV == "development" else ""
).strip()

PAYMENT_PHONE = os.environ.get(
    "TELEBIRR_NUMBER",
    "0913706670"
).strip()

MIN_DEPOSIT = float(os.environ.get("MIN_DEPOSIT_ETB", "1"))
MAX_DEPOSIT = float(os.environ.get("MAX_DEPOSIT_ETB", "100000"))
CARTELA_STAKE = float(os.environ.get("CARTELA_STAKE_ETB", "10"))

MIN_PLAY_BALANCE = float(
    os.environ.get("MIN_PLAY_BALANCE_ETB", str(CARTELA_STAKE))
)

MAX_CARTELAS = 800
SELECTION_SECONDS = 30
PREPARATION_SECONDS = 5
WINNER_SECONDS = 5
NUMBER_CALL_INTERVAL = 3

PRIZE_RATE = float(os.environ.get("PRIZE_RATE", "0.5"))

BINGO_RANGES = {
    "B": range(1, 16),
    "I": range(16, 31),
    "N": range(31, 46),
    "G": range(46, 61),
    "O": range(61, 76),
}

app = Flask(__name__, static_folder=BASE_DIR)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024

CORS(app, resources={r"/api/*": {"origins": "*"}})

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("guder-bingo")


# ============================================================
# DATABASE
# ============================================================

def connect_db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def db_transaction():
    conn = connect_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def db_read():
    conn = connect_db()
    try:
        yield conn
    finally:
        conn.close()


def table_columns(conn, table):
    return {
        row["name"]
        for row in conn.execute(f"PRAGMA table_info({table})")
    }


def add_column_if_missing(conn, table, column, definition):
    if column not in table_columns(conn, table):
        conn.execute(
            f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
        )


def row_get(row, key, default=None):
    if row is None:
        return default
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


def normalize_phone(raw):
    cleaned = re.sub(r"[\s\-()]", "", str(raw or "").strip())

    if re.fullmatch(r"\+251[79][0-9]{8}", cleaned):
        return "0" + cleaned[4:]

    if re.fullmatch(r"251[79][0-9]{8}", cleaned):
        return "0" + cleaned[3:]

    if re.fullmatch(r"0[79][0-9]{8}", cleaned):
        return cleaned

    return ""


def save_user_phone(conn, user_id, raw_phone):
    phone = normalize_phone(raw_phone)
    if not phone:
        return ""

    conn.execute(
        "UPDATE users SET phone_number=? WHERE user_id=?",
        (phone, user_id)
    )
    return phone


def init_db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)

    with db_transaction() as conn:

        statements = [
            """CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id TEXT NOT NULL UNIQUE,
                first_name TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                phone_number TEXT NOT NULL DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )""",

            """CREATE TABLE IF NOT EXISTS game_rooms (
                room_id INTEGER PRIMARY KEY AUTOINCREMENT,
                status TEXT NOT NULL DEFAULT 'OPEN',
                selection_ends_at INTEGER,
                preparation_ends_at INTEGER,
                winner_user_id INTEGER,
                winner_cartela INTEGER,
                prize_amount REAL NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                completed_at TEXT
            )""",

            """CREATE TABLE IF NOT EXISTS ledger_transactions (
                txn_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                txn_type TEXT NOT NULL,
                reference_id TEXT NOT NULL UNIQUE,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            )""",

            """CREATE TABLE IF NOT EXISTS provisional_deposits (
                deposit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                payer_reference TEXT NOT NULL UNIQUE,
                receipt_text TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'PROVISIONAL',
                admin_note TEXT DEFAULT '',
                payer_phone TEXT DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                reviewed_at TEXT,
                reviewed_by TEXT DEFAULT '',
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            )""",

            """CREATE TABLE IF NOT EXISTS cartelas (
                cartela_id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                cartela_no INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                numbers_json TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(room_id, cartela_no),
                UNIQUE(room_id, user_id),
                FOREIGN KEY(room_id) REFERENCES game_rooms(room_id),
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            )""",

            """CREATE TABLE IF NOT EXISTS called_numbers (
                call_id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                number INTEGER NOT NULL,
                called_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(room_id, number),
                FOREIGN KEY(room_id) REFERENCES game_rooms(room_id)
            )""",

            """CREATE TABLE IF NOT EXISTS game_results (
                result_id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL UNIQUE,
                user_id INTEGER NOT NULL,
                cartela_no INTEGER NOT NULL,
                winning_pattern TEXT NOT NULL,
                prize_amount REAL NOT NULL DEFAULT 0,
                winner_phone TEXT NOT NULL DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(room_id) REFERENCES game_rooms(room_id),
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            )""",
        ]

        for sql in statements:
            conn.execute(sql)

        migrations = [
            ("game_rooms", "prize_amount", "REAL NOT NULL DEFAULT 0"),
            ("game_results", "prize_amount", "REAL NOT NULL DEFAULT 0"),
            ("game_results", "winner_phone", "TEXT NOT NULL DEFAULT ''"),
            ("users", "phone_number", "TEXT NOT NULL DEFAULT ''"),
            ("provisional_deposits", "payer_phone", "TEXT DEFAULT ''"),
            ("provisional_deposits", "admin_note", "TEXT DEFAULT ''"),
            ("provisional_deposits", "reviewed_at", "TEXT"),
            ("provisional_deposits", "reviewed_by", "TEXT DEFAULT ''"),
        ]

        for table, column, definition in migrations:
            add_column_if_missing(conn, table, column, definition)

        latest = conn.execute(
            "SELECT room_id FROM game_rooms ORDER BY room_id DESC LIMIT 1"
        ).fetchone()

        if not latest:
            conn.execute(
                """INSERT INTO game_rooms(status,selection_ends_at)
                   VALUES('OPEN',?)""",
                (int(time.time()) + SELECTION_SECONDS,)
            )


init_db()


# ============================================================
# AUTHENTICATION
# ============================================================

def verify_telegram_init_data(init_data):
    if not BOT_TOKEN or not init_data:
        return None

    try:
        values = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = values.pop("hash", None)

        if not received_hash:
            return None

        auth_date = int(values.get("auth_date", "0"))
        now = int(time.time())

        if auth_date <= 0 or now - auth_date > 86400 or auth_date - now > 60:
            return None

        check_string = "\n".join(
            f"{key}={value}"
            for key, value in sorted(values.items())
        )

        secret = hmac.new(
            b"WebAppData",
            BOT_TOKEN.encode(),
            hashlib.sha256
        ).digest()

        expected = hmac.new(
            secret,
            check_string.encode(),
            hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(expected, received_hash):
            return None

        tg_user = json.loads(values.get("user", "{}"))
        return tg_user if tg_user.get("id") else None

    except Exception:
        log.exception("Telegram authentication failed")
        return None


def authenticated_user():
    tg_user = verify_telegram_init_data(
        request.headers.get("X-Telegram-Init-Data", "")
    )

    if not tg_user and APP_ENV == "development":
        test_id = request.headers.get("X-Test-User", "").strip()

        if test_id.isdigit():
            tg_user = {
                "id": int(test_id),
                "first_name": "Test Player",
                "username": "test_player",
            }

    if not tg_user:
        return None

    telegram_id = str(tg_user["id"])

    with db_transaction() as conn:
        conn.execute(
            """INSERT INTO users(telegram_id,first_name,username)
               VALUES(?,?,?)
               ON CONFLICT(telegram_id) DO UPDATE SET
                   first_name=excluded.first_name,
                   username=excluded.username""",
            (
                telegram_id,
                str(tg_user.get("first_name", ""))[:100],
                str(tg_user.get("username", ""))[:100],
            )
        )

        row = conn.execute(
            "SELECT * FROM users WHERE telegram_id=?",
            (telegram_id,)
        ).fetchone()

        return dict(row)


def require_user():
    user = authenticated_user()

    if not user:
        return None, (
            jsonify(
                success=False,
                status="error",
                error="Telegram authentication failed. Open this game from the Telegram bot.",
                error_am="የቴሌግራም ማረጋገጫ አልተሳካም።"
            ),
            401
        )

    return user, None


def require_bot():
    supplied = request.headers.get("X-Bot-Secret", "")

    return bool(
        BOT_API_SECRET
        and hmac.compare_digest(supplied, BOT_API_SECRET)
    )


def require_manager():
    supplied = request.headers.get("X-Manager-PIN", "").strip()

    return bool(
        ADMIN_PIN
        and hmac.compare_digest(supplied, ADMIN_PIN)
    )


# ============================================================
# WALLET
# ============================================================

def balance_for(conn, user_id):
    row = conn.execute(
        """SELECT COALESCE(SUM(amount),0) AS balance
           FROM ledger_transactions WHERE user_id=?""",
        (user_id,)
    ).fetchone()

    return round(float(row["balance"]), 2)


def add_ledger_entry(conn, user_id, amount, txn_type, reference):
    reference_id = f"{txn_type}_{reference}"

    conn.execute(
        """INSERT INTO ledger_transactions(
               txn_id,user_id,amount,txn_type,reference_id
           ) VALUES(?,?,?,?,?)""",
        (
            f"{txn_type}_{reference}_{time.time_ns()}",
            user_id,
            round(float(amount), 2),
            txn_type,
            reference_id
        )
    )


# ============================================================
# BINGO HELPERS
# ============================================================

def generate_cartela(room_id, cartela_no):
    rng = random.Random(f"{room_id}-{cartela_no}-GUDER")

    columns = [
        sorted(rng.sample(list(BINGO_RANGES[letter]), 5))
        for letter in "BINGO"
    ]

    matrix = [
        [columns[col][row] for col in range(5)]
        for row in range(5)
    ]

    matrix[2][2] = "FREE"
    return matrix


def _cell_marked(value, called_set):
    if isinstance(value, str) and value.strip().upper() in ("FREE", "★", "*"):
        return True

    try:
        return int(value) in called_set
    except (ValueError, TypeError):
        return False


def winning_patterns(matrix, called):
    if not isinstance(matrix, list) or len(matrix) != 5:
        return []

    if any(not isinstance(row, list) or len(row) != 5 for row in matrix):
        return []

    called_set = set()

    for number in called or []:
        try:
            called_set.add(int(number))
        except (TypeError, ValueError):
            pass

    patterns = []

    for r in range(5):
        if all(_cell_marked(matrix[r][c], called_set) for c in range(5)):
            patterns.append(f"horizontal_row_{r + 1}")

    for c in range(5):
        if all(_cell_marked(matrix[r][c], called_set) for r in range(5)):
            patterns.append(f"vertical_col_{c + 1}")

    if all(_cell_marked(matrix[i][i], called_set) for i in range(5)):
        patterns.append("diagonal_main")

    if all(_cell_marked(matrix[i][4 - i], called_set) for i in range(5)):
        patterns.append("diagonal_anti")

    return patterns


def create_next_room(conn):
    conn.execute(
        """INSERT INTO game_rooms(status,selection_ends_at)
           VALUES('OPEN',?)""",
        (int(time.time()) + SELECTION_SECONDS,)
    )


# ============================================================
# GAME ENGINE
# ============================================================

def game_engine_once():
    now = int(time.time())

    with db_transaction() as conn:
        room = conn.execute(
            """SELECT * FROM game_rooms
               WHERE status IN ('OPEN','REGISTRATION','PREPARATION','PLAYING')
               ORDER BY room_id DESC LIMIT 1"""
        ).fetchone()

        if not room:
            latest = conn.execute(
                "SELECT * FROM game_rooms ORDER BY room_id DESC LIMIT 1"
            ).fetchone()

            if not latest or latest["status"] in ("CANCELLED", "COMPLETED"):
                if latest and latest["status"] == "COMPLETED":
                    completed = conn.execute(
                        """SELECT strftime('%s',completed_at) AS t
                           FROM game_rooms WHERE room_id=?""",
                        (latest["room_id"],)
                    ).fetchone()

                    if completed and completed["t"]:
                        if now - int(completed["t"]) < WINNER_SECONDS:
                            return

                create_next_room(conn)

            return

        rid = room["room_id"]
        status = room["status"]

        if status in ("OPEN", "REGISTRATION"):
            end = row_get(room, "selection_ends_at")

            if not end:
                conn.execute(
                    "UPDATE game_rooms SET selection_ends_at=? WHERE room_id=?",
                    (now + SELECTION_SECONDS, rid)
                )

            elif now >= int(end):
                count = conn.execute(
                    "SELECT COUNT(*) AS n FROM cartelas WHERE room_id=?",
                    (rid,)
                ).fetchone()["n"]

                if count == 0:
                    conn.execute(
                        """UPDATE game_rooms SET status='CANCELLED',
                           completed_at=CURRENT_TIMESTAMP WHERE room_id=?""",
                        (rid,)
                    )
                else:
                    conn.execute(
                        """UPDATE game_rooms SET status='PREPARATION',
                           preparation_ends_at=? WHERE room_id=?""",
                        (now + PREPARATION_SECONDS, rid)
                    )

        elif status == "PREPARATION":
            prep_end = row_get(room, "preparation_ends_at")

            if prep_end and now >= int(prep_end):
                conn.execute(
                    "UPDATE game_rooms SET status='PLAYING' WHERE room_id=?",
                    (rid,)
                )

        elif status == "PLAYING":
            last = conn.execute(
                """SELECT strftime('%s',called_at) AS t
                   FROM called_numbers WHERE room_id=?
                   ORDER BY call_id DESC LIMIT 1""",
                (rid,)
            ).fetchone()

            last_time = int(last["t"]) if last and last["t"] else 0

            if now - last_time >= NUMBER_CALL_INTERVAL:
                called = {
                    row["number"]
                    for row in conn.execute(
                        "SELECT number FROM called_numbers WHERE room_id=?",
                        (rid,)
                    ).fetchall()
                }

                remaining = [n for n in range(1, 76) if n not in called]

                if remaining:
                    conn.execute(
                        "INSERT INTO called_numbers(room_id,number) VALUES(?,?)",
                        (rid, random.choice(remaining))
                    )
                else:
                    conn.execute(
                        """UPDATE game_rooms SET status='COMPLETED',
                           completed_at=CURRENT_TIMESTAMP WHERE room_id=?""",
                        (rid,)
                    )


_engine_started = False
_engine_lock = threading.Lock()


def start_game_engine():
    global _engine_started

    with _engine_lock:
        if _engine_started:
            return
        _engine_started = True

    def loop():
        while True:
            try:
                game_engine_once()
            except Exception:
                log.exception("Game engine error")
            time.sleep(2)

    threading.Thread(
        target=loop,
        daemon=True,
        name="guder-game-engine"
    ).start()


@app.before_request
def ensure_engine_started():
    start_game_engine()


# ============================================================
# TELEBIRR RECEIPT EXTRACTION
# ============================================================

def extract_payer_phone(receipt):
    """
    Extracts the payer's phone number from pasted receipt text.
    This does not use image OCR and does not modify the player's
    registered winner-contact phone number.
    """

    text = str(receipt or "")

    patterns = [
        r"(?:sender|from|payer|paid\s+by|customer|debit\s+account|account\s+number|mobile\s+number|phone)\s*[:\-]?\s*(\+?251[\s\-]?[79][\d\s\-]{8,12}|0[79][\d\s\-]{8,12})",
        r"(?:ከ|ከፋይ|የከፋይ\sቁጥር|ስልክ\sቁጥር)\s*[:\-]?\s*(\+?251[\s\-]?[79][\d\s\-]{8,12}|0[79][\d\s\-]{8,12})",
    ]

    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            phone = normalize_phone(match.group(1))
            if phone:
                return phone

    # Fallback: only accept a unique Ethiopian mobile number.
    candidates = re.findall(
        r"(?<!\d)(?:\+251|251|0)?[79](?:[\s\-]?\d){8}(?!\d)",
        text
    )

    phones = {
        normalize_phone(item)
        for item in candidates
        if normalize_phone(item)
    }

    if len(phones) == 1:
        return next(iter(phones))

    return ""


def extract_receipt_details(receipt, supplied_amount=None, supplied_reference=None):
    text = str(receipt or "")
    amount = None
    reference = str(supplied_reference or "").strip()

    if supplied_amount not in (None, ""):
        try:
            amount = float(str(supplied_amount).replace(",", "").strip())
        except (TypeError, ValueError):
            return None

    if amount is None:
        amount_patterns = [
            r"(?:transferred\s+ETB|amount|paid|birr|ETB|total)\s*[:\-]?\s*([0-9,]+(?:\.[0-9]{1,2})?)",
            r"ETB\s*([0-9,]+(?:\.[0-9]{1,2})?)",
            r"([0-9,]+(?:\.[0-9]{1,2})?)\s*(?:ETB|Birr)",
            r"([0-9,]+(?:\.[0-9]{1,2})?)\s*ብር",
        ]

        for pattern in amount_patterns:
            match = re.search(pattern, text, re.I)
            if match:
                try:
                    amount = float(match.group(1).replace(",", ""))
                    break
                except ValueError:
                    pass

    if not reference:
        url_match = re.search(
            r"(?:transactioninfo\.ethiotelecom\.et/receipt/|/receipt/)([A-Z0-9\-]{3,50})",
            text,
            re.I
        )

        if url_match:
            reference = url_match.group(1).strip()

    if not reference:
        reference_patterns = [
            r"(?:transaction\s*(?:id|no|number|reference)?|reference|txn\s*id|receipt\s*no)\s*(?:number\s*)?(?:is\s*)?[:#\-]?\s*([A-Z0-9\-]{3,50})",
            r"(?:የግብይት\s*(?:ቁጥር|መለያ)|የደረሰኝ\s*ቁጥር)\s*[:#\-]?\s*([A-Z0-9\-]{3,50})",
        ]

        for pattern in reference_patterns:
            match = re.search(pattern, text, re.I)
            if match:
                reference = match.group(1).strip()
                break

    if amount is None or not reference:
        return None

    if not (MIN_DEPOSIT <= amount <= MAX_DEPOSIT):
        return None

    if len(reference) < 3 or len(reference) > 50:
        return None

    return round(amount, 2), reference


def record_provisional_deposit(conn, user_id, amount, reference, receipt):
    payer_phone = extract_payer_phone(receipt)

    cur = conn.execute(
        """INSERT INTO provisional_deposits(
               user_id,amount,payer_reference,receipt_text,status,payer_phone
           ) VALUES(?,?,?,?,'PROVISIONAL',?)""",
        (user_id, amount, reference, receipt, payer_phone)
    )

    deposit_id = cur.lastrowid

    add_ledger_entry(
        conn,
        user_id,
        amount,
        "PROVISIONAL_DEPOSIT",
        f"deposit_{deposit_id}"
    )

    return deposit_id, payer_phone


# ============================================================
# WEBSITE AND SYSTEM ENDPOINTS
# ============================================================

@app.get("/")
def home():
    response = send_from_directory(BASE_DIR, "index.html", conditional=True)
    response.headers["Cache-Control"] = "no-store, must-revalidate"
    return response


@app.get("/health")
def health():
    try:
        with db_read() as conn:
            conn.execute("SELECT 1")

        return jsonify(
            status="ok",
            service="Guder Bingo API",
            database="connected"
        )

    except Exception:
        log.exception("Health check failed")
        return jsonify(status="error", database="error"), 500


@app.get("/bingo_amharic_audio/<path:filename>")
def amharic_audio(filename):
    directory = os.path.join(BASE_DIR, "bingo_amharic_audio")

    if not os.path.isdir(directory):
        abort(404)

    response = send_from_directory(directory, filename, conditional=True)
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@app.get("/audio/<path:filename>")
def audio_alias(filename):
    for folder in (
        "bingo_amharic_audio",
        "audio",
        os.path.join("static", "audio")
    ):
        directory = os.path.join(BASE_DIR, folder)

        if (
            os.path.isdir(directory)
            and os.path.isfile(os.path.join(directory, filename))
        ):
            return send_from_directory(directory, filename, conditional=True)

    abort(404)


@app.get("/api/config")
def config():
    return jsonify(
        success=True,
        telebirr_phone=PAYMENT_PHONE,
        telebirr_color="green",
        telebirr_copyable=True,
        min_play_balance=MIN_PLAY_BALANCE,
        cartela_stake=CARTELA_STAKE,
        max_cartela_no=MAX_CARTELAS,
        selection_seconds=SELECTION_SECONDS,
        preparation_seconds=PREPARATION_SECONDS,
        winner_seconds=WINNER_SECONDS,
        number_call_interval=NUMBER_CALL_INTERVAL,
        deposit_verification="PROVISIONAL_CREDIT_MANAGER_REVIEW",
        deposit_credit="IMMEDIATE_PROVISIONAL",
        receipt_submission="TEXT_ONLY",
        chapa_enabled=False,
        manager_pin_required=True
    )


# ============================================================
# PLAYER PROFILE
# ============================================================

@app.post("/api/profile/phone")
def update_phone():
    user, error = require_user()
    if error:
        return error

    data = request.get_json(silent=True) or {}
    phone = normalize_phone(data.get("phone") or data.get("phone_number"))

    if not phone:
        return jsonify(success=False, error="Enter a valid phone number."), 400

    with db_transaction() as conn:
        save_user_phone(conn, user["user_id"], phone)

    return jsonify(success=True, phone=phone, phone_number=phone)


@app.post("/api/bot/phone")
def bot_update_phone():
    if not require_bot():
        return jsonify(success=False, error="Unauthorized bot request."), 401

    data = request.get_json(silent=True) or {}
    telegram_id = str(data.get("user_id", "")).strip()
    phone = normalize_phone(data.get("phone") or data.get("phone_number"))

    if not telegram_id.isdigit() or not phone:
        return jsonify(success=False, error="Invalid user or phone."), 400

    with db_transaction() as conn:
        conn.execute(
            """INSERT INTO users(telegram_id,first_name,username,phone_number)
               VALUES(?,?,?,?)
               ON CONFLICT(telegram_id) DO UPDATE SET
                   phone_number=excluded.phone_number""",
            (
                telegram_id,
                str(data.get("first_name", ""))[:100],
                str(data.get("username", ""))[:100],
                phone
            )
        )

    return jsonify(success=True, phone=phone)


# ============================================================
# PLAYER WALLET
# ============================================================

@app.get("/api/wallet")
def wallet():
    user, error = require_user()
    if error:
        return error

    with db_read() as conn:
        balance = balance_for(conn, user["user_id"])

        transactions = conn.execute(
            """SELECT txn_id,amount,txn_type,reference_id,created_at
               FROM ledger_transactions WHERE user_id=?
               ORDER BY created_at DESC LIMIT 50""",
            (user["user_id"],)
        ).fetchall()

        provisional_total = conn.execute(
            """SELECT COALESCE(SUM(amount),0) AS total
               FROM provisional_deposits
               WHERE user_id=? AND status='PROVISIONAL'""",
            (user["user_id"],)
        ).fetchone()["total"]

    can_play = balance >= MIN_PLAY_BALANCE

    return jsonify(
        success=True,
        balance=balance,
        available_balance=balance,
        phone_number=user.get("phone_number", ""),
        provisional_deposits=round(float(provisional_total), 2),
        transactions=[dict(row) for row in transactions],
        can_select_cartela=can_play,
        can_play=can_play,
        required_balance=MIN_PLAY_BALANCE
    )


# ============================================================
# PLAYER DEPOSIT
# ============================================================

@app.post("/api/deposit")
def player_deposit():
    user, error = require_user()
    if error:
        return error

    data = request.get_json(silent=True) or {}

    receipt = str(
        data.get("receipt", data.get("receipt_text", ""))
    ).strip()

    if len(receipt) < 5 or len(receipt) > 5000:
        return jsonify(
            success=False,
            error="Paste the complete TeleBirr receipt text. Images are not accepted."
        ), 400

    details = extract_receipt_details(
        receipt,
        data.get("amount"),
        data.get("payer_reference", data.get("reference"))
    )

    if not details:
        return jsonify(
            success=False,
            error="Could not identify the payment amount and transaction reference. Check the pasted receipt text."
        ), 400

    amount, reference = details

    try:
        with db_transaction() as conn:
            deposit_id, payer_phone = record_provisional_deposit(
                conn,
                user["user_id"],
                amount,
                reference,
                receipt
            )

            balance = balance_for(conn, user["user_id"])

    except sqlite3.IntegrityError:
        return jsonify(
            success=False,
            error="This transaction reference has already been submitted."
        ), 409

    log.info(
        "Provisional deposit credited: user=%s deposit=%s amount=%s",
        user["user_id"],
        deposit_id,
        amount
    )

    return jsonify(
        success=True,
        status="PROVISIONAL",
        amount=amount,
        reference=reference,
        deposit_id=deposit_id,
        balance=balance,
        available_balance=balance,
        can_play=balance >= MIN_PLAY_BALANCE,
        can_select_cartela=balance >= MIN_PLAY_BALANCE,
        required_balance=MIN_PLAY_BALANCE,
        deposit_credited=True,
        message="Your wallet has been credited provisionally. You can play now.",
        message_am="ገንዘቡ ወዲያውኑ ወደ ቦርሳዎ ተጨምሯል።",
    )


# ============================================================
# TELEGRAM BOT DEPOSIT
# ============================================================

@app.post("/api/bot/deposit")
def bot_deposit():
    if not require_bot():
        return jsonify(success=False, error="Unauthorized bot request."), 401

    data = request.get_json(silent=True) or {}

    telegram_id = str(data.get("user_id", "")).strip()
    receipt = str(
        data.get("receipt", data.get("receipt_text", ""))
    ).strip()

    if not telegram_id.isdigit():
        return jsonify(success=False, error="Invalid Telegram user."), 400

    if len(receipt) < 5 or len(receipt) > 5000:
        return jsonify(success=False, error="Receipt text is incomplete."), 400

    details = extract_receipt_details(
        receipt,
        data.get("amount"),
        data.get("payer_reference", data.get("reference"))
    )

    if not details:
        return jsonify(
            success=False,
            error="Could not identify payment amount and transaction reference."
        ), 400

    amount, reference = details

    try:
        with db_transaction() as conn:
            conn.execute(
                """INSERT INTO users(telegram_id,first_name,username)
                   VALUES(?,?,?)
                   ON CONFLICT(telegram_id) DO UPDATE SET
                       first_name=CASE
                           WHEN excluded.first_name!='' THEN excluded.first_name
                           ELSE users.first_name END,
                       username=CASE
                           WHEN excluded.username!='' THEN excluded.username
                           ELSE users.username END""",
                (
                    telegram_id,
                    str(data.get("first_name", ""))[:100],
                    str(data.get("username", ""))[:100]
                )
            )

            user = conn.execute(
                "SELECT * FROM users WHERE telegram_id=?",
                (telegram_id,)
            ).fetchone()

            deposit_id, payer_phone = record_provisional_deposit(
                conn,
                user["user_id"],
                amount,
                reference,
                receipt
            )

            balance = balance_for(conn, user["user_id"])

    except sqlite3.IntegrityError:
        return jsonify(
            success=False,
            error="This transaction reference has already been submitted."
        ), 409

    return jsonify(
        success=True,
        status="PROVISIONAL",
        amount=amount,
        reference=reference,
        deposit_id=deposit_id,
        balance=balance,
        available_balance=balance,
        can_play=balance >= MIN_PLAY_BALANCE,
        can_select_cartela=balance >= MIN_PLAY_BALANCE,
        required_balance=MIN_PLAY_BALANCE,
        deposit_credited=True,
        message="Deposit credited immediately. You can select a cartela and play."
    )


# ============================================================
# PLAYER DEPOSIT STATUS
# ============================================================

@app.get("/api/deposits/<int:deposit_id>")
def deposit_status(deposit_id):
    user, error = require_user()
    if error:
        return error

    with db_read() as conn:
        row = conn.execute(
            """SELECT deposit_id,amount,payer_reference,status,
                      created_at,reviewed_at
               FROM provisional_deposits
               WHERE deposit_id=? AND user_id=?""",
            (deposit_id, user["user_id"])
        ).fetchone()

        balance = balance_for(conn, user["user_id"])

    if not row:
        return jsonify(success=False, error="Deposit not found."), 404

    return jsonify(
        success=True,
        deposit=dict(row),
        balance=balance,
        available_balance=balance
    )


# ============================================================
# GAME STATE
# ============================================================

def _recent_winners(conn, limit=15, manager=False):
    rows = conn.execute(
        """SELECT gr.room_id,gr.cartela_no,gr.winning_pattern,
                  gr.prize_amount,gr.winner_phone,gr.created_at,
                  u.first_name,u.username
           FROM game_results gr
           JOIN users u ON u.user_id=gr.user_id
           ORDER BY gr.result_id DESC LIMIT ?""",
        (limit,)
    ).fetchall()

    winners = []

    for row in rows:
        name = (
            row["first_name"]
            or row["username"]
            or "Player"
        ).strip()

        item = {
            "room_id": row["room_id"],
            "session": row["room_id"],
            "winner_name": name,
            "winner": name,
            "cartela_no": row["cartela_no"],
            "cartela": row["cartela_no"],
            "winning_pattern": row["winning_pattern"],
            "date": row["created_at"],
            "created_at": row["created_at"]
        }

        if manager:
            item["winner_phone"] = row["winner_phone"]
            item["phone_number"] = row["winner_phone"]
            item["prize_amount"] = round(float(row["prize_amount"]), 2)

        winners.append(item)

    return winners


def _current_room(conn):
    return conn.execute(
        """SELECT * FROM game_rooms
           ORDER BY room_id DESC LIMIT 1"""
    ).fetchone()


@app.get("/api/game/state")
def game_state():
    user = authenticated_user()
    now = int(time.time())

    with db_read() as conn:
        room = _current_room(conn)

        if not room:
            return jsonify(
                success=True,
                room_id=None,
                game_status="WAITING",
                remaining_seconds=0,
                called_numbers=[],
                taken_cartelas=[],
                available_cartelas=list(range(1, MAX_CARTELAS + 1)),
                cartela=None,
                selections=[],
                winners=_recent_winners(conn),
                balance=balance_for(conn, user["user_id"]) if user else 0
            )

        rid = room["room_id"]
        status = room["status"]

        remaining = 0
        sel_end = row_get(room, "selection_ends_at")
        prep_end = row_get(room, "preparation_ends_at")

        if status in ("OPEN", "REGISTRATION") and sel_end:
            remaining = max(0, int(sel_end) - now)
        elif status == "PREPARATION" and prep_end:
            remaining = max(0, int(prep_end) - now)

        elif status == "COMPLETED" and room["completed_at"]:
            comp = conn.execute(
                """SELECT strftime('%s',completed_at) AS t
                   FROM game_rooms WHERE room_id=?""",
                (rid,)
            ).fetchone()

            if comp and comp["t"]:
                remaining = max(
                    0,
                    WINNER_SECONDS - (now - int(comp["t"]))
                )

        called_numbers = [
            int(row["number"])
            for row in conn.execute(
                """SELECT number FROM called_numbers
                   WHERE room_id=? ORDER BY call_id ASC""",
                (rid,)
            ).fetchall()
        ]

        selections_rows = conn.execute(
            """SELECT c.cartela_no,c.user_id,c.numbers_json,
                      u.first_name,u.username
               FROM cartelas c JOIN users u ON u.user_id=c.user_id
               WHERE c.room_id=? ORDER BY c.cartela_no""",
            (rid,)
        ).fetchall()

        taken = [int(row["cartela_no"]) for row in selections_rows]
        taken_set = set(taken)

        available = [
            number for number in range(1, MAX_CARTELAS + 1)
            if number not in taken_set
        ]

        selections = []
        my_card = None

        for row in selections_rows:
            try:
                matrix = json.loads(row["numbers_json"])
            except Exception:
                matrix = []

            selections.append({
                "cartela_no": int(row["cartela_no"]),
                "player_name": (
                    row["first_name"]
                    or row["username"]
                    or "Player"
                ),
                "numbers": matrix
            })

            if user and int(row["user_id"]) == int(user["user_id"]):
                my_card = {
                    "cartela_no": int(row["cartela_no"]),
                    "numbers": matrix
                }

        players_count = len({
            int(row["user_id"]) for row in selections_rows
        })

        balance = (
            balance_for(conn, user["user_id"])
            if user else 0
        )

        winner_name = ""

        winner_uid = row_get(room, "winner_user_id")

        if winner_uid:
            winner = conn.execute(
                "SELECT first_name,username FROM users WHERE user_id=?",
                (winner_uid,)
            ).fetchone()

            if winner:
                winner_name = (
                    winner["first_name"]
                    or winner["username"]
                    or "Player"
                )

        return jsonify(
            success=True,
            room_id=rid,
            game_id=f"{rid}_GUDER",
            game_status=status,
            remaining_seconds=remaining,
            called_numbers=called_numbers,
            called_count=len(called_numbers),
            taken_cartelas=taken,
            available_cartelas=available,
            players_count=players_count,
            stake=CARTELA_STAKE,
            cartela=my_card,
            selections=selections,
            winners=_recent_winners(conn),
            balance=balance,
            room={
                "room_id": rid,
                "status": status,
                "winner_name": winner_name,
                "winner_cartela": row_get(room, "winner_cartela")
            }
        )


# ============================================================
# CARTELA SELECTION
# ============================================================

@app.post("/api/cartela/select")
def select_cartela():
    user, error = require_user()
    if error:
        return error

    data = request.get_json(silent=True) or {}

    try:
        cartela_no = int(
            data.get("cartela_no", data.get("cartela_number"))
        )
    except (TypeError, ValueError):
        return jsonify(success=False, error="Invalid cartela number."), 400

    if not 1 <= cartela_no <= MAX_CARTELAS:
        return jsonify(success=False, error="Cartela number must be 1–800."), 400

    with db_transaction() as conn:
        room = conn.execute(
            """SELECT * FROM game_rooms
               WHERE status IN ('OPEN','REGISTRATION')
               ORDER BY room_id DESC LIMIT 1"""
        ).fetchone()

        if not room:
            return jsonify(
                success=False,
                error="Cartela selection is closed."
            ), 400

        rid = room["room_id"]

        if (
            room["selection_ends_at"]
            and int(time.time()) >= int(room["selection_ends_at"])
        ):
            return jsonify(
                success=False,
                error="Cartela selection time has ended."
            ), 400

        existing = conn.execute(
            """SELECT cartela_no FROM cartelas
               WHERE room_id=? AND user_id=?""",
            (rid, user["user_id"])
        ).fetchone()

        if existing:
            return jsonify(
                success=False,
                error="You have already selected a cartela."
            ), 409

        balance = balance_for(conn, user["user_id"])

        if balance < max(CARTELA_STAKE, MIN_PLAY_BALANCE):
            return jsonify(
                success=False,
                error=f"Insufficient balance. At least {CARTELA_STAKE:.2f} ETB is required."
            ), 400

        matrix = generate_cartela(rid, cartela_no)

        try:
            conn.execute(
                """INSERT INTO cartelas(
                       room_id,cartela_no,user_id,numbers_json
                   ) VALUES(?,?,?,?)""",
                (rid, cartela_no, user["user_id"], json.dumps(matrix))
            )
        except sqlite3.IntegrityError:
            return jsonify(
                success=False,
                error="This cartela has already been taken."
            ), 409

        add_ledger_entry(
            conn,
            user["user_id"],
            -CARTELA_STAKE,
            "CARTELA_STAKE",
            f"room_{rid}_cartela_{cartela_no}_user_{user['user_id']}"
        )

        new_balance = balance_for(conn, user["user_id"])

    return jsonify(
        success=True,
        cartela_no=cartela_no,
        balance=new_balance,
        message=f"Cartela #{cartela_no} selected successfully."
    )


# ============================================================
# BINGO CLAIM
# ============================================================

@app.post("/api/game/claim")
def claim_bingo():
    user, error = require_user()
    if error:
        return error

    data = request.get_json(silent=True) or {}

    with db_transaction() as conn:
        room = conn.execute(
            """SELECT * FROM game_rooms
               WHERE status='PLAYING'
               ORDER BY room_id DESC LIMIT 1"""
        ).fetchone()

        if not room:
            return jsonify(success=False, error="No active game round."), 400

        rid = room["room_id"]

        if room["winner_user_id"]:
            return jsonify(
                success=False,
                error="This round already has a winner."
            ), 409

        card = conn.execute(
            """SELECT * FROM cartelas
               WHERE room_id=? AND user_id=?""",
            (rid, user["user_id"])
        ).fetchone()

        if not card:
            return jsonify(
                success=False,
                error="You do not have a cartela in this round."
            ), 400

        raw_no = data.get("cartela_no")

        if raw_no is not None:
            try:
                if int(raw_no) != int(card["cartela_no"]):
                    return jsonify(
                        success=False,
                        error="Cartela mismatch."
                    ), 400
            except (TypeError, ValueError):
                return jsonify(success=False, error="Invalid cartela number."), 400

        matrix = json.loads(card["numbers_json"])

        called = [
            int(row["number"])
            for row in conn.execute(
                "SELECT number FROM called_numbers WHERE room_id=?",
                (rid,)
            ).fetchall()
        ]

        patterns = winning_patterns(matrix, called)

        if not patterns:
            return jsonify(
                success=False,
                error="No complete winning line yet."
            ), 400

        players_count = conn.execute(
            """SELECT COUNT(DISTINCT user_id) AS n
               FROM cartelas WHERE room_id=?""",
            (rid,)
        ).fetchone()["n"]

        prize = round(
            float(players_count) * CARTELA_STAKE * PRIZE_RATE,
            2
        )

        winner = conn.execute(
            "SELECT phone_number FROM users WHERE user_id=?",
            (user["user_id"],)
        ).fetchone()

        winner_phone = normalize_phone(
            row_get(winner, "phone_number")
        )

        conn.execute(
            """UPDATE game_rooms
               SET status='COMPLETED',winner_user_id=?,
                   winner_cartela=?,prize_amount=?,
                   completed_at=CURRENT_TIMESTAMP
               WHERE room_id=?""",
            (
                user["user_id"],
                card["cartela_no"],
                prize,
                rid
            )
        )

        conn.execute(
            """INSERT OR IGNORE INTO game_results(
                   room_id,user_id,cartela_no,winning_pattern,
                   prize_amount,winner_phone
               ) VALUES(?,?,?,?,?,?)""",
            (
                rid,
                user["user_id"],
                card["cartela_no"],
                ", ".join(patterns),
                prize,
                winner_phone
            )
        )

        if prize > 0:
            add_ledger_entry(
                conn,
                user["user_id"],
                prize,
                "BINGO_PRIZE",
                f"room_{rid}_user_{user['user_id']}"
            )

    return jsonify(
        success=True,
        prize_amount=prize,
        phone_number=winner_phone,
        patterns=patterns,
        message="BINGO! You won!"
    )


# ============================================================
# PUBLIC GAME HISTORY
# ============================================================

@app.get("/api/game/history")
def game_history():
    with db_read() as conn:
        winners = _recent_winners(conn, limit=30)

    return jsonify(
        success=True,
        history=winners,
        winners=winners
    )


# ============================================================
# MANAGER: OVERVIEW
# ============================================================

@app.get("/api/manager/overview")
def manager_overview():
    if not require_manager():
        return jsonify(success=False, error="Invalid manager PIN."), 401

    with db_read() as conn:
        players_count = conn.execute(
            "SELECT COUNT(*) AS n FROM users"
        ).fetchone()["n"]

        deposits_row = conn.execute(
            """SELECT COUNT(*) AS cnt,COALESCE(SUM(amount),0) AS total
               FROM provisional_deposits"""
        ).fetchone()

        winners_count = conn.execute(
            "SELECT COUNT(*) AS n FROM game_results"
        ).fetchone()["n"]

        total_balance = conn.execute(
            "SELECT COALESCE(SUM(amount),0) AS total FROM ledger_transactions"
        ).fetchone()["total"]

        room = _current_room(conn)

        players = [
            dict(row)
            for row in conn.execute(
                """SELECT u.user_id,u.telegram_id,u.first_name,
                          u.username,u.phone_number,
                          COALESCE(SUM(lt.amount),0) AS balance
                   FROM users u
                   LEFT JOIN ledger_transactions lt ON lt.user_id=u.user_id
                   GROUP BY u.user_id
                   ORDER BY u.user_id DESC LIMIT 100"""
            ).fetchall()
        ]

        deposits = [
            dict(row)
            for row in conn.execute(
                """SELECT pd.deposit_id,pd.user_id,pd.amount,
                          pd.payer_reference,pd.status,pd.admin_note,
                          pd.payer_phone,pd.receipt_text,pd.created_at,
                          pd.reviewed_at,pd.reviewed_by,
                          u.telegram_id,u.first_name,u.username,
                          u.phone_number AS player_phone
                   FROM provisional_deposits pd
                   JOIN users u ON u.user_id=pd.user_id
                   ORDER BY pd.deposit_id DESC LIMIT 100"""
            ).fetchall()
        ]

        rooms = [
            dict(row)
            for row in conn.execute(
                """SELECT gr.room_id,gr.status,gr.created_at,
                          gr.winner_user_id,gr.winner_cartela,
                          gr.prize_amount,
                          (SELECT COUNT(*) FROM cartelas c
                           WHERE c.room_id=gr.room_id) AS selections,
                          (SELECT COUNT(*) FROM called_numbers cn
                           WHERE cn.room_id=gr.room_id) AS called_count
                   FROM game_rooms gr
                   ORDER BY gr.room_id DESC LIMIT 50"""
            ).fetchall()
        ]

        transactions = [
            dict(row)
            for row in conn.execute(
                """SELECT lt.txn_id,lt.txn_type,lt.amount,
                          lt.reference_id,lt.created_at,
                          u.telegram_id,u.first_name,u.phone_number
                   FROM ledger_transactions lt
                   JOIN users u ON u.user_id=lt.user_id
                   ORDER BY lt.created_at DESC LIMIT 100"""
            ).fetchall()
        ]

        return jsonify(
            success=True,
            stats={
                "players": players_count,
                "deposits": deposits_row["cnt"],
                "winners": winners_count,
                "total_deposits": round(float(deposits_row["total"]), 2),
                "total_balance": round(float(total_balance), 2)
            },
            room=dict(room) if room else None,
            players=players,
            deposits=deposits,
            winners=_recent_winners(conn, 100, manager=True),
            rooms=rooms,
            transactions=transactions,
            system={
                "stake_etb": CARTELA_STAKE,
                "max_cartelas": MAX_CARTELAS,
                "selection_seconds": SELECTION_SECONDS,
                "call_interval_seconds": NUMBER_CALL_INTERVAL
            }
        )


# ============================================================
# MANAGER: EDIT PAYER PHONE
# ============================================================

@app.post("/api/manager/deposits/<int:deposit_id>/payer-phone")
def manager_edit_payer_phone(deposit_id):
    if not require_manager():
        return jsonify(success=False, error="Invalid manager PIN."), 401

    data = request.get_json(silent=True) or {}
    phone = normalize_phone(data.get("payer_phone", ""))

    if not phone:
        return jsonify(success=False, error="Invalid payer phone number."), 400

    with db_transaction() as conn:
        cur = conn.execute(
            """UPDATE provisional_deposits
               SET payer_phone=? WHERE deposit_id=?""",
            (phone, deposit_id)
        )

        if cur.rowcount == 0:
            return jsonify(success=False, error="Deposit not found."), 404

    return jsonify(success=True, payer_phone=phone)


# ============================================================
# MANAGER: VERIFY DEPOSIT
# ============================================================

@app.post("/api/manager/deposits/<int:deposit_id>/verify")
def manager_verify_deposit(deposit_id):
    if not require_manager():
        return jsonify(success=False, error="Invalid manager PIN."), 401

    data = request.get_json(silent=True) or {}
    note = str(data.get("note", "Verified by manager"))[:500]

    with db_transaction() as conn:
        deposit = conn.execute(
            """SELECT * FROM provisional_deposits
               WHERE deposit_id=?""",
            (deposit_id,)
        ).fetchone()

        if not deposit:
            return jsonify(success=False, error="Deposit not found."), 404

        if deposit["status"] == "REVERSED":
            return jsonify(
                success=False,
                error="A reversed deposit cannot be verified."
            ), 409

        conn.execute(
            """UPDATE provisional_deposits
               SET status='VERIFIED',admin_note=?,
                   reviewed_at=CURRENT_TIMESTAMP,reviewed_by='MANAGER'
               WHERE deposit_id=?""",
            (note, deposit_id)
        )

    return jsonify(success=True, status="VERIFIED")


# ============================================================
# MANAGER: REJECT / REVERSE DEPOSIT
# ============================================================

@app.post("/api/manager/deposits/<int:deposit_id>/reject")
@app.post("/api/manager/deposits/<int:deposit_id>/reverse")
def manager_reverse_deposit(deposit_id):
    if not require_manager():
        return jsonify(success=False, error="Invalid manager PIN."), 401

    data = request.get_json(silent=True) or {}
    note = str(data.get("note", "Deposit rejected by manager"))[:500]

    with db_transaction() as conn:
        deposit = conn.execute(
            """SELECT * FROM provisional_deposits
               WHERE deposit_id=?""",
            (deposit_id,)
        ).fetchone()

        if not deposit:
            return jsonify(success=False, error="Deposit not found."), 404

        if deposit["status"] == "REVERSED":
            return jsonify(
                success=False,
                error="This deposit has already been reversed."
            ), 409

        if deposit["status"] == "VERIFIED":
            return jsonify(
                success=False,
                error="A verified deposit cannot be reversed through this action."
            ), 409

        add_ledger_entry(
            conn,
            deposit["user_id"],
            -float(deposit["amount"]),
            "DEPOSIT_REVERSAL",
            f"deposit_{deposit_id}"
        )

        conn.execute(
            """UPDATE provisional_deposits
               SET status='REVERSED',admin_note=?,
                   reviewed_at=CURRENT_TIMESTAMP,reviewed_by='MANAGER'
               WHERE deposit_id=?""",
            (note, deposit_id)
        )

        new_balance = balance_for(conn, deposit["user_id"])

    return jsonify(
        success=True,
        status="REVERSED",
        balance=new_balance,
        message="Deposit reversed and wallet adjusted."
    )


# ============================================================
# START SERVER
# ============================================================

if __name__ == "__main__":
    init_db()
    start_game_engine()

    port = int(os.environ.get("PORT", "5000"))

    app.run(
        host="0.0.0.0",
        port=port,
        debug=(APP_ENV == "development")
    )
