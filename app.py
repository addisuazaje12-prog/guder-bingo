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

CARTELA_STAKE = float(
    os.environ.get("CARTELA_STAKE_ETB")
    or os.environ.get("CARTELA_STAKE")
    or "10"
)
MAX_CARTELAS = 800
SELECTION_SECONDS = int(os.environ.get("ROUND_SECONDS", "30"))
ROUND_SECONDS = SELECTION_SECONDS
PREPARATION_SECONDS = 5
WINNER_SECONDS = 5
NUMBER_CALL_INTERVAL = 3
PRIZE_RATE = float(os.environ.get("PRIZE_RATE", "0.5"))

DEFAULT_FINDER_SOURCES = [
    ("Guder Bingo Official Channel", "Telegram Channel", "High", "Active"),
    ("Ethiopia Bingo Community", "Telegram Group", "High", "Active"),
    ("Addis Gaming & Referral Hub", "Telegram Group", "Medium", "Active"),
    ("TeleBirr Cash & Games Board", "Telegram Channel", "Medium", "Active"),
    ("Daily Bingo Winners Watch", "Telegram Channel", "Medium", "Active"),
]

DEFAULT_FINDER_CAMPAIGNS = [
    ("GUDER_LAUNCH", "Guder Bingo Launch Campaign"),
    ("TELEGRAM_VIP", "Telegram VIP Players Push"),
    ("FRIEND_INVITE", "Friend Referral Boost"),
    ("WEEKEND_DERASH", "Weekend Derash Promo"),
]

app = Flask(__name__, static_folder=BASE_DIR)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
db_lock = threading.Lock()

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("guder-bingo")


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def connect_db():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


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
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def add_column_if_missing(conn, table, column, definition):
    if column not in table_columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def seed_finder_defaults(conn):
    ts = now_iso()
    for name, stype, audience, status in DEFAULT_FINDER_SOURCES:
        conn.execute(
            """INSERT OR IGNORE INTO finder_sources(
                   name, source_type, audience_level, status, last_seen_at
               ) VALUES(?,?,?,?,?)""",
            (name, stype, audience, status, ts),
        )
    for code, title in DEFAULT_FINDER_CAMPAIGNS:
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
        ]
        for sql in statements:
            conn.execute(sql)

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
        seed_finder_defaults(conn)


try:
    init_db()
except Exception:
    log.exception("Initial database setup failed")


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
        check_string = "\n".join(f"{k}={v}" for k, v in sorted(values.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, received_hash):
            return None
        tg_user = json.loads(values.get("user", "{}"))
        return tg_user if tg_user.get("id") else None
    except Exception:
        log.exception("Telegram authentication failed")
        return None


def authenticated_user():
    tg_user = verify_telegram_init_data(request.headers.get("X-Telegram-Init-Data", ""))
    if not tg_user and APP_ENV == "development":
        test_id = request.headers.get("X-Test-User", "").strip()
        if test_id.isdigit():
            tg_user = {"id": int(test_id), "first_name": "Test Player", "username": "test_player"}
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
            (telegram_id, str(tg_user.get("first_name", ""))[:100], str(tg_user.get("username", ""))[:100]),
        )
        row = conn.execute("SELECT * FROM users WHERE telegram_id=?", (telegram_id,)).fetchone()
        return dict(row)


def get_player_id():
    hdr_id = (request.headers.get("X-Telegram-User-Id") or "").strip()
    if hdr_id:
        return hdr_id
    q_uid = (request.args.get("uid") or "").strip()
    if q_uid:
        return q_uid
    q_id = (request.args.get("telegram_id") or "").strip()
    if q_id:
        return q_id
    return "guest_demo"


def ensure_player(conn, telegram_id, first_name="Player"):
    row = conn.execute("SELECT * FROM players WHERE telegram_id = ?", (telegram_id,)).fetchone()
    if row:
        return dict(row)
    conn.execute(
        """INSERT INTO players
           (telegram_id, first_name, phone_number, balance, created_at)
           VALUES (?, ?, '', 0, ?)""",
        (telegram_id, first_name or "Player", now_iso()),
    )
    row = conn.execute("SELECT * FROM players WHERE telegram_id = ?", (telegram_id,)).fetchone()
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
        return jsonify(success=False, error="Unauthorized manager PIN"), 401
    return None


def is_authorized_bot_request():
    if not BOT_API_SECRET:
        return True
    provided = (request.headers.get("X-Bot-Secret") or "").strip()
    return provided == BOT_API_SECRET


