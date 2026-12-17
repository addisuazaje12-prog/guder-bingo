import hashlib
import hmac
import json
import logging
import os
import random
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import parse_qsl

from flask import Flask, abort, jsonify, make_response, request, send_from_directory

# ============================================================
# CONFIGURATION
# ============================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DB_PATH = os.environ.get(
    "GUDER_DB_PATH",
    os.environ.get("DATABASE_PATH", os.path.join(BASE_DIR, "guder_bingo.db")),
)
AUDIO_DIR = os.path.join(BASE_DIR, "bingo_amharic_audio")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
BOT_API_SECRET = os.environ.get("BOT_API_SECRET", "").strip()

APP_ENV = os.environ.get("APP_ENV", "production").strip().lower()

MANAGER_PIN = (
    os.environ.get("ADMIN_PIN")
    or os.environ.get("MANAGER_PIN")
    or ("191919" if APP_ENV == "development" else "1234")
).strip()

ADMIN_PIN = MANAGER_PIN

PAYMENT_PHONE = (
    os.environ.get("TELEBIRR_NUMBER")
    or os.environ.get("PAYMENT_PHONE")
    or "0913706670"
).strip()

MIN_DEPOSIT = float(os.environ.get("MIN_DEPOSIT_ETB", "1"))
MAX_DEPOSIT = float(os.environ.get("MAX_DEPOSIT_ETB", "100000"))

CARTELA_STAKE = float(
    os.environ.get("CARTELA_STAKE_ETB")
    or os.environ.get("CARTELA_STAKE")
    or "10"
)

MIN_PLAY_BALANCE = float(
    os.environ.get("MIN_PLAY_BALANCE_ETB", str(CARTELA_STAKE))
)

MAX_CARTELAS = 800

SELECTION_SECONDS = int(os.environ.get("ROUND_SECONDS", "30"))
ROUND_SECONDS = SELECTION_SECONDS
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

DEFAULT_FINDER_SOURCES = [
    ("Guder Bingo Official Channel", "Telegram Channel", "High", "Active"),
    ("Ethiopia Bingo Community", "Telegram Group", "High", "Active"),
    ("Addis Gaming & Referral Hub", "Telegram Group", "Medium", "Active"),
    ("TeleBirr Cash & Games Board", "Telegram Channel", "Medium", "Active"),
    ("Daily Bingo Winners Watch", "Telegram Channel", "Medium", "Active"),
]

DEFAULT_FINDER_CAMPAIGNS = [
    ("GUDER_LAUNCH", "Guder Bingo Launch Campaign", "Launch"),
    ("TELEGRAM_VIP", "Telegram VIP Players Push", "VIP"),
    ("FRIEND_INVITE", "Friend Referral Boost", "Referral"),
    ("WEEKEND_DERASH", "Weekend Derash Promo", "Promo"),
]

app = Flask(__name__, static_folder=BASE_DIR)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
db_lock = threading.Lock()

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("guder-bingo")


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ============================================================
# DATABASE
# ============================================================

def connect_db():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row

    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")

    return conn


get_conn = connect_db


@contextmanager
def db_transaction():
    with db_lock:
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
    with db_lock:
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


def seed_finder_defaults(conn):
    ts = now_iso()
    for name, stype, audience, status in DEFAULT_FINDER_SOURCES:
        conn.execute(
            """INSERT OR IGNORE INTO finder_sources(
                   name, source_type, audience_level, status, last_seen_at
               ) VALUES(?,?,?,?,?)""",
            (name, stype, audience, status, ts),
        )

    for code, title, _tag in DEFAULT_FINDER_CAMPAIGNS:
        invite_link = f"https://t.me/guderbingo_bot?start={code}"
        conn.execute(
            """INSERT OR IGNORE INTO finder_campaigns(
                   campaign_code, title, invite_link
               ) VALUES(?,?,?)""",
            (code, title, invite_link),
        )


