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


def _cell_marked(value, called_set):
    if isinstance(value, str) and value.strip().upper() in ("FREE", "★", "*"):
        return True
    try:
        return int(value) in called_set
    except (ValueError, TypeError):
        return False


def winning_patterns(matrix, called):
    """
    Checks horizontal rows, vertical columns, and both diagonals
    against called numbers. Returns descriptive pattern names.
    """
    if not isinstance(matrix, list) or len(matrix) != 5:
        return []
    if any(not isinstance(row, list) or len(row) != 5 for row in matrix):
        return []

    called_set = set()
    for n in (called or []):
        try:
            called_set.add(int(n))
        except (ValueError, TypeError):
            pass

    patterns = []

    # Horizontal rows (1..5)
    for r in range(5):
        if all(_cell_marked(matrix[r][c], called_set) for c in range(5)):
            patterns.append(f"horizontal_row_{r + 1}")

    # Vertical columns (1..5)
    for c in range(5):
        if all(_cell_marked(matrix[r][c], called_set) for r in range(5)):
            patterns.append(f"vertical_col_{c + 1}")

    # Main diagonal (top-left to bottom-right)
    if all(_cell_marked(matrix[i][i], called_set) for i in range(5)):
        patterns.append("diagonal_main")

    # Anti-diagonal (top-right to bottom-left)
    if all(_cell_marked(matrix[i][4 - i], called_set) for i in range(5)):
        patterns.append("diagonal_anti")

    return patterns


def has_winning_line(matrix, called):
    return len(winning_patterns(matrix, called)) > 0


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
        telebirr_color="green",
        telebirr_copyable=True,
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
# GAME STATE, CARTELA SELECTION & BINGO CLAIM
# ============================================================

def _current_room(conn):
    room = conn.execute(
        """SELECT * FROM game_rooms
           WHERE status IN ('OPEN','REGISTRATION','PREPARATION','PLAYING')
           ORDER BY room_id DESC LIMIT 1"""
    ).fetchone()
    if room:
        return room
    return conn.execute(
        "SELECT * FROM game_rooms ORDER BY room_id DESC LIMIT 1"
    ).fetchone()


@app.get("/api/game/state")
def game_state():
    user = authenticated_user()
    now = int(time.time())

    with db_read() as conn:
        room = _current_room(conn)
        rid = room["room_id"] if room else None
        status = room["status"] if room else "WAITING"

        remaining = 0
        if room:
            if status in ("OPEN", "REGISTRATION") and room["selection_ends_at"]:
                remaining = max(0, int(room["selection_ends_at"]) - now)
            elif status == "PREPARATION" and room["preparation_ends_at"]:
                remaining = max(0, int(room["preparation_ends_at"]) - now)
            elif status == "COMPLETED" and room["completed_at"]:
                comp = conn.execute(
                    "SELECT strftime('%s', completed_at) AS t FROM game_rooms WHERE room_id=?",
                    (rid,)
                ).fetchone()
                if comp and comp["t"]:
                    remaining = max(0, WINNER_SECONDS - (now - int(comp["t"])))

        taken = []
        selections = []
        user_cartela = None
        if rid:
            rows = conn.execute(
                """SELECT c.cartela_no, c.user_id, c.numbers_json, u.first_name, u.username
                   FROM cartelas c
                   JOIN users u ON u.user_id = c.user_id
                   WHERE c.room_id=?
                   ORDER BY c.cartela_no ASC""",
                (rid,)
            ).fetchall()
            for r in rows:
                cno = int(r["cartela_no"])
                taken.append(cno)
                matrix = json.loads(r["numbers_json"])
                selections.append({
                    "cartela_no": cno,
                    "player_name": r["first_name"] or r["username"] or "Player",
                    "numbers": matrix,
                })
                if user and int(r["user_id"]) == int(user["user_id"]):
                    user_cartela = {"cartela_no": cno, "numbers": matrix}

        taken_set = set(taken)
        available = [i for i in range(1, MAX_CARTELAS + 1) if i not in taken_set]

        called_rows = conn.execute(
            "SELECT number FROM called_numbers WHERE room_id=? ORDER BY call_id ASC",
            (rid,)
        ).fetchall() if rid else []
        called_numbers = [int(r["number"]) for r in called_rows]

        winners_rows = conn.execute(
            """SELECT gr.room_id, gr.cartela_no, gr.winning_pattern, gr.prize_amount, gr.created_at,
                      u.first_name, u.username, u.phone_number
               FROM game_results gr
               JOIN users u ON u.user_id = gr.user_id
               ORDER BY gr.result_id DESC LIMIT 20"""
        ).fetchall()
        winners = [
            {
                "room_id": r["room_id"],
                "winner_name": r["first_name"] or r["username"] or "Player",
                "phone_number": r["phone_number"] or "",
                "cartela_no": r["cartela_no"],
                "winning_pattern": r["winning_pattern"],
                "prize_amount": r["prize_amount"],
                "created_at": r["created_at"],
            }
            for r in winners_rows
        ]

        bal = balance_for(conn, user["user_id"]) if user else 0.0

    return jsonify(
        success=True,
        room_id=rid,
        game_status=status,
        remaining_seconds=remaining,
        taken_cartelas=taken,
        available_cartelas=available,
        selections=selections,
        cartela=user_cartela,
        called_numbers=called_numbers,
        winners=winners,
        balance=bal,
        room=dict(room) if room else {},
    )


