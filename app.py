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
from datetime import datetime, timezone, timedelta
from urllib.parse import parse_qsl
from contextlib import contextmanager

from flask import Flask, request, jsonify, send_from_directory, abort
from flask_cors import CORS

# ============================================================
# GUDER BINGO - BACKEND
# Compatible with the existing index.html and Telegram bot APIs
# ============================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("GUDER_DB_PATH", os.path.join(BASE_DIR, "guder_bingo.db"))

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
BOT_API_SECRET = os.environ.get("BOT_API_SECRET", "").strip()
# Set ADMIN_PIN in EthioDeploy. The fallback preserves the requested test PIN.
ADMIN_PIN = os.environ.get("ADMIN_PIN", "191919").strip()
APP_ENV = os.environ.get("APP_ENV", "production").strip().lower()

PAYMENT_PHONE = os.environ.get("TELEBIRR_NUMBER", "0913706670").strip()
AUTO_CREDIT_RECEIPTS = os.environ.get(
    "AUTO_CREDIT_RECEIPTS", "true"
).strip().lower() in ("1", "true", "yes", "on")

EAT_TZ = timezone(timedelta(hours=3))
RECEIPT_MAX_AGE_SECONDS = int(os.environ.get("RECEIPT_MAX_AGE_SECONDS", "120"))
RECEIPT_FUTURE_SKEW_SECONDS = int(os.environ.get("RECEIPT_FUTURE_SKEW_SECONDS", "30"))
REQUIRE_ACTIVE_PLAY_RECEIPT = os.environ.get(
    "REQUIRE_ACTIVE_PLAY_RECEIPT", "false"
).strip().lower() in ("1", "true", "yes", "on")

MIN_DEPOSIT = float(os.environ.get("MIN_DEPOSIT_ETB", "1"))
MAX_DEPOSIT = float(os.environ.get("MAX_DEPOSIT_ETB", "100000"))

CARTELA_STAKE = float(os.environ.get("CARTELA_STAKE_ETB", "10"))
MIN_PLAY_BALANCE = float(os.environ.get("MIN_PLAY_BALANCE_ETB", str(CARTELA_STAKE)))
MAX_CARTELAS = 800

SELECTION_SECONDS = 30
PREPARATION_SECONDS = 5
WINNER_SECONDS = 5
NUMBER_CALL_INTERVAL = 3

# The whole collected stake is recorded as the session prize pool.
# This is a record only; the app does not automatically send money.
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


@app.errorhandler(Exception)
def handle_api_exception(exc):
    if request.path.startswith("/api/"):
        code = getattr(exc, "code", 500)
        if not isinstance(code, int) or code < 400 or code > 599:
            code = 500
        log.exception("API error on %s", request.path)
        return jsonify(success=False, status="error", error=str(exc) or "Server error"), code
    raise exc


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
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def add_column_if_missing(conn, table, column, definition):
    if column not in table_columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def row_get(row, key, default=None):
    if row is None:
        return default
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


def normalize_phone(raw):
    digits = re.sub(r"\D", "", str(raw or ""))
    if digits.startswith("251") and len(digits) == 12:
        return "0" + digits[3:]
    if digits.startswith("9") and len(digits) == 9:
        return "0" + digits
    return digits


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

        add_column_if_missing(conn, "game_rooms", "prize_amount", "REAL NOT NULL DEFAULT 0")
        add_column_if_missing(conn, "game_results", "prize_amount", "REAL NOT NULL DEFAULT 0")
        add_column_if_missing(conn, "users", "phone_number", "TEXT NOT NULL DEFAULT ''")
        add_column_if_missing(conn, "provisional_deposits", "payer_phone", "TEXT NOT NULL DEFAULT ''")

        latest = conn.execute(
            "SELECT room_id, status FROM game_rooms ORDER BY room_id DESC LIMIT 1"
        ).fetchone()
        if not latest:
            conn.execute(
                "INSERT INTO game_rooms(status, selection_ends_at) VALUES('OPEN', ?)",
                (int(time.time()) + SELECTION_SECONDS,),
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

        check_string = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()

        if not hmac.compare_digest(expected, received_hash):
            return None

        tg_user = json.loads(values.get("user", "{}"))
        return tg_user if tg_user.get("id") else None
    except Exception:
        log.exception("Telegram authentication failed")
        return None


def get_or_create_user(conn, telegram_id, first_name="", username="", phone_number=""):
    tid = str(telegram_id).strip()
    clean_phone = normalize_phone(phone_number)
    conn.execute(
        """INSERT INTO users(telegram_id, first_name, username, phone_number)
           VALUES(?,?,?,?)
           ON CONFLICT(telegram_id) DO UPDATE SET
             first_name=CASE WHEN excluded.first_name != '' THEN excluded.first_name ELSE users.first_name END,
             username=CASE WHEN excluded.username != '' THEN excluded.username ELSE users.username END,
             phone_number=CASE WHEN excluded.phone_number != '' THEN excluded.phone_number ELSE users.phone_number END""",
        (tid, str(first_name)[:100], str(username)[:100], clean_phone),
    )
    row = conn.execute("SELECT * FROM users WHERE telegram_id=?", (tid,)).fetchone()
    return dict(row)


def authenticated_user():
    data = request.get_json(silent=True) or {}
    tg_user = verify_telegram_init_data(request.headers.get("X-Telegram-Init-Data", ""))
    if not tg_user:
        fallback_id = (
            request.headers.get("X-Telegram-User-Id")
            or request.headers.get("X-Test-User")
            or request.args.get("uid")
            or request.args.get("telegram_id")
            or str(data.get("uid") or data.get("telegram_id") or "")
        ).strip()
        if fallback_id.isdigit() and (APP_ENV == "development" or request.headers.get("X-Telegram-User-Id") or request.args.get("uid")):
            tg_user = {
                "id": int(fallback_id),
                "first_name": str(data.get("player_name") or data.get("first_name") or "Player")[:100],
                "username": str(data.get("username") or "")[:100],
            }
    if not tg_user:
        return None
    phone = normalize_phone(data.get("phone") or data.get("phone_number") or "")
    with db_transaction() as conn:
        return get_or_create_user(
            conn,
            tg_user["id"],
            tg_user.get("first_name", ""),
            tg_user.get("username", ""),
            phone_number=phone,
        )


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
        "SELECT COALESCE(SUM(amount),0) AS balance FROM ledger_transactions WHERE user_id=?",
        (user_id,),
    ).fetchone()
    return round(float(row["balance"]), 2)


