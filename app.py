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

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("GUDER_DB_PATH", os.path.join(BASE_DIR, "guder_bingo.db"))

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
BOT_API_SECRET = os.environ.get("BOT_API_SECRET", "").strip()
APP_ENV = os.environ.get("APP_ENV", "production").strip().lower()
ADMIN_PIN = os.environ.get("ADMIN_PIN", "191919" if APP_ENV == "development" else "").strip()

PAYMENT_PHONE = os.environ.get("TELEBIRR_NUMBER", "0913706670").strip()
MIN_DEPOSIT = float(os.environ.get("MIN_DEPOSIT_ETB", "1"))
MAX_DEPOSIT = float(os.environ.get("MAX_DEPOSIT_ETB", "100000"))

CARTELA_STAKE = float(os.environ.get("CARTELA_STAKE_ETB", "10"))
MIN_PLAY_BALANCE = float(os.environ.get("MIN_PLAY_BALANCE_ETB", str(CARTELA_STAKE)))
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

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("guder-bingo")

app = Flask(__name__, static_folder=None)
CORS(app, resources={r"/api/*": {"origins": "*"}})

DB_LOCK = threading.RLock()
ENGINE_STARTED = False
ENGINE_LOCK = threading.Lock()


# ============================================================
# DATABASE
# ============================================================

@contextmanager
def db_transaction():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")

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
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")

    try:
        yield conn
    finally:
        conn.close()


def table_columns(conn, table):
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def add_column_if_missing(conn, table, column, definition):
    if column not in table_columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db():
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
            """CREATE TABLE IF NOT EXISTS referrals (
                referral_id INTEGER PRIMARY KEY AUTOINCREMENT,
                inviter_user_id INTEGER NOT NULL,
                referred_user_id INTEGER NOT NULL UNIQUE,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(inviter_user_id) REFERENCES users(user_id),
                FOREIGN KEY(referred_user_id) REFERENCES users(user_id),
                CHECK(inviter_user_id <> referred_user_id)
            )""",
            """CREATE TABLE IF NOT EXISTS user_activity (
                activity_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                activity_date TEXT NOT NULL,
                last_seen_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, activity_date),
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            )""",
        ]

        for sql in statements:
            conn.execute(sql)

        add_column_if_missing(conn, "game_rooms", "prize_amount", "REAL NOT NULL DEFAULT 0")
        add_column_if_missing(conn, "game_results", "prize_amount", "REAL NOT NULL DEFAULT 0")
        add_column_if_missing(conn, "users", "phone_number", "TEXT NOT NULL DEFAULT ''")

        latest = conn.execute(
            "SELECT room_id, status FROM game_rooms ORDER BY room_id DESC LIMIT 1"
        ).fetchone()

        if not latest:
            conn.execute(
                "INSERT INTO game_rooms(status, selection_ends_at) VALUES('OPEN', ?)",
                (int(time.time()) + SELECTION_SECONDS,),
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
            f"{key}={value}" for key, value in sorted(values.items())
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
            """INSERT INTO users(telegram_id, first_name, username)
               VALUES(?,?,?)
               ON CONFLICT(telegram_id) DO UPDATE SET
                 first_name=excluded.first_name,
                 username=excluded.username""",
            (
                telegram_id,
                str(tg_user.get("first_name", ""))[:100],
                str(tg_user.get("username", ""))[:100],
            ),
        )

        row = conn.execute(
            "SELECT * FROM users WHERE telegram_id=?",
            (telegram_id,)
        ).fetchone()

        conn.execute(
            """INSERT INTO user_activity(user_id, activity_date, last_seen_at)
               VALUES(?, date('now','+3 hours'), CURRENT_TIMESTAMP)
               ON CONFLICT(user_id, activity_date) DO UPDATE SET
                 last_seen_at=CURRENT_TIMESTAMP""",
            (row["user_id"],),
        )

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

