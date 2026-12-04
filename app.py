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

PRIZE_RATE = float(os.environ.get("PRIZE_RATE", "1.0"))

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
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                reviewed_at TEXT,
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
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(room_id) REFERENCES game_rooms(room_id),
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            )""",
        ]

        for sql in statements:
            conn.execute(sql)

        add_column_if_missing(
            conn,
            "game_rooms",
            "prize_amount",
            "REAL NOT NULL DEFAULT 0"
        )

        add_column_if_missing(
            conn,
            "game_results",
            "prize_amount",
            "REAL NOT NULL DEFAULT 0"
        )

        add_column_if_missing(
            conn,
            "users",
            "phone_number",
            "TEXT NOT NULL DEFAULT ''"
        )

        latest = conn.execute(
            """SELECT room_id,status
               FROM game_rooms
               ORDER BY room_id DESC LIMIT 1"""
        ).fetchone()

        if not latest:
            conn.execute(
                """INSERT INTO game_rooms(status,selection_ends_at)
                   VALUES('OPEN',?)""",
                (int(time.time()) + SELECTION_SECONDS,)
            )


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
                error_am="የቴሌግራም ማረጋገጫ አልተሳካም። ጨዋታውን ከቴሌግራም ቦት ይክፈቱ።",
            ),
            401,
        )

    return user, None


# ============================================================
# WALLET AND GAME HELPERS
# ============================================================

def balance_for(conn, user_id):
    row = conn.execute(
        """SELECT COALESCE(SUM(amount),0) AS balance
           FROM ledger_transactions
           WHERE user_id=?""",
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
            reference_id,
        )
    )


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


def winning_patterns(matrix, called):
    called = {int(n) for n in called}

    lines = [matrix[row] for row in range(5)]

    lines += [
        [matrix[row][col] for row in range(5)]
        for col in range(5)
    ]

    lines += [
        [matrix[i][i] for i in range(5)],
        [matrix[i][4 - i] for i in range(5)],
    ]

    patterns = []

    for i, line in enumerate(lines):
        if all(
            str(value).upper() == "FREE" or int(value) in called
            for value in line
        ):
            patterns.append(f"line_{i + 1}")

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
               WHERE status IN (
                   'OPEN','REGISTRATION','PREPARATION','PLAYING'
               )
               ORDER BY room_id DESC LIMIT 1"""
        ).fetchone()

        if not room:
            latest = conn.execute(
                """SELECT * FROM game_rooms
                   ORDER BY room_id DESC LIMIT 1"""
            ).fetchone()

            if not latest or latest["status"] == "CANCELLED":
                create_next_room(conn)
                return

            if latest["status"] == "COMPLETED":
                completed = conn.execute(
                    """SELECT strftime('%s',completed_at) AS t
                       FROM game_rooms WHERE room_id=?""",
                    (latest["room_id"],)
                ).fetchone()

                if (
                    completed
                    and completed["t"]
                    and now - int(completed["t"]) >= WINNER_SECONDS
                ):
                    create_next_room(conn)

            return

        rid = room["room_id"]
        status = room["status"]

        if status in ("OPEN", "REGISTRATION"):
            end = room["selection_ends_at"]

            if not end:
                conn.execute(
                    """UPDATE game_rooms
                       SET selection_ends_at=?
                       WHERE room_id=?""",
                    (now + SELECTION_SECONDS, rid)
                )

            elif now >= int(end):
                count = conn.execute(
                    """SELECT COUNT(*) AS n
                       FROM cartelas WHERE room_id=?""",
                    (rid,)
                ).fetchone()["n"]

                if count == 0:
                    conn.execute(
                        """UPDATE game_rooms
                           SET status='CANCELLED',
                               completed_at=CURRENT_TIMESTAMP
                           WHERE room_id=?""",
                        (rid,)
                    )

                else:
                    conn.execute(
                        """UPDATE game_rooms
                           SET status='PREPARATION',
                               preparation_ends_at=?
                           WHERE room_id=?""",
                        (now + PREPARATION_SECONDS, rid)
                    )

        elif status == "PREPARATION":
            if (
                room["preparation_ends_at"]
                and now >= int(room["preparation_ends_at"])
            ):
                conn.execute(
                    """UPDATE game_rooms
                       SET status='PLAYING'
                       WHERE room_id=?""",
                    (rid,)
                )

        elif status == "PLAYING":
            last = conn.execute(
                """SELECT strftime('%s',called_at) AS t
                   FROM called_numbers
                   WHERE room_id=?
                   ORDER BY call_id DESC LIMIT 1""",
                (rid,)
            ).fetchone()

            last_time = int(last["t"]) if last and last["t"] else 0

            if now - last_time >= NUMBER_CALL_INTERVAL:
                called = {
                    row["number"]
                    for row in conn.execute(
                        """SELECT number FROM called_numbers
                           WHERE room_id=?""",
                        (rid,)
                    ).fetchall()
                }

                remaining = [
                    n for n in range(1, 76)
                    if n not in called
                ]

                if remaining:
                    conn.execute(
                        """INSERT INTO called_numbers(room_id,number)
                           VALUES(?,?)""",
                        (rid, random.choice(remaining))
                    )

                else:
                    conn.execute(
                        """UPDATE game_rooms
                           SET status='COMPLETED',
                               completed_at=CURRENT_TIMESTAMP
                           WHERE room_id=?""",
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
# WEBSITE, AUDIO, HEALTH AND CONFIG
# ============================================================

@app.get("/")
def home():
    return send_from_directory(
        BASE_DIR,
        "index.html",
        conditional=True
    )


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

        return jsonify(
            status="error",
            service="Guder Bingo API",
            database="error"
        ), 500


@app.get("/bingo_amharic_audio/<path:filename>")
def amharic_audio(filename):
    directory = os.path.join(BASE_DIR, "bingo_amharic_audio")

    if not os.path.isdir(directory):
        abort(404)

    response = send_from_directory(
        directory,
        filename,
        conditional=True
    )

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
            return send_from_directory(
                directory,
                filename,
                conditional=True
            )

    abort(404)


@app.get("/api/config")
def config():
    return jsonify(
        success=True,
        status="success",
        telebirr_phone=PAYMENT_PHONE,
        min_play_balance=MIN_PLAY_BALANCE,
        cartela_stake=CARTELA_STAKE,
        max_cartela_no=MAX_CARTELAS,
        selection_seconds=SELECTION_SECONDS,
        preparation_seconds=PREPARATION_SECONDS,
        winner_seconds=WINNER_SECONDS,
        number_call_interval=NUMBER_CALL_INTERVAL,
        deposit_verification="INSTANT_AUTOMATIC_NO_MANAGER_WAIT",
        deposit_credit="IMMEDIATE",
        chapa_enabled=False,
        manager_pin_required=True,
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

    phone = re.sub(
        r"[\s\-]",
        "",
        str(data.get("phone", ""))
    )

    if not re.fullmatch(r"\+?[0-9]{9,15}", phone):
        return jsonify(
            success=False,
            error="Enter a valid phone number."
        ), 400

    with db_transaction() as conn:
        conn.execute(
            """UPDATE users SET phone_number=?
               WHERE user_id=?""",
            (phone, user["user_id"])
        )

    return jsonify(
        success=True,
        phone=phone,
        message="Phone number saved."
    )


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
               FROM ledger_transactions
               WHERE user_id=?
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
        status="success",
        balance=balance,
        available_balance=balance,
        provisional_deposits=round(float(provisional_total), 2),
        transactions=[dict(row) for row in transactions],
        can_select_cartela=can_play,
        can_play=can_play,
        required_balance=MIN_PLAY_BALANCE,
    )


# ============================================================
# DEPOSIT RECEIPT PROCESSING
# ============================================================

def extract_receipt_details(
    receipt,
    supplied_amount=None,
    supplied_reference=None
):
    amount = None
    reference = str(supplied_reference or "").strip()

    if supplied_amount not in (None, ""):
        try:
            amount = float(
                str(supplied_amount).replace(",", "").strip()
            )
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
            match = re.search(pattern, receipt, re.I)
            if match:
                try:
                    amount = float(
                        match.group(1).replace(",", "")
                    )
                    break
                except ValueError:
                    pass

    if not reference:
        # Support Telebirr / 127 receipts including URLs like /receipt/DJ79J1GOCH and transaction numbers
        url_receipt_match = re.search(
            r"(?:transactioninfo\.ethiotelecom\.et/receipt/|/receipt/)([A-Z0-9\-]{3,50})",
            receipt,
            re.I
        )
        if url_receipt_match:
            reference = url_receipt_match.group(1).strip()

    if not reference:
        reference_patterns = [
            r"(?:transaction\s*(?:id|no|number|reference)?|reference|txn\s*id|receipt\s*no)\s*(?:number\s*)?(?:is\s*)?[:#\-]?\s*([A-Z0-9\-]{3,50})",
            r"(?:የግብይት\s*(?:ቁጥር|መለያ)|የደረሰኝ\s*ቁጥር)\s*[:#\-]?\s*([A-Z0-9\-]{3,50})",
        ]

        for pattern in reference_patterns:
            match = re.search(pattern, receipt, re.I)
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


def record_provisional_deposit(
    conn,
    user_id,
    amount,
    reference,
    receipt
):
    """
    Atomically records the receipt and immediately credits
    the player's wallet without requiring manual manager approval.
    """
    cur = conn.execute(
        """INSERT INTO provisional_deposits(
               user_id,amount,payer_reference,receipt_text,status
           ) VALUES(?,?,?,?,'PROVISIONAL')""",
        (user_id, amount, reference, receipt)
    )

    deposit_id = cur.lastrowid

    add_ledger_entry(
        conn,
        user_id,
        amount,
        "PROVISIONAL_DEPOSIT",
        f"deposit_{deposit_id}"
    )

    return deposit_id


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
        data.get(
            "receipt",
            data.get("receipt_text", "")
        )
    ).strip()

    details = extract_receipt_details(
        receipt,
        data.get("amount"),
        data.get(
            "payer_reference",
            data.get("reference")
        )
    )

    if len(receipt) < 5 or len(receipt) > 5000 or not details:
        return jsonify(
            success=False,
            error="Submit the receipt text, amount and transaction reference.",
            error_am="የደረሰኙን ጽሑፍ፣ መጠን እና የግብይት ቁጥር ያስገቡ።",
        ), 400

    amount, reference = details

    try:
        with db_transaction() as conn:

            deposit_id = record_provisional_deposit(
                conn,
                user["user_id"],
                amount,
                reference,
                receipt
            )

            balance = balance_for(
                conn,
                user["user_id"]
            )

    except sqlite3.IntegrityError:
        return jsonify(
            success=False,
            error="This transaction reference has already been submitted.",
            error_am="ይህ የግብይት ቁጥር ከዚህ በፊት ተመዝግቧል።"
        ), 409

    log.info(
        "Deposit immediately credited: user_id=%s amount=%s deposit_id=%s",
        user["user_id"],
        amount,
        deposit_id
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
        balance_message="Wallet credited immediately.",
        message="Deposit credited to your wallet. You can select a cartela now.",
        message_am="ገንዘቡ ወዲያውኑ ወደ ቦርሳዎ ተጨምሯል። አሁን ካርቴላ መምረጥ ይችላሉ።",
    )