def add_ledger_entry(conn, user_id, amount, txn_type, reference):
    reference_id = f"{txn_type}_{reference}"
    conn.execute(
        """INSERT INTO ledger_transactions(txn_id,user_id,amount,txn_type,reference_id)
           VALUES(?,?,?,?,?)""",
        (
            f"{txn_type}_{reference}_{time.time_ns()}",
            user_id,
            round(float(amount), 2),
            txn_type,
            reference_id,
        ),
    )


def generate_cartela(room_id, cartela_no):
    rng = random.Random(f"{room_id}-{cartela_no}-GUDER")
    columns = [
        sorted(rng.sample(list(BINGO_RANGES[letter]), 5))
        for letter in "BINGO"
    ]
    matrix = [[columns[col][row] for col in range(5)] for row in range(5)]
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
    called_set = {int(n) for n in (called or []) if str(n).lstrip("-").isdigit()}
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
    corners = [matrix[0][0], matrix[0][4], matrix[4][0], matrix[4][4]]
    if all(_cell_marked(val, called_set) for val in corners):
        patterns.append("four_corners")
    return patterns


def create_next_room(conn):
    conn.execute(
        "INSERT INTO game_rooms(status,selection_ends_at) VALUES('OPEN',?)",
        (int(time.time()) + SELECTION_SECONDS,),
    )


def ensure_open_selection_window(conn):
    now = int(time.time())
    room = conn.execute(
        """SELECT * FROM game_rooms
           WHERE status IN ('OPEN','REGISTRATION','PREPARATION','PLAYING')
           ORDER BY room_id DESC LIMIT 1"""
    ).fetchone()
    if not room:
        create_next_room(conn)
        return conn.execute("SELECT * FROM game_rooms ORDER BY room_id DESC LIMIT 1").fetchone()
    if room["status"] in ("OPEN", "REGISTRATION"):
        end_ts = int(row_get(room, "selection_ends_at") or 0)
        if end_ts <= now:
            conn.execute(
                "UPDATE game_rooms SET status='OPEN',selection_ends_at=? WHERE room_id=?",
                (now + SELECTION_SECONDS, room["room_id"]),
            )
            room = conn.execute("SELECT * FROM game_rooms WHERE room_id=?", (room["room_id"],)).fetchone()
    return room


def _current_room(conn):
    room = conn.execute("SELECT * FROM game_rooms ORDER BY room_id DESC LIMIT 1").fetchone()
    if not room:
        create_next_room(conn)
        room = conn.execute("SELECT * FROM game_rooms ORDER BY room_id DESC LIMIT 1").fetchone()
    return room