def wallet_balance(conn, user_id):
    row = conn.execute(
        """SELECT COALESCE(SUM(
               CASE
                 WHEN txn_type IN ('DEPOSIT','PROVISIONAL_DEPOSIT','WIN')
                   THEN amount
                 WHEN txn_type IN ('STAKE','WITHDRAWAL','DEPOSIT_REVERSAL')
                   THEN -amount
                 ELSE 0
               END
           ),0) AS balance
           FROM ledger_transactions
           WHERE user_id=?""",
        (user_id,),
    ).fetchone()

    return round(float(row["balance"] or 0), 2)


def make_cartela_numbers():
    columns = []

    for letter in ("B", "I", "N", "G", "O"):
        values = random.sample(list(BINGO_RANGES[letter]), 5)
        columns.append(values)

    numbers = []

    for row in range(5):
        line = []

        for col in range(5):
            if row == 2 and col == 2:
                line.append(0)
            else:
                line.append(columns[col][row])

        numbers.append(line)

    return numbers


def get_current_room(conn):
    room = conn.execute(
        "SELECT * FROM game_rooms ORDER BY room_id DESC LIMIT 1"
    ).fetchone()

    if room:
        return room

    conn.execute(
        "INSERT INTO game_rooms(status,selection_ends_at) VALUES('OPEN',?)",
        (int(time.time()) + SELECTION_SECONDS,),
    )

    return conn.execute(
        "SELECT * FROM game_rooms ORDER BY room_id DESC LIMIT 1"
    ).fetchone()


def ensure_open_room(conn):
    room = get_current_room(conn)

    if room["status"] == "COMPLETED":
        conn.execute(
            "INSERT INTO game_rooms(status,selection_ends_at) VALUES('OPEN',?)",
            (int(time.time()) + SELECTION_SECONDS,),
        )
        room = conn.execute(
            "SELECT * FROM game_rooms ORDER BY room_id DESC LIMIT 1"
        ).fetchone()

    return room


def get_called_numbers(conn, room_id):
    rows = conn.execute(
        "SELECT number FROM called_numbers WHERE room_id=? ORDER BY call_id",
        (room_id,),
    ).fetchall()

    return [int(row["number"]) for row in rows]


def get_room_selections(conn, room_id):
    rows = conn.execute(
        """SELECT c.cartela_no,c.numbers_json,c.user_id,
                  u.first_name,u.username,u.telegram_id
           FROM cartelas c
           JOIN users u ON u.user_id=c.user_id
           WHERE c.room_id=?
           ORDER BY c.cartela_no""",
        (room_id,),
    ).fetchall()

    result = []

    for row in rows:
        result.append({
            "cartela_no": row["cartela_no"],
            "numbers": json.loads(row["numbers_json"]),
            "user_id": row["user_id"],
            "first_name": row["first_name"],
            "username": row["username"],
            "telegram_id": row["telegram_id"],
        })

    return result


def get_room_winners(conn, room_id=None, limit=50):
    sql = """SELECT gr.result_id,gr.room_id,gr.cartela_no,
                    gr.winning_pattern,gr.prize_amount,gr.created_at,
                    u.first_name,u.username,u.telegram_id
             FROM game_results gr
             JOIN users u ON u.user_id=gr.user_id"""

    params = []

    if room_id is not None:
        sql += " WHERE gr.room_id=?"
        params.append(room_id)

    sql += " ORDER BY gr.created_at DESC LIMIT ?"
    params.append(limit)

    rows = conn.execute(sql, params).fetchall()
    winners = []

    for row in rows:
        item = dict(row)
        item["winner_name"] = item.get("first_name") or item.get("username") or "Player"
        winners.append(item)

    return winners


def room_remaining_seconds(room):
    now = int(time.time())
    status = room["status"]

    if status == "OPEN":
        return max(0, int(room["selection_ends_at"] or now) - now)

    if status == "PREPARING":
        return max(0, int(room["preparation_ends_at"] or now) - now)

    return 0