# ============================================================
# BOT DEPOSIT
# ============================================================

@app.post("/api/bot/deposit")
def bot_deposit():
    supplied = request.headers.get("X-Bot-Secret", "")

    if not BOT_API_SECRET or not hmac.compare_digest(
        supplied,
        BOT_API_SECRET
    ):
        return jsonify(
            success=False,
            error="Unauthorized bot request."
        ), 401

    data = request.get_json(silent=True) or {}

    telegram_id = str(
        data.get("user_id", "")
    ).strip()

    receipt = str(
        data.get("receipt", data.get("receipt_text", ""))
    ).strip()

    if not telegram_id.isdigit():
        return jsonify(
            success=False,
            error="Invalid Telegram user."
        ), 400

    if len(receipt) < 5 or len(receipt) > 5000:
        return jsonify(
            success=False,
            error="Receipt text is incomplete."
        ), 400

    details = extract_receipt_details(
        receipt,
        data.get("amount"),
        data.get(
            "payer_reference",
            data.get("reference")
        )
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
                       first_name=excluded.first_name,
                       username=excluded.username""",
                (
                    telegram_id,
                    str(data.get("first_name", ""))[:100],
                    str(data.get("username", ""))[:100],
                )
            )

            user = conn.execute(
                """SELECT * FROM users
                   WHERE telegram_id=?""",
                (telegram_id,)
            ).fetchone()

            deposit_id = record_provisional_deposit(
                conn,
                user["user_id"],
                amount,
                reference,
                receipt
            )

            balance = balance_for(
                conn,
                user["user_id"]
            )

    except sqlite3.IntegrityError:
        return jsonify(
            success=False,
            error="This transaction reference has already been submitted."
        ), 409

    log.info(
        "Bot deposit immediately credited: telegram_id=%s amount=%s deposit_id=%s",
        telegram_id,
        amount,
        deposit_id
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
        message="Deposit credited immediately. Player can select a cartela and play.",
        message_am="ገንዘቡ ወዲያውኑ ተጨምሯል። ተጫዋቹ ካርቴላ መርጦ መጫወት ይችላል።",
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
            """SELECT deposit_id,amount,payer_reference,status,admin_note,
                      created_at,reviewed_at
               FROM provisional_deposits
               WHERE deposit_id=? AND user_id=?""",
            (deposit_id, user["user_id"])
        ).fetchone()

        balance = balance_for(
            conn,
            user["user_id"]
        )

    if not row:
        return jsonify(
            success=False,
            error="Deposit not found."
        ), 404

    return jsonify(
        success=True,
        status="success",
        deposit=dict(row),
        balance=balance,
        available_balance=balance,
        can_play=balance >= MIN_PLAY_BALANCE,
    )


# ============================================================
# MANAGER AUTHENTICATION
# ============================================================

def manager_authorized():
    supplied = request.headers.get(
        "X-Manager-PIN",
        request.headers.get("X-Admin-Pin", "")
    )

    return bool(ADMIN_PIN) and hmac.compare_digest(
        supplied,
        ADMIN_PIN
    )


def manager_guard():
    if not ADMIN_PIN:
        return jsonify(
            success=False,
            status="error",
            error="Manager access is not configured. Set ADMIN_PIN in the hosting environment.",
            error_am="የአስተዳዳሪ ፒን አልተዘጋጀም። በHosting Environment ውስጥ ADMIN_PIN ያስገቡ።",
        ), 503

    if not manager_authorized():
        return jsonify(
            success=False,
            status="error",
            error="Unauthorized manager PIN.",
            error_am="የተሳሳተ የአስተዳዳሪ ፒን።",
        ), 401

    return None


# ============================================================
# GAME STATE, CARTELA SELECTION, CLAIM AND HISTORY
# ============================================================

def current_room_record(conn):
    room = conn.execute(
        """SELECT * FROM game_rooms
           WHERE status IN ('OPEN','REGISTRATION','PREPARATION','PLAYING')
           ORDER BY room_id DESC LIMIT 1"""
    ).fetchone()

    if not room:
        room = conn.execute(
            "SELECT * FROM game_rooms ORDER BY room_id DESC LIMIT 1"
        ).fetchone()

    return room


@app.get("/api/game/state")
def game_state():
    user = authenticated_user()
    now = int(time.time())

    with db_transaction() as conn:
        room = current_room_record(conn)
        if not room:
            create_next_room(conn)
            room = current_room_record(conn)

        rid = room["room_id"]
        raw_status = room["status"]

        if raw_status in ("OPEN", "REGISTRATION"):
            ui_status = "OPEN"
            remaining = max(0, int(room["selection_ends_at"] or now) - now)
        elif raw_status == "PREPARATION":
            ui_status = "PREPARING"
            remaining = max(0, int(room["preparation_ends_at"] or now) - now)
        elif raw_status == "PLAYING":
            ui_status = "PLAYING"
            remaining = 0
        elif raw_status == "COMPLETED":
            ui_status = "COMPLETED"
            completed_row = conn.execute(
                "SELECT strftime('%s', completed_at) AS t FROM game_rooms WHERE room_id=?",
                (rid,)
            ).fetchone()
            comp_t = int(completed_row["t"]) if completed_row and completed_row["t"] else now
            remaining = max(0, WINNER_SECONDS - (now - comp_t))
        else:
            ui_status = raw_status
            remaining = 0

        taken_rows = conn.execute(
            "SELECT cartela_no, user_id, numbers_json FROM cartelas WHERE room_id=?",
            (rid,)
        ).fetchall()

        taken_cartelas = sorted(int(r["cartela_no"]) for r in taken_rows)
        taken_set = set(taken_cartelas)
        available_cartelas = [n for n in range(1, MAX_CARTELAS + 1) if n not in taken_set]

        my_card = None
        selections = []
        for r in taken_rows:
            matrix = json.loads(r["numbers_json"])
            selections.append({
                "cartela_no": int(r["cartela_no"]),
                "user_id": r["user_id"],
                "numbers": matrix,
            })
            if user and int(r["user_id"]) == int(user["user_id"]):
                my_card = {
                    "cartela_no": int(r["cartela_no"]),
                    "numbers": matrix,
                }

        called_numbers = [
            int(r["number"])
            for r in conn.execute(
                "SELECT number FROM called_numbers WHERE room_id=? ORDER BY call_id ASC",
                (rid,)
            ).fetchall()
        ]

        winners_rows = conn.execute(
            """SELECT gr.room_id, gr.cartela_no, gr.winning_pattern, gr.prize_amount,
                      gr.created_at, u.first_name, u.username
               FROM game_results gr
               JOIN users u ON u.user_id = gr.user_id
               ORDER BY gr.result_id DESC LIMIT 10"""
        ).fetchall()

        winners = [
            {
                "room_id": w["room_id"],
                "cartela_no": w["cartela_no"],
                "winning_pattern": w["winning_pattern"],
                "prize_amount": w["prize_amount"],
                "created_at": w["created_at"],
                "winner_name": w["first_name"] or w["username"] or "Player",
            }
            for w in winners_rows
        ]

        user_balance = balance_for(conn, user["user_id"]) if user else 0.0

    return jsonify(
        success=True,
        status="success",
        room_id=rid,
        game_status=ui_status,
        remaining_seconds=remaining,
        taken_cartelas=taken_cartelas,
        available_cartelas=available_cartelas,
        cartela=my_card,
        selections=selections,
        called_numbers=called_numbers,
        winners=winners,
        spectator_allowed=True,
        balance=user_balance,
        can_play=user_balance >= MIN_PLAY_BALANCE,
        required_balance=MIN_PLAY_BALANCE,
    )


@app.post("/api/cartela/select")
def select_cartela():
    user, error = require_user()
    if error:
        return error

    data = request.get_json(silent=True) or {}
    cartela_val = data.get("cartela_no", data.get("cartela_number"))

    try:
        cartela_no = int(cartela_val)
    except (TypeError, ValueError):
        return jsonify(
            success=False,
            error="Invalid cartela number.",
            error_am="የተሳሳተ የካርቴላ ቁጥር።",
        ), 400

    if not (1 <= cartela_no <= MAX_CARTELAS):
        return jsonify(
            success=False,
            error=f"Cartela must be between 1 and {MAX_CARTELAS}.",
            error_am=f"የካርቴላ ቁጥር ከ1 እስከ {MAX_CARTELAS} መሆን አለበት።",
        ), 400

    with db_transaction() as conn:
        room = current_room_record(conn)
        if not room or room["status"] not in ("OPEN", "REGISTRATION"):
            return jsonify(
                success=False,
                error="Cartela selection is closed for this round.",
                error_am="የዚህ ዙር የካርቴላ ምርጫ ተዘግቷል።",
            ), 400

        rid = room["room_id"]
        current_bal = balance_for(conn, user["user_id"])

        if current_bal < CARTELA_STAKE:
            return jsonify(
                success=False,
                error=f"Insufficient balance. Minimum {CARTELA_STAKE:.2f} ETB required.",
                error_am=f"በቂ ሂሳብ የለዎትም። ቢያንስ {CARTELA_STAKE:.2f} ብር ያስፈልጋል።",
                balance=current_bal,
            ), 400

        existing_mine = conn.execute(
            "SELECT cartela_no FROM cartelas WHERE room_id=? AND user_id=?",
            (rid, user["user_id"])
        ).fetchone()

        if existing_mine:
            return jsonify(
                success=False,
                error=f"You already selected cartela #{existing_mine['cartela_no']} in this round.",
                error_am=f"በዚህ ዙር ካርቴላ #{existing_mine['cartela_no']} መርጠዋል።",
            ), 400

        taken = conn.execute(
            "SELECT 1 FROM cartelas WHERE room_id=? AND cartela_no=?",
            (rid, cartela_no)
        ).fetchone()

        if taken:
            return jsonify(
                success=False,
                error=f"Cartela #{cartela_no} is already taken.",
                error_am=f"ካርቴላ #{cartela_no} ተይዟል።",
            ), 409

        matrix = generate_cartela(rid, cartela_no)
        conn.execute(
            """INSERT INTO cartelas(room_id, cartela_no, user_id, numbers_json)
               VALUES(?,?,?,?)""",
            (rid, cartela_no, user["user_id"], json.dumps(matrix))
        )

        add_ledger_entry(
            conn,
            user["user_id"],
            -CARTELA_STAKE,
            "CARTELA_STAKE",
            f"room_{rid}_card_{cartela_no}"
        )

        new_balance = balance_for(conn, user["user_id"])

    return jsonify(
        success=True,
        room_id=rid,
        cartela_no=cartela_no,
        balance=new_balance,
        message=f"Cartela #{cartela_no} selected.",
        message_am=f"ካርቴላ #{cartela_no} ተመርጧል።",
    )


@app.post("/api/game/claim")
def claim_bingo():
    user, error = require_user()
    if error:
        return error

    data = request.get_json(silent=True) or {}
    cartela_val = data.get("cartela_no")

    try:
        cartela_no = int(cartela_val)
    except (TypeError, ValueError):
        return jsonify(success=False, error="Invalid cartela number."), 400

    with db_transaction() as conn:
        room = current_room_record(conn)
        if not room or room["status"] != "PLAYING":
            return jsonify(
                success=False,
                error="Game is not currently in active playing mode.",
                error_am="ጨዋታው በአሁኑ ሰዓት በቀጥታ መጫወት ላይ አይደለም።",
            ), 400

        rid = room["room_id"]
        card_row = conn.execute(
            "SELECT numbers_json FROM cartelas WHERE room_id=? AND user_id=? AND cartela_no=?",
            (rid, user["user_id"], cartela_no)
        ).fetchone()

        if not card_row:
            return jsonify(
                success=False,
                error="You do not own this cartela in the active round.",
                error_am="በዚህ ዙር ይህ ካርቴላ የእርስዎ አይደለም።",
            ), 400

        called = [
            int(r["number"])
            for r in conn.execute("SELECT number FROM called_numbers WHERE room_id=?", (rid,)).fetchall()
        ]
        patterns = winning_patterns(json.loads(card_row["numbers_json"]), called)

        if not patterns:
            return jsonify(
                success=False,
                error="No complete winning line yet on your cartela.",
                error_am="በካርቴላዎ ላይ የተሟላ አሸናፊ መስመር የለም።",
            ), 400

        total_players = conn.execute(
            "SELECT COUNT(*) AS n FROM cartelas WHERE room_id=?",
            (rid,)
        ).fetchone()["n"]
        prize = round(total_players * CARTELA_STAKE * PRIZE_RATE, 2)

        conn.execute(
            """INSERT OR IGNORE INTO game_results(room_id, user_id, cartela_no, winning_pattern, prize_amount)
               VALUES(?,?,?,?,?)""",
            (rid, user["user_id"], cartela_no, ",".join(patterns), prize)
        )

        conn.execute(
            """UPDATE game_rooms
               SET status='COMPLETED', winner_user_id=?, winner_cartela=?, prize_amount=?, completed_at=CURRENT_TIMESTAMP
               WHERE room_id=?""",
            (user["user_id"], cartela_no, prize, rid)
        )

        if prize > 0:
            add_ledger_entry(
                conn,
                user["user_id"],
                prize,
                "GAME_PRIZE",
                f"room_{rid}_win"
            )

    return jsonify(
        success=True,
        room_id=rid,
        cartela_no=cartela_no,
        prize_amount=prize,
        message=f"BINGO! You won {prize:.2f} ETB!",
        message_am=f"ቢንጎ! {prize:.2f} ብር አሸንፈዋል!",
    )


@app.get("/api/game/history")
def game_history():
    with db_read() as conn:
        rows = conn.execute(
            """SELECT gr.room_id, gr.cartela_no, gr.winning_pattern, gr.prize_amount,
                      gr.created_at, u.first_name, u.username
               FROM game_results gr
               JOIN users u ON u.user_id = gr.user_id
               ORDER BY gr.result_id DESC LIMIT 30"""
        ).fetchall()

    history = [
        {
            "room_id": r["room_id"],
            "session": r["room_id"],
            "cartela_no": r["cartela_no"],
            "winning_pattern": r["winning_pattern"],
            "prize_amount": r["prize_amount"],
            "created_at": r["created_at"],
            "date": r["created_at"],
            "winner_name": r["first_name"] or r["username"] or "Player",
        }
        for r in rows
    ]

    return jsonify(success=True, history=history, winners=history)


# ============================================================
# MANAGER ENDPOINTS
# ============================================================

@app.get("/api/manager/overview")
def manager_overview():
    guard = manager_guard()
    if guard:
        return guard

    with db_read() as conn:
        players_count = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        deposits_count = conn.execute("SELECT COUNT(*) AS n FROM provisional_deposits").fetchone()["n"]
        winners_count = conn.execute("SELECT COUNT(*) AS n FROM game_results").fetchone()["n"]
        total_deposits = conn.execute("SELECT COALESCE(SUM(amount),0) AS s FROM provisional_deposits").fetchone()["s"]
        total_balance = conn.execute("SELECT COALESCE(SUM(amount),0) AS s FROM ledger_transactions").fetchone()["s"]
        room = current_room_record(conn)

        players = [
            dict(r, balance=balance_for(conn, r["user_id"]))
            for r in conn.execute("SELECT user_id, telegram_id, first_name, username, phone_number FROM users ORDER BY user_id DESC LIMIT 100").fetchall()
        ]

        deposits = [
            dict(r)
            for r in conn.execute(
                """SELECT pd.*, u.first_name, u.telegram_id
                   FROM provisional_deposits pd
                   JOIN users u ON u.user_id = pd.user_id
                   ORDER BY pd.deposit_id DESC LIMIT 50"""
            ).fetchall()
        ]

        winners = [
            dict(r, winner_name=(r["first_name"] or r["username"] or "Player"))
            for r in conn.execute(
                """SELECT gr.*, u.first_name, u.username, u.phone_number
                   FROM game_results gr
                   JOIN users u ON u.user_id = gr.user_id
                   ORDER BY gr.result_id DESC LIMIT 50"""
            ).fetchall()
        ]

        rooms = []
        for rm in conn.execute("SELECT * FROM game_rooms ORDER BY room_id DESC LIMIT 20").fetchall():
            sel_cnt = conn.execute("SELECT COUNT(*) AS n FROM cartelas WHERE room_id=?", (rm["room_id"],)).fetchone()["n"]
            call_cnt = conn.execute("SELECT COUNT(*) AS n FROM called_numbers WHERE room_id=?", (rm["room_id"],)).fetchone()["n"]
            rooms.append({
                "room_id": rm["room_id"],
                "status": rm["status"],
                "selections": sel_cnt,
                "called_count": call_cnt,
                "created_at": rm["created_at"],
            })

        txns = [
            dict(r)
            for r in conn.execute(
                """SELECT lt.*, u.first_name, u.telegram_id
                   FROM ledger_transactions lt
                   JOIN users u ON u.user_id = lt.user_id
                   ORDER BY lt.created_at DESC LIMIT 100"""
            ).fetchall()
        ]

    return jsonify(
        success=True,
        stats={
            "players": players_count,
            "deposits": deposits_count,
            "winners": winners_count,
            "total_deposits": round(float(total_deposits), 2),
            "total_balance": round(float(total_balance), 2),
        },
        room=dict(room) if room else None,
        players=players,
        deposits=deposits,
        winners=winners,
        rooms=rooms,
        transactions=txns,
        system={
            "app_env": APP_ENV,
            "telebirr_phone": PAYMENT_PHONE,
            "cartela_stake": CARTELA_STAKE,
            "deposit_mode": "INSTANT_AUTO_CREDIT",
        },
    )


if __name__ == "__main__":
    init_db()
    start_game_engine()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
else:
    init_db()
    start_game_engine()