@app.post("/api/cartela/select")
def select_cartela():
    user, error = require_user()
    if error:
        return error

    data = request.get_json(silent=True) or {}
    raw_no = data.get("cartela_no", data.get("cartela_number"))
    try:
        cartela_no = int(raw_no)
    except (TypeError, ValueError):
        return jsonify(success=False, error="Invalid cartela number."), 400

    if not (1 <= cartela_no <= MAX_CARTELAS):
        return jsonify(success=False, error="Cartela must be between 1 and 800."), 400

    with db_transaction() as conn:
        room = _current_room(conn)
        if not room or room["status"] not in ("OPEN", "REGISTRATION"):
            return jsonify(
                success=False,
                error="Cartela selection is closed.",
                error_am="የካርቴላ ምርጫ ተዘግቷል።"
            ), 400

        rid = room["room_id"]
        bal = balance_for(conn, user["user_id"])
        if bal < CARTELA_STAKE:
            return jsonify(
                success=False,
                error="Insufficient balance.",
                error_am="በቂ ሂሳብ የለዎትም። ቢያንስ 10 ብር ያስገቡ።"
            ), 400

        existing_user_card = conn.execute(
            "SELECT cartela_no FROM cartelas WHERE room_id=? AND user_id=?",
            (rid, user["user_id"])
        ).fetchone()
        if existing_user_card:
            return jsonify(
                success=False,
                error="You already selected a cartela for this round.",
                error_am="ለዚህ ዙር ቀድመው ካርቴላ መርጠዋል።"
            ), 400

        matrix = generate_cartela(rid, cartela_no)
        try:
            conn.execute(
                """INSERT INTO cartelas(room_id, cartela_no, user_id, numbers_json)
                   VALUES(?,?,?,?)""",
                (rid, cartela_no, user["user_id"], json.dumps(matrix))
            )
        except sqlite3.IntegrityError:
            return jsonify(
                success=False,
                error="Cartela already taken.",
                error_am="ካርቴላው ተይዟል።"
            ), 409

        add_ledger_entry(
            conn,
            user["user_id"],
            -CARTELA_STAKE,
            "CARTELA_STAKE",
            f"room_{rid}_card_{cartela_no}_user_{user['user_id']}"
        )
        new_bal = balance_for(conn, user["user_id"])

    return jsonify(
        success=True,
        cartela_no=cartela_no,
        balance=new_bal,
        message=f"Cartela #{cartela_no} selected.",
        message_am=f"ካርቴላ #{cartela_no} ተመርጧል።"
    )


