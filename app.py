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
from urllib.parse import parse_qsl

from flask import Flask, abort, jsonify, request, send_from_directory
from flask_cors import CORS


# ============================================================
# CONFIGURATION
# ============================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DB_PATH = os.environ.get(
    "GUDER_DB_PATH",
    os.path.join(BASE_DIR, "guder_bingo.db"),
)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
BOT_API_SECRET = os.environ.get("BOT_API_SECRET", "").strip()

APP_ENV = os.environ.get("APP_ENV", "production").strip().lower()

ADMIN_PIN = os.environ.get("ADMIN_PIN", "191919").strip()

PAYMENT_PHONE = os.environ.get(
    "TELEBIRR_NUMBER",
    "0913706670",
).strip()

# IMPORTANT:
# Do not automatically credit unverified receipt text.
# Confirmed bot deposits use /api/bot/deposit.
AUTO_CREDIT_RECEIPTS = os.environ.get(
    "AUTO_CREDIT_RECEIPTS",
    "false",
).strip().lower() in ("1", "true", "yes", "on")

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
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id TEXT NOT NULL UNIQUE,
                first_name TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                phone_number TEXT NOT NULL DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """,

            """
            CREATE TABLE IF NOT EXISTS game_rooms (
                room_id INTEGER PRIMARY KEY AUTOINCREMENT,
                status TEXT NOT NULL DEFAULT 'OPEN',
                selection_ends_at INTEGER,
                preparation_ends_at INTEGER,
                winner_user_id INTEGER,
                winner_cartela INTEGER,
                prize_amount REAL NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                completed_at TEXT
            )
            """,

            """
            CREATE TABLE IF NOT EXISTS ledger_transactions (
                txn_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                txn_type TEXT NOT NULL,
                reference_id TEXT NOT NULL UNIQUE,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            )
            """,

            """
            CREATE TABLE IF NOT EXISTS provisional_deposits (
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
            )
            """,

            """
            CREATE TABLE IF NOT EXISTS cartelas (
                cartela_id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                cartela_no INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                numbers_json TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(room_id, cartela_no),
                FOREIGN KEY(room_id) REFERENCES game_rooms(room_id),
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            )
            """,

            """
            CREATE TABLE IF NOT EXISTS called_numbers (
                call_id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                number INTEGER NOT NULL,
                called_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(room_id, number),
                FOREIGN KEY(room_id) REFERENCES game_rooms(room_id)
            )
            """,

            """
            CREATE TABLE IF NOT EXISTS game_results (
                result_id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL UNIQUE,
                user_id INTEGER NOT NULL,
                cartela_no INTEGER NOT NULL,
                winning_pattern TEXT NOT NULL,
                prize_amount REAL NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(room_id) REFERENCES game_rooms(room_id),
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            )
            """,
        ]

        for sql in statements:
            conn.execute(sql)

        add_column_if_missing(
            conn,
            "game_rooms",
            "prize_amount",
            "REAL NOT NULL DEFAULT 0",
        )

        add_column_if_missing(
            conn,
            "game_results",
            "prize_amount",
            "REAL NOT NULL DEFAULT 0",
        )

        add_column_if_missing(
            conn,
            "users",
            "phone_number",
            "TEXT NOT NULL DEFAULT ''",
        )

        latest = conn.execute(
            """
            SELECT room_id, status
            FROM game_rooms
            ORDER BY room_id DESC LIMIT 1
            """
        ).fetchone()

        if not latest:
            conn.execute(
                """
                INSERT INTO game_rooms(status, selection_ends_at)
                VALUES('OPEN', ?)
                """,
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

        check_string = "\n".join(
            f"{k}={v}"
            for k, v in sorted(values.items())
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


def get_or_create_user(
    conn,
    telegram_id,
    first_name="",
    username="",
    phone_number="",
):
    tid = str(telegram_id).strip()
    clean_phone = normalize_phone(phone_number)

    conn.execute(
        """
        INSERT INTO users(
            telegram_id,
            first_name,
            username,
            phone_number
        )
        VALUES(?, ?, ?, ?)

        ON CONFLICT(telegram_id) DO UPDATE SET
            first_name=CASE
                WHEN excluded.first_name != ''
                THEN excluded.first_name
                ELSE users.first_name
            END,

            username=CASE
                WHEN excluded.username != ''
                THEN excluded.username
                ELSE users.username
            END,

            phone_number=CASE
                WHEN excluded.phone_number != ''
                THEN excluded.phone_number
                ELSE users.phone_number
            END
        """,
        (
            tid,
            str(first_name)[:100],
            str(username)[:100],
            clean_phone,
        ),
    )

    row = conn.execute(
        "SELECT * FROM users WHERE telegram_id=?",
        (tid,),
    ).fetchone()

    return dict(row)


def authenticated_user():
    data = request.get_json(silent=True) or {}

    tg_user = verify_telegram_init_data(
        request.headers.get("X-Telegram-Init-Data", "")
    )

    if not tg_user:

        fallback_id = (
            request.headers.get("X-Telegram-User-Id")
            or request.headers.get("X-Test-User")
            or request.args.get("uid")
            or request.args.get("telegram_id")
            or str(
                data.get("uid")
                or data.get("telegram_id")
                or ""
            )
        ).strip()

        if fallback_id.isdigit():
            tg_user = {
                "id": int(fallback_id),
                "first_name": str(
                    data.get("player_name")
                    or data.get("first_name")
                    or "Player"
                )[:100],
                "username": str(data.get("username") or "")[:100],
            }

    if not tg_user:
        return None

    phone = normalize_phone(
        data.get("phone")
        or data.get("phone_number")
        or ""
    )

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
                error=(
                    "Telegram authentication failed. "
                    "Open this game from the Telegram bot."
                ),
                error_am=(
                    "የቴሌግራም ማረጋገጫ አልተሳካም። "
                    "ጨዋታውን ከቴሌግራም ቦት ይክፈቱ።"
                ),
            ),
            401,
        )

    return user, None


def require_admin():
    pin = (
        request.headers.get("X-Manager-PIN")
        or request.args.get("pin")
        or ""
    ).strip()

    if not ADMIN_PIN:
        return jsonify(
            success=False,
            error="Manager PIN is not configured.",
        ), 503

    if not hmac.compare_digest(pin, ADMIN_PIN):
        return jsonify(
            success=False,
            error="Invalid manager PIN.",
        ), 403

    return None


# ============================================================
# WALLET HELPERS
# ============================================================

def balance_for(conn, user_id):
    row = conn.execute(
        """
        SELECT COALESCE(SUM(amount), 0) AS balance
        FROM ledger_transactions
        WHERE user_id=?
        """,
        (user_id,),
    ).fetchone()

    return round(float(row["balance"]), 2)


def add_ledger_entry(conn, user_id, amount, txn_type, reference):
    reference_id = f"{txn_type}_{reference}"

    conn.execute(
        """
        INSERT INTO ledger_transactions(
            txn_id,
            user_id,
            amount,
            txn_type,
            reference_id
        )
        VALUES(?, ?, ?, ?, ?)
        """,
        (
            f"{txn_type}_{reference}_{time.time_ns()}",
            user_id,
            round(float(amount), 2),
            txn_type,
            reference_id,
        ),
    )


# ============================================================
# BINGO CARTELA AND WINNING HELPERS
# ============================================================

def generate_cartela(room_id, cartela_no):
    rng = random.Random(
        f"{room_id}-{cartela_no}-GUDER"
    )

    columns = [
        sorted(
            rng.sample(
                list(BINGO_RANGES[letter]),
                5,
            )
        )
        for letter in "BINGO"
    ]

    matrix = [
        [columns[col][row] for col in range(5)]
        for row in range(5)
    ]

    matrix[2][2] = "FREE"

    return matrix


def _cell_marked(value, called_set):
    if isinstance(value, str) and value.strip().upper() in (
        "FREE",
        "★",
        "*",
    ):
        return True

    try:
        return int(value) in called_set
    except (ValueError, TypeError):
        return False


def winning_patterns(matrix, called):
    if not isinstance(matrix, list) or len(matrix) != 5:
        return []

    if any(
        not isinstance(row, list) or len(row) != 5
        for row in matrix
    ):
        return []

    called_set = {
        int(n)
        for n in (called or [])
        if str(n).lstrip("-").isdigit()
    }

    patterns = []

    for r in range(5):
        if all(
            _cell_marked(matrix[r][c], called_set)
            for c in range(5)
        ):
            patterns.append(f"horizontal_row_{r + 1}")

    for c in range(5):
        if all(
            _cell_marked(matrix[r][c], called_set)
            for r in range(5)
        ):
            patterns.append(f"vertical_col_{c + 1}")

    if all(
        _cell_marked(matrix[i][i], called_set)
        for i in range(5)
    ):
        patterns.append("diagonal_main")

    if all(
        _cell_marked(matrix[i][4 - i], called_set)
        for i in range(5)
    ):
        patterns.append("diagonal_anti")

    return patterns


def has_winning_line(matrix, called):
    return bool(winning_patterns(matrix, called))


# ============================================================
# GAME ROOM MANAGEMENT
# ============================================================

def create_next_room(conn):
    conn.execute(
        """
        INSERT INTO game_rooms(status, selection_ends_at)
        VALUES('OPEN', ?)
        """,
        (int(time.time()) + SELECTION_SECONDS,),
    )


def ensure_open_selection_window(conn):
    now = int(time.time())

    room = conn.execute(
        """
        SELECT *
        FROM game_rooms
        WHERE status IN (
            'OPEN',
            'REGISTRATION',
            'PREPARATION',
            'PLAYING'
        )
        ORDER BY room_id DESC LIMIT 1
        """
    ).fetchone()

    if not room:
        create_next_room(conn)

        return conn.execute(
            """
            SELECT *
            FROM game_rooms
            ORDER BY room_id DESC LIMIT 1
            """
        ).fetchone()

    # Do not restart an expired timer here.
    # The game engine controls the shared countdown.
    return room


# ============================================================
# GAME ENGINE
# ============================================================

def game_engine_once():
    now = int(time.time())

    with db_transaction() as conn:

        room = conn.execute(
            """
            SELECT *
            FROM game_rooms
            WHERE status IN (
                'OPEN',
                'REGISTRATION',
                'PREPARATION',
                'PLAYING'
            )
            ORDER BY room_id DESC LIMIT 1
            """
        ).fetchone()

        if not room:

            latest = conn.execute(
                """
                SELECT *
                FROM game_rooms
                ORDER BY room_id DESC LIMIT 1
                """
            ).fetchone()

            if not latest:
                create_next_room(conn)
                return

            if latest["status"] in ("COMPLETED", "CANCELLED"):

                completed = conn.execute(
                    """
                    SELECT strftime('%s', completed_at) AS t
                    FROM game_rooms
                    WHERE room_id=?
                    """,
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

        # Registration countdown
        if status in ("OPEN", "REGISTRATION"):

            end = row_get(room, "selection_ends_at")

            if not end:

                conn.execute(
                    """
                    UPDATE game_rooms
                    SET selection_ends_at=?
                    WHERE room_id=?
                    """,
                    (now + SELECTION_SECONDS, rid),
                )

            elif now >= int(end):

                count = conn.execute(
                    """
                    SELECT COUNT(*) AS n
                    FROM cartelas
                    WHERE room_id=?
                    """,
                    (rid,),
                ).fetchone()["n"]

                if count == 0:

                    # Start another continuous selection window
                    conn.execute(
                        """
                        UPDATE game_rooms
                        SET selection_ends_at=?
                        WHERE room_id=?
                        """,
                        (now + SELECTION_SECONDS, rid),
                    )

                else:

                    conn.execute(
                        """
                        UPDATE game_rooms
                        SET status='PREPARATION',
                            preparation_ends_at=?
                        WHERE room_id=?
                        """,
                        (now + PREPARATION_SECONDS, rid),
                    )

        # Preparation countdown
        elif status == "PREPARATION":

            prep_end = row_get(
                room,
                "preparation_ends_at",
            )

            if prep_end and now >= int(prep_end):

                conn.execute(
                    """
                    UPDATE game_rooms
                    SET status='PLAYING'
                    WHERE room_id=?
                    """,
                    (rid,),
                )

        # Number calling
        elif status == "PLAYING":

            last = conn.execute(
                """
                SELECT strftime('%s', called_at) AS t
                FROM called_numbers
                WHERE room_id=?
                ORDER BY call_id DESC LIMIT 1
                """,
                (rid,),
            ).fetchone()

            last_time = (
                int(last["t"])
                if last and last["t"]
                else 0
            )

            if now - last_time >= NUMBER_CALL_INTERVAL:

                called = {
                    row["number"]
                    for row in conn.execute(
                        """
                        SELECT number
                        FROM called_numbers
                        WHERE room_id=?
                        """,
                        (rid,),
                    ).fetchall()
                }

                remaining = [
                    n for n in range(1, 76)
                    if n not in called
                ]

                if remaining:

                    number = random.choice(remaining)

                    conn.execute(
                        """
                        INSERT INTO called_numbers(room_id, number)
                        VALUES(?, ?)
                        """,
                        (rid, number),
                    )

                else:

                    conn.execute(
                        """
                        UPDATE game_rooms
                        SET status='COMPLETED',
                            completed_at=CURRENT_TIMESTAMP
                        WHERE room_id=?
                        """,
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

    threading.Thread(
        target=loop,
        daemon=True,
        name="guder-game-engine",
    ).start()


@app.before_request
def ensure_engine_started():
    start_game_engine()


# ============================================================
# WEBSITE, AUDIO, HEALTH AND CONFIGURATION
# ============================================================

@app.get("/")
def home():
    return send_from_directory(
        BASE_DIR,
        "index.html",
        conditional=True,
    )


@app.get("/health")
def health():

    try:
        with db_read() as conn:
            conn.execute("SELECT 1")

        return jsonify(
            status="ok",
            service="Guder Bingo API",
            database="connected",
        )

    except Exception:

        log.exception("Health check failed")

        return jsonify(
            status="error",
            service="Guder Bingo API",
            database="error",
        ), 500


@app.get("/bingo_amharic_audio/<path:filename>")
def amharic_audio(filename):

    directory = os.path.join(
        BASE_DIR,
        "bingo_amharic_audio",
    )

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

    folders = (
        "bingo_amharic_audio",
        "audio",
        os.path.join("static", "audio"),
    )

    for folder in folders:

        directory = os.path.join(BASE_DIR, folder)

        if (
            os.path.isdir(directory)
            and os.path.isfile(
                os.path.join(directory, filename)
            )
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
        deposit_verification="BOT_CONFIRMATION_OR_ADMIN_REVIEW",
        deposit_credit="ON_CONFIRMED_BOT_DEPOSIT",
        chapa_enabled=False,
        manager_pin_required=True,
    )


@app.post("/api/finder/track")
def finder_track():
    return jsonify(success=True)


# ============================================================
# PLAYER PROFILE & WALLET
# ============================================================

@app.post("/api/profile/phone")
@app.post("/api/user/phone")
def update_phone():

    user, error = require_user()

    if error:
        return error

    data = request.get_json(silent=True) or {}

    phone = normalize_phone(
        data.get("phone")
        or data.get("phone_number")
        or ""
    )

    if not re.fullmatch(r"0?[0-9]{9,14}", phone):

        return jsonify(
            success=False,
            error="Enter a valid phone number.",
        ), 400

    with db_transaction() as conn:

        conn.execute(
            """
            UPDATE users
            SET phone_number=?
            WHERE user_id=?
            """,
            (phone, user["user_id"]),
        )

    return jsonify(
        success=True,
        phone=phone,
        phone_number=phone,
        message="Phone number saved.",
    )


@app.get("/api/wallet")
@app.get("/api/wallet/refresh")
def wallet():

    user, error = require_user()

    if error:
        return error

    with db_read() as conn:

        balance = balance_for(
            conn,
            user["user_id"],
        )

        transactions = conn.execute(
            """
            SELECT
                txn_id,
                amount,
                txn_type,
                reference_id,
                created_at
            FROM ledger_transactions
            WHERE user_id=?
            ORDER BY created_at DESC
            LIMIT 50
            """,
            (user["user_id"],),
        ).fetchall()

        provisional_total = conn.execute(
            """
            SELECT COALESCE(SUM(amount), 0) AS total
            FROM provisional_deposits
            WHERE user_id=?
            AND status='PROVISIONAL'
            """,
            (user["user_id"],),
        ).fetchone()["total"]

    can_play = balance >= MIN_PLAY_BALANCE

    return jsonify(
        success=True,
        status="success",
        telegram_id=user["telegram_id"],
        first_name=user["first_name"],
        phone=user["phone_number"],
        phone_number=user["phone_number"],
        balance=balance,
        available_balance=balance,
        provisional_deposits=round(
            float(provisional_total),
            2,
        ),
        transactions=[
            dict(row)
            for row in transactions
        ],
        can_select_cartela=can_play,
        can_play=can_play,
        required_balance=MIN_PLAY_BALANCE,
    )


# ============================================================
# TELEBIRR RECEIPT PROCESSING
# ============================================================

def extract_receipt_details(
    receipt,
    supplied_amount=None,
    supplied_reference=None,
    allow_generated_ref=False,
):

    receipt = str(receipt or "").strip()

    amount = None

    reference = re.sub(
        r"[^A-Za-z0-9\-]",
        "",
        str(supplied_reference or "").strip(),
    )[:50]

    cleaned = re.sub(
        r"(?i)\b(?:your\s+)?(?:current\s+|available\s+|new\s+)?balance(?:\s+is)?\s*[:=\-]?\s*(?:ETB|BIRR|ብር)?\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?(?:\s*(?:ETB|BIRR|ብር))?",
        " ",
        receipt,
    )

    if supplied_amount not in (None, ""):

        try:
            amount = float(
                str(supplied_amount).replace(",", "").strip()
            )

        except (TypeError, ValueError):
            return None

    if amount is None:

        amount_patterns = [

            r"(?:received|sent|transferred|paid|credited|amount|total)\s*(?:an?\s+amount\s+of\s+)?(?:ETB|BIRR|ብር)?\s*[:\-]?\s*([0-9,]+(?:\.[0-9]{1,2})?)",

            r"(?:ETB|BIRR)\s*([0-9,]+(?:\.[0-9]{1,2})?)",

            r"([0-9,]+(?:\.[0-9]{1,2})?)\s*(?:ETB|Birr|ብር)",
        ]

        for pattern in amount_patterns:

            match = re.search(
                pattern,
                cleaned,
                re.I,
            )

            if match:

                try:
                    amount = float(
                        match.group(1).replace(",", "")
                    )
                    break

                except ValueError:
                    pass

    if not reference:

        url_match = re.search(
            r"(?:transactioninfo\.ethiotelecom\.et/receipt/|/receipt/)([A-Z0-9\-]{3,50})",
            receipt,
            re.I,
        )

        if url_match:
            reference = url_match.group(1).strip()

    if not reference:

        ref_patterns = [

            r"(?:transaction\s*(?:id|no\.?|number|reference)?|reference|txn\s*(?:id|no\.?|number)?|receipt\s*(?:id|no\.?|number)?|ref\s*(?:no\.?|number)?)\s*(?:number\s*)?(?:is\s*)?[:#=\-]?\s*([A-Z0-9\-]{3,50})",

            r"(?:የግብይት\s*(?:ቁጥር|መለያ)|የደረሰኝ\s*ቁጥር)\s*[:#=\-]?\s*([A-Z0-9\-]{3,50})",
        ]

        for pattern in ref_patterns:

            match = re.search(
                pattern,
                receipt,
                re.I,
            )

            if match:
                reference = match.group(1).strip()
                break

    if not reference:

        standalone = re.fullmatch(
            r"[A-Za-z0-9\-]{5,50}",
            receipt.strip(),
        )

        if standalone:
            reference = receipt.strip()

    # Never invent a payment reference for an unverified receipt.
    if not reference and allow_generated_ref and receipt:
        digest = hashlib.sha256(
            receipt.encode("utf-8")
        ).hexdigest()[:16].upper()

        reference = f"TB-{digest}"

    if amount is None or not reference:
        return None

    if not (
        MIN_DEPOSIT <= amount <= MAX_DEPOSIT
    ):
        return None

    if not (3 <= len(reference) <= 50):
        return None

    return round(amount, 2), reference


def record_provisional_deposit(
    conn,
    user_id,
    amount,
    reference,
    receipt,
    status="PROVISIONAL",
):

    cur = conn.execute(
        """
        INSERT INTO provisional_deposits(
            user_id,
            amount,
            payer_reference,
            receipt_text,
            status
        )
        VALUES(?, ?, ?, ?, ?)
        """,
        (
            user_id,
            amount,
            reference,
            receipt,
            status,
        ),
    )

    return cur.lastrowid


# ============================================================
# MINI APP DEPOSIT
# ============================================================

@app.post("/api/deposit")
@app.post("/api/deposit/receipt")
def player_deposit():

    user, error = require_user()

    if error:
        return error

    data = request.get_json(silent=True) or {}

    receipt = str(
        data.get("receipt")
        or data.get("receipt_text")
        or ""
    ).strip()

    details = extract_receipt_details(
        receipt,
        data.get("amount"),
        data.get("payer_reference") or data.get("reference"),
        allow_generated_ref=False,
    )

    if len(receipt) < 3 or len(receipt) > 5000 or not details:

        return jsonify(
            success=False,
            error=(
                "Submit a valid receipt with its amount "
                "and transaction reference."
            ),
            error_am=(
                "የደረሰኙን ጽሑፍ፣ መጠን እና "
                "የግብይት ቁጥር ያስገቡ።"
            ),
        ), 400

    amount, reference = details

    phone = normalize_phone(
        data.get("phone")
        or data.get("phone_number")
        or ""
    )

    try:

        with db_transaction() as conn:

            existing = conn.execute(
                """
                SELECT deposit_id
                FROM provisional_deposits
                WHERE payer_reference=?
                """,
                (reference,),
            ).fetchone()

            if existing:

                return jsonify(
                    success=False,
                    error="This transaction reference has already been submitted.",
                ), 409

            # Receipt text from the Mini App is not independently verified.
            # It is therefore recorded for manager review.
            status = "PROVISIONAL"

            if phone:

                conn.execute(
                    """
                    UPDATE users
                    SET phone_number=?
                    WHERE user_id=?
                    """,
                    (phone, user["user_id"]),
                )

            deposit_id = record_provisional_deposit(
                conn,
                user["user_id"],
                amount,
                reference,
                receipt,
                status=status,
            )

            balance = balance_for(
                conn,
                user["user_id"],
            )

        return jsonify(
            success=True,
            status=status,
            deposit_id=deposit_id,
            amount=amount,
            credited_amount=0,
            reference=reference,
            balance=balance,
            available_balance=balance,
            can_play=balance >= MIN_PLAY_BALANCE,
            can_select_cartela=balance >= MIN_PLAY_BALANCE,
            required_balance=MIN_PLAY_BALANCE,
            deposit_credited=False,
            message="Deposit submitted for verification.",
        )

    except sqlite3.IntegrityError:

        return jsonify(
            success=False,
            error="This transaction reference has already been recorded.",
        ), 409

    except Exception:

        log.exception("Deposit processing failed")

        return jsonify(
            success=False,
            error="Deposit processing failed. Please try again.",
        ), 500


# ============================================================
# TRUSTED TELEGRAM BOT DEPOSIT
# ============================================================

@app.post("/api/bot/deposit")
def bot_deposit():

    supplied = request.headers.get(
        "X-Bot-Secret",
        "",
    )

    if (
        not BOT_API_SECRET
        or not hmac.compare_digest(
            supplied,
            BOT_API_SECRET,
        )
    ):

        return jsonify(
            success=False,
            error="Unauthorized bot request.",
        ), 401

    data = request.get_json(silent=True) or {}

    telegram_id = str(
        data.get("telegram_id")
        or data.get("user_id")
        or ""
    ).strip()

    if not telegram_id:

        return jsonify(
            success=False,
            error="telegram_id is required.",
        ), 400

    receipt = str(
        data.get("receipt_text")
        or data.get("receipt")
        or ""
    ).strip()

    details = extract_receipt_details(
        receipt,
        data.get("amount"),
        data.get("payer_reference") or data.get("reference"),
        allow_generated_ref=False,
    )

    if not details:

        return jsonify(
            success=False,
            error="Invalid amount or transaction reference.",
        ), 400

    amount, reference = details

    # The trusted bot must send credit_now=true only after
    # it has verified the actual TeleBirr payment.
    credit_now = (
        str(data.get("credit_now", "true")).lower()
        in ("1", "true", "yes", "on")
    )

    phone = normalize_phone(
        data.get("phone_number")
        or data.get("phone")
        or ""
    )

    try:

        with db_transaction() as conn:

            existing = conn.execute(
                """
                SELECT deposit_id, user_id, status
                FROM provisional_deposits
                WHERE payer_reference=?
                """,
                (reference,),
            ).fetchone()

            if existing:

                return jsonify(
                    success=False,
                    error="Duplicate transaction reference.",
                ), 409

            user = get_or_create_user(
                conn,
                telegram_id,
                first_name=data.get("first_name", ""),
                username=data.get("username", ""),
                phone_number=phone,
            )

            status = (
                "CREDITED"
                if credit_now
                else "PROVISIONAL"
            )

            deposit_id = record_provisional_deposit(
                conn,
                user["user_id"],
                amount,
                reference,
                receipt,
                status=status,
            )

            if credit_now:

                add_ledger_entry(
                    conn,
                    user["user_id"],
                    amount,
                    "DEPOSIT_BOT",
                    reference,
                )

            balance = balance_for(
                conn,
                user["user_id"],
            )

        return jsonify(
            success=True,
            status=status,
            deposit_id=deposit_id,
            amount=amount,
            amount_credited=amount if credit_now else 0,
            reference=reference,
            balance=balance,
            available_balance=balance,
            can_play=balance >= MIN_PLAY_BALANCE,
            can_select_cartela=balance >= MIN_PLAY_BALANCE,
            required_balance=MIN_PLAY_BALANCE,
            deposit_credited=credit_now,
            message=(
                "Deposit credited successfully."
                if credit_now
                else "Deposit submitted for review."
            ),
        )

    except sqlite3.IntegrityError:

        return jsonify(
            success=False,
            error="Duplicate transaction reference.",
        ), 409

    except Exception:

        log.exception("Bot deposit processing failed")

        return jsonify(
            success=False,
            error="Bot deposit processing failed.",
        ), 500


# ============================================================
# GAME STATE
# ============================================================

def _current_room(conn):

    room = conn.execute(
        """
        SELECT *
        FROM game_rooms
        ORDER BY room_id DESC LIMIT 1
        """
    ).fetchone()

    if not room:

        create_next_room(conn)

        room = conn.execute(
            """
            SELECT *
            FROM game_rooms
            ORDER BY room_id DESC LIMIT 1
            """
        ).fetchone()

    return room


@app.get("/api/game/state")
@app.get("/api/game/status")
def game_state():

    user = authenticated_user()

    now = int(time.time())

    with db_read() as conn:

        room = _current_room(conn)

        rid = room["room_id"]

        taken_rows = conn.execute(
            """
            SELECT
                c.cartela_no,
                c.user_id,
                c.numbers_json,
                u.first_name,
                u.username
            FROM cartelas c
            JOIN users u ON u.user_id=c.user_id
            WHERE c.room_id=?
            ORDER BY c.cartela_no
            """,
            (rid,),
        ).fetchall()

        taken = [
            int(r["cartela_no"])
            for r in taken_rows
        ]

        taken_set = set(taken)

        available = [
            n
            for n in range(1, MAX_CARTELAS + 1)
            if n not in taken_set
        ]

        called = [
            int(r["number"])
            for r in conn.execute(
                """
                SELECT number
                FROM called_numbers
                WHERE room_id=?
                ORDER BY call_id
                """,
                (rid,),
            ).fetchall()
        ]

        own_card = None
        balance = 0.0

        if user:

            balance = balance_for(
                conn,
                user["user_id"],
            )

            own_row = conn.execute(
                """
                SELECT cartela_no, numbers_json
                FROM cartelas
                WHERE room_id=? AND user_id=?
                """,
                (rid, user["user_id"]),
            ).fetchone()

            if own_row:

                own_card = {
                    "cartela_no": int(own_row["cartela_no"]),
                    "numbers": json.loads(own_row["numbers_json"]),
                }

        winners_rows = conn.execute(
            """
            SELECT
                gr.room_id,
                gr.cartela_no,
                gr.prize_amount,
                gr.created_at,
                u.first_name AS winner_name,
                u.phone_number,
                u.telegram_id
            FROM game_results gr
            JOIN users u ON u.user_id=gr.user_id
            ORDER BY gr.result_id DESC
            LIMIT 20
            """
        ).fetchall()

        winners = [
            dict(r)
            for r in winners_rows
        ]

        room_winner = next(
            (
                w for w in winners
                if int(w["room_id"]) == int(rid)
            ),
            None,
        )

        if room["status"] in ("OPEN", "REGISTRATION"):
            end_ts = room["selection_ends_at"]

        elif room["status"] == "PREPARATION":
            end_ts = room["preparation_ends_at"]

        else:
            end_ts = None

        remaining = (
            max(0, int(end_ts) - now)
            if end_ts
            else 0
        )

        players_count = len(taken_rows)

        derash = round(
            players_count * CARTELA_STAKE * PRIZE_RATE,
            2,
        )

        return jsonify(
            success=True,
            room_id=rid,
            game_id=rid,
            game_status=room["status"],
            remaining_seconds=remaining,
            selection_ends_at=room["selection_ends_at"],
            preparation_ends_at=room["preparation_ends_at"],
            players_count=players_count,
            stake=CARTELA_STAKE,
            derash=derash,
            taken_cartelas=taken,
            available_cartelas=available,
            called_numbers=called,
            cartela=own_card,
            winners=winners,
            balance=balance,
            can_select_cartela=balance >= MIN_PLAY_BALANCE,
            room={
                "room_id": rid,
                "winner_name": (
                    room_winner["winner_name"]
                    if room_winner
                    else None
                ),
                "winner_cartela": (
                    room_winner["cartela_no"]
                    if room_winner
                    else None
                ),
            },
            selections=[
                {
                    "cartela_no": int(r["cartela_no"]),
                    "player_name": (
                        r["first_name"]
                        or r["username"]
                        or "Player"
                    ),
                    "numbers": json.loads(r["numbers_json"]),
                }
                for r in taken_rows
            ],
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
            data.get("cartela_number")
            or data.get("cartela_no")
            or 0
        )
    except (TypeError, ValueError):
        cartela_no = 0

    if not (1 <= cartela_no <= MAX_CARTELAS):

        return jsonify(
            success=False,
            error="Invalid cartela number.",
        ), 400

    phone = normalize_phone(
        data.get("phone_number")
        or data.get("phone")
        or ""
    )

    with db_transaction() as conn:

        if phone:

            conn.execute(
                """
                UPDATE users
                SET phone_number=?
                WHERE user_id=?
                """,
                (phone, user["user_id"]),
            )

        room = ensure_open_selection_window(conn)

        if room["status"] not in ("OPEN", "REGISTRATION"):

            return jsonify(
                success=False,
                error=(
                    "Cartela selection is closed for this round. "
                    "Wait for next round."
                ),
                error_am="ለዚህ ዙር ካርቴላ መምረጫ ተዘግቷል።",
            ), 409

        existing = conn.execute(
            """
            SELECT cartela_no, numbers_json
            FROM cartelas
            WHERE room_id=? AND user_id=?
            """,
            (room["room_id"], user["user_id"]),
        ).fetchone()

        if existing:

            return jsonify(
                success=True,
                room_id=room["room_id"],
                balance=balance_for(
                    conn,
                    user["user_id"],
                ),
                cartela={
                    "cartela_no": int(existing["cartela_no"]),
                    "numbers": json.loads(existing["numbers_json"]),
                },
            )

        balance = balance_for(
            conn,
            user["user_id"],
        )

        if balance < CARTELA_STAKE:

            return jsonify(
                success=False,
                error="Insufficient wallet balance. Deposit at least 10 ETB.",
                error_am="በቂ ሂሳብ የለዎትም። ቢያንስ 10 ብር ያስገቡ።",
                balance=balance,
                required_balance=CARTELA_STAKE,
            ), 400

        matrix = generate_cartela(
            room["room_id"],
            cartela_no,
        )

        try:

            conn.execute(
                """
                INSERT INTO cartelas(
                    room_id,
                    cartela_no,
                    user_id,
                    numbers_json
                )
                VALUES(?, ?, ?, ?)
                """,
                (
                    room["room_id"],
                    cartela_no,
                    user["user_id"],
                    json.dumps(matrix),
                ),
            )

            add_ledger_entry(
                conn,
                user["user_id"],
                -CARTELA_STAKE,
                "STAKE",
                (
                    f"R{room['room_id']}_"
                    f"C{cartela_no}_"
                    f"U{user['user_id']}"
                ),
            )

        except sqlite3.IntegrityError:

            return jsonify(
                success=False,
                error="Cartela already taken.",
                error_am="ይህ ካርቴላ ተይዟል።",
            ), 409

        new_balance = balance_for(
            conn,
            user["user_id"],
        )

    return jsonify(
        success=True,
        room_id=room["room_id"],
        balance=new_balance,
        cartela={
            "cartela_no": cartela_no,
            "numbers": matrix,
        },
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

    phone = normalize_phone(
        data.get("phone_number")
        or data.get("phone")
        or ""
    )

    with db_transaction() as conn:

        if phone:

            conn.execute(
                """
                UPDATE users
                SET phone_number=?
                WHERE user_id=?
                """,
                (phone, user["user_id"]),
            )

        room = _current_room(conn)

        rid = room["room_id"]

        if room["status"] not in ("PLAYING", "RUNNING"):

            return jsonify(
                success=False,
                error="Game is not currently running.",
            ), 400

        card_row = conn.execute(
            """
            SELECT cartela_no, numbers_json
            FROM cartelas
            WHERE room_id=? AND user_id=?
            """,
            (rid, user["user_id"]),
        ).fetchone()

        if not card_row:

            return jsonify(
                success=False,
                error="You do not have an active cartela in this room.",
            ), 400

        called = [
            int(r["number"])
            for r in conn.execute(
                """
                SELECT number
                FROM called_numbers
                WHERE room_id=?
                """,
                (rid,),
            ).fetchall()
        ]

        matrix = json.loads(
            card_row["numbers_json"]
        )

        patterns = winning_patterns(
            matrix,
            called,
        )

        if not patterns:

            return jsonify(
                success=False,
                error="No winning line verified yet.",
                error_am="ገና አሸናፊ መስመር አልተሞላም።",
            ), 400

        players_count = conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM cartelas
            WHERE room_id=?
            """,
            (rid,),
        ).fetchone()["n"]

        prize = round(
            players_count * CARTELA_STAKE * PRIZE_RATE,
            2,
        )

        cartela_no = int(
            card_row["cartela_no"]
        )

        try:

            conn.execute(
                """
                INSERT INTO game_results(
                    room_id,
                    user_id,
                    cartela_no,
                    winning_pattern,
                    prize_amount
                )
                VALUES(?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    user["user_id"],
                    cartela_no,
                    patterns[0],
                    prize,
                ),
            )

            conn.execute(
                """
                UPDATE game_rooms
                SET status='COMPLETED',
                    winner_user_id=?,
                    winner_cartela=?,
                    prize_amount=?,
                    completed_at=CURRENT_TIMESTAMP
                WHERE room_id=?
                """,
                (
                    user["user_id"],
                    cartela_no,
                    prize,
                    rid,
                ),
            )

            if prize > 0:

                add_ledger_entry(
                    conn,
                    user["user_id"],
                    prize,
                    "PRIZE",
                    f"R{rid}_U{user['user_id']}",
                )

        except sqlite3.IntegrityError:

            return jsonify(
                success=False,
                error="A winner has already been recorded for this round.",
            ), 409

        new_balance = balance_for(
            conn,
            user["user_id"],
        )

    return jsonify(
        success=True,
        winner=user["first_name"] or user["username"] or "Player",
        cartela_no=cartela_no,
        pattern=patterns[0],
        prize=prize,
        balance=new_balance,
    )


# ============================================================
# GAME HISTORY
# ============================================================

@app.get("/api/game/history")
def game_history():

    with db_read() as conn:

        rows = conn.execute(
            """
            SELECT
                gr.room_id,
                gr.cartela_no,
                gr.prize_amount,
                gr.created_at,
                u.first_name AS winner_name,
                u.phone_number,
                u.telegram_id
            FROM game_results gr
            JOIN users u ON u.user_id=gr.user_id
            ORDER BY gr.result_id DESC
            LIMIT 50
            """
        ).fetchall()

    return jsonify(
        success=True,
        winners=[
            dict(r)
            for r in rows
        ],
    )


# ============================================================
# MANAGER OVERVIEW
# ============================================================

@app.get("/api/manager/overview")
def manager_overview():

    err = require_admin()

    if err:
        return err

    with db_read() as conn:

        room = _current_room(conn)

        players_rows = conn.execute(
            """
            SELECT
                u.user_id,
                u.telegram_id,
                u.first_name,
                u.username,
                u.phone_number,
                COALESCE(SUM(l.amount), 0) AS balance
            FROM users u
            LEFT JOIN ledger_transactions l
                ON l.user_id=u.user_id
            GROUP BY u.user_id
            ORDER BY u.user_id DESC
            LIMIT 200
            """
        ).fetchall()

        winners_rows = conn.execute(
            """
            SELECT
                gr.room_id,
                gr.cartela_no,
                gr.prize_amount AS prize,
                gr.created_at,
                u.first_name AS winner_name,
                u.phone_number,
                u.telegram_id
            FROM game_results gr
            JOIN users u ON u.user_id=gr.user_id
            ORDER BY gr.result_id DESC
            LIMIT 100
            """
        ).fetchall()

        dep_stats = conn.execute(
            """
            SELECT
                COUNT(*) AS cnt,
                COALESCE(SUM(amount), 0) AS total
            FROM provisional_deposits
            WHERE status IN ('CREDITED', 'APPROVED')
            """
        ).fetchone()

        total_bal = sum(
            float(r["balance"] or 0)
            for r in players_rows
        )

    players_list = [

        {
            "user_id": r["user_id"],
            "telegram_id": r["telegram_id"],
            "first_name": r["first_name"],
            "username": r["username"],
            "phone": r["phone_number"],
            "phone_number": r["phone_number"],
            "balance": round(
                float(r["balance"] or 0),
                2,
            ),
        }

        for r in players_rows
    ]

    return jsonify(
        success=True,
        current_room=room["room_id"],
        game_status=room["status"],
        players=len(players_list),
        players_list=players_list,
        players_data=players_list,
        users=players_list,
        deposit_count=int(dep_stats["cnt"] or 0),
        total_deposits=round(
            float(dep_stats["total"] or 0),
            2,
        ),
        total_balance=round(total_bal, 2),
        winners_count=len(winners_rows),
        winners_list=[
            dict(r)
            for r in winners_rows
        ],
        winners_data=[
            dict(r)
            for r in winners_rows
        ],
        winners=[
            dict(r)
            for r in winners_rows
        ],
    )


# ============================================================
# APPLICATION START
# ============================================================

if __name__ == "__main__":

    port = int(
        os.environ.get("PORT", "5000")
    )

    app.run(
        host="0.0.0.0",
        port=port,
        threaded=True,
    )