def _room_payload(conn, room, user_id=None):
    rid = room["room_id"]
    now = int(time.time())
    called_rows = conn.execute(
        "SELECT number FROM called_numbers WHERE room_id=? ORDER BY call_id ASC",
        (rid,),
    ).fetchall()
    called_numbers = [int(r["number"]) for r in called_rows]

    cartela_rows = conn.execute(
        "SELECT cartela_no, user_id, numbers_json FROM cartelas WHERE room_id=? ORDER BY cartela_no ASC",
        (rid,),
    ).fetchall()
    taken_cartelas = [int(r["cartela_no"]) for r in cartela_rows]
    player_count = len({int(r["user_id"]) for r in cartela_rows})
    stake_total = round(len(cartela_rows) * CARTELA_STAKE, 2)
    derash = round(stake_total * PRIZE_RATE, 2)

    my_cartela = None
    if user_id is not None:
        mine = conn.execute(
            "SELECT cartela_no, numbers_json FROM cartelas WHERE room_id=? AND user_id=? ORDER BY cartela_id DESC LIMIT 1",
            (rid, user_id),
        ).fetchone()
        if mine:
            try:
                matrix = json.loads(mine["numbers_json"])
            except Exception:
                matrix = generate_cartela(rid, mine["cartela_no"])
            my_cartela = {
                "cartela_no": int(mine["cartela_no"]),
                "matrix": matrix,
            }

    status = room["status"]
    selection_ends_at = row_get(room, "selection_ends_at")
    prep_ends_at = row_get(room, "preparation_ends_at")
    remaining = 0
    if status in ("OPEN", "REGISTRATION") and selection_ends_at:
        remaining = max(0, int(selection_ends_at) - now)
    elif status == "PREPARATION" and prep_ends_at:
        remaining = max(0, int(prep_ends_at) - now)

    winner_row = conn.execute(
        """SELECT gr.room_id, gr.cartela_no, gr.winning_pattern, gr.prize_amount, gr.created_at,
                  u.telegram_id, u.first_name, u.username, u.phone_number
           FROM game_results gr
           JOIN users u ON u.user_id = gr.user_id
           WHERE gr.room_id=?""",
        (rid,),
    ).fetchone()
    winner = None
    if winner_row:
        winner = {
            "room_id": int(winner_row["room_id"]),
            "cartela_no": int(winner_row["cartela_no"]),
            "pattern": winner_row["winning_pattern"],
            "prize_amount": float(winner_row["prize_amount"] or 0),
            "winner_name": winner_row["first_name"] or winner_row["username"] or winner_row["telegram_id"],
            "telegram_id": winner_row["telegram_id"],
            "phone_number": winner_row["phone_number"],
            "matrix": generate_cartela(rid, winner_row["cartela_no"]),
            "created_at": winner_row["created_at"],
        }

    recent_rows = conn.execute(
        """SELECT gr.room_id, gr.cartela_no, gr.winning_pattern, gr.prize_amount, gr.created_at,
                  u.first_name, u.username, u.telegram_id
           FROM game_results gr
           JOIN users u ON u.user_id = gr.user_id
           ORDER BY gr.result_id DESC LIMIT 10""",
    ).fetchall()
    recent_winners = [
        {
            "room_id": int(r["room_id"]),
            "cartela_no": int(r["cartela_no"]),
            "pattern": r["winning_pattern"],
            "prize_amount": float(r["prize_amount"] or 0),
            "winner_name": r["first_name"] or r["username"] or r["telegram_id"],
            "created_at": r["created_at"],
        }
        for r in recent_rows
    ]

    return {
        "room": {
            "room_id": int(rid),
            "status": status,
            "selection_ends_at": selection_ends_at,
            "preparation_ends_at": prep_ends_at,
            "prize_amount": derash,
            "players_count": player_count,
            "stake_total": stake_total,
        },
        "time_remaining": remaining,
        "called_numbers": called_numbers,
        "last_number": called_numbers[-1] if called_numbers else None,
        "taken_cartelas": taken_cartelas,
        "cartela": my_cartela,
        "winner": winner,
        "recent_winners": recent_winners,
        "stats": {
            "game_id": int(rid),
            "derash": derash,
            "players": player_count,
            "stake": CARTELA_STAKE,
            "called": len(called_numbers),
        },
    }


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

            if not latest:
                create_next_room(conn)
                return

            if latest["status"] in ("COMPLETED", "CANCELLED"):
                completed = conn.execute(
                    "SELECT strftime('%s',completed_at) AS t FROM game_rooms WHERE room_id=?",
                    (latest["room_id"],),
                ).fetchone()
                if completed and completed["t"] and now - int(completed["t"]) >= WINNER_SECONDS:
                    create_next_room(conn)
            return

        rid = room["room_id"]
        status = room["status"]

        if status in ("OPEN", "REGISTRATION"):
            end = row_get(room, "selection_ends_at")
            if not end:
                conn.execute(
                    "UPDATE game_rooms SET selection_ends_at=? WHERE room_id=?",
                    (now + SELECTION_SECONDS, rid),
                )
            elif now >= int(end):
                count = conn.execute(
                    "SELECT COUNT(*) AS n FROM cartelas WHERE room_id=?", (rid,)
                ).fetchone()["n"]
                if count == 0:
                    conn.execute(
                        "UPDATE game_rooms SET selection_ends_at=? WHERE room_id=?",
                        (now + SELECTION_SECONDS, rid),
                    )
                else:
                    conn.execute(
                        "UPDATE game_rooms SET status='PREPARATION',preparation_ends_at=? WHERE room_id=?",
                        (now + PREPARATION_SECONDS, rid),
                    )

        elif status == "PREPARATION":
            prep_end = row_get(room, "preparation_ends_at")
            if prep_end and now >= int(prep_end):
                conn.execute("UPDATE game_rooms SET status='PLAYING' WHERE room_id=?", (rid,))

        elif status == "PLAYING":
            last = conn.execute(
                "SELECT strftime('%s',called_at) AS t FROM called_numbers WHERE room_id=? ORDER BY call_id DESC LIMIT 1",
                (rid,),
            ).fetchone()
            last_time = int(last["t"]) if last and last["t"] else 0

            if now - last_time >= NUMBER_CALL_INTERVAL:
                called = {
                    row["number"]
                    for row in conn.execute(
                        "SELECT number FROM called_numbers WHERE room_id=?", (rid,)
                    ).fetchall()
                }
                remaining = [n for n in range(1, 76) if n not in called]
                if remaining:
                    conn.execute(
                        "INSERT INTO called_numbers(room_id,number) VALUES(?,?)",
                        (rid, random.choice(remaining)),
                    )
                else:
                    conn.execute(
                        "UPDATE game_rooms SET status='COMPLETED',completed_at=CURRENT_TIMESTAMP WHERE room_id=?",
                        (rid,),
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
            time.sleep(1)

    threading.Thread(target=loop, daemon=True, name="guder-game-engine").start()


@app.before_request
def ensure_engine_started():
    start_game_engine()


# ============================================================
# WEBSITE, AUDIO, HEALTH AND CONFIG
# ============================================================

@app.get("/")
def home():
    return send_from_directory(BASE_DIR, "index.html", conditional=True)


@app.get("/health")
def health():
    try:
        with db_read() as conn:
            conn.execute("SELECT 1")
        return jsonify(status="ok", service="Guder Bingo API", database="connected")
    except Exception:
        log.exception("Health check failed")
        return jsonify(status="error", service="Guder Bingo API", database="error"), 500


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
    for folder in ("bingo_amharic_audio", "audio", os.path.join("static", "audio")):
        directory = os.path.join(BASE_DIR, folder)
        if os.path.isdir(directory) and os.path.isfile(os.path.join(directory, filename)):
            return send_from_directory(directory, filename, conditional=True)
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
        receipt_max_age_seconds=RECEIPT_MAX_AGE_SECONDS,
        deposit_verification="AUTO_CREDIT_ON_RECEIPT" if AUTO_CREDIT_RECEIPTS else "PROVISIONAL_UNTIL_MANAGER_REVIEW",
        deposit_credit="IMMEDIATE" if AUTO_CREDIT_RECEIPTS else "ON_APPROVAL",
        chapa_enabled=False,
        manager_pin_required=True,
    )