@app.post("/api/game/claim")
def claim_bingo():
    user, error = require_user()
    if error:
        return error

    data = request.get_json(silent=True) or {}
    with db_transaction() as conn:
        room = _current_room(conn)
        if not room or room["status"] != "PLAYING":
            return jsonify(
                success=False,
                error="Game is not currently in BINGO calling phase.",
                error_am="ጨዋታው አሁን የቁጥር መጥሪያ ደረጃ ላይ አይደለም።"
            ), 400

        rid = room["room_id"]
        already_won = conn.execute(
            "SELECT result_id FROM game_results WHERE room_id=?",
            (rid,)
        ).fetchone()
        if already_won:
            return jsonify(
                success=False,
                error="This round already has a confirmed BINGO winner.",
                error_am="ለዚህ ዙር አሸናፊ ተረጋግጧል።"
            ), 409

        card_row = conn.execute(
            "SELECT cartela_no, numbers_json FROM cartelas WHERE room_id=? AND user_id=?",
            (rid, user["user_id"])
        ).fetchone()
        if not card_row:
            return jsonify(
                success=False,
                error="No cartela selected for this room.",
                error_am="ለዚህ ዙር የመረጡት ካርቴላ የለም።"
            ), 400

        requested_no = data.get("cartela_no")
        if requested_no is not None and int(requested_no) != int(card_row["cartela_no"]):
            return jsonify(
                success=False,
                error="Cartela mismatch.",
                error_am="የካርቴላ ቁጥር አልተጣጣመም።"
            ), 400

        matrix = json.loads(card_row["numbers_json"])
        called_nums = [
            int(r["number"])
            for r in conn.execute(
                "SELECT number FROM called_numbers WHERE room_id=?",
                (rid,)
            ).fetchall()
        ]

        patterns = winning_patterns(matrix, called_nums)
        if not patterns:
            return jsonify(
                success=False,
                error="No complete horizontal, vertical, or diagonal line matched yet.",
                error_am="ገና የተሟላ አግድም፣ አቀባዊ ወይም ሰያፍ መስመር አልተገኘም።"
            ), 400

        total_stakes = conn.execute(
            "SELECT COUNT(*) AS n FROM cartelas WHERE room_id=?",
            (rid,)
        ).fetchone()["n"] * CARTELA_STAKE
        prize = round(total_stakes * PRIZE_RATE, 2)
        pattern_label = ", ".join(patterns)

        conn.execute(
            """INSERT INTO game_results(room_id, user_id, cartela_no, winning_pattern, prize_amount)
               VALUES(?,?,?,?,?)""",
            (rid, user["user_id"], int(card_row["cartela_no"]), pattern_label, prize)
        )
        conn.execute(
            """UPDATE game_rooms
               SET status='COMPLETED',
                   winner_user_id=?,
                   winner_cartela=?,
                   prize_amount=?,
                   completed_at=CURRENT_TIMESTAMP
               WHERE room_id=?""",
            (user["user_id"], int(card_row["cartela_no"]), prize, rid)
        )

        if prize > 0:
            add_ledger_entry(
                conn,
                user["user_id"],
                prize,
                "BINGO_PRIZE",
                f"room_{rid}_user_{user['user_id']}"
            )

        winner_name = user["first_name"] or user["username"] or f"Player {user['telegram_id']}"

    return jsonify(
        success=True,
        winner_name=winner_name,
        cartela_no=int(card_row["cartela_no"]),
        winning_pattern=pattern_label,
        prize_amount=prize,
        message=f"BINGO confirmed ({pattern_label})! Prize: {prize:.2f} ETB.",
        message_am=f"ቢንጎ ተረጋግጧል ({pattern_label})! ሽልማት: {prize:.2f} ብር።"
    )


@app.get("/api/game/history")
def game_history():
    with db_read() as conn:
        rows = conn.execute(
            """SELECT gr.room_id, gr.cartela_no, gr.winning_pattern, gr.prize_amount, gr.created_at,
                      u.first_name, u.username, u.phone_number
               FROM game_results gr
               JOIN users u ON u.user_id = gr.user_id
               ORDER BY gr.result_id DESC LIMIT 100"""
        ).fetchall()

    history = [
        {
            "no": idx + 1,
            "winner_name": r["first_name"] or r["username"] or "Player",
            "phone_number": r["phone_number"] or "",
            "session": r["room_id"],
            "room_id": r["room_id"],
            "cartela_no": r["cartela_no"],
            "winning_pattern": r["winning_pattern"],
            "prize_amount": r["prize_amount"],
            "date": r["created_at"],
            "created_at": r["created_at"],
        }
        for idx, r in enumerate(rows)
    ]

    return jsonify(success=True, history=history, winners=history)


