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
    if re.fullmatch(r"\+?[0-9]{9,15}", cleaned):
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
                winner_phone TEXT NOT NULL DEFAULT '',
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
            "game_results",
            "winner_phone",
            "TEXT NOT NULL DEFAULT ''"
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


try:
    init_db()
except Exception:
    log.exception("Initial database setup failed")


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
            end = row_get(room, "selection_ends_at")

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
            prep_end = row_get(room, "preparation_ends_at")
            if prep_end and now >= int(prep_end):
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
    response = send_from_directory(
        BASE_DIR,
        "index.html",
        conditional=True
    )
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

    phone = normalize_phone(
        data.get("phone") or data.get("phone_number") or ""
    )

    if not phone:
        return jsonify(
            success=False,
            error="Enter a valid TeleBirr phone number (e.g. 09... or 07...)."
        ), 400

    with db_transaction() as conn:
        save_user_phone(conn, user["user_id"], phone)

    return jsonify(
        success=True,
        phone=phone,
        phone_number=phone,
        message="Phone number saved."
    )


@app.post("/api/bot/phone")
def bot_update_phone():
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
    telegram_id = str(data.get("user_id", "")).strip()
    phone = normalize_phone(
        data.get("phone") or data.get("phone_number") or ""
    )

    if not telegram_id.isdigit():
        return jsonify(
            success=False,
            error="Invalid Telegram user."
        ), 400

    if not phone:
        return jsonify(
            success=False,
            error="Enter a valid phone number."
        ), 400

    with db_transaction() as conn:
        conn.execute(
            """INSERT INTO users(telegram_id,first_name,username,phone_number)
               VALUES(?,?,?,?)
               ON CONFLICT(telegram_id) DO UPDATE SET
                   first_name=CASE WHEN excluded.first_name != '' THEN excluded.first_name ELSE users.first_name END,
                   username=CASE WHEN excluded.username != '' THEN excluded.username ELSE users.username END,
                   phone_number=excluded.phone_number""",
            (
                telegram_id,
                str(data.get("first_name", ""))[:100],
                str(data.get("username", ""))[:100],
                phone,
            )
        )

    return jsonify(
        success=True,
        phone=phone,
        phone_number=phone,
        message="TeleBirr phone number saved."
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
        phone_number=row_get(user, "phone_number") or "",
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
    phone = normalize_phone(
        data.get("phone_number") or data.get("phone") or ""
    )

    try:
        with db_transaction() as conn:
            if phone:
                save_user_phone(conn, user["user_id"], phone)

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

    phone = normalize_phone(
        data.get("phone_number") or data.get("phone") or ""
    )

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
                """INSERT INTO users(telegram_id,first_name,username,phone_number)
                   VALUES(?,?,?,?)
                   ON CONFLICT(telegram_id) DO UPDATE SET
                       first_name=excluded.first_name,
                       username=excluded.username,
                       phone_number=CASE
                           WHEN excluded.phone_number != '' THEN excluded.phone_number
                           ELSE users.phone_number
                       END""",
                (
                    telegram_id,
                    str(data.get("first_name", ""))[:100],
                    str(data.get("username", ""))[:100],
                    phone,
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
        phone_number=row_get(user, "phone_number") or "",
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
    )


# ============================================================
# GAME STATE, CARTELA SELECTION AND BINGO CLAIM
# ============================================================

def _recent_winners(conn, limit=15):
    rows = conn.execute(
        """SELECT gr.room_id, gr.cartela_no, gr.winning_pattern,
                  gr.prize_amount, gr.winner_phone, gr.created_at,
                  u.first_name, u.username, u.phone_number
           FROM game_results gr
           JOIN users u ON u.user_id = gr.user_id
           ORDER BY gr.result_id DESC LIMIT ?""",
        (limit,)
    ).fetchall()

    winners = []
    for r in rows:
        name = (r["first_name"] or r["username"] or "Player").strip()
        phone_val = (
            row_get(r, "winner_phone")
            or row_get(r, "phone_number")
            or ""
        ).strip()
        winners.append({
            "room_id": r["room_id"],
            "session": r["room_id"],
            "winner_name": name,
            "winner": name,
            "phone_number": phone_val,
            "winner_phone": phone_val,
            "cartela_no": r["cartela_no"],
            "cartela": r["cartela_no"],
            "winning_pattern": r["winning_pattern"],
            "prize_amount": round(float(row_get(r, "prize_amount") or 0), 2),
            "date": r["created_at"],
            "created_at": r["created_at"],
        })
    return winners


def _current_room(conn):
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
                balance=balance_for(conn, user["user_id"]) if user else 0.0,
                phone_number=row_get(user, "phone_number") or "" if user else "",
            )

        rid = room["room_id"]
        status = room["status"]

        remaining = 0
        sel_end = row_get(room, "selection_ends_at")
        prep_end = row_get(room, "preparation_ends_at")
        comp_at = row_get(room, "completed_at")

        if status in ("OPEN", "REGISTRATION") and sel_end:
            remaining = max(0, int(sel_end) - now)
        elif status == "PREPARATION" and prep_end:
            remaining = max(0, int(prep_end) - now)
        elif status == "COMPLETED" and comp_at:
            comp = conn.execute(
                "SELECT strftime('%s', completed_at) AS t FROM game_rooms WHERE room_id=?",
                (rid,)
            ).fetchone()
            if comp and comp["t"]:
                remaining = max(0, WINNER_SECONDS - (now - int(comp["t"])))

        called_rows = conn.execute(
            """SELECT number FROM called_numbers
               WHERE room_id=? ORDER BY call_id ASC""",
            (rid,)
        ).fetchall()
        called_numbers = [int(r["number"]) for r in called_rows]

        sel_rows = conn.execute(
            """SELECT c.cartela_no, c.user_id, c.numbers_json,
                      u.first_name, u.username
               FROM cartelas c
               JOIN users u ON u.user_id = c.user_id
               WHERE c.room_id=? ORDER BY c.cartela_no ASC""",
            (rid,)
        ).fetchall()

        taken_cartelas = [int(r["cartela_no"]) for r in sel_rows]
        taken_set = set(taken_cartelas)
        available_cartelas = [
            i for i in range(1, MAX_CARTELAS + 1) if i not in taken_set
        ]

        selections = []
        my_card = None
        for r in sel_rows:
            try:
                matrix = json.loads(r["numbers_json"])
            except Exception:
                matrix = []
            entry = {
                "cartela_no": int(r["cartela_no"]),
                "player_name": (r["first_name"] or r["username"] or "Player").strip(),
                "numbers": matrix,
            }
            selections.append(entry)
            if user and int(r["user_id"]) == int(user["user_id"]):
                my_card = {
                    "cartela_no": int(r["cartela_no"]),
                    "numbers": matrix,
                }

        players_count = len({int(r["user_id"]) for r in sel_rows})
        total_pool = round(len(taken_cartelas) * CARTELA_STAKE, 2)
        derash_amount = round(float(players_count) * CARTELA_STAKE * PRIZE_RATE, 2)

        winner_name = ""
        winner_uid = row_get(room, "winner_user_id")
        if winner_uid:
            w_row = conn.execute(
                "SELECT first_name, username FROM users WHERE user_id=?",
                (winner_uid,)
            ).fetchone()
            if w_row:
                winner_name = (w_row["first_name"] or w_row["username"] or "Player").strip()

        balance = balance_for(conn, user["user_id"]) if user else 0.0

        return jsonify(
            success=True,
            room_id=rid,
            game_id=f"{rid}_GUDER",
            game_status=status,
            remaining_seconds=remaining,
            called_numbers=called_numbers,
            called_count=len(called_numbers),
            taken_cartelas=taken_cartelas,
            available_cartelas=available_cartelas,
            players_count=players_count,
            stake=CARTELA_STAKE,
            total_pool=total_pool,
            derash=derash_amount,
            prize_amount=derash_amount,
            cartela=my_card,
            selections=selections,
            winners=_recent_winners(conn),
            balance=balance,
            phone_number=row_get(user, "phone_number") or "" if user else "",
            room={
                "room_id": rid,
                "status": status,
                "winner_name": winner_name,
                "winner_cartela": row_get(room, "winner_cartela"),
                "prize_amount": derash_amount,
            },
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
        return jsonify(
            success=False,
            error="Invalid cartela number.",
            error_am="ትክክለኛ የካርቴላ ቁጥር ይምረጡ።"
        ), 400

    if not (1 <= cartela_no <= MAX_CARTELAS):
        return jsonify(
            success=False,
            error=f"Cartela number must be between 1 and {MAX_CARTELAS}.",
            error_am=f"የካርቴላ ቁጥር ከ1 እስከ {MAX_CARTELAS} መሆን አለበት።"
        ), 400

    supplied_phone = normalize_phone(
        data.get("phone_number") or data.get("phone") or ""
    )

    with db_transaction() as conn:
        if supplied_phone:
            save_user_phone(conn, user["user_id"], supplied_phone)

        room = conn.execute(
            """SELECT * FROM game_rooms
               WHERE status IN ('OPEN','REGISTRATION')
               ORDER BY room_id DESC LIMIT 1"""
        ).fetchone()

        if not room:
            return jsonify(
                success=False,
                error="Cartela selection is closed for this round.",
                error_am="ለዚህ ዙር የካርቴላ ምርጫ ተዘግቷል።"
            ), 400

        rid = room["room_id"]
        now = int(time.time())
        sel_end = row_get(room, "selection_ends_at")
        if sel_end and now >= int(sel_end):
            return jsonify(
                success=False,
                error="Cartela selection time has ended.",
                error_am="የካርቴላ መምረጫ ጊዜ አብቅቷል።"
            ), 400

        existing_user_card = conn.execute(
            "SELECT cartela_no FROM cartelas WHERE room_id=? AND user_id=?",
            (rid, user["user_id"])
        ).fetchone()
        if existing_user_card:
            return jsonify(
                success=False,
                error="You have already selected a cartela for this round.",
                error_am="በዚህ ዙር ቀድመው ካርቴላ መርጠዋል።"
            ), 409

        bal = balance_for(conn, user["user_id"])
        if bal < CARTELA_STAKE:
            return jsonify(
                success=False,
                error=f"Insufficient balance. At least {CARTELA_STAKE:.2f} ETB required.",
                error_am=f"በቂ ሂሳብ የለዎትም። ቢያንስ {CARTELA_STAKE:.0f} ብር ያስገቡ።"
            ), 400

        matrix = generate_cartela(rid, cartela_no)

        try:
            conn.execute(
                """INSERT INTO cartelas(room_id, cartela_no, user_id, numbers_json)
                   VALUES(?, ?, ?, ?)""",
                (rid, cartela_no, user["user_id"], json.dumps(matrix))
            )
        except sqlite3.IntegrityError:
            return jsonify(
                success=False,
                error="This cartela has already been taken.",
                error_am="ይህ ካርቴላ ተይዟል። ሌላ ይምረጡ።"
            ), 409

        add_ledger_entry(
            conn,
            user["user_id"],
            -CARTELA_STAKE,
            "CARTELA_STAKE",
            f"room_{rid}_cartela_{cartela_no}_user_{user['user_id']}"
        )

        players_count = conn.execute(
            "SELECT COUNT(DISTINCT user_id) AS n FROM cartelas WHERE room_id=?",
            (rid,)
        ).fetchone()["n"]
        prize = round(float(players_count) * CARTELA_STAKE * PRIZE_RATE, 2)
        conn.execute(
            "UPDATE game_rooms SET prize_amount=? WHERE room_id=?",
            (prize, rid)
        )

        new_bal = balance_for(conn, user["user_id"])

    return jsonify(
        success=True,
        cartela_no=cartela_no,
        balance=new_bal,
        message=f"Cartela #{cartela_no} selected! | ካርቴላ #{cartela_no} ተመርጧል።"
    )


@app.post("/api/game/claim")
def claim_bingo():
    user, error = require_user()
    if error:
        return error

    data = request.get_json(silent=True) or {}
    raw_no = data.get("cartela_no")
    supplied_phone = normalize_phone(
        data.get("phone_number") or data.get("phone") or ""
    )

    with db_transaction() as conn:
        if supplied_phone:
            save_user_phone(conn, user["user_id"], supplied_phone)

        fresh_user = conn.execute(
            "SELECT * FROM users WHERE user_id=?",
            (user["user_id"],)
        ).fetchone()
        winner_phone = normalize_phone(row_get(fresh_user, "phone_number"))

        room = conn.execute(
            """SELECT * FROM game_rooms
               WHERE status IN ('PLAYING','RUNNING')
               ORDER BY room_id DESC LIMIT 1"""
        ).fetchone()

        if not room:
            return jsonify(
                success=False,
                error="No active game round right now.",
                error_am="በአሁኑ ሰዓት ንቁ ጨዋታ የለም።"
            ), 400

        rid = room["room_id"]

        if row_get(room, "winner_user_id"):
            return jsonify(
                success=False,
                error="This round already has a winner.",
                error_am="ይህ ዙር አሸናፊ አግኝቷል።"
            ), 409

        card_row = conn.execute(
            "SELECT * FROM cartelas WHERE room_id=? AND user_id=?",
            (rid, user["user_id"])
        ).fetchone()

        if not card_row:
            return jsonify(
                success=False,
                error="You do not have a cartela in this round.",
                error_am="በዚህ ዙር ካርቴላ አልመረጡም።"
            ), 400

        if raw_no is not None and int(raw_no) != int(card_row["cartela_no"]):
            return jsonify(
                success=False,
                error="Cartela mismatch.",
                error_am="የካርቴላ ቁጥር አይመሳሰልም።"
            ), 400

        matrix = json.loads(card_row["numbers_json"])
        called = [
            int(r["number"])
            for r in conn.execute(
                "SELECT number FROM called_numbers WHERE room_id=?",
                (rid,)
            ).fetchall()
        ]

        patterns = winning_patterns(matrix, called)
        if not patterns:
            return jsonify(
                success=False,
                error="No complete winning line yet.",
                error_am="ገና የተሟላ አሸናፊ መስመር የለም።"
            ), 400

        players_count = conn.execute(
            "SELECT COUNT(DISTINCT user_id) AS n FROM cartelas WHERE room_id=?",
            (rid,)
        ).fetchone()["n"]
        prize = round(float(players_count) * CARTELA_STAKE * PRIZE_RATE, 2)

        conn.execute(
            """UPDATE game_rooms
               SET status='COMPLETED',
                   winner_user_id=?,
                   winner_cartela=?,
                   prize_amount=?,
                   completed_at=CURRENT_TIMESTAMP
               WHERE room_id=?""",
            (user["user_id"], card_row["cartela_no"], prize, rid)
        )

        conn.execute(
            """INSERT OR IGNORE INTO game_results(
                   room_id, user_id, cartela_no, winning_pattern, prize_amount, winner_phone
               ) VALUES(?, ?, ?, ?, ?, ?)""",
            (rid, user["user_id"], card_row["cartela_no"], ", ".join(patterns), prize, winner_phone)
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
        message="BINGO! You won! | ቢንጎ! አሸንፈዋል!"
    )


@app.get("/api/game/history")
def game_history():
    with db_read() as conn:
        winners = _recent_winners(conn, limit=30)
    return jsonify(
        success=True,
        history=winners,
        winners=winners,
    )


# ============================================================
# MANAGER OVERVIEW
# ============================================================

@app.get("/api/manager/overview")
def manager_overview():
    supplied_pin = request.headers.get("X-Manager-PIN", "").strip()
    if not ADMIN_PIN or not hmac.compare_digest(supplied_pin, ADMIN_PIN):
        return jsonify(
            success=False,
            error="Invalid manager PIN.",
            error_am="የተሳሳተ የአስተዳዳሪ ፒን።"
        ), 401

    with db_read() as conn:
        players_count = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        deposits_row = conn.execute(
            """SELECT COUNT(*) AS cnt, COALESCE(SUM(amount), 0) AS total
               FROM provisional_deposits"""
        ).fetchone()
        winners_count = conn.execute("SELECT COUNT(*) AS n FROM game_results").fetchone()["n"]
        total_balance = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS total FROM ledger_transactions"
        ).fetchone()["total"]

        room = _current_room(conn)
        players = [
            dict(r)
            for r in conn.execute(
                """SELECT u.telegram_id, u.first_name, u.username, u.phone_number,
                          COALESCE(SUM(lt.amount), 0) AS balance
                   FROM users u
                   LEFT JOIN ledger_transactions lt ON lt.user_id = u.user_id
                   GROUP BY u.user_id
                   ORDER BY u.user_id DESC LIMIT 100"""
            ).fetchall()
        ]

        deposits = [
            dict(r)
            for r in conn.execute(
                """SELECT pd.deposit_id, pd.amount, pd.payer_reference, pd.status,
                          pd.created_at, u.telegram_id, u.first_name, u.phone_number
                   FROM provisional_deposits pd
                   JOIN users u ON u.user_id = pd.user_id
                   ORDER BY pd.deposit_id DESC LIMIT 100"""
            ).fetchall()
        ]

        rooms = [
            dict(r)
            for r in conn.execute(
                """SELECT gr.room_id, gr.status, gr.created_at,
                          (SELECT COUNT(*) FROM cartelas c WHERE c.room_id = gr.room_id) AS selections,
                          (SELECT COUNT(*) FROM called_numbers cn WHERE cn.room_id = gr.room_id) AS called_count
                   FROM game_rooms gr
                   ORDER BY gr.room_id DESC LIMIT 50"""
            ).fetchall()
        ]

        transactions = [
            dict(r)
            for r in conn.execute(
                """SELECT lt.txn_id, lt.txn_type, lt.amount, lt.reference_id, lt.created_at,
                          u.telegram_id, u.first_name, u.phone_number
                   FROM ledger_transactions lt
                   JOIN users u ON u.user_id = lt.user_id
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
                "total_balance": round(float(total_balance), 2),
            },
            room=dict(room) if room else None,
            players=players,
            deposits=deposits,
            winners=_recent_winners(conn, limit=100),
            rooms=rooms,
            transactions=transactions,
            system={
                "stake_etb": CARTELA_STAKE,
                "max_cartelas": MAX_CARTELAS,
                "selection_seconds": SELECTION_SECONDS,
                "call_interval_seconds": NUMBER_CALL_INTERVAL,
            },
        )


if __name__ == "__main__":
    init_db()
    start_game_engine()
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