@app.post("/api/finder/track")
def finder_track():
    return jsonify(success=True)


# ============================================================
# PLAYER PROFILE / WALLET
# ============================================================

@app.post("/api/profile/phone")
def update_phone():
    user, error = require_user()
    if error:
        return error

    data = request.get_json(silent=True) or {}
    phone = normalize_phone(data.get("phone") or data.get("phone_number") or "")
    if not re.fullmatch(r"0?[0-9]{9,14}", phone):
        return jsonify(success=False, error="Enter a valid phone number."), 400

    with db_transaction() as conn:
        conn.execute(
            "UPDATE users SET phone_number=? WHERE user_id=?",
            (phone, user["user_id"]),
        )
    return jsonify(success=True, phone=phone, message="Phone number saved.")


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
            (user["user_id"],),
        ).fetchall()
        provisional_total = conn.execute(
            """SELECT COALESCE(SUM(amount), 0) AS total
               FROM provisional_deposits
               WHERE user_id=? AND status='PROVISIONAL'""",
            (user["user_id"],),
        ).fetchone()["total"]

    can_play = balance >= max(MIN_PLAY_BALANCE, CARTELA_STAKE)
    return jsonify(
        success=True,
        status="success",
        telegram_id=user["telegram_id"],
        first_name=user["first_name"],
        phone=user["phone_number"],
        phone_number=user["phone_number"],
        balance=balance,
        available_balance=balance,
        provisional_deposits=round(float(provisional_total), 2),
        transactions=[dict(row) for row in transactions],
        can_select_cartela=can_play,
        can_play=can_play,
        required_balance=MIN_PLAY_BALANCE,
    )


# ============================================================
# DEPOSIT RECEIPT SUBMISSION & FRESHNESS CHECK
# ============================================================

RECEIPT_TIME_PATTERNS = [
    (
        r"\b(20\d{2}-\d{2}-\d{2}[T\s]\d{2}:\d{2}(?::\d{2})?)(?:Z|[+-]\d{2}:?\d{2})?\b",
        ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"],
    ),
    (
        r"\b(\d{2}/\d{2}/20\d{2}\s+\d{2}:\d{2}(?::\d{2})?)\b",
        ["%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"],
    ),
    (
        r"\b(\d{2}-\d{2}-20\d{2}\s+\d{2}:\d{2}(?::\d{2})?)\b",
        ["%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M"],
    ),
]


def extract_receipt_timestamp(receipt_text):
    text = str(receipt_text or "")
    for regex, formats in RECEIPT_TIME_PATTERNS:
        match = re.search(regex, text)
        if not match:
            continue
        raw_ts = match.group(1).replace("T", " ").strip()
        for fmt in formats:
            try:
                dt = datetime.strptime(raw_ts, fmt)
                return dt.replace(tzinfo=EAT_TZ)
            except ValueError:
                continue
    return None