def extract_receipt_details(receipt_text):
    text = re.sub(r"\s+", " ", (receipt_text or "").strip())

    paid_match = re.search(
        r"(?:paid|received|transferred|sent)\s*(?:of\s*)?(?:ETB|Birr)\s*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]{1,2})?)",
        text,
        re.IGNORECASE,
    )
    if not paid_match:
        paid_match = re.search(
            r"(?:ETB|Birr)\s*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]{1,2})?)",
            text,
            re.IGNORECASE,
        )

    ref_match = re.search(
        r"transaction\s*(?:number|id|ref)?\s*(?:is|:)?\s*([A-Z0-9]{6,25})",
        text,
        re.IGNORECASE,
    )
    if not ref_match:
        ref_match = re.search(r"/receipt/([A-Z0-9]{6,25})", text, re.IGNORECASE)

    amount = 0.0
    if paid_match:
        amount = float(paid_match.group(1).replace(",", ""))

    reference = ref_match.group(1).upper() if ref_match else ""
    return amount, reference


def process_receipt_deposit(
    player_id,
    first_name,
    phone_number,
    receipt_text,
    fallback_amount=None,
):
    player_id = str(player_id or "").strip()
    if not player_id:
        return False, "Player ID is required", 400

    first_name = str(first_name or "Player").strip()[:100]
    phone_number = str(phone_number or "").strip()
    receipt_text = str(receipt_text or "").strip()

    if not receipt_text:
        return False, "Receipt text is required", 400

    amount, reference = extract_receipt_details(receipt_text)
    if amount <= 0:
        amount = float(fallback_amount if fallback_amount is not None else CARTELA_STAKE)

    with db_transaction() as conn:
        player = ensure_player(conn, player_id, first_name)
        saved_phone = phone_number or (player.get("phone_number") or "")
        conn.execute(
            """UPDATE players
               SET phone_number = COALESCE(NULLIF(?, ''), phone_number),
                   first_name = ?
               WHERE telegram_id = ?""",
            (phone_number, first_name or player["first_name"], player_id),
        )
        if phone_number:
            conn.execute(
                """INSERT INTO users(telegram_id, first_name, phone_number)
                   VALUES(?,?,?)
                   ON CONFLICT(telegram_id) DO UPDATE SET
                       phone_number = COALESCE(NULLIF(excluded.phone_number, ''), users.phone_number)""",
                (player_id, first_name or player["first_name"], phone_number),
            )

        if reference:
            dup = conn.execute(
                "SELECT deposit_id FROM deposits WHERE payer_reference = ?",
                (reference,),
            ).fetchone()
            if dup:
                return (
                    False,
                    {
                        "error": "This transaction reference was already submitted.",
                        "error_am": "ይህ የክፍያ ቁጥር ቀድሞ ተመዝግቧል።",
                    },
                    400,
                )

        ref_to_store = reference or f"RECEIPT-{int(time.time())}"
        conn.execute(
            """INSERT INTO deposits(
                   telegram_id, amount, payer_phone, payer_reference,
                   receipt_text, status, created_at
               ) VALUES(?,?,?,?,?,?,?)""",
            (
                player_id,
                amount,
                saved_phone,
                ref_to_store,
                receipt_text,
                "PROVISIONAL_CREDITED",
                now_iso(),
            ),
        )
        conn.execute(
            "UPDATE players SET balance = balance + ? WHERE telegram_id = ?",
            (amount, player_id),
        )
        conn.execute(
            """INSERT INTO transactions(
                   telegram_id, txn_type, amount, reference_id, created_at
               ) VALUES(?,?,?,?,?)""",
            (player_id, "PROVISIONAL_DEPOSIT", amount, ref_to_store, now_iso()),
        )

        updated = conn.execute(
            "SELECT balance, phone_number FROM players WHERE telegram_id = ?",
            (player_id,),
        ).fetchone()

        return (
            True,
            {
                "success": True,
                "can_play": float(updated["balance"]) >= CARTELA_STAKE,
                "balance": float(updated["balance"]),
                "phone_number": updated["phone_number"],
                "amount_credited": amount,
                "reference": ref_to_store,
            },
            200,
        )


def generate_cartela_matrix(cartela_no):
    rng = random.Random(int(cartela_no) * 7919)
    ranges = [range(1, 16), range(16, 31), range(31, 46), range(46, 61), range(61, 76)]
    cols = [rng.sample(list(r), 5) for r in ranges]
    matrix = []
    for row_idx in range(5):
        row = []
        for col_idx in range(5):
            row.append("FREE" if (row_idx == 2 and col_idx == 2) else cols[col_idx][row_idx])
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
    room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
    return dict(room)


