import hashlib
import hmac
import json
import logging
import os
import random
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
                phone TEXT NOT NULL DEFAULT '',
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
        add_column_if_missing(conn, "finder_announcements", "phone", "TEXT NOT NULL DEFAULT ''")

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


# ============================================================
# WALLET, CARTELA AND ROOM HELPERS
# ============================================================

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
        elif now_ts >= deadline:
            sel_count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM selections WHERE room_id = ?",
                (room["room_id"],),
            ).fetchone()["cnt"]

            if sel_count > 0:
                next_deadline = now_ts + PREPARATION_SECONDS
                conn.execute(
                    """UPDATE rooms
                       SET status = 'PREPARING', round_deadline = ?
                       WHERE room_id = ?""",
                    (next_deadline, room["room_id"]),
                )
                status = "PREPARING"
                deadline = next_deadline
            else:
                next_deadline = now_ts + ROUND_SECONDS
                conn.execute(
                    "UPDATE rooms SET round_deadline = ? WHERE room_id = ?",
                    (next_deadline, room["room_id"]),
                )
                deadline = next_deadline

    if status == "PREPARING" and now_ts >= deadline:
        next_call_at = now_ts + NUMBER_CALL_INTERVAL
        conn.execute(
            """UPDATE rooms
               SET status = 'RUNNING', round_deadline = ?
               WHERE room_id = ?""",
            (next_call_at, room["room_id"]),
        )
        status = "RUNNING"
        deadline = next_call_at

    if status == "RUNNING" and now_ts >= deadline:
        remaining = [n for n in range(1, 76) if n not in called]
        if remaining:
            picked = random.choice(remaining)
            called.append(picked)
            next_call_at = now_ts + NUMBER_CALL_INTERVAL
            conn.execute(
                """UPDATE rooms
                   SET called_numbers = ?, round_deadline = ?
                   WHERE room_id = ?""",
                (json.dumps(called), next_call_at, room["room_id"]),
            )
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
                    "UPDATE game_rooms SET selection_ends_at=? WHERE room_id=?",
                    (now + SELECTION_SECONDS, rid),
                )
            elif now >= int(end):
                count = conn.execute(
                    "SELECT COUNT(*) AS n FROM cartelas WHERE room_id=?",
                    (rid,),
                ).fetchone()["n"]
                if count == 0:
                    conn.execute(
                        """UPDATE game_rooms
                           SET status='CANCELLED', completed_at=CURRENT_TIMESTAMP
                           WHERE room_id=?""",
                        (rid,),
                    )
                else:
                    conn.execute(
                        """UPDATE game_rooms
                           SET status='PREPARATION', preparation_ends_at=?
                           WHERE room_id=?""",
                        (now + PREPARATION_SECONDS, rid),
                    )

        elif status == "PREPARATION":
            prep_end = row_get(room, "preparation_ends_at")
            if prep_end and now >= int(prep_end):
                conn.execute(
                    "UPDATE game_rooms SET status='PLAYING' WHERE room_id=?",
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
                        "SELECT number FROM called_numbers WHERE room_id=?",
                        (rid,),
                    ).fetchall()
                }
                remaining = [n for n in range(1, 76) if n not in called]
                if remaining:
                    conn.execute(
                        "INSERT INTO called_numbers(room_id, number) VALUES(?,?)",
                        (rid, random.choice(remaining)),
                    )
                else:
                    conn.execute(
                        """UPDATE game_rooms
                           SET status='COMPLETED', completed_at=CURRENT_TIMESTAMP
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

    threading.Thread(target=loop, daemon=True, name="guder-game-engine").start()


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


def build_finder_payload(conn):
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
            "SELECT * FROM finder_announcements ORDER BY announcement_id DESC"
        ).fetchall()
    ]
    referrals = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM finder_referrals ORDER BY referral_id DESC"
        ).fetchall()
    ]
    repeat_winners = [
        a for a in announcements
        if int(a.get("is_repeat_winner") or 0) == 1 or int(a.get("appearance_count") or 1) >= 2
    ]
    return {
        "sources": sources,
        "campaigns": campaigns,
        "announcements": announcements,
        "repeat_winners": repeat_winners,
        "referrals": referrals,
    }


# ============================================================
# ROUTES: FRONTEND, AUDIO & API
# ============================================================

@app.get("/")
def home():
    index_path = os.path.join(BASE_DIR, "index.html")
    if not os.path.exists(index_path):
        return jsonify(success=False, error="index.html not found"), 404
    return send_from_directory(BASE_DIR, "index.html")


@app.get("/bingo_amharic_audio/<path:filename>")
def amharic_audio(filename):
    if not os.path.isdir(AUDIO_DIR):
        abort(404)
    return send_from_directory(AUDIO_DIR, filename)


@app.get("/health")
def health():
    return jsonify(success=True, status="ok", time=now_iso())


@app.get("/api/wallet")
def api_wallet():
    user = authenticated_user()
    player_id = str(user["telegram_id"]) if user else get_player_id()

    with db_transaction() as conn:
        player = ensure_player(conn, player_id, user["first_name"] if user else "Player")
        phone = (user.get("phone_number") if user else "") or player.get("phone_number") or ""
        return jsonify(
            success=True,
            telegram_id=player_id,
            available_balance=float(player["balance"]),
            balance=float(player["balance"]),
            phone_number=phone,
        )


@app.post("/api/profile/phone")
def api_save_phone():
    body = request.get_json(silent=True) or {}
    phone = str(body.get("phone") or body.get("phone_number") or "").strip()
    if not phone:
        return jsonify(success=False, error="Phone number is required"), 400

    user = authenticated_user()
    player_id = str(user["telegram_id"]) if user else get_player_id()

    with db_transaction() as conn:
        ensure_player(conn, player_id, user["first_name"] if user else "Player")
        conn.execute(
            "UPDATE players SET phone_number=? WHERE telegram_id=?",
            (phone, player_id),
        )
        if user:
            conn.execute(
                "UPDATE users SET phone_number=? WHERE telegram_id=?",
                (phone, player_id),
            )
        return jsonify(success=True, phone_number=phone)


@app.get("/api/game/state")
def api_game_state():
    user = authenticated_user()
    player_id = str(user["telegram_id"]) if user else get_player_id()

    with db_transaction() as conn:
        player = ensure_player(conn, player_id, user["first_name"] if user else "Player")
        room = get_or_create_active_room(conn)
        room = advance_room_state(conn, room)
        rid = room["room_id"]

        taken = [
            int(r["cartela_no"])
            for r in conn.execute(
                "SELECT cartela_no FROM selections WHERE room_id=? ORDER BY cartela_no ASC",
                (rid,),
            ).fetchall()
        ]
        mine_row = conn.execute(
            "SELECT cartela_no FROM selections WHERE room_id=? AND telegram_id=?",
            (rid, player_id),
        ).fetchone()
        my_cartela = None
        if mine_row:
            c_no = int(mine_row["cartela_no"])
            my_cartela = {
                "cartela_no": c_no,
                "numbers": generate_cartela_matrix(c_no),
            }

        called = json.loads(room.get("called_numbers") or "[]")
        rem_sec = max(0, int(float(room.get("round_deadline") or 0) - time.time()))
        stake = float(room.get("stake") or CARTELA_STAKE)
        derash = round(len(taken) * stake * PRIZE_RATE, 2)

        winners = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM winners ORDER BY id DESC LIMIT 10"
            ).fetchall()
        ]

        return jsonify(
            success=True,
            room_id=rid,
            game_id=rid,
            game_status=room["status"],
            remaining_seconds=rem_sec,
            stake=stake,
            derash=derash,
            players_count=len(taken),
            called_numbers=called,
            taken_cartelas=taken,
            cartela=my_cartela,
            balance=float(player["balance"]),
            winners=winners,
        )


@app.post("/api/cartela/select")
def api_cartela_select():
    body = request.get_json(silent=True) or {}
    try:
        cartela_no = int(body.get("cartela_no"))
    except (TypeError, ValueError):
        return jsonify(success=False, error="Invalid cartela number"), 400

    if cartela_no < 1 or cartela_no > MAX_CARTELAS:
        return jsonify(success=False, error="Cartela must be between 1 and 800"), 400

    user = authenticated_user()
    player_id = str(user["telegram_id"]) if user else get_player_id()

    with db_transaction() as conn:
        player = ensure_player(conn, player_id, user["first_name"] if user else "Player")
        room = get_or_create_active_room(conn)
        room = advance_room_state(conn, room)
        rid = room["room_id"]

        if room["status"] != "OPEN":
            return jsonify(success=False, error="Cartela selection is closed for this round"), 400

        existing_mine = conn.execute(
            "SELECT cartela_no FROM selections WHERE room_id=? AND telegram_id=?",
            (rid, player_id),
        ).fetchone()
        if existing_mine:
            return jsonify(
                success=False,
                error=f"You already selected Cartela #{existing_mine['cartela_no']}",
            ), 400

        taken = conn.execute(
            "SELECT id FROM selections WHERE room_id=? AND cartela_no=?",
            (rid, cartela_no),
        ).fetchone()
        if taken:
            return jsonify(success=False, error="Cartela is already taken"), 400

        stake = float(room.get("stake") or CARTELA_STAKE)
        bal = float(player["balance"])
        if bal < stake:
            return jsonify(success=False, error="Insufficient balance"), 400

        conn.execute(
            "UPDATE players SET balance = balance - ? WHERE telegram_id = ?",
            (stake, player_id),
        )
        conn.execute(
            """INSERT INTO selections(room_id, telegram_id, cartela_no, created_at)
               VALUES(?,?,?,?)""",
            (rid, player_id, cartela_no, now_iso()),
        )
        conn.execute(
            """INSERT INTO transactions(telegram_id, txn_type, amount, reference_id, created_at)
               VALUES(?,?,?,?,?)""",
            (player_id, "CARTELA_STAKE", -stake, f"ROOM-{rid}-C-{cartela_no}", now_iso()),
        )

        return jsonify(
            success=True,
            cartela_no=cartela_no,
            message=f"Cartela #{cartela_no} selected",
        )


@app.get("/api/manager/overview")
def api_manager_overview():
    denied = require_manager()
    if denied:
        return denied

    with db_read() as conn:
        players = [
            dict(r)
            for r in conn.execute(
                "SELECT telegram_id, first_name, phone_number, balance, created_at FROM players ORDER BY rowid DESC LIMIT 200"
            ).fetchall()
        ]
        deposits = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM deposits ORDER BY deposit_id DESC LIMIT 100"
            ).fetchall()
        ]
        winners = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM winners ORDER BY id DESC LIMIT 100"
            ).fetchall()
        ]
        rooms = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM rooms ORDER BY room_id DESC LIMIT 50"
            ).fetchall()
        ]
        transactions = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM transactions ORDER BY txn_id DESC LIMIT 100"
            ).fetchall()
        ]

        current_room = rooms[0] if rooms else None
        sel_count = 0
        if current_room:
            sel_count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM selections WHERE room_id=?",
                (current_room["room_id"],),
            ).fetchone()["cnt"]

        total_deposits = round(
            sum(float(d.get("amount") or 0) for d in deposits),
            2,
        )
        total_balance = round(
            sum(float(p.get("balance") or 0) for p in players),
            2,
        )

        return jsonify(
            success=True,
            players_count=len(players),
            deposits_count=len(deposits),
            winners_count=len(winners),
            total_deposits=total_deposits,
            total_balance=total_balance,
            current_room=current_room["room_id"] if current_room else None,
            game_status=current_room["status"] if current_room else "OPEN",
            live_game={
                "room_id": current_room["room_id"] if current_room else None,
                "status": current_room["status"] if current_room else "OPEN",
                "selections": sel_count,
            },
            players=players,
            deposits=deposits,
            winners=winners,
            rooms=rooms,
            transactions=transactions,
            finder=build_finder_payload(conn),
        )


@app.post("/api/finder/campaigns")
def api_finder_create_campaign():
    denied = require_manager()
    if denied:
        return denied

    body = request.get_json(silent=True) or {}
    code = str(body.get("campaign_code") or "").strip()
    title = str(body.get("title") or code).strip()
    if not code:
        return jsonify(success=False, error="Campaign code is required"), 400

    invite_link = f"https://t.me/guderbingo_bot?start={code}"
    with db_transaction() as conn:
        conn.execute(
            """INSERT INTO finder_campaigns(campaign_code, title, invite_link)
               VALUES(?,?,?)
               ON CONFLICT(campaign_code) DO UPDATE SET title=excluded.title""",
            (code, title, invite_link),
        )
        return jsonify(success=True, finder=build_finder_payload(conn))


@app.post("/api/finder/announcements")
def api_finder_add_announcement():
    denied = require_manager()
    if denied:
        return denied

    body = request.get_json(silent=True) or {}
    source_name = str(body.get("source_name") or "Manual").strip() or "Manual"
    observed_handle = str(body.get("observed_handle") or "").strip()
    phone = str(body.get("phone") or body.get("phone_number") or "").strip()
    prize_text = str(body.get("prize_text") or "").strip()
    source_mode = str(body.get("source_mode") or "Text").strip() or "Text"
    post_link = str(body.get("post_link") or "").strip()

    if not observed_handle and not phone:
        return jsonify(success=False, error="Winner name/handle or phone is required"), 400

    handle_key = (observed_handle or phone).strip().lower()
    phone_key = phone.strip()

    with db_transaction() as conn:
        ts = now_iso()
        conn.execute(
            """INSERT OR IGNORE INTO finder_sources(
                   name, source_type, audience_level, status, last_seen_at
               ) VALUES(?,?,?,?,?)""",
            (source_name, "Telegram Channel / Group", "Medium", "Active", ts),
        )
        conn.execute(
            "UPDATE finder_sources SET last_seen_at=? WHERE name=?",
            (ts, source_name),
        )

        existing = conn.execute(
            """SELECT announcement_id, appearance_count
               FROM finder_announcements
               WHERE LOWER(TRIM(observed_handle)) = ?
                  OR (? != '' AND TRIM(phone) = ?)
               ORDER BY announcement_id ASC""",
            (handle_key, phone_key, phone_key),
        ).fetchall()

        new_count = len(existing) + 1
        is_repeat = 1 if new_count >= 2 else 0

        conn.execute(
            """INSERT INTO finder_announcements(
                   source_name, observed_handle, phone, prize_text,
                   source_mode, post_link, appearance_count,
                   is_repeat_winner, verification_status, created_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                source_name,
                observed_handle or phone,
                phone,
                prize_text,
                source_mode,
                post_link,
                new_count,
                is_repeat,
                "Repeat Winner" if is_repeat else "Observed",
                ts,
            ),
        )

        if is_repeat:
            conn.execute(
                """UPDATE finder_announcements
                   SET appearance_count=?, is_repeat_winner=1, verification_status='Repeat Winner'
                   WHERE LOWER(TRIM(observed_handle)) = ?
                      OR (? != '' AND TRIM(phone) = ?)""",
                (new_count, handle_key, phone_key, phone_key),
            )

        return jsonify(success=True, finder=build_finder_payload(conn))


@app.post("/api/finder/sources")
def api_finder_add_source():
    denied = require_manager()
    if denied:
        return denied

    body = request.get_json(silent=True) or {}
    name = str(body.get("name") or "").strip()
    stype = str(body.get("source_type") or "Telegram Channel / Group").strip()
    audience = str(body.get("audience_level") or "Medium").strip()
    if not name:
        return jsonify(success=False, error="Source name is required"), 400

    with db_transaction() as conn:
        ts = now_iso()
        conn.execute(
            """INSERT INTO finder_sources(
                   name, source_type, audience_level, status, last_seen_at
               ) VALUES(?,?,?,?,?)
               ON CONFLICT(name) DO UPDATE SET
                   source_type=excluded.source_type,
                   audience_level=excluded.audience_level,
                   last_seen_at=excluded.last_seen_at""",
            (name, stype, audience, "Active", ts),
        )
        return jsonify(success=True, finder=build_finder_payload(conn))


if __name__ == "__main__":
    start_game_engine()
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