def validate_receipt_freshness(receipt_text, supplied_ts=None):
    receipt_dt = None
    if supplied_ts not in (None, ""):
        try:
            epoch = float(supplied_ts)
            receipt_dt = datetime.fromtimestamp(epoch, tz=timezone.utc)
        except (TypeError, ValueError):
            receipt_dt = extract_receipt_timestamp(str(supplied_ts))
    if receipt_dt is None:
        receipt_dt = extract_receipt_timestamp(receipt_text)
    if receipt_dt is None:
        return (
            False,
            "Receipt must include a valid payment date and time (within 1-2 minutes).",
            "ደረሰኙ ትክክለኛ የክፍያ ቀን እና ሰዓት (በ1-2 ደቂቃ ውስጥ) መያዝ አለበት።",
        )

    now_dt = datetime.now(timezone.utc)
    age_seconds = (now_dt - receipt_dt.astimezone(timezone.utc)).total_seconds()
    if age_seconds < -RECEIPT_FUTURE_SKEW_SECONDS:
        return (
            False,
            "Receipt timestamp is in the future.",
            "የደረሰኙ ሰዓት ከአሁኑ በላይ ነው።",
        )
    if age_seconds > RECEIPT_MAX_AGE_SECONDS:
        minutes = max(1, RECEIPT_MAX_AGE_SECONDS // 60)
        return (
            False,
            f"Expired receipt. Only transfers within the last {minutes} minutes are accepted during play.",
            "ጊዜው ያለፈ ደረሰኝ ነው። በጨዋታ ወቅት የቅርብ 1-2 ደቂቃ ክፍያ ብቻ ይቀበላል።",
        )
    return True, "", ""


def extract_payer_phone(receipt):
    text = str(receipt or "")
    normalized = re.sub(r"[()]+", " ", text)
    labelled = re.search(
        r"(?:from|sender(?:'s)?(?:\s+(?:phone|mobile|account))?|payer(?:'s)?(?:\s+(?:phone|mobile|account))?|customer(?:\s+(?:phone|mobile))?|ተከፋይ|ከ|ከፋይ|የከፋይ\s*ስልክ)\s*[:：#-]?\s*(\+?251\s*[79](?:[\s-]*\d){8}|0[79](?:[\s-]*\d){8})",
        normalized, re.I
    )
    candidates = []
    if labelled:
        candidates.append(labelled.group(1))
    candidates.extend(re.findall(r"\+?251\s*[79](?:[\s-]*\d){8}|0[79](?:[\s-]*\d){8}", normalized))
    recipient = re.sub(r"\D", "", PAYMENT_PHONE)
    for raw in candidates:
        digits = re.sub(r"\D", "", raw)
        if digits.startswith("251") and len(digits) == 12:
            digits = "0" + digits[3:]
        if len(digits) == 9 and digits[0] in "79":
            digits = "0" + digits
        if len(digits) == 10 and digits[0] == "0" and digits[1] in "79" and digits != recipient:
            return digits
    return ""


def extract_receipt_details(receipt, supplied_amount=None, supplied_reference=None, allow_generated_ref=False):
    amount = None
    reference = re.sub(r"[^A-Za-z0-9\-]", "", str(supplied_reference or "").strip())[:50]
    text = str(receipt or "")
    cleaned = re.sub(
        r"(?i)\b(?:your\s+)?(?:current\s+|available\s+|new\s+)?balance(?:\s+is)?\s*[:=\-]?\s*(?:ETB|BIRR|ብር)?\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?(?:\s*(?:ETB|BIRR|ብር))?",
        " ",
        text,
    )

    if supplied_amount not in (None, ""):
        try:
            amount = float(str(supplied_amount).replace(",", "").strip())
        except (TypeError, ValueError):
            return None

    if amount is None:
        amount_patterns = [
            r"(?:received|sent|transferred|paid|credited|amount|total|የተከፈለ|መጠን)\s*(?:an?\s+amount\s+of\s+)?(?:ETB|BIRR|ብር)?\s*[:：-]?\s*([0-9,]+(?:\.[0-9]{1,2})?)",
            r"(?:ETB|BIRR)\s*([0-9,]+(?:\.[0-9]{1,2})?)",
            r"([0-9,]+(?:\.[0-9]{1,2})?)\s*(?:ETB|Birr|ብር)",
        ]
        for pattern in amount_patterns:
            match = re.search(pattern, cleaned, re.I)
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
            re.I,
        )
        if url_match:
            reference = url_match.group(1).strip()

    if not reference:
        reference_patterns = [
            r"(?:transaction\s*(?:id|no\.?|number|reference)?|reference|txn\s*(?:id|no\.?|number)?|receipt\s*(?:id|no\.?|number)?|ref\s*(?:no\.?|number)?)\s*(?:number\s*)?(?:is\s*)?[:#=\-]?\s*([A-Z0-9\-]{3,50})",
            r"(?:የግብይት\s*(?:ቁጥር|መለያ)|የደረሰኝ\s*ቁጥር)\s*[:#=\-]?\s*([A-Z0-9\-]{3,50})",
        ]
        for pattern in reference_patterns:
            match = re.search(pattern, text, re.I)
            if match:
                reference = match.group(1).strip()
                break

    if not reference:
        standalone = re.fullmatch(r"[A-Za-z0-9\-]{5,50}", text.strip())
        if standalone:
            reference = text.strip()
            if amount is None:
                amount = CARTELA_STAKE

    if not reference and allow_generated_ref and text.strip():
        digest = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16].upper()
        reference = f"TB-{digest}"

    if amount is None or not reference or not (MIN_DEPOSIT <= amount <= MAX_DEPOSIT):
        return None
    if len(reference) < 3 or len(reference) > 50:
        return None
    return round(amount, 2), reference, extract_payer_phone(text)


def record_provisional_deposit(conn, user_id, amount, reference, receipt, payer_phone="", status="PROVISIONAL"):
    cur = conn.execute(
        """INSERT INTO provisional_deposits(
               user_id,amount,payer_reference,receipt_text,payer_phone,status
           ) VALUES(?,?,?,?,?,?)""",
        (user_id, amount, reference, receipt, payer_phone, status),
    )
    deposit_id = cur.lastrowid
    if status == "CREDITED":
        add_ledger_entry(conn, user_id, amount, "DEPOSIT_RECEIPT", reference)
    else:
        add_ledger_entry(conn, user_id, amount, "PROVISIONAL_DEPOSIT", f"deposit_{deposit_id}")
    return deposit_id