def init_db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)

    with db_transaction() as conn:
        statements = [
            """CREATE TABLE IF NOT EXISTS players (
                telegram_id TEXT PRIMARY KEY,
                first_name TEXT NOT NULL DEFAULT 'Player',
                phone_number TEXT NOT NULL DEFAULT '',
                balance REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS rooms (
                room_id INTEGER PRIMARY KEY AUTOINCREMENT,
                status TEXT NOT NULL DEFAULT 'OPEN',
                stake REAL NOT NULL DEFAULT 10,
                round_deadline REAL NOT NULL DEFAULT 0,
                called_numbers TEXT NOT NULL DEFAULT '[]',
                winner_telegram_id TEXT NOT NULL DEFAULT '',
                winner_name TEXT NOT NULL DEFAULT '',
                winner_cartela INTEGER,
                winner_prize REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS selections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                telegram_id TEXT NOT NULL,
                cartela_no INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(room_id, cartela_no),
                UNIQUE(room_id, telegram_id)
            )""",
            """CREATE TABLE IF NOT EXISTS winners (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                telegram_id TEXT NOT NULL DEFAULT '',
                winner_name TEXT NOT NULL DEFAULT '',
                phone_number TEXT NOT NULL DEFAULT '',
                cartela_no INTEGER NOT NULL DEFAULT 0,
                prize_amount REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS deposits (
                deposit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id TEXT NOT NULL,
                amount REAL NOT NULL DEFAULT 0,
                payer_phone TEXT NOT NULL DEFAULT '',
                payer_reference TEXT NOT NULL DEFAULT '',
                receipt_text TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'APPROVED',
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS transactions (
                txn_id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id TEXT NOT NULL,
                txn_type TEXT NOT NULL,
                amount REAL NOT NULL DEFAULT 0,
                reference_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS finder_sources (
                source_id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                source_type TEXT NOT NULL DEFAULT 'Telegram Channel / Group',
                audience_level TEXT NOT NULL DEFAULT 'Medium',
                status TEXT NOT NULL DEFAULT 'Active',
                last_seen_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS finder_campaigns (
                campaign_id INTEGER PRIMARY KEY AUTOINCREMENT,
                campaign_code TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                invite_link TEXT NOT NULL,
                clicks_count INTEGER NOT NULL DEFAULT 0,
                registrations_count INTEGER NOT NULL DEFAULT 0,
                first_deposits_count INTEGER NOT NULL DEFAULT 0,
                first_games_count INTEGER NOT NULL DEFAULT 0,
                returning_players_count INTEGER NOT NULL DEFAULT 0
            )""",
            """CREATE TABLE IF NOT EXISTS finder_announcements (
                announcement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_name TEXT NOT NULL DEFAULT 'Manual',
                observed_handle TEXT NOT NULL,
                prize_text TEXT NOT NULL DEFAULT '',
                source_mode TEXT NOT NULL DEFAULT 'Text',
                post_link TEXT NOT NULL DEFAULT '',
                appearance_count INTEGER NOT NULL DEFAULT 1,
                is_repeat_winner INTEGER NOT NULL DEFAULT 0,
                verification_status TEXT NOT NULL DEFAULT 'Observed',
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS finder_referrals (
                referral_id INTEGER PRIMARY KEY AUTOINCREMENT,
                invitee_telegram_id TEXT NOT NULL,
                invitee_name TEXT NOT NULL DEFAULT '',
                campaign_code TEXT NOT NULL DEFAULT '',
                referrer_telegram_id TEXT NOT NULL DEFAULT '',
                stage TEXT NOT NULL DEFAULT 'Invited',
                first_deposit TEXT NOT NULL DEFAULT 'No',
                first_game TEXT NOT NULL DEFAULT 'No',
                returning_player TEXT NOT NULL DEFAULT 'No',
                updated_at TEXT NOT NULL
            )""",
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

        cur = conn.execute("SELECT room_id FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
        if not cur:
            conn.execute(
                """INSERT INTO rooms
                   (status, stake, round_deadline, called_numbers, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                ("OPEN", CARTELA_STAKE, time.time() + SELECTION_SECONDS, "[]", now_iso()),
            )

        latest = conn.execute(
            """SELECT room_id, status
               FROM game_rooms
               ORDER BY room_id DESC LIMIT 1"""
        ).fetchone()

        if not latest:
            conn.execute(
                """INSERT INTO game_rooms(status, selection_ends_at)
                   VALUES('OPEN', ?)""",
                (int(time.time()) + SELECTION_SECONDS,),
            )

        seed_finder_defaults(conn)


try:
    init_db()
except Exception:
    log.exception("Initial database setup failed")


# ============================================================
# AUTHENTICATION & PLAYER HELPERS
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
            hashlib.sha256,
        ).digest()

        expected = hmac.new(
            secret,
            check_string.encode(),
            hashlib.sha256,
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
            (telegram_id,),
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


def get_player_id():
    hdr_id = (request.headers.get("X-Telegram-User-Id") or "").strip()
    if hdr_id:
        return hdr_id

    q_id = (request.args.get("telegram_id") or "").strip()
    if q_id:
        return q_id

    return "guest_demo"


def ensure_player(conn, telegram_id, first_name="Player"):
    row = conn.execute(
        "SELECT * FROM players WHERE telegram_id = ?",
        (telegram_id,),
    ).fetchone()

    if row:
        return dict(row)

    conn.execute(
        """INSERT INTO players
           (telegram_id, first_name, phone_number, balance, created_at)
           VALUES (?, ?, '', 0, ?)""",
        (telegram_id, first_name or "Player", now_iso()),
    )
    conn.commit()

    row = conn.execute(
        "SELECT * FROM players WHERE telegram_id = ?",
        (telegram_id,),
    ).fetchone()

    return dict(row)


def is_authorized_manager():
    provided = (
        request.headers.get("X-Manager-PIN")
        or request.args.get("pin")
        or ""
    ).strip()
    return bool(MANAGER_PIN) and provided == MANAGER_PIN


def require_manager():
    if not is_authorized_manager():
        return jsonify(
            success=False,
            error="Unauthorized manager PIN",
        ), 401
    return None


def check_bot_secret():
    if not BOT_API_SECRET:
        return False
    supplied_secret = (request.headers.get("X-Bot-Secret") or "").strip()
    return hmac.compare_digest(supplied_secret, BOT_API_SECRET)


# ============================================================
# WALLET AND GAME HELPERS
# ============================================================

def balance_for(conn, user_id):
    row = conn.execute(
        """SELECT COALESCE(SUM(amount),0) AS balance
           FROM ledger_transactions
           WHERE user_id=?""",
        (user_id,),
    ).fetchone()
    return round(float(row["balance"]), 2)


def add_ledger_entry(conn, user_id, amount, txn_type, reference):
    reference_id = f"{txn_type}_{reference}"
    conn.execute(
        """INSERT INTO ledger_transactions(
               txn_id, user_id, amount, txn_type, reference_id
           ) VALUES(?,?,?,?,?)""",
        (
            f"{txn_type}_{reference}_{time.time_ns()}",
            user_id,
            round(float(amount), 2),
            txn_type,
            reference_id,
        ),
    )


def generate_cartela_matrix(cartela_no):
    rng = random.Random(int(cartela_no) * 7919)
    ranges = [
        range(1, 16),
        range(16, 31),
        range(31, 46),
        range(46, 61),
        range(61, 76),
    ]
    cols = [rng.sample(list(r), 5) for r in ranges]

    matrix = []
    for row_idx in range(5):
        row = []
        for col_idx in range(5):
            if row_idx == 2 and col_idx == 2:
                row.append("FREE")
            else:
                row.append(cols[col_idx][row_idx])
        matrix.append(row)
    return matrix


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


def check_card_bingo(matrix, called_set):
    return has_winning_line(matrix, list(called_set or []))


def get_or_create_active_room(conn):
    room = conn.execute(
        """SELECT * FROM rooms
           WHERE status IN ('OPEN', 'PREPARING', 'RUNNING')
           ORDER BY room_id DESC LIMIT 1"""
    ).fetchone()

    if room:
        return dict(room)

    conn.execute(
        """INSERT INTO rooms
           (status, stake, round_deadline, called_numbers, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        ("OPEN", CARTELA_STAKE, time.time() + ROUND_SECONDS, "[]", now_iso()),
    )
    conn.commit()

    room = conn.execute(
        "SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1"
    ).fetchone()
    return dict(room)


def advance_room_state(conn, room):
    now_ts = time.time()
    status = room["status"]
    deadline = float(room.get("round_deadline") or 0)
    called = json.loads(room.get("called_numbers") or "[]")

    if status == "OPEN":
        if deadline <= 0:
            deadline = now_ts + ROUND_SECONDS
            conn.execute(
                "UPDATE rooms SET round_deadline = ? WHERE room_id = ?",
                (deadline, room["room_id"]),
            )
            conn.commit()

        elif now_ts >= deadline:
            sel_count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM selections WHERE room_id = ?",
                (room["room_id"],),
            ).fetchone()["cnt"]

            if sel_count > 0:
                next_deadline = now_ts + 3
                conn.execute(
                    """UPDATE rooms
                       SET status = 'PREPARING', round_deadline = ?
                       WHERE room_id = ?""",
                    (next_deadline, room["room_id"]),
                )
                conn.commit()
                status = "PREPARING"
                deadline = next_deadline
            else:
                next_deadline = now_ts + ROUND_SECONDS
                conn.execute(
                    "UPDATE rooms SET round_deadline = ? WHERE room_id = ?",
                    (next_deadline, room["room_id"]),
                )
                conn.commit()
                deadline = next_deadline

    if status == "PREPARING" and now_ts >= deadline:
        next_call_at = now_ts + 2.5
        conn.execute(
            """UPDATE rooms
               SET status = 'RUNNING', round_deadline = ?
               WHERE room_id = ?""",
            (next_call_at, room["room_id"]),
        )
        conn.commit()
        status = "RUNNING"
        deadline = next_call_at

    if status == "RUNNING" and now_ts >= deadline:
        remaining = [n for n in range(1, 76) if n not in called]

        if remaining:
            picked = random.choice(remaining)
            called.append(picked)
            next_call_at = now_ts + 3.0

            conn.execute(
                """UPDATE rooms
                   SET called_numbers = ?, round_deadline = ?
                   WHERE room_id = ?""",
                (json.dumps(called), next_call_at, room["room_id"]),
            )
            conn.commit()

        else:
            conn.execute(
                "UPDATE rooms SET status = 'FINISHED' WHERE room_id = ?",
                (room["room_id"],),
            )
            conn.execute(
                """INSERT INTO rooms
                   (status, stake, round_deadline, called_numbers, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                ("OPEN", CARTELA_STAKE, now_ts + ROUND_SECONDS, "[]", now_iso()),
            )
            conn.commit()

            room = conn.execute(
                "SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1"
            ).fetchone()
            return dict(room)

    updated = conn.execute(
        "SELECT * FROM rooms WHERE room_id = ?",
        (room["room_id"],),
    ).fetchone()
    return dict(updated)


def create_next_room(conn):
    conn.execute(
        """INSERT INTO game_rooms(status, selection_ends_at)
           VALUES('OPEN', ?)""",
        (int(time.time()) + SELECTION_SECONDS,),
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
                    """SELECT strftime('%s', completed_at) AS t
                       FROM game_rooms WHERE room_id=?""",
                    (latest["room_id"],),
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
                    (now + SELECTION_SECONDS, rid),
                )

            elif now >= int(end):
                count = conn.execute(
                    """SELECT COUNT(*) AS n
                       FROM cartelas WHERE room_id=?""",
                    (rid,),
                ).fetchone()["n"]

                if count == 0:
                    conn.execute(
                        """UPDATE game_rooms
                           SET status='CANCELLED',
                               completed_at=CURRENT_TIMESTAMP
                           WHERE room_id=?""",
                        (rid,),
                    )

                else:
                    conn.execute(
                        """UPDATE game_rooms
                           SET status='PREPARATION',
                               preparation_ends_at=?
                           WHERE room_id=?""",
                        (now + PREPARATION_SECONDS, rid),
                    )

        elif status == "PREPARATION":
            prep_end = row_get(room, "preparation_ends_at")
            if prep_end and now >= int(prep_end):
                conn.execute(
                    """UPDATE game_rooms
                       SET status='PLAYING'
                       WHERE room_id=?""",
                    (rid,),
                )

        elif status == "PLAYING":
            last = conn.execute(
                """SELECT strftime('%s', called_at) AS t
                   FROM called_numbers
                   WHERE room_id=?
                   ORDER BY call_id DESC LIMIT 1""",
                (rid,),
            ).fetchone()

            last_time = int(last["t"]) if last and last["t"] else 0

            if now - last_time >= NUMBER_CALL_INTERVAL:
                called = {
                    row["number"]
                    for row in conn.execute(
                        """SELECT number FROM called_numbers
                           WHERE room_id=?""",
                        (rid,),
                    ).fetchall()
                }

                remaining = [
                    n for n in range(1, 76)
                    if n not in called
                ]

                if remaining:
                    conn.execute(
                        """INSERT INTO called_numbers(room_id, number)
                           VALUES(?,?)""",
                        (rid, random.choice(remaining)),
                    )

                else:
                    conn.execute(
                        """UPDATE game_rooms
                           SET status='COMPLETED',
                               completed_at=CURRENT_TIMESTAMP
                           WHERE room_id=?""",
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
            time.sleep(2)

    threading.Thread(
        target=loop,
        daemon=True,
        name="guder-game-engine",
    ).start()


@app.before_request
def ensure_engine_started():
    start_game_engine()


@app.after_request
def add_cors_headers(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = (
        "Content-Type, X-Manager-PIN, X-Telegram-Init-Data, "
        "X-Telegram-User-Id, X-Bot-Secret, X-Test-User"
    )
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


@app.route("/<path:path>", methods=["OPTIONS"])
def options_handler(path):
    return make_response("", 204)


# ============================================================
# WEBSITE, AUDIO, HEALTH AND CONFIG
# ============================================================

@app.get("/")
def home():
    html_path = os.path.join(BASE_DIR, "index.html")
    if os.path.exists(html_path):
        return send_from_directory(
            BASE_DIR,
            "index.html",
            conditional=True,
        )
    return make_response(
        "<h1>Guder Bingo</h1><p>index.html not found.</p>",
        200,
        {"Content-Type": "text/html; charset=utf-8"},
    )


@app.get("/health")
@app.get("/api/health")
def health():
    try:
        with db_read() as conn:
            conn.execute("SELECT 1")

        return jsonify(
            success=True,
            status="ok",
            service="Guder Bingo API",
            database="connected",
            time=now_iso(),
        )

    except Exception:
        log.exception("Health check failed")

        return jsonify(
            success=False,
            status="error",
            service="Guder Bingo API",
            database="error",
        ), 500


@app.get("/bingo_amharic_audio/<path:filename>")
def amharic_audio(filename):
    directory = os.path.join(BASE_DIR, "bingo_amharic_audio")

    if not os.path.isdir(directory):
        abort(404)

    response = send_from_directory(
        directory,
        filename,
        conditional=True,
    )
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@app.get("/audio/<path:filename>")
def audio_alias(filename):
    for folder in (
        "bingo_amharic_audio",
        "audio",
        os.path.join("static", "audio"),
    ):
        directory = os.path.join(BASE_DIR, folder)
        if (
            os.path.isdir(directory)
            and os.path.isfile(os.path.join(directory, filename))
        ):
            return send_from_directory(
                directory,
                filename,
                conditional=True,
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
# PLAYER PROFILE & WALLET
# ============================================================

@app.post("/api/profile/phone")
def update_phone():
    user = authenticated_user()
    data = request.get_json(silent=True) or {}

    phone = re.sub(
        r"[\s\-]",
        "",
        str(data.get("phone", "")),
    )

    if not re.fullmatch(r"\+?[0-9]{9,15}", phone):
        return jsonify(
            success=False,
            error="Enter a valid phone number.",
        ), 400

    if user:
        with db_transaction() as conn:
            conn.execute(
                """UPDATE users SET phone_number=?
                   WHERE user_id=?""",
                (phone, user["user_id"]),
            )
        return jsonify(
            success=True,
            phone=phone,
            phone_number=phone,
            message="Phone number saved.",
        )

    pid = get_player_id()
    with db_transaction() as conn:
        ensure_player(conn, pid)
        conn.execute(
            "UPDATE players SET phone_number = ? WHERE telegram_id = ?",
            (phone, pid),
        )
        latest_deposit = conn.execute(
            """SELECT deposit_id FROM deposits
               WHERE telegram_id = ?
               ORDER BY deposit_id DESC LIMIT 1""",
            (pid,),
        ).fetchone()
        if latest_deposit:
            conn.execute(
                "UPDATE deposits SET payer_phone = ? WHERE deposit_id = ?",
                (phone, latest_deposit["deposit_id"]),
            )

    return jsonify(
        success=True,
        phone=phone,
        phone_number=phone,
        message="Phone number saved.",
    )


@app.get("/api/wallet")
def wallet():
    user = authenticated_user()
    if user:
        with db_read() as conn:
            balance = balance_for(conn, user["user_id"])

            transactions = conn.execute(
                """SELECT txn_id, amount, txn_type, reference_id, created_at
                   FROM ledger_transactions
                   WHERE user_id=?
                   ORDER BY created_at DESC LIMIT 50""",
                (user["user_id"],),
            ).fetchall()

            provisional_total = conn.execute(
                """SELECT COALESCE(SUM(amount),0) AS total
                   FROM provisional_deposits
                   WHERE user_id=? AND status='PROVISIONAL'""",
                (user["user_id"],),
            ).fetchone()["total"]

        can_play = balance >= MIN_PLAY_BALANCE

        return jsonify(
            success=True,
            status="success",
            telegram_id=user["telegram_id"],
            phone_number=user.get("phone_number") or "",
            balance=balance,
            available_balance=balance,
            provisional_deposits=round(float(provisional_total), 2),
            transactions=[dict(row) for row in transactions],
            can_select_cartela=can_play,
            can_play=can_play,
            required_balance=MIN_PLAY_BALANCE,
        )

    pid = get_player_id()
    with db_transaction() as conn:
        player = ensure_player(conn, pid)
        bal = float(player["balance"] or 0)
        return jsonify(
            success=True,
            status="success",
            telegram_id=player["telegram_id"],
            balance=bal,
            available_balance=bal,
            phone_number=player["phone_number"] or "",
            can_select_cartela=bal >= MIN_PLAY_BALANCE,
            can_play=bal >= MIN_PLAY_BALANCE,
            required_balance=MIN_PLAY_BALANCE,
        )


# ============================================================
# DEPOSIT RECEIPT PROCESSING
# ============================================================

def _strip_balance_text(text):
    return re.sub(
        r"(?i)\b(?:your\s+)?(?:current\s+|available\s+|new\s+)?balance(?:\s+is)?\s*[:=\-]?\s*(?:ETB|BIRR|ብር)?\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?(?:\s*(?:ETB|BIRR|ብር))?",
        " ",
        text or "",
    )


def normalize_receipt_reference(receipt_text):
    text = receipt_text or ""
    url_match = re.search(
        r"(?:transactioninfo\.ethiotelecom\.et/receipt/|/receipt/)([A-Z0-9][A-Z0-9_./-]{2,50})",
        text,
        re.I,
    )
    if url_match:
        return url_match.group(1).strip(" .,:;#")[:120]

    pattern = (
        r"(?im)\b(?:transaction\s*(?:id|no\.?|number)|"
        r"txn\s*(?:id|no\.?|number)|reference\s*(?:id|no\.?|number)?|"
        r"receipt\s*(?:id|no\.?|number)|ref\s*(?:no\.?|number)?|"
        r"የግብይት\s*(?:ቁጥር|መለያ)|የደረሰኝ\s*ቁጥር)"
        r"\s*(?:number\s*)?(?:is\s*)?[:#=\-]?\s*([A-Z0-9][A-Z0-9_./-]{2,50})"
    )
    match = re.search(pattern, text)
    return match.group(1).strip(" .,:;#")[:120] if match else ""


def parse_receipt_amount(receipt_text):
    cleaned = _strip_balance_text(receipt_text)

    directional = re.search(
        r"(?is)\b(?:received|sent|transferred|paid|credited|debited)\s+"
        r"(?:an?\s+amount\s+of\s+)?(?:ETB|BIRR|ብር)\s*"
        r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        cleaned,
    )
    if directional:
        try:
            amt = float(directional.group(1).replace(",", ""))
            if 0 < amt <= MAX_DEPOSIT:
                return round(amt, 2)
        except ValueError:
            pass

    pattern = (
        r"(?im)\b(?:transferred\s*amount|transaction\s*amount|"
        r"payment\s*amount|amount\s*paid|paid\s*amount|amount|total)"
        r"\s*[:=\-]?\s*(?:ETB\s*|BIRR\s*|ብር\s*)?"
        r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*(?:ETB|BIRR|ብር)?\b"
    )
    match = re.search(pattern, cleaned)

    if not match:
        match = re.search(
            r"(?i)(?:ETB|BIRR)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)|"
            r"(?i)(?<![A-Z0-9])([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*(?:ETB|BIRR|ብር)\b",
            cleaned,
        )

    if not match:
        return None

    raw_num = next((g for g in match.groups() if g), None)
    try:
        amount = float(raw_num.replace(",", ""))
        return round(amount, 2) if 0 < amount <= MAX_DEPOSIT else None
    except ValueError:
        return None


def extract_payer_phone(receipt_text):
    phone_pattern = (
        r"(?:\+?251\s?9\d[\s-]?\d{3}[\s-]?\d{4}|"
        r"09\d[\s-]?\d{3}[\s-]?\d{3})"
    )

    labeled = (
        r"(?im)\b(?:payer|sender|from|customer|debited\s*account|"
        r"mobile\s*number)\b[^\n]{0,70}?(" + phone_pattern + r")"
    )

    match = re.search(labeled, receipt_text, re.X)
    if not match:
        match = re.search(phone_pattern, receipt_text)
    if not match:
        return ""

    phone = re.sub(r"[\s-]", "", match.group(1))
    digits = re.sub(r"\D", "", phone)
    merchant = re.sub(r"\D", "", PAYMENT_PHONE)

    if digits in (merchant, "251" + merchant.lstrip("0")):
        return ""

    if digits.startswith("251") and len(digits) == 12:
        return "+" + digits

    return phone if digits.startswith("09") and len(digits) == 10 else ""


def extract_receipt_details(
    receipt,
    supplied_amount=None,
    supplied_reference=None,
):
    amount = None
    reference = str(supplied_reference or "").strip(" .,:;#")

    if supplied_amount not in (None, ""):
        try:
            amount = float(
                str(supplied_amount).replace(",", "").strip()
            )
        except (TypeError, ValueError):
            amount = None

    if amount is None:
        amount = parse_receipt_amount(receipt)

    if not reference:
        reference = normalize_receipt_reference(receipt)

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
    receipt,
):
    cur = conn.execute(
        """INSERT INTO provisional_deposits(
               user_id, amount, payer_reference, receipt_text, status
           ) VALUES(?,?,?,?, 'PROVISIONAL')""",
        (user_id, amount, reference, receipt),
    )

    deposit_id = cur.lastrowid

    add_ledger_entry(
        conn,
        user_id,
        amount,
        "PROVISIONAL_DEPOSIT",
        f"deposit_{deposit_id}",
    )

    return deposit_id


# ============================================================
# PLAYER DEPOSIT & BOT DEPOSIT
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
            data.get("receipt_text", ""),
        )
    ).strip()

    details = extract_receipt_details(
        receipt,
        data.get("amount"),
        data.get(
            "payer_reference",
            data.get("reference"),
        ),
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
                receipt,
            )
            balance = balance_for(conn, user["user_id"])

    except sqlite3.IntegrityError:
        return jsonify(
            success=False,
            error="This transaction reference has already been submitted.",
            error_am="ይህ የግብይት ቁጥር ከዚህ በፊት ተመዝግቧል።",
        ), 409

    log.info(
        "Deposit immediately credited: user_id=%s amount=%s deposit_id=%s",
        user["user_id"],
        amount,
        deposit_id,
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


@app.post("/api/bot/deposit")
def bot_deposit():
    if not BOT_API_SECRET:
        return jsonify(
            success=False,
            error="Deposit service is not configured",
        ), 503

    if not check_bot_secret():
        return jsonify(
            success=False,
            error="Unauthorized bot request.",
        ), 401

    data = request.get_json(silent=True) or {}

    telegram_id = str(data.get("user_id", "")).strip()
    first_name = str(data.get("first_name", "Player")).strip()[:100]
    username = str(data.get("username", "")).strip()[:100]
    receipt = str(
        data.get("receipt", data.get("receipt_text", ""))
    ).strip()

    if not telegram_id:
        return jsonify(
            success=False,
            error="Invalid Telegram user.",
        ), 400

    if len(receipt) < 5 or len(receipt) > 5000:
        return jsonify(
            success=False,
            error="Receipt text is incomplete.",
        ), 400

    details = extract_receipt_details(
        receipt,
        data.get("amount"),
        data.get(
            "payer_reference",
            data.get("reference"),
        ),
    )

    if not details:
        return jsonify(
            success=False,
            error="Could not identify payment amount and transaction reference.",
        ), 400

    amount, reference = details
    payer_phone = extract_payer_phone(receipt)

    try:
        with db_transaction() as conn:
            if telegram_id.isdigit():
                conn.execute(
                    """INSERT INTO users(telegram_id, first_name, username)
                       VALUES(?,?,?)
                       ON CONFLICT(telegram_id) DO UPDATE SET
                           first_name=excluded.first_name,
                           username=excluded.username""",
                    (telegram_id, first_name, username),
                )
                user = conn.execute(
                    "SELECT * FROM users WHERE telegram_id=?",
                    (telegram_id,),
                ).fetchone()

                deposit_id = record_provisional_deposit(
                    conn,
                    user["user_id"],
                    amount,
                    reference,
                    receipt,
                )
                balance = balance_for(conn, user["user_id"])
            else:
                deposit_id = None
                balance = 0.0

            player = ensure_player(conn, telegram_id, first_name)
            existing_dep = conn.execute(
                "SELECT * FROM deposits WHERE payer_reference = ? LIMIT 1",
                (reference,),
            ).fetchone()
            if existing_dep:
                if str(existing_dep["telegram_id"]) != telegram_id:
                    return jsonify(
                        success=False,
                        error="This transaction reference has already been submitted.",
                    ), 409
                player_bal = float(player["balance"] or 0)
            else:
                player_bal = float(player["balance"] or 0) + amount
                conn.execute(
                    """UPDATE players
                       SET balance = ?,
                           first_name = CASE
                               WHEN first_name = 'Player' THEN ?
                               ELSE first_name
                           END
                       WHERE telegram_id = ?""",
                    (player_bal, first_name or "Player", telegram_id),
                )
                conn.execute(
                    """INSERT INTO deposits
                       (telegram_id, amount, payer_phone, payer_reference,
                        receipt_text, status, created_at)
                       VALUES (?, ?, ?, ?, ?, 'PROVISIONAL', ?)""",
                    (telegram_id, amount, payer_phone, reference, receipt, now_iso()),
                )
                conn.execute(
                    """INSERT INTO transactions
                       (telegram_id, txn_type, amount, reference_id, created_at)
                       VALUES (?, 'DEPOSIT_PROVISIONAL', ?, ?, ?)""",
                    (telegram_id, amount, reference, now_iso()),
                )

            final_balance = max(balance, player_bal)

    except sqlite3.IntegrityError:
        return jsonify(
            success=False,
            error="This transaction reference has already been submitted.",
        ), 409

    log.info(
        "Bot deposit immediately credited: telegram_id=%s amount=%s deposit_id=%s",
        telegram_id,
        amount,
        deposit_id,
    )

    return jsonify(
        success=True,
        status="PROVISIONAL",
        amount=amount,
        reference=reference,
        deposit_id=deposit_id,
        balance=final_balance,
        available_balance=final_balance,
        can_play=final_balance >= MIN_PLAY_BALANCE,
        can_select_cartela=final_balance >= MIN_PLAY_BALANCE,
        required_balance=MIN_PLAY_BALANCE,
        deposit_credited=True,
        message="Deposit credited immediately. Player can select a cartela and play.",
        message_am="ገንዘቡ ወዲያውኑ ተጨምሯል። ተጫዋቹ ካርቴላ መርጦ መጫወት ይችላል።",
    )


@app.post("/api/bot/phone")
def bot_save_phone():
    if not BOT_API_SECRET:
        return jsonify(success=False, error="Phone service is not configured"), 503
    if not check_bot_secret():
        return jsonify(success=False, error="Unauthorized bot request"), 401

    body = request.get_json(silent=True) or {}
    telegram_id = str(body.get("user_id") or "").strip()
    phone = str(body.get("phone") or body.get("phone_number") or "").strip()

    if not telegram_id:
        return jsonify(success=False, error="Telegram user ID is missing"), 400
    if not phone:
        return jsonify(success=False, error="Phone number is required"), 400

    with db_transaction() as conn:
        ensure_player(conn, telegram_id)
        conn.execute(
            "UPDATE players SET phone_number = ? WHERE telegram_id = ?",
            (phone, telegram_id),
        )
        conn.execute(
            "UPDATE users SET phone_number = ? WHERE telegram_id = ?",
            (phone, telegram_id),
        )
        latest_deposit = conn.execute(
            """SELECT deposit_id FROM deposits
               WHERE telegram_id = ?
               ORDER BY deposit_id DESC LIMIT 1""",
            (telegram_id,),
        ).fetchone()
        if latest_deposit:
            conn.execute(
                "UPDATE deposits SET payer_phone = ? WHERE deposit_id = ?",
                (phone, latest_deposit["deposit_id"]),
            )

    return jsonify(
        success=True,
        phone_number=phone,
        message="Phone number saved",
    )


@app.get("/api/deposits/<int:deposit_id>")
def deposit_status(deposit_id):
    user, error = require_user()
    if error:
        return error

    with db_read() as conn:
        row = conn.execute(
            """SELECT deposit_id, amount, payer_reference, status, admin_note,
                      created_at, reviewed_at
               FROM provisional_deposits
               WHERE deposit_id=? AND user_id=?""",
            (deposit_id, user["user_id"]),
        ).fetchone()

        balance = balance_for(conn, user["user_id"])

    if not row:
        return jsonify(
            success=False,
            error="Deposit not found.",
        ), 404

    return jsonify(
        success=True,
        status="success",
        deposit=dict(row),
        balance=balance,
        available_balance=balance,
    )


# ============================================================
# GAME STATE & CARTELA SELECTION
# ============================================================

@app.get("/api/game/state")
def game_state():
    pid = get_player_id()

    with db_transaction() as conn:
        player = ensure_player(conn, pid)
        room = get_or_create_active_room(conn)
        room = advance_room_state(conn, room)
        rid = room["room_id"]

        sel_rows = conn.execute(
            """SELECT telegram_id, cartela_no
               FROM selections
               WHERE room_id = ?""",
            (rid,),
        ).fetchall()

        taken = [int(r["cartela_no"]) for r in sel_rows]
        my_row = next(
            (r for r in sel_rows if r["telegram_id"] == pid),
            None,
        )

        my_cartela = None
        if my_row:
            c_no = int(my_row["cartela_no"])
            my_cartela = {
                "cartela_no": c_no,
                "numbers": generate_cartela_matrix(c_no),
            }

        called = json.loads(room.get("called_numbers") or "[]")
        remaining_sec = max(
            0,
            int(float(room.get("round_deadline") or 0) - time.time()),
        )

        players_count = len(taken)
        stake = float(room.get("stake") or CARTELA_STAKE)
        derash = players_count * stake * PRIZE_RATE

        recent_winners = [
            dict(w)
            for w in conn.execute(
                """SELECT room_id, winner_name, cartela_no,
                          prize_amount, created_at
                   FROM winners
                   ORDER BY id DESC LIMIT 5"""
            ).fetchall()
        ]

        return jsonify({
            "success": True,
            "room_id": rid,
            "game_id": rid,
            "game_status": room["status"],
            "remaining_seconds": remaining_sec,
            "players_count": players_count,
            "stake": stake,
            "derash": derash,
            "taken_cartelas": taken,
            "cartela": my_cartela,
            "called_numbers": called,
            "balance": float(player["balance"] or 0),
            "winners": recent_winners,
            "room": {
                "room_id": rid,
                "winner_name": room.get("winner_name") or "",
                "winner_cartela": room.get("winner_cartela"),
                "winner_prize": float(room.get("winner_prize") or 0),
            },
        })


@app.post("/api/cartela/select")
def select_cartela():
    pid = get_player_id()
    body = request.get_json(silent=True) or {}

    try:
        cartela_no = int(body.get("cartela_no"))
    except (TypeError, ValueError):
        return jsonify({
            "success": False,
            "error": "Invalid cartela number",
        }), 400

    if cartela_no < 1 or cartela_no > MAX_CARTELAS:
        return jsonify({
            "success": False,
            "error": f"Cartela must be between 1 and {MAX_CARTELAS}",
        }), 400

    with db_transaction() as conn:
        player = ensure_player(conn, pid)
        room = get_or_create_active_room(conn)
        room = advance_room_state(conn, room)

        if room["status"] not in ("OPEN", "WAITING"):
            return jsonify({
                "success": False,
                "error": "Selection closed for this round",
            }), 400

        stake = float(room.get("stake") or CARTELA_STAKE)
        bal = float(player["balance"] or 0)

        if bal < stake:
            return jsonify({
                "success": False,
                "error": "Insufficient balance",
            }), 400

        existing = conn.execute(
            """SELECT cartela_no
               FROM selections
               WHERE room_id = ? AND telegram_id = ?""",
            (room["room_id"], pid),
        ).fetchone()

        if existing:
            return jsonify({
                "success": False,
                "error": "You already selected a cartela",
            }), 400

        taken = conn.execute(
            """SELECT id
               FROM selections
               WHERE room_id = ? AND cartela_no = ?""",
            (room["room_id"], cartela_no),
        ).fetchone()

        if taken:
            return jsonify({
                "success": False,
                "error": "Cartela already taken",
            }), 409

        new_bal = bal - stake

        conn.execute(
            "UPDATE players SET balance = ? WHERE telegram_id = ?",
            (new_bal, pid),
        )

        conn.execute(
            """INSERT INTO selections
               (room_id, telegram_id, cartela_no, created_at)
               VALUES (?, ?, ?, ?)""",
            (room["room_id"], pid, cartela_no, now_iso()),
        )

        conn.execute(
            """INSERT INTO transactions
               (telegram_id, txn_type, amount, reference_id, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (
                pid,
                "CARTELA_STAKE",
                -stake,
                f"ROOM-{room['room_id']}-C{cartela_no}",
                now_iso(),
            ),
        )

        return jsonify({
            "success": True,
            "message": f"Cartela #{cartela_no} selected",
            "cartela_no": cartela_no,
            "balance": new_bal,
        })


# ============================================================
# MANAGER OVERVIEW & AI PLAYER FINDER ENDPOINTS
# ============================================================

def _build_finder_payload(conn):
    seed_finder_defaults(conn)

    sources = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM finder_sources ORDER BY source_id ASC"
        ).fetchall()
    ]
    campaigns = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM finder_campaigns ORDER BY campaign_id ASC"
        ).fetchall()
    ]
    announcements = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM finder_announcements ORDER BY announcement_id DESC LIMIT 100"
        ).fetchall()
    ]
    referrals = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM finder_referrals ORDER BY referral_id DESC LIMIT 100"
        ).fetchall()
    ]

    repeat_winners = [a for a in announcements if int(a.get("is_repeat_winner") or 0) == 1]

    return {
        "sources": sources,
        "campaigns": campaigns,
        "announcements": announcements,
        "referrals": referrals,
        "repeat_winners": repeat_winners,
        "counts": {
            "sources": len(sources),
            "campaigns": len(campaigns),
            "announcements": len(announcements),
            "referrals": len(referrals),
            "repeat_winners": len(repeat_winners),
        },
    }


