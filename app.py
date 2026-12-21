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

ADMIN_PIN = os.environ.get(
    "ADMIN_PIN",
    "191919" if APP_ENV == "development" else "",
).strip()

PAYMENT_PHONE = os.environ.get(
    "TELEBIRR_NUMBER",
    "0913706670",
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
            conn, "game_rooms", "prize_amount",
            "REAL NOT NULL DEFAULT 0"
        )

        add_column_if_missing(
            conn, "game_results", "prize_amount",
            "REAL NOT NULL DEFAULT 0"
        )

        add_column_if_missing(
            conn, "users", "phone_number",
            "TEXT NOT NULL DEFAULT ''"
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
        values = dict(
            parse_qsl(init_data, keep_blank_values=True)
        )

        received_hash = values.pop("hash", None)

        if not received_hash:
            return None

        auth_date = int(values.get("auth_date", "0"))
        now = int(time.time())

        if (
            auth_date <= 0
            or now - auth_date > 86400
            or auth_date - now > 60
        ):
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

        test_id = (
            request.headers.get("X-Telegram-User-Id")
            or request.headers.get("X-Test-User")
            or request.args.get("uid")
            or request.args.get("telegram_id")
            or ""
        ).strip()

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
            """
            INSERT INTO users(
                telegram_id,
                first_name,
                username
            )
            VALUES(?, ?, ?)

            ON CONFLICT(telegram_id) DO UPDATE SET
                first_name=excluded.first_name,
                username=excluded.username
            """,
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


def add_ledger_entry(
    conn,
    user_id,
    amount,
    txn_type,
    reference,
):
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
            rng.sample(list(BINGO_RANGES[letter]), 5)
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
    if isinstance(value, str):
        if value.strip().upper() in ("FREE", "★", "*"):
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

    called_set = set()

    for number in called or []:
        try:
            called_set.add(int(number))
        except (ValueError, TypeError):
            pass

    patterns = []

    # Horizontal lines
    for r in range(5):
        if all(
            _cell_marked(matrix[r][c], called_set)
            for c in range(5)
        ):
            patterns.append(f"horizontal_row_{r + 1}")

    # Vertical lines
    for c in range(5):
        if all(
            _cell_marked(matrix[r][c], called_set)
            for r in range(5)
        ):
            patterns.append(f"vertical_col_{c + 1}")

    # Main diagonal
    if all(
        _cell_marked(matrix[i][i], called_set)
        for i in range(5)
    ):
        patterns.append("diagonal_main")

    # Opposite diagonal
    if all(
        _cell_marked(matrix[i][4 - i], called_set)
        for i in range(5)
    ):
        patterns.append("diagonal_anti")

    return patterns


def has_winning_line(matrix, called):
    return bool(winning_patterns(matrix, called))


def create_next_room(conn):
    conn.execute(
        """
        INSERT INTO game_rooms(
            status,
            selection_ends_at
        )
        VALUES('OPEN', ?)
        """,
        (int(time.time()) + SELECTION_SECONDS,),
    )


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
            ORDER BY room_id DESC
            LIMIT 1
            """
        ).fetchone()

        if not room:

            latest = conn.execute(
                """
                SELECT *
                FROM game_rooms
                ORDER BY room_id DESC
                LIMIT 1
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

        # --------------------------------------------
        # CARTELA SELECTION
        # --------------------------------------------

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

                    conn.execute(
                        """
                        UPDATE game_rooms
                        SET status='CANCELLED',
                            completed_at=CURRENT_TIMESTAMP
                        WHERE room_id=?
                        """,
                        (rid,),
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

        # --------------------------------------------
        # PREPARATION
        # --------------------------------------------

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

        # --------------------------------------------
        # NUMBER CALLING
        # --------------------------------------------

        elif status == "PLAYING":

            last = conn.execute(
                """
                SELECT strftime('%s', called_at) AS t
                FROM called_numbers
                WHERE room_id=?
                ORDER BY call_id DESC
                LIMIT 1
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
                        INSERT INTO called_numbers(
                            room_id,
                            number
                        )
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

        deposit_verification="PROVISIONAL_ADMIN_REVIEW",
        deposit_credit="ON_APPROVAL",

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
        str(data.get("phone", "")),
    )

    if not re.fullmatch(r"\+?[0-9]{9,15}", phone):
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
        message="Phone number saved.",
    )


# ============================================================
# WALLET
# ============================================================

@app.get("/api/wallet")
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

def extract_receipt_phone(receipt):
    patterns = [
        r"(?:payer|sender|from|account|mobile|phone)"
        r"[^0-9]{0,30}(09\d{8}|\+251\d{9})",

        r"\b(09\d{8})\b",
        r"\b(\+251\d{9})\b",
    ]

    for pattern in patterns:

        match = re.search(
            pattern,
            receipt,
            re.I,
        )

        if match:
            return match.group(1)

    return ""


def extract_receipt_details(
    receipt,
    supplied_amount=None,
    supplied_reference=None,
):
    amount = None

    reference = str(
        supplied_reference or ""
    ).strip()

    if supplied_amount not in (None, ""):

        try:
            amount = float(
                str(supplied_amount)
                .replace(",", "")
                .strip()
            )

        except (TypeError, ValueError):
            return None

    if amount is None:

        amount_patterns = [
            r"(?:transferred\s+ETB|amount|paid|birr|ETB|total)"
            r"\s*[:\-]?\s*([0-9,]+(?:\.[0-9]{1,2})?)",

            r"ETB\s*([0-9,]+(?:\.[0-9]{1,2})?)",

            r"([0-9,]+(?:\.[0-9]{1,2})?)\s*(?:ETB|Birr)",

            r"([0-9,]+(?:\.[0-9]{1,2})?)\s*ብር",
        ]

        for pattern in amount_patterns:

            match = re.search(
                pattern,
                receipt,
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

        url_receipt_match = re.search(
            r"(?:transactioninfo\.ethiotelecom\.et/receipt/|/receipt/)"
            r"([A-Z0-9\-]{3,50})",
            receipt,
            re.I,
        )

        if url_receipt_match:
            reference = url_receipt_match.group(1).strip()

    if not reference:

        reference_patterns = [
            r"(?:transaction\s*(?:id|no|number|reference)?|"
            r"reference|txn\s*id|receipt\s*no)"
            r"\s*(?:number\s*)?(?:is\s*)?[:#\-]?"
            r"\s*([A-Z0-9\-]{3,50})",

            r"(?:የግብይት\s*(?:ቁጥር|መለያ)|"
            r"የደረሰኝ\s*ቁጥር)"
            r"\s*[:#\-]?\s*([A-Z0-9\-]{3,50})",
        ]

        for pattern in reference_patterns:

            match = re.search(
                pattern,
                receipt,
                re.I,
            )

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
    receipt,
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
        VALUES(?, ?, ?, ?, 'PROVISIONAL')
        """,
        (
            user_id,
            amount,
            reference,
            receipt,
        ),
    )

    return cur.lastrowid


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

    if (
        len(receipt) < 5
        or len(receipt) > 5000
        or not details
    ):
        return jsonify(
            success=False,
            error=(
                "Submit the receipt text, amount "
                "and transaction reference."
            ),
            error_am=(
                "የደረሰኙን ጽሑፍ፣ መጠን እና "
                "የግብይት ቁጥር ያስገቡ።"
            ),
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

            balance = balance_for(
                conn,
                user["user_id"],
            )

    except sqlite3.IntegrityError:

        return jsonify(
            success=False,
            error=(
                "This transaction reference "
                "has already been submitted."
            ),
            error_am=(
                "ይህ የግብይት ቁጥር "
                "ከዚህ በፊት ተመዝግቧል።"
            ),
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

        deposit_credited=False,

        message=(
            "Provisional deposit submitted. "
            "Awaiting manager verification."
        ),

        message_am=(
            "ገቢው በጊዜያዊነት ተመዝግቧል። "
            "የአስተዳዳሪ ማረጋገጫ በመጠበቅ ላይ ነው።"
        ),
    )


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
        data.get("user_id", "")
    ).strip()

    receipt = str(
        data.get(
            "receipt",
            data.get("receipt_text", ""),
        )
    ).strip()

    if not telegram_id.isdigit():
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
            error=(
                "Could not identify payment amount "
                "and transaction reference."
            ),
        ), 400

    amount, reference = details

    payer_phone = extract_receipt_phone(receipt)

    try:

        with db_transaction() as conn:

            conn.execute(
                """
                INSERT INTO users(
                    telegram_id,
                    first_name,
                    username
                )
                VALUES(?, ?, ?)

                ON CONFLICT(telegram_id) DO UPDATE SET
                    first_name=excluded.first_name,
                    username=excluded.username
                """,
                (
                    telegram_id,
                    str(data.get("first_name", ""))[:100],
                    str(data.get("username", ""))[:100],
                ),
            )

            user = conn.execute(
                """
                SELECT * FROM users
                WHERE telegram_id=?
                """,
                (telegram_id,),
            ).fetchone()

            if payer_phone:
                conn.execute(
                    """
                    UPDATE users
                    SET phone_number=?
                    WHERE user_id=?
                    """,
                    (
                        payer_phone,
                        user["user_id"],
                    ),
                )

            deposit_id = record_provisional_deposit(
                conn,
                user["user_id"],
                amount,
                reference,
                receipt,
            )

            balance = balance_for(
                conn,
                user["user_id"],
            )

    except sqlite3.IntegrityError:

        return jsonify(
            success=False,
            error=(
                "This transaction reference "
                "has already been submitted."
            ),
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

        deposit_credited=False,

        message=(
            "Provisional deposit recorded. "
            "Awaiting manager approval."
        ),

        message_am=(
            "ገቢው ተመዝግቧል። "
            "የአስተዳዳሪ ማረጋገጫ ይጠበቃል።"
        ),
    )


@app.get("/api/deposits/<int:deposit_id>")
def deposit_status(deposit_id):
    user, error = require_user()

    if error:
        return error

    with db_read() as conn:

        row = conn.execute(
            """
            SELECT
                deposit_id,
                amount,
                payer_reference,
                status,
                admin_note,
                created_at,
                reviewed_at
            FROM provisional_deposits
            WHERE deposit_id=?
              AND user_id=?
            """,
            (
                deposit_id,
                user["user_id"],
            ),
        ).fetchone()

        balance = balance_for(
            conn,
            user["user_id"],
        )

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
# GAME STATE
# ============================================================

@app.get("/api/game/state")
def game_state():
    user = authenticated_user()

    with db_transaction() as conn:

        room = conn.execute(
            """
            SELECT *
            FROM game_rooms
            ORDER BY room_id DESC
            LIMIT 1
            """
        ).fetchone()

        if not room:

            create_next_room(conn)

            room = conn.execute(
                """
                SELECT *
                FROM game_rooms
                ORDER BY room_id DESC
                LIMIT 1
                """
            ).fetchone()

        rid = room["room_id"]

        taken_rows = conn.execute(
            """
            SELECT cartela_no
            FROM cartelas
            WHERE room_id=?
            ORDER BY cartela_no
            """,
            (rid,),
        ).fetchall()

        taken = [
            int(r["cartela_no"])
            for r in taken_rows
        ]

        called_rows = conn.execute(
            """
            SELECT number
            FROM called_numbers
            WHERE room_id=?
            ORDER BY call_id ASC
            """,
            (rid,),
        ).fetchall()

        called = [
            int(r["number"])
            for r in called_rows
        ]

        balance = 0.0
        my_cartela_row = None

        if user:

            balance = balance_for(
                conn,
                user["user_id"],
            )

            my_cartela_row = conn.execute(
                """
                SELECT cartela_no, numbers_json
                FROM cartelas
                WHERE room_id=?
                  AND user_id=?
                """,
                (
                    rid,
                    user["user_id"],
                ),
            ).fetchone()

        now = int(time.time())
        status = str(room["status"]).upper()

        if status in ("OPEN", "REGISTRATION"):

            end = room["selection_ends_at"] or now
            remaining = max(0, int(end) - now)

        elif status == "PREPARATION":

            end = room["preparation_ends_at"] or now
            remaining = max(0, int(end) - now)

        else:
            remaining = 0

        players_count = conn.execute(
            """
            SELECT COUNT(DISTINCT user_id) AS n
            FROM cartelas
            WHERE room_id=?
            """,
            (rid,),
        ).fetchone()["n"]

        derash = round(
            players_count
            * CARTELA_STAKE
            * PRIZE_RATE,
            2,
        )

        winners_rows = conn.execute(
            """
            SELECT
                gr.room_id,
                u.first_name AS winner_name,
                gr.cartela_no,
                gr.prize_amount,
                gr.winning_pattern,
                gr.created_at
            FROM game_results gr
            JOIN users u
              ON u.user_id=gr.user_id
            ORDER BY gr.result_id DESC
            LIMIT 10
            """
        ).fetchall()

        winners = [
            dict(r)
            for r in winners_rows
        ]

        current_winner = None

        if status == "COMPLETED":

            current_winner_row = conn.execute(
                """
                SELECT
                    gr.room_id,
                    u.first_name AS winner_name,
                    u.username,
                    gr.cartela_no,
                    gr.prize_amount,
                    gr.winning_pattern,
                    gr.created_at
                FROM game_results gr
                JOIN users u
                  ON u.user_id=gr.user_id
                WHERE gr.room_id=?
                LIMIT 1
                """,
                (rid,),
            ).fetchone()

            if current_winner_row:
                current_winner = dict(
                    current_winner_row
                )

        cartela_payload = None

        if my_cartela_row:

            cartela_payload = {
                "cartela_no": my_cartela_row["cartela_no"],
                "numbers": json.loads(
                    my_cartela_row["numbers_json"]
                ),
            }

        return jsonify(
            success=True,

            game_id=rid,
            room_id=rid,

            game_status=status,

            remaining_seconds=remaining,

            stake=CARTELA_STAKE,
            players_count=players_count,
            derash=derash,

            taken_cartelas=taken,

            available_cartelas=[
                i for i in range(1, MAX_CARTELAS + 1)
                if i not in set(taken)
            ],

            my_cartela=(
                my_cartela_row["cartela_no"]
                if my_cartela_row else None
            ),

            my_cartelas=(
                [my_cartela_row["cartela_no"]]
                if my_cartela_row else []
            ),

            cartela=cartela_payload,

            called_numbers=called,

            winner=current_winner,

            winner_name=(
                current_winner["winner_name"]
                if current_winner else None
            ),

            winner_cartela=(
                current_winner["cartela_no"]
                if current_winner else None
            ),

            prize_amount=(
                current_winner["prize_amount"]
                if current_winner else 0
            ),

            winners=winners,

            balance=balance,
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
        cartela_no = int(data.get("cartela_no"))

    except (TypeError, ValueError):

        return jsonify(
            success=False,
            error="Invalid cartela number.",
        ), 400

    if not (1 <= cartela_no <= MAX_CARTELAS):

        return jsonify(
            success=False,
            error="Cartela must be between 1 and 800.",
        ), 400

    with db_transaction() as conn:

        room = conn.execute(
            """
            SELECT *
            FROM game_rooms
            ORDER BY room_id DESC
            LIMIT 1
            """
        ).fetchone()

        if (
            not room
            or room["status"] not in (
                "OPEN",
                "REGISTRATION",
            )
        ):
            return jsonify(
                success=False,
                error="Cartela selection is closed.",
            ), 409

        rid = room["room_id"]

        now = int(time.time())

        if (
            room["selection_ends_at"]
            and now >= int(room["selection_ends_at"])
        ):
            return jsonify(
                success=False,
                error="Cartela selection time has ended.",
            ), 409

        existing = conn.execute(
            """
            SELECT *
            FROM cartelas
            WHERE room_id=?
              AND user_id=?
            """,
            (
                rid,
                user["user_id"],
            ),
        ).fetchone()

        if existing:

            return jsonify(
                success=False,
                error=(
                    "You already selected a cartela "
                    "for this round."
                ),
            ), 409

        balance = balance_for(
            conn,
            user["user_id"],
        )

        if (
            balance < MIN_PLAY_BALANCE
            or balance < CARTELA_STAKE
        ):

            return jsonify(
                success=False,
                error="Insufficient wallet balance.",
                error_am="በቂ የሂሳብ ቀሪ ሂሳብ የለዎትም።",
                balance=balance,
                required_balance=MIN_PLAY_BALANCE,
            ), 400

        matrix = generate_cartela(
            rid,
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
                    rid,
                    cartela_no,
                    user["user_id"],
                    json.dumps(matrix),
                ),
            )

        except sqlite3.IntegrityError:

            return jsonify(
                success=False,
                error="Cartela already taken.",
            ), 409

        add_ledger_entry(
            conn,
            user["user_id"],
            -CARTELA_STAKE,
            "STAKE",
            f"room_{rid}_cartela_{cartela_no}",
        )

        new_balance = balance_for(
            conn,
            user["user_id"],
        )

        return jsonify(
            success=True,

            room_id=rid,
            game_id=rid,

            balance=new_balance,
            available_balance=new_balance,

            cartela={
                "cartela_no": cartela_no,
                "numbers": matrix,
            },

            my_cartela=cartela_no,
            my_cartelas=[cartela_no],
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
            """
            SELECT *
            FROM game_rooms
            ORDER BY room_id DESC
            LIMIT 1
            """
        ).fetchone()

        if not room:

            return jsonify(
                success=False,
                error="No active room.",
            ), 404

        rid = room["room_id"]

        if room["status"] != "PLAYING":

            return jsonify(
                success=False,
                error=(
                    "BINGO claims are only accepted "
                    "during gameplay."
                ),
                error_am=(
                    "ቢንጎ ማስታወቅ የሚቻለው "
                    "ጨዋታው ሲካሄድ ብቻ ነው።"
                ),
            ), 409

        card = conn.execute(
            """
            SELECT cartela_no, numbers_json
            FROM cartelas
            WHERE room_id=?
              AND user_id=?
            """,
            (
                rid,
                user["user_id"],
            ),
        ).fetchone()

        if not card:

            return jsonify(
                success=False,
                error="No cartela selected in this round.",
            ), 400

        requested_cartela = data.get("cartela_no")

        if requested_cartela is not None:

            try:

                if int(requested_cartela) != int(
                    card["cartela_no"]
                ):
                    return jsonify(
                        success=False,
                        error="Cartela number does not match.",
                    ), 400

            except (ValueError, TypeError):

                return jsonify(
                    success=False,
                    error="Invalid cartela number.",
                ), 400

        called = [
            r["number"]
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
            card["numbers_json"]
        )

        patterns = winning_patterns(
            matrix,
            called,
        )

        if not patterns:

            return jsonify(
                success=False,
                error="No valid BINGO line yet.",
                error_am="የተሟላ የቢንጎ መስመር አልተገኘም።",
            ), 400

        players_count = conn.execute(
            """
            SELECT COUNT(DISTINCT user_id) AS n
            FROM cartelas
            WHERE room_id=?
            """,
            (rid,),
        ).fetchone()["n"]

        prize = round(
            players_count
            * CARTELA_STAKE
            * PRIZE_RATE,
            2,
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
                    card["cartela_no"],
                    ",".join(patterns),
                    prize,
                ),
            )

        except sqlite3.IntegrityError:

            return jsonify(
                success=False,
                error="This game already has a winner.",
            ), 409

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
                card["cartela_no"],
                prize,
                rid,
            ),
        )

        add_ledger_entry(
            conn,
            user["user_id"],
            prize,
            "PRIZE",
            f"room_{rid}",
        )

        new_balance = balance_for(
            conn,
            user["user_id"],
        )

        winner_name = (
            user["first_name"]
            or user["username"]
            or "Player"
        )

    return jsonify(
        success=True,
        status="COMPLETED",

        room_id=rid,
        game_id=rid,

        winner={
            "room_id": rid,
            "winner_name": winner_name,
            "cartela_no": card["cartela_no"],
            "prize_amount": prize,
            "patterns": patterns,
        },

        winner_name=winner_name,
        cartela_no=card["cartela_no"],
        prize_amount=prize,

        balance=new_balance,
        available_balance=new_balance,
    )