@app.post("/api/deposit")
@app.post("/api/deposit/receipt")
def player_deposit():
    user, error = require_user()
    if error:
        return error

    data = request.get_json(silent=True) or {}
    receipt = str(data.get("receipt", data.get("receipt_text", ""))).strip()
    details = extract_receipt_details(
        receipt,
        data.get("amount"),
        data.get("payer_reference", data.get("reference")),
        allow_generated_ref=True,
    )
    if len(receipt) < 3 or len(receipt) > 5000 or not details:
        return jsonify(
            success=False,
            error="Submit the receipt text, amount and transaction reference.",
            error_am="የደረሰኙን ጽሑፍ፣ መጠን እና የግብይት ቁጥር ያስገቡ።",
        ), 400

    fresh_ok, fresh_err, fresh_err_am = validate_receipt_freshness(
        receipt, data.get("paid_at") or data.get("timestamp")
    )
    if not fresh_ok:
        return jsonify(success=False, error=fresh_err, error_am=fresh_err_am), 400

    amount, reference, payer_phone = details
    phone = normalize_phone(data.get("phone") or data.get("phone_number") or payer_phone)
    status = "CREDITED" if AUTO_CREDIT_RECEIPTS else "PROVISIONAL"

    try:
        with db_transaction() as conn:
            if REQUIRE_ACTIVE_PLAY_RECEIPT:
                room_check = _current_room(conn)
                if room_check["status"] not in ("OPEN", "REGISTRATION", "PREPARATION", "PLAYING"):
                    return jsonify(
                        success=False,
                        error="Receipts are only accepted during an active game round.",
                        error_am="ደረሰኝ የሚቀበለው በንቁ የጨዋታ ዙር ውስጥ ብቻ ነው።",
                    ), 409
            if phone:
                conn.execute("UPDATE users SET phone_number=? WHERE user_id=?", (phone, user["user_id"]))
            deposit_id = record_provisional_deposit(
                conn, user["user_id"], amount, reference, receipt, payer_phone, status=status
            )
            room = ensure_open_selection_window(conn)
            balance = balance_for(conn, user["user_id"])
    except sqlite3.IntegrityError:
        return jsonify(
            success=False,
            error="This transaction reference has already been submitted.",
            error_am="ይህ የግብይት ቁጥር ከዚህ በፊት ተመዝግቧል።",
        ), 409

    return jsonify(
        success=True,
        status=status,
        amount=amount,
        credited_amount=amount,
        reference=reference,
        deposit_id=deposit_id,
        payer_phone_extracted=bool(payer_phone),
        balance=balance,
        available_balance=balance,
        room_id=room["room_id"] if room else None,
        selection_seconds=SELECTION_SECONDS,
        can_play=balance >= MIN_PLAY_BALANCE,
        can_select_cartela=balance >= MIN_PLAY_BALANCE,
        required_balance=MIN_PLAY_BALANCE,
        deposit_credited=True,
        balance_message="Playing credit recorded immediately in your wallet.",
        message="Receipt submitted. You can select a cartela now.",
        message_am="ደረሰኙ ተልኳል። አሁን ካርቴላ መምረጥ ይችላሉ።",
    )


@app.post("/api/bot/deposit")
def bot_deposit():
    supplied = request.headers.get("X-Bot-Secret", "")
    if not BOT_API_SECRET or not hmac.compare_digest(supplied, BOT_API_SECRET):
        return jsonify(success=False, error="Unauthorized bot request."), 401

    data = request.get_json(silent=True) or {}
    telegram_id = str(data.get("telegram_id") or data.get("user_id") or "").strip()
    receipt = str(data.get("receipt") or data.get("receipt_text") or "BOT_RECEIPT").strip()
    if not telegram_id.isdigit():
        return jsonify(success=False, error="Invalid Telegram user."), 400
    if len(receipt) < 3 or len(receipt) > 5000:
        return jsonify(success=False, error="Receipt text is incomplete."), 400

    details = extract_receipt_details(
        receipt,
        data.get("amount"),
        data.get("payer_reference") or data.get("reference"),
        allow_generated_ref=True,
    )
    if not details:
        return jsonify(success=False, error="Could not identify payment amount and transaction reference."), 400

    fresh_ok, fresh_err, fresh_err_am = validate_receipt_freshness(
        receipt, data.get("paid_at") or data.get("timestamp")
    )
    if not fresh_ok:
        return jsonify(success=False, error=fresh_err, error_am=fresh_err_am), 400

    amount, reference, payer_phone = details
    credit_now = bool(data.get("credit_now", True))
    status = "CREDITED" if credit_now else "PROVISIONAL"
    phone = normalize_phone(data.get("phone_number") or data.get("phone") or payer_phone)

    try:
        with db_transaction() as conn:
            user = get_or_create_user(
                conn,
                telegram_id,
                first_name=data.get("first_name", ""),
                username=data.get("username", ""),
                phone_number=phone,
            )
            deposit_id = record_provisional_deposit(
                conn, user["user_id"], amount, reference, receipt, payer_phone, status=status
            )
            room = ensure_open_selection_window(conn)
            balance = balance_for(conn, user["user_id"])
    except sqlite3.IntegrityError:
        return jsonify(success=False, error="This transaction reference has already been submitted."), 409

    return jsonify(
        success=True,
        status=status,
        amount=amount,
        amount_credited=amount if credit_now else 0,
        reference=reference,
        deposit_id=deposit_id,
        payer_phone_extracted=bool(payer_phone),
        balance=balance,
        room_id=room["room_id"] if room else None,
        selection_seconds=SELECTION_SECONDS,
        can_select_cartela=balance >= MIN_PLAY_BALANCE,
        message="Receipt submitted. Playing credit recorded immediately.",
    )


@app.get("/api/deposits/<int:deposit_id>")
def deposit_status(deposit_id):
    user, error = require_user()
    if error:
        return error

    with db_read() as conn:
        row = conn.execute(
            "SELECT deposit_id,amount,payer_reference,status,admin_note,created_at,reviewed_at FROM provisional_deposits WHERE deposit_id=? AND user_id=?",
            (deposit_id, user["user_id"]),
        ).fetchone()
    if not row:
        return jsonify(success=False, error="Deposit not found."), 404
    return jsonify(success=True, status="success", deposit=dict(row))