@app.get("/api/manager/overview")
def manager_overview():
    err = require_manager()
    if err:
        return err

    with db_transaction() as conn:
        players_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM players"
        ).fetchone()["cnt"]

        deposits_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM deposits ORDER BY deposit_id DESC LIMIT 50"
            ).fetchall()
        ]
        deposits_count = len(deposits_rows)
        total_deposits = sum(float(d.get("amount") or 0) for d in deposits_rows)

        winners_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM winners"
        ).fetchone()["cnt"]

        total_balance = float(
            conn.execute(
                "SELECT COALESCE(SUM(balance), 0) AS bal FROM players"
            ).fetchone()["bal"]
            or 0
        )

        room = get_or_create_active_room(conn)
        room = advance_room_state(conn, room)
        finder = _build_finder_payload(conn)

        return jsonify({
            "success": True,
            "current_room": room["room_id"],
            "players_count": players_count,
            "deposits": deposits_rows,
            "deposits_count": deposits_count,
            "total_deposits": round(total_deposits, 2),
            "winners_count": winners_count,
            "total_balance": round(total_balance, 2),
            "finder": finder,
            "game_status": room["status"],
            "live_game": {
                "room_id": room["room_id"],
                "status": room["status"],
                "selections": conn.execute(
                    "SELECT COUNT(*) AS cnt FROM selections WHERE room_id = ?",
                    (room["room_id"],),
                ).fetchone()["cnt"],
            },
        })