# ============================================================
# MANAGER AUTHENTICATION & OVERVIEW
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
            error_am="የአስተዳዳሪ መግቢያ አልተዋቀረም። በአስተናጋጅ አካባቢ ADMIN_PIN ያስቀምጡ።",
        ), 503

    if not manager_authorized():
        return jsonify(
            success=False,
            status="error",
            error="Invalid or missing Manager PIN.",
            error_am="የአስተዳዳሪ ፒን ልክ አይደለም ወይም አልገባም።",
        ), 401

    return None


@app.get("/api/manager/overview")
def manager_overview():
    denied = manager_guard()
    if denied:
        return denied

    with db_read() as conn:
        players_rows = conn.execute(
            """SELECT u.user_id, u.telegram_id, u.first_name, u.username, u.phone_number,
                      COALESCE(SUM(lt.amount), 0) AS balance
               FROM users u
               LEFT JOIN ledger_transactions lt ON lt.user_id = u.user_id
               GROUP BY u.user_id
               ORDER BY u.user_id DESC"""
        ).fetchall()

        deposits_rows = conn.execute(
            """SELECT pd.deposit_id, pd.amount, pd.payer_reference, pd.status, pd.created_at,
                      u.telegram_id, u.first_name, u.username
               FROM provisional_deposits pd
               JOIN users u ON u.user_id = pd.user_id
               ORDER BY pd.deposit_id DESC LIMIT 100"""
        ).fetchall()

        winners_rows = conn.execute(
            """SELECT gr.room_id, gr.cartela_no, gr.winning_pattern, gr.prize_amount, gr.created_at,
                      u.first_name, u.username, u.phone_number
               FROM game_results gr
               JOIN users u ON u.user_id = gr.user_id
               ORDER BY gr.result_id DESC LIMIT 100"""
        ).fetchall()

        rooms_rows = conn.execute(
            """SELECT gr.room_id, gr.status, gr.created_at,
                      (SELECT COUNT(*) FROM cartelas c WHERE c.room_id = gr.room_id) AS selections,
                      (SELECT COUNT(*) FROM called_numbers cn WHERE cn.room_id = gr.room_id) AS called_count
               FROM game_rooms gr
               ORDER BY gr.room_id DESC LIMIT 50"""
        ).fetchall()

        txns_rows = conn.execute(
            """SELECT lt.txn_id, lt.txn_type, lt.amount, lt.reference_id, lt.created_at,
                      u.telegram_id, u.first_name, u.username
               FROM ledger_transactions lt
               JOIN users u ON u.user_id = lt.user_id
               ORDER BY lt.created_at DESC LIMIT 100"""
        ).fetchall()

        total_deposits = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS s FROM provisional_deposits"
        ).fetchone()["s"]

        total_balance = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS s FROM ledger_transactions"
        ).fetchone()["s"]

        latest_room = conn.execute(
            "SELECT room_id, status FROM game_rooms ORDER BY room_id DESC LIMIT 1"
        ).fetchone()

    winners_list = [
        {
            "no": idx + 1,
            "winner_name": r["first_name"] or r["username"] or "Player",
            "phone_number": r["phone_number"] or "",
            "room_id": r["room_id"],
            "session": r["room_id"],
            "cartela_no": r["cartela_no"],
            "prize_amount": r["prize_amount"],
            "winning_pattern": r["winning_pattern"],
            "created_at": r["created_at"],
            "date": r["created_at"],
        }
        for idx, r in enumerate(winners_rows)
    ]

    stats = {
        "players": len(players_rows),
        "deposits": len(deposits_rows),
        "winners": len(winners_list),
        "total_deposits": round(float(total_deposits), 2),
        "total_balance": round(float(total_balance), 2),
    }

    return jsonify(
        success=True,
        stats=stats,
        room=dict(latest_room) if latest_room else None,
        players=[dict(r) for r in players_rows],
        deposits=[dict(r) for r in deposits_rows],
        winners=winners_list,
        rooms=[dict(r) for r in rooms_rows],
        transactions=[dict(r) for r in txns_rows],
        system={
            "env": APP_ENV,
            "cartela_stake": CARTELA_STAKE,
            "max_cartelas": MAX_CARTELAS,
            "telebirr_phone": PAYMENT_PHONE,
        },
    )


init_db()
start_game_engine()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=(APP_ENV == "development"))