# ============================================================
# GAME STATE, CARTELA SELECTION, CLAIM & HISTORY
# ============================================================

@app.get("/api/game/state")
def game_state():
    user = authenticated_user()
    uid = user["user_id"] if user else None
    with db_transaction() as conn:
        room = _current_room(conn)
        payload = _room_payload(conn, room, user_id=uid)
        payload["balance"] = balance_for(conn, uid) if uid else 0.0
    return jsonify(success=True, status="success", **payload)


@app.post("/api/cartela/select")
@app.post("/api/game/select-cartela")
def select_cartela():
    user, error = require_user()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    cartela_no = int(data.get("cartela_no") or data.get("cartela") or 0)
    if not (1 <= cartela_no <= MAX_CARTELAS):
        return jsonify(success=False, error=f"Select a cartela between 1 and {MAX_CARTELAS}."), 400

    with db_transaction() as conn:
        room = ensure_open_selection_window(conn)
        rid = room["room_id"]
        if room["status"] not in ("OPEN", "REGISTRATION"):
            return jsonify(success=False, error="Cartela selection is closed for this round."), 409

        existing_mine = conn.execute(
            "SELECT cartela_no, numbers_json FROM cartelas WHERE room_id=? AND user_id=?",
            (rid, user["user_id"]),
        ).fetchone()
        if existing_mine:
            matrix = json.loads(existing_mine["numbers_json"])
            return jsonify(
                success=True,
                cartela_no=int(existing_mine["cartela_no"]),
                matrix=matrix,
                balance=balance_for(conn, user["user_id"]),
                room_id=rid,
            )

        taken = conn.execute(
            "SELECT user_id FROM cartelas WHERE room_id=? AND cartela_no=?",
            (rid, cartela_no),
        ).fetchone()
        if taken:
            return jsonify(success=False, error="Cartela already taken."), 409

        bal = balance_for(conn, user["user_id"])
        if bal < CARTELA_STAKE:
            return jsonify(
                success=False,
                error=f"Insufficient balance. Need at least {CARTELA_STAKE:.2f} ETB.",
                error_am=f"በቂ ሂሳብ የለዎትም። ቢያንስ {CARTELA_STAKE:.0f} ብር ያስገቡ።",
            ), 400

        matrix = generate_cartela(rid, cartela_no)
        try:
            conn.execute(
                "INSERT INTO cartelas(room_id, cartela_no, user_id, numbers_json) VALUES(?, ?, ?, ?)",
                (rid, cartela_no, user["user_id"], json.dumps(matrix)),
            )
            add_ledger_entry(
                conn,
                user["user_id"],
                -CARTELA_STAKE,
                "CARTELA_STAKE",
                f"room_{rid}_card_{cartela_no}_user_{user['user_id']}",
            )
        except sqlite3.IntegrityError:
            return jsonify(success=False, error="Cartela already taken."), 409

        new_bal = balance_for(conn, user["user_id"])
        payload = _room_payload(conn, room, user_id=user["user_id"])

    return jsonify(
        success=True,
        cartela_no=cartela_no,
        matrix=matrix,
        balance=new_bal,
        room_id=rid,
        **payload,
    )


@app.post("/api/game/claim")
@app.post("/api/bingo/claim")
def claim_bingo():
    user, error = require_user()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    requested_room = data.get("room_id")

    with db_transaction() as conn:
        room = _current_room(conn)
        rid = int(requested_room) if requested_room else int(room["room_id"])
        room_row = conn.execute("SELECT * FROM game_rooms WHERE room_id=?", (rid,)).fetchone()
        if not room_row:
            return jsonify(success=False, error="Game room not found."), 404

        existing = conn.execute(
            "SELECT * FROM game_results WHERE room_id=?", (rid,)
        ).fetchone()
        if existing:
            return jsonify(
                success=False,
                error="Winner already declared for this round.",
                winner_user_id=existing["user_id"],
                cartela_no=existing["cartela_no"],
            ), 409

        card_row = conn.execute(
            "SELECT cartela_no, numbers_json FROM cartelas WHERE room_id=? AND user_id=?",
            (rid, user["user_id"]),
        ).fetchone()
        if not card_row:
            return jsonify(success=False, error="You do not have a cartela in this round."), 400

        called = [
            int(r["number"])
            for r in conn.execute("SELECT number FROM called_numbers WHERE room_id=?", (rid,)).fetchall()
        ]
        matrix = json.loads(card_row["numbers_json"])
        patterns = winning_patterns(matrix, called)
        if not patterns:
            return jsonify(
                success=False,
                error="No valid BINGO line yet against called numbers.",
                error_am="እስካሁን የተጠሩ ቁጥሮች ላይ የተሟላ ቢንጎ መስመር የለም።",
            ), 400

        cartela_count = conn.execute(
            "SELECT COUNT(*) AS n FROM cartelas WHERE room_id=?", (rid,)
        ).fetchone()["n"]
        prize = round(cartela_count * CARTELA_STAKE * PRIZE_RATE, 2)

        conn.execute(
            """INSERT INTO game_results(room_id, user_id, cartela_no, winning_pattern, prize_amount)
               VALUES(?, ?, ?, ?, ?)""",
            (rid, user["user_id"], card_row["cartela_no"], ",".join(patterns), prize),
        )
        conn.execute(
            """UPDATE game_rooms
               SET status='COMPLETED', winner_user_id=?, winner_cartela=?, prize_amount=?, completed_at=CURRENT_TIMESTAMP
               WHERE room_id=?""",
            (user["user_id"], card_row["cartela_no"], prize, rid),
        )
        if prize > 0:
            add_ledger_entry(conn, user["user_id"], prize, "BINGO_PRIZE", f"room_{rid}")

        new_bal = balance_for(conn, user["user_id"])
        updated_room = conn.execute("SELECT * FROM game_rooms WHERE room_id=?", (rid,)).fetchone()
        payload = _room_payload(conn, updated_room, user_id=user["user_id"])
        winner_info = payload.get("winner")

    return jsonify(
        success=True,
        winner_declared=True,
        winner=winner_info,
        patterns=patterns,
        prize_amount=prize,
        balance=new_bal,
        room=payload["room"],
        time_remaining=payload["time_remaining"],
        called_numbers=payload["called_numbers"],
        last_number=payload["last_number"],
        taken_cartelas=payload["taken_cartelas"],
        cartela=payload["cartela"],
        recent_winners=payload["recent_winners"],
        stats=payload["stats"],
    )