@app.post("/api/finder/track")
def finder_track():
    data = request.get_json(silent=True) or {}
    event_type = str(data.get("event_type") or "START").strip().upper()
    code = str(
        data.get("campaign_code") or data.get("start_param") or ""
    ).strip()
    user_id = str(data.get("user_id") or "").strip()
    first_name = str(data.get("first_name") or "").strip()[:100]

    with db_transaction() as conn:
        seed_finder_defaults(conn)
        if code:
            invite_link = f"https://t.me/guderbingo_bot?start={code}"
            conn.execute(
                """INSERT OR IGNORE INTO finder_campaigns(
                       campaign_code, title, invite_link
                   ) VALUES(?,?,?)""",
                (code, code.replace("_", " ").title(), invite_link),
            )
            if event_type == "CLICK":
                conn.execute(
                    """UPDATE finder_campaigns
                       SET clicks_count = clicks_count + 1
                       WHERE campaign_code = ?""",
                    (code,),
                )
            else:
                conn.execute(
                    """UPDATE finder_campaigns
                       SET clicks_count = clicks_count + 1,
                           registrations_count = registrations_count + 1
                       WHERE campaign_code = ?""",
                    (code,),
                )

            if user_id:
                existing_ref = conn.execute(
                    """SELECT referral_id FROM finder_referrals
                       WHERE invitee_telegram_id = ? AND campaign_code = ?
                       LIMIT 1""",
                    (user_id, code),
                ).fetchone()
                if existing_ref:
                    conn.execute(
                        """UPDATE finder_referrals
                           SET invitee_name = CASE WHEN ? != '' THEN ? ELSE invitee_name END,
                               stage = 'Registered',
                               updated_at = ?
                           WHERE referral_id = ?""",
                        (first_name, first_name, now_iso(), existing_ref["referral_id"]),
                    )
                else:
                    conn.execute(
                        """INSERT INTO finder_referrals(
                               invitee_telegram_id, invitee_name, campaign_code,
                               referrer_telegram_id, stage, updated_at
                           ) VALUES(?,?,?,?, 'Registered', ?)""",
                        (user_id, first_name, code, "", now_iso()),
                    )

        return jsonify(success=True, campaign_code=code, event_type=event_type)