def advance_room_state(conn, room):
    now_ts = time.time()
    status = room["status"]
    deadline = float(room.get("round_deadline") or 0)
    called = json.loads(room.get("called_numbers") or "[]")

    if status == "OPEN":
        if deadline <= 0:
            deadline = now_ts + ROUND_SECONDS
            conn.execute("UPDATE rooms SET round_deadline = ? WHERE room_id = ?", (deadline, room["room_id"]))
        elif now_ts >= deadline:
            sel_count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM selections WHERE room_id = ?",
                (room["room_id"],),
            ).fetchone()["cnt"]
            if sel_count > 0:
                next_deadline = now_ts + PREPARATION_SECONDS
                conn.execute(
                    "UPDATE rooms SET status = 'PREPARING', round_deadline = ? WHERE room_id = ?",
                    (next_deadline, room["room_id"]),
                )
                status = "PREPARING"
                deadline = next_deadline
            else:
                next_deadline = now_ts + ROUND_SECONDS
                conn.execute("UPDATE rooms SET round_deadline = ? WHERE room_id = ?", (next_deadline, room["room_id"]))
                deadline = next_deadline

    if status == "PREPARING" and now_ts >= deadline:
        next_call_at = now_ts + NUMBER_CALL_INTERVAL
        conn.execute(
            "UPDATE rooms SET status = 'RUNNING', round_deadline = ? WHERE room_id = ?",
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
                "UPDATE rooms SET called_numbers = ?, round_deadline = ? WHERE room_id = ?",
                (json.dumps(called), next_call_at, room["room_id"]),
            )
        else:
            conn.execute("UPDATE rooms SET status = 'FINISHED' WHERE room_id = ?", (room["room_id"],))
            conn.execute(
                """INSERT INTO rooms
                   (status, stake, round_deadline, called_numbers, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                ("OPEN", CARTELA_STAKE, now_ts + ROUND_SECONDS, "[]", now_iso()),
            )
            room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
            return dict(room)

    updated = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (room["room_id"],)).fetchone()
    return dict(updated)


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
    sources = [dict(r) for r in conn.execute("SELECT * FROM finder_sources ORDER BY source_id ASC").fetchall()]
    campaigns = [dict(r) for r in conn.execute("SELECT * FROM finder_campaigns ORDER BY campaign_id ASC").fetchall()]
    announcements = [dict(r) for r in conn.execute("SELECT * FROM finder_announcements ORDER BY announcement_id DESC").fetchall()]
    referrals = [dict(r) for r in conn.execute("SELECT * FROM finder_referrals ORDER BY referral_id DESC").fetchall()]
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
        conn.execute("UPDATE players SET phone_number=? WHERE telegram_id=?", (phone, player_id))
        if user:
            conn.execute("UPDATE users SET phone_number=? WHERE telegram_id=?", (phone, player_id))
        return jsonify(success=True, phone_number=phone)


@app.post("/api/deposits/submit-with-phone")
def api_submit_deposit_with_phone():
    body = request.get_json(silent=True) or {}
    user = authenticated_user()
    player_id = str(body.get("telegram_id") or body.get("user_id") or (user["telegram_id"] if user else "") or get_player_id()).strip()
    first_name = str(body.get("first_name") or (user["first_name"] if user else "Player")).strip()[:100]
    phone_number = str(body.get("phone_number") or body.get("phone") or (user.get("phone_number") if user else "") or "").strip()
    receipt_text = str(body.get("receipt_text") or body.get("receipt") or "").strip()

    ok, payload, status_code = process_receipt_deposit(
        player_id=player_id,
        first_name=first_name,
        phone_number=phone_number,
        receipt_text=receipt_text,
        fallback_amount=body.get("amount"),
    )
    if not ok:
        if isinstance(payload, dict):
            return jsonify(success=False, **payload), status_code
        return jsonify(success=False, error=str(payload)), status_code
    return jsonify(**payload), status_code


@app.post("/api/bot/deposit")
def api_bot_deposit():
    if not is_authorized_bot_request():
        return jsonify(success=False, error="Unauthorized bot secret"), 401
    body = request.get_json(silent=True) or {}
    player_id = str(body.get("telegram_id") or body.get("user_id") or "").strip()
    first_name = str(body.get("first_name") or "Player").strip()[:100]
    phone_number = str(body.get("phone_number") or body.get("phone") or "").strip()
    receipt_text = str(body.get("receipt_text") or body.get("receipt") or body.get("text") or "").strip()

    ok, payload, status_code = process_receipt_deposit(
        player_id=player_id,
        first_name=first_name,
        phone_number=phone_number,
        receipt_text=receipt_text,
        fallback_amount=body.get("amount"),
    )
    if not ok:
        if isinstance(payload, dict):
            return jsonify(success=False, **payload), status_code
        return jsonify(success=False, error=str(payload)), status_code
    return jsonify(**payload), status_code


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
            my_cartela = {"cartela_no": c_no, "numbers": generate_cartela_matrix(c_no)}
        called = json.loads(room.get("called_numbers") or "[]")
        rem_sec = max(0, int(float(room.get("round_deadline") or 0) - time.time()))
        stake = float(room.get("stake") or CARTELA_STAKE)
        derash = round(len(taken) * stake * PRIZE_RATE, 2)
        winners = [dict(r) for r in conn.execute("SELECT * FROM winners ORDER BY id DESC LIMIT 10").fetchall()]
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
        if conn.execute("SELECT cartela_no FROM selections WHERE room_id=? AND telegram_id=?", (rid, player_id)).fetchone():
            return jsonify(success=False, error="Cartela already selected for this round"), 400
        if conn.execute("SELECT id FROM selections WHERE room_id=? AND cartela_no=?", (rid, cartela_no)).fetchone():
            return jsonify(success=False, error="Cartela is already taken"), 400
        stake = float(room.get("stake") or CARTELA_STAKE)
        if float(player["balance"]) < stake:
            return jsonify(success=False, error="Insufficient balance"), 400

        conn.execute("UPDATE players SET balance = balance - ? WHERE telegram_id = ?", (stake, player_id))
        conn.execute(
            "INSERT INTO selections(room_id, telegram_id, cartela_no, created_at) VALUES(?,?,?,?)",
            (rid, player_id, cartela_no, now_iso()),
        )
        conn.execute(
            "INSERT INTO transactions(telegram_id, txn_type, amount, reference_id, created_at) VALUES(?,?,?,?,?)",
            (player_id, "CARTELA_STAKE", -stake, f"ROOM-{rid}-C-{cartela_no}", now_iso()),
        )
        return jsonify(success=True, cartela_no=cartela_no, message=f"Cartela #{cartela_no} selected")


@app.get("/api/manager/overview")
def api_manager_overview():
    denied = require_manager()
    if denied:
        return denied
    with db_read() as conn:
        players = [
            dict(r)
            for r in conn.execute(
                """SELECT p.telegram_id,
                          p.first_name,
                          COALESCE(NULLIF(TRIM(p.phone_number), ''), u.phone_number, '') AS phone_number,
                          p.balance,
                          p.created_at
                   FROM players p
                   LEFT JOIN users u ON u.telegram_id = p.telegram_id
                   ORDER BY p.rowid DESC LIMIT 200"""
            ).fetchall()
        ]
        deposits = [
            dict(r)
            for r in conn.execute("SELECT * FROM deposits ORDER BY deposit_id DESC LIMIT 100").fetchall()
        ]
        winners = [
            dict(r)
            for r in conn.execute(
                """SELECT w.id,
                          w.room_id,
                          w.telegram_id,
                          w.winner_name,
                          COALESCE(
                              NULLIF(TRIM(w.phone_number), ''),
                              NULLIF(TRIM(p.phone_number), ''),
                              u.phone_number,
                              ''
                          ) AS phone_number,
                          w.cartela_no,
                          w.prize_amount,
                          w.created_at
                   FROM winners w
                   LEFT JOIN players p ON p.telegram_id = w.telegram_id
                   LEFT JOIN users u ON u.telegram_id = w.telegram_id
                   ORDER BY w.id DESC LIMIT 100"""
            ).fetchall()
        ]
        rooms = [dict(r) for r in conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 50").fetchall()]
        transactions = [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY txn_id DESC LIMIT 100").fetchall()]
        current_room = rooms[0] if rooms else None
        sel_count = 0
        if current_room:
            sel_count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM selections WHERE room_id=?",
                (current_room["room_id"],),
            ).fetchone()["cnt"]
        total_deposits = round(sum(float(d.get("amount") or 0) for d in deposits), 2)
        total_balance = round(sum(float(p.get("balance") or 0) for p in players), 2)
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
        conn.execute("UPDATE finder_sources SET last_seen_at=? WHERE name=?", (ts, source_name))

        existing = conn.execute(
            """SELECT announcement_id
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
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