def public_room_state(conn, room):
    room_id = room["room_id"]
    called = get_called_numbers(conn, room_id)
    selections = get_room_selections(conn, room_id)
    winners = get_room_winners(conn, limit=50)

    return {
        "success": True,
        "room_id": room_id,
        "game_status": room["status"],
        "remaining_seconds": room_remaining_seconds(room),
        "room": dict(room),
        "called_numbers": called,
        "selections": selections,
        "winners": winners,
    }


# ============================================================
# BINGO VALIDATION
# ============================================================

def has_winning_pattern(numbers, called_numbers):
    called = set(int(number) for number in called_numbers)

    for row in range(5):
        if all(
            numbers[row][col] == 0 or numbers[row][col] in called
            for col in range(5)
        ):
            return True, f"ROW_{row + 1}"

    for col in range(5):
        if all(
            numbers[row][col] == 0 or numbers[row][col] in called
            for row in range(5)
        ):
            return True, f"COLUMN_{col + 1}"

    if all(
        numbers[i][i] == 0 or numbers[i][i] in called
        for i in range(5)
    ):
        return True, "DIAGONAL_1"

    if all(
        numbers[i][4 - i] == 0 or numbers[i][4 - i] in called
        for i in range(5)
    ):
        return True, "DIAGONAL_2"

    return False, ""


# ============================================================
# GAME ENGINE
# ============================================================

def game_engine_tick():
    with db_transaction() as conn:
        room = get_current_room(conn)
        now = int(time.time())

        if room["status"] == "OPEN":
            if now >= int(room["selection_ends_at"] or now):
                conn.execute(
                    """UPDATE game_rooms
                       SET status='PREPARING',preparation_ends_at=?
                       WHERE room_id=? AND status='OPEN'""",
                    (now + PREPARATION_SECONDS, room["room_id"]),
                )

        elif room["status"] == "PREPARING":
            if now >= int(room["preparation_ends_at"] or now):
                conn.execute(
                    """UPDATE game_rooms
                       SET status='RUNNING'
                       WHERE room_id=? AND status='PREPARING'""",
                    (room["room_id"],),
                )

        elif room["status"] == "RUNNING":
            last_call = conn.execute(
                """SELECT called_at FROM called_numbers
                   WHERE room_id=? ORDER BY call_id DESC LIMIT 1""",
                (room["room_id"],),
            ).fetchone()

            should_call = True

            if last_call:
                try:
                    from datetime import datetime
                    last_time = datetime.strptime(
                        last_call["called_at"], "%Y-%m-%d %H:%M:%S"
                    ).timestamp()
                    should_call = time.time() - last_time >= NUMBER_CALL_INTERVAL
                except Exception:
                    should_call = True

            if should_call:
                called = get_called_numbers(conn, room["room_id"])
                available = list(set(range(1, 76)) - set(called))

                if available:
                    number = random.choice(available)
                    conn.execute(
                        "INSERT OR IGNORE INTO called_numbers(room_id,number) VALUES(?,?)",
                        (room["room_id"], number),
                    )

        elif room["status"] == "COMPLETED":
            completed_at = room["completed_at"]

            if completed_at:
                try:
                    from datetime import datetime
                    completed_ts = datetime.strptime(
                        completed_at, "%Y-%m-%d %H:%M:%S"
                    ).timestamp()

                    if time.time() - completed_ts >= WINNER_SECONDS:
                        conn.execute(
                            """INSERT INTO game_rooms(status,selection_ends_at)
                               VALUES('OPEN',?)""",
                            (int(time.time()) + SELECTION_SECONDS,),
                        )
                except Exception:
                    pass


def game_engine_loop():
    while True:
        try:
            game_engine_tick()
        except Exception:
            log.exception("Game engine error")

        time.sleep(2)