# ============================================================
# GAME HISTORY
# ============================================================

@app.get("/api/history")
def history():
    with db_read() as conn:

        rows = conn.execute(
            """
            SELECT
                gr.room_id,
                u.first_name AS winner_name,
                gr.cartela_no,
                gr.prize_amount,
                gr.created_at
            FROM game_results gr
            JOIN users u
              ON u.user_id=gr.user_id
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

        users = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    user_id,
                    telegram_id,
                    first_name,
                    username,
                    phone_number
                FROM users
                ORDER BY user_id DESC
                """
            ).fetchall()
        ]

        for u in users:
            u["balance"] = balance_for(
                conn,
                u["user_id"],
            )

        deposits = [
            dict(r)
            for r in conn.execute(
                """
                SELECT *
                FROM provisional_deposits
                ORDER BY deposit_id DESC
                LIMIT 100
                """
            ).fetchall()
        ]

        winners = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    gr.room_id,
                    u.first_name AS winner_name,
                    u.phone_number,
                    gr.cartela_no,
                    gr.prize_amount,
                    gr.created_at
                FROM game_results gr
                JOIN users u
                  ON u.user_id=gr.user_id
                ORDER BY gr.result_id DESC
                LIMIT 100
                """
            ).fetchall()
        ]

        total_approved = sum(
            float(d["amount"])
            for d in deposits
            if d["status"] == "APPROVED"
        )

        total_balance = sum(
            float(u["balance"])
            for u in users
        )

        return jsonify(
            success=True,

            players_count=len(users),
            deposits_count=len(deposits),
            winners_count=len(winners),

            total_deposits=round(
                total_approved,
                2,
            ),

            total_balance=round(
                total_balance,
                2,
            ),

            players=users,
            deposits=deposits,
            winners=winners,
        )


# ============================================================
# MANAGER: APPROVE DEPOSIT
# ============================================================

@app.post("/api/manager/deposits/<int:deposit_id>/approve")
def manager_approve_deposit(deposit_id):
    err = require_admin()

    if err:
        return err

    with db_transaction() as conn:

        dep = conn.execute(
            """
            SELECT *
            FROM provisional_deposits
            WHERE deposit_id=?
            """,
            (deposit_id,),
        ).fetchone()

        if not dep:

            return jsonify(
                success=False,
                error="Deposit not found.",
            ), 404

        if dep["status"] != "PROVISIONAL":

            return jsonify(
                success=False,
                error="This deposit has already been reviewed.",
            ), 409

        conn.execute(
            """
            UPDATE provisional_deposits
            SET status='APPROVED',
                reviewed_at=CURRENT_TIMESTAMP
            WHERE deposit_id=?
            """,
            (deposit_id,),
        )

        add_ledger_entry(
            conn,
            dep["user_id"],
            dep["amount"],
            "DEPOSIT",
            f"deposit_{deposit_id}",
        )

        balance = balance_for(
            conn,
            dep["user_id"],
        )

    return jsonify(
        success=True,

        deposit_id=deposit_id,
        status="APPROVED",

        balance=balance,
        available_balance=balance,
    )


# ============================================================
# MANAGER: REJECT DEPOSIT
# ============================================================

@app.post("/api/manager/deposits/<int:deposit_id>/reject")
def manager_reject_deposit(deposit_id):
    err = require_admin()

    if err:
        return err

    data = request.get_json(silent=True) or {}

    note = str(
        data.get("note", "Deposit rejected.")
    )[:500]

    with db_transaction() as conn:

        dep = conn.execute(
            """
            SELECT *
            FROM provisional_deposits
            WHERE deposit_id=?
            """,
            (deposit_id,),
        ).fetchone()

        if not dep:

            return jsonify(
                success=False,
                error="Deposit not found.",
            ), 404

        if dep["status"] != "PROVISIONAL":

            return jsonify(
                success=False,
                error="This deposit has already been reviewed.",
            ), 409

        conn.execute(
            """
            UPDATE provisional_deposits
            SET status='REJECTED',
                admin_note=?,
                reviewed_at=CURRENT_TIMESTAMP
            WHERE deposit_id=?
            """,
            (
                note,
                deposit_id,
            ),
        )

    return jsonify(
        success=True,
        deposit_id=deposit_id,
        status="REJECTED",
        message=note,
    )


# ============================================================
# MANAGER: PLAYER DETAILS
# ============================================================

@app.get("/api/manager/player/<int:user_id>")
def manager_player_details(user_id):
    err = require_admin()

    if err:
        return err

    with db_read() as conn:

        player = conn.execute(
            """
            SELECT
                user_id,
                telegram_id,
                first_name,
                username,
                phone_number,
                created_at
            FROM users
            WHERE user_id=?
            """,
            (user_id,),
        ).fetchone()

        if not player:

            return jsonify(
                success=False,
                error="Player not found.",
            ), 404

        transactions = conn.execute(
            """
            SELECT *
            FROM ledger_transactions
            WHERE user_id=?
            ORDER BY created_at DESC
            LIMIT 100
            """,
            (user_id,),
        ).fetchall()

        deposits = conn.execute(
            """
            SELECT
                deposit_id,
                amount,
                payer_reference,
                status,
                admin_note,
                created_at,
                reviewed_at
            FROM provisional_deposits
            WHERE user_id=?
            ORDER BY deposit_id DESC
            """,
            (user_id,),
        ).fetchall()

        balance = balance_for(
            conn,
            user_id,
        )

    return jsonify(
        success=True,

        player=dict(player),

        balance=balance,

        transactions=[
            dict(r)
            for r in transactions
        ],

        deposits=[
            dict(r)
            for r in deposits
        ],
    )


# ============================================================
# APPLICATION START
# ============================================================

if __name__ == "__main__":

    start_game_engine()

    port = int(
        os.environ.get("PORT", "5000")
    )

    app.run(
        host="0.0.0.0",
        port=port,
        threaded=True,
    )