@app.post("/api/finder/sources")
def finder_add_source():
    err = require_manager()
    if err:
        return err

    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    if not name:
        return jsonify(success=False, error="Source name is required"), 400

    source_type = str(data.get("source_type") or "Telegram Channel / Group").strip()
    audience_level = str(data.get("audience_level") or "Medium").strip()
    status = str(data.get("status") or "Active").strip()

    with db_transaction() as conn:
        conn.execute(
            """INSERT INTO finder_sources(name, source_type, audience_level, status, last_seen_at)
               VALUES(?,?,?,?,?)
               ON CONFLICT(name) DO UPDATE SET
                   source_type=excluded.source_type,
                   audience_level=excluded.audience_level,
                   status=excluded.status,
                   last_seen_at=excluded.last_seen_at""",
            (name, source_type, audience_level, status, now_iso()),
        )
        finder = _build_finder_payload(conn)
    return jsonify(success=True, finder=finder)


@app.post("/api/finder/campaigns")
def finder_add_campaign():
    err = require_manager()
    if err:
        return err

    data = request.get_json(silent=True) or {}
    code = re.sub(
        r"[^A-Za-z0-9_-]",
        "_",
        str(data.get("campaign_code") or data.get("code") or "").strip(),
    ).strip("_")
    title = str(data.get("title") or code or "Campaign").strip()

    if not code:
        code = f"CAMP_{int(time.time())}"

    invite_link = str(
        data.get("invite_link") or f"https://t.me/guderbingo_bot?start={code}"
    ).strip()

    with db_transaction() as conn:
        conn.execute(
            """INSERT INTO finder_campaigns(campaign_code, title, invite_link)
               VALUES(?,?,?)
               ON CONFLICT(campaign_code) DO UPDATE SET
                   title=excluded.title,
                   invite_link=excluded.invite_link""",
            (code, title, invite_link),
        )
        finder = _build_finder_payload(conn)
    return jsonify(success=True, finder=finder)