def start_game_engine():
    global ENGINE_STARTED

    with ENGINE_LOCK:
        if ENGINE_STARTED:
            return

        thread = threading.Thread(
            target=game_engine_loop,
            name="guder-game-engine",
            daemon=True,
        )
        thread.start()
        ENGINE_STARTED = True


# ============================================================
# REQUEST HELPERS
# ============================================================

def bot_authorized():
    supplied = request.headers.get("X-Bot-Secret", "")

    return bool(BOT_API_SECRET) and hmac.compare_digest(
        supplied,
        BOT_API_SECRET
    )


def parse_amount(value):
    try:
        amount = float(value)
        if amount <= 0:
            return None
        return round(amount, 2)
    except (TypeError, ValueError):
        return None


def api_error(message, status=400, message_am=""):
    return jsonify(
        success=False,
        status="error",
        error=message,
        error_am=message_am,
    ), status


# ============================================================
# BASIC ROUTES
# ============================================================

@app.get("/")
def home():
    return send_from_directory(BASE_DIR, "index.html")


@app.get("/health")
def health():
    return jsonify(
        success=True,
        status="healthy",
        service="Guder Bingo",
        database="connected",
        timestamp=int(time.time()),
    )


@app.get("/api/config")
def api_config():
    return jsonify(
        success=True,
        payment_phone=PAYMENT_PHONE,
        telebirr_number=PAYMENT_PHONE,
        min_deposit=MIN_DEPOSIT,
        max_deposit=MAX_DEPOSIT,
        cartela_stake=CARTELA_STAKE,
        min_play_balance=MIN_PLAY_BALANCE,
        max_cartelas=MAX_CARTELAS,
        selection_seconds=SELECTION_SECONDS,
        preparation_seconds=PREPARATION_SECONDS,
        winner_seconds=WINNER_SECONDS,
    )


@app.get("/audio/<path:filename>")
def audio_file(filename):
    for folder in (
        os.path.join(BASE_DIR, "audio"),
        os.path.join(BASE_DIR, "static", "audio"),
        os.path.join(BASE_DIR, "bingo_amharic_audio"),
    ):
        if os.path.isdir(folder) and os.path.isfile(os.path.join(folder, filename)):
            return send_from_directory(folder, filename)

    abort(404)


# ============================================================
# PLAYER PROFILE AND WALLET
# ============================================================

@app.get("/api/profile")
def profile():
    user, error = require_user()

    if error:
        return error

    return jsonify(
        success=True,
        user={
            "user_id": user["user_id"],
            "telegram_id": user["telegram_id"],
            "first_name": user["first_name"],
            "username": user["username"],
            "phone_number": user["phone_number"],
        },
    )


@app.post("/api/profile/phone")
def save_phone():
    user, error = require_user()

    if error:
        return error

    data = request.get_json(silent=True) or {}
    phone = re.sub(r"[^0-9+]", "", str(data.get("phone_number", "")))[:20]

    if len(re.sub(r"\D", "", phone)) < 9:
        return api_error("Please enter a valid phone number.", 400)

    with db_transaction() as conn:
        conn.execute(
            "UPDATE users SET phone_number=? WHERE user_id=?",
            (phone, user["user_id"]),
        )

    return jsonify(success=True, phone_number=phone)


@app.get("/api/wallet")
def wallet():
    user, error = require_user()

    if error:
        return error

    with db_read() as conn:
        balance = wallet_balance(conn, user["user_id"])

        rows = conn.execute(
            """SELECT txn_id,amount,txn_type,reference_id,created_at
               FROM ledger_transactions
               WHERE user_id=?
               ORDER BY created_at DESC LIMIT 100""",
            (user["user_id"],),
        ).fetchall()

    return jsonify(
        success=True,
        balance=balance,
        transactions=[dict(row) for row in rows],
        min_play_balance=MIN_PLAY_BALANCE,
    )