@app.get("/api/history")
@app.get("/api/game/history")
def game_history():
    with db_read() as conn:
        rows = conn.execute(
            """SELECT gr.room_id, gr.cartela_no, gr.winning_pattern, gr.prize_amount, gr.created_at,
                      u.first_name, u.username, u.telegram_id, u.phone_number
               FROM game_results gr
               JOIN users u ON u.user_id = gr.user_id
               ORDER BY gr.result_id DESC LIMIT 50""",
        ).fetchall()
    items = [
        {
            "room_id": int(r["room_id"]),
            "cartela_no": int(r["cartela_no"]),
            "pattern": r["winning_pattern"],
            "prize_amount": float(r["prize_amount"] or 0),
            "winner_name": r["first_name"] or r["username"] or r["telegram_id"],
            "telegram_id": r["telegram_id"],
            "phone_number": r["phone_number"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]
    return jsonify(success=True, status="success", winners=items, history=items)


# ============================================================
# MANAGER AUTHENTICATION AND DASHBOARD
# ============================================================

def manager_authorized():
    supplied = request.headers.get("X-Manager-PIN", request.headers.get("X-Admin-Pin", "")).strip()
    return bool(ADMIN_PIN) and hmac.compare_digest(supplied, ADMIN_PIN)


def manager_guard():
    if not manager_authorized():
        return jsonify(
            success=False,
            status="error",
            error="Manager authentication failed.",
            error_am="د مدیر د ننوتلو کوډ ناسم دی.",
        ), 401
    return None


@app.get("/api/manager/overview")
def manager_overview():
    denied = manager_guard()
    if denied:
        return denied

    with db_read() as conn:
        room = conn.execute(
            "SELECT * FROM game_rooms ORDER BY room_id DESC LIMIT 1"
        ).fetchone()
        deposits = conn.execute(
            """SELECT d.*,u.telegram_id,u.first_name,u.username,u.phone_number
               FROM provisional_deposits d JOIN users u ON u.user_id=d.user_id
               ORDER BY d.created_at DESC LIMIT 100"""
        ).fetchall()
        winners = conn.execute(
            """SELECT gr.result_id,gr.room_id,gr.cartela_no,gr.prize_amount,
                      gr.created_at,gr.winning_pattern,u.first_name,u.username,
                      u.phone_number,u.telegram_id
               FROM game_results gr JOIN users u ON u.user_id=gr.user_id
               ORDER BY gr.created_at DESC LIMIT 200"""
        ).fetchall()
        player_rows = conn.execute(
            """SELECT u.user_id,u.telegram_id,u.first_name,u.username,u.phone_number,u.created_at,
                      COALESCE((SELECT SUM(l.amount) FROM ledger_transactions l WHERE l.user_id=u.user_id),0) AS balance
               FROM users u ORDER BY u.created_at DESC LIMIT 500"""
        ).fetchall()
        players = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        deposit_count = conn.execute("SELECT COUNT(*) AS n FROM provisional_deposits").fetchone()["n"]
        total_balance = conn.execute("SELECT COALESCE(SUM(amount),0) AS n FROM ledger_transactions").fetchone()["n"]
        total_deposits = conn.execute(
            "SELECT COALESCE(SUM(amount),0) AS n FROM provisional_deposits WHERE status IN ('PROVISIONAL','CREDITED','VERIFIED')"
        ).fetchone()["n"]

    deposit_list = []
    for row in deposits:
        item = dict(row)
        item["id"] = item["deposit_id"]
        item["reference"] = item["payer_reference"]
        deposit_list.append(item)

    winner_list = []
    for index, row in enumerate(winners, start=1):
        item = dict(row)
        item["row_no"] = index
        item["winner_name"] = item.get("first_name") or item.get("username") or item.get("telegram_id")
        item["session"] = item["room_id"]
        item["date"] = item["created_at"]
        winner_list.append(item)

    return jsonify(
        success=True,
        status="success",
        room_id=room["room_id"] if room else None,
        current_room=room["room_id"] if room else None,
        game_status=room["status"] if room else "WAITING",
        players_count=players,
        deposits_count=deposit_count,
        winners_count=len(winner_list),
        players=[{
            **dict(row),
            "name": row["first_name"] or row["username"] or row["telegram_id"],
            "uid": row["telegram_id"],
            "phone": row["phone_number"],
        } for row in player_rows],
        winners=winner_list,
        deposits=deposit_list,
        total_deposits=round(float(total_deposits), 2),
        total_balance=round(float(total_balance), 2),
    )


if __name__ == "__main__":
    start_game_engine()
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