@app.post("/api/finder/announcements")
def finder_add_announcement():
    err = require_manager()
    if err:
        return err

    data = request.get_json(silent=True) or {}
    handle = str(data.get("observed_handle") or data.get("handle") or "").strip()
    if not handle:
        return jsonify(success=False, error="Observed handle is required"), 400

    source_name = str(data.get("source_name") or "Manual").strip()
    prize_text = str(data.get("prize_text") or "").strip()
    source_mode = str(data.get("source_mode") or "Text").strip()
    post_link = str(data.get("post_link") or "").strip()

    with db_transaction() as conn:
        prev = conn.execute(
            """SELECT announcement_id, appearance_count
               FROM finder_announcements
               WHERE LOWER(observed_handle) = LOWER(?)
               ORDER BY announcement_id DESC LIMIT 1""",
            (handle,),
        ).fetchone()

        app_count = (int(prev["appearance_count"]) + 1) if prev else 1
        is_repeat = 1 if app_count >= 2 else 0

        conn.execute(
            """INSERT INTO finder_announcements(
                   source_name, observed_handle, prize_text, source_mode,
                   post_link, appearance_count, is_repeat_winner,
                   verification_status, created_at
               ) VALUES(?,?,?,?,?,?,?,'Observed',?)""",
            (
                source_name,
                handle,
                prize_text,
                source_mode,
                post_link,
                app_count,
                is_repeat,
                now_iso(),
            ),
        )
        if is_repeat:
            conn.execute(
                """UPDATE finder_announcements
                   SET is_repeat_winner = 1
                   WHERE LOWER(observed_handle) = LOWER(?)""",
                (handle,),
            )

        finder = _build_finder_payload(conn)
    return jsonify(success=True, finder=finder)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
