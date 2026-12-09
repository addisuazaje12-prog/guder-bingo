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


def _normalize_masked_or_full_phone(raw):
    cleaned = re.sub(r"[\s\-()]", "", str(raw or "").strip())
    norm = normalize_phone(cleaned)
    if norm:
        return norm
    if re.fullmatch(r"(?:\+?251|0)[79][0-9*xX]{4,10}", cleaned):
        if cleaned.startswith("+251"):
            return "0" + cleaned[4:]
        if cleaned.startswith("251"):
            return "0" + cleaned[3:]
        return cleaned
    return ""


def extract_telebirr_phone_from_receipt(receipt_text, merchant_phone=PAYMENT_PHONE):
    text = str(receipt_text or "")
    if not text.strip():
        return ""

    excluded = {
        normalize_phone(merchant_phone),
        re.sub(r"\D", "", str(merchant_phone or "")),
    }
    excluded.discard("")

    candidates = []

    sender_patterns = [
        r"(?:from|sender|payer|customer|account|msisdn|tel|phone|mobile|ላኪ|ከ)\s*[:\-]?\s*(\+?251[\s\-()]*[79][0-9*xX\s\-()]{6,12}|0[79][0-9*xX\s\-()]{6,12})",
        r"(?:\+?251[\s\-()]*[79][0-9*xX\s\-()]{6,12}|0[79][0-9*xX\s\-()]{6,12})",
    ]

    for pattern in sender_patterns:
        for match in re.finditer(pattern, text, re.I):
            raw_candidate = match.group(1) if match.lastindex else match.group(0)
            candidate = _normalize_masked_or_full_phone(raw_candidate)
            digits_only = re.sub(r"\D", "", candidate)
            if candidate and candidate not in excluded and digits_only not in excluded:
                if candidate not in candidates:
                    candidates.append(candidate)

    for c in candidates:
        if "*" not in c and "x" not in c.lower():
            return c

    return candidates[0] if candidates else ""


def save_user_phone(conn, user_id, raw_phone, overwrite=True):
    phone = _normalize_masked_or_full_phone(raw_phone)
    if not phone:
        return ""
    if overwrite:
        conn.execute(
            "UPDATE users SET phone_number=? WHERE user_id=?",
            (phone, user_id)
        )
    else:
        conn.execute(
            """UPDATE users
               SET phone_number=CASE
                   WHEN COALESCE(phone_number, '') = '' THEN ?
                   ELSE phone_number
               END
               WHERE user_id=?""",
            (phone, user_id)
        )
    row = conn.execute(
        "SELECT phone_number FROM users WHERE user_id=?",
        (user_id,)
    ).fetchone()
    return row_get(row, "phone_number") or phone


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

        add_column_if_missing(conn, "game_rooms", "prize_amount", "REAL NOT NULL DEFAULT 0")
        add_column_if_missing(conn, "game_results", "prize_amount", "REAL NOT NULL DEFAULT 0")
        add_column_if_missing(conn, "game_results", "winner_phone", "TEXT NOT NULL DEFAULT ''")
        add_column_if_missing(conn, "users", "phone_number", "TEXT NOT NULL DEFAULT ''")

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


def require_manager():
    supplied = (
        request.headers.get("X-Manager-PIN")
        or request.args.get("pin")
        or (request.get_json(silent=True) or {}).get("pin")
        or ""
    ).strip()

    if not ADMIN_PIN or not supplied or not hmac.compare_digest(supplied, ADMIN_PIN):
        return False, (
            jsonify(
                success=False,
                status="error",
                error="Invalid manager PIN.",
                error_am="የተሳሳተ የአስተዳዳሪ ፒን።",
            ),
            401,
        )

    return True, None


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


def room_pot_prize(conn, room_id):
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM cartelas WHERE room_id=?",
        (room_id,)
    ).fetchone()["n"]
    return round(float(count) * CARTELA_STAKE * PRIZE_RATE, 2)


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

    try:
        extracted_phone = extract_telebirr_phone_from_receipt(receipt, PAYMENT_PHONE)
        if extracted_phone:
            save_user_phone(conn, user_id, extracted_phone, overwrite=True)
    except Exception:
        log.exception("Non-blocking receipt phone extraction failed for user %s", user_id)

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
                       first_name=CASE WHEN excluded.first_name != '' THEN excluded.first_name ELSE users.first_name END,
                       username=CASE WHEN excluded.username != '' THEN excluded.username ELSE users.username END""",
                (
                    telegram_id,
                    str(data.get("first_name", ""))[:100],
                    str(data.get("username", ""))[:100],
                )
            )

            user_row = conn.execute(
                "SELECT * FROM users WHERE telegram_id=?",
                (telegram_id,)
            ).fetchone()

            user_id = user_row["user_id"]

            deposit_id = record_provisional_deposit(
                conn,
                user_id,
                amount,
                reference,
                receipt
            )

            balance = balance_for(conn, user_id)

            updated_user = conn.execute(
                "SELECT phone_number FROM users WHERE user_id=?",
                (user_id,)
            ).fetchone()
            recorded_phone = row_get(updated_user, "phone_number") or ""

    except sqlite3.IntegrityError:
        return jsonify(
            success=False,
            error="This transaction reference has already been submitted."
        ), 409

    return jsonify(
        success=True,
        status="PROVISIONAL",
        amount=amount,
        reference=reference,
        deposit_id=deposit_id,
        balance=balance,
        available_balance=balance,
        phone_number=recorded_phone,
        deposit_credited=True,
    )


# ============================================================
# GAME STATE, CARTELA SELECTION AND BINGO CLAIM
# ============================================================

def _current_or_latest_room(conn):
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
        room = _current_or_latest_room(conn)
        if not room:
            return jsonify(
                success=True,
                game_status="WAITING",
                room_id=None,
                remaining_seconds=0,
                called_numbers=[],
                taken_cartelas=[],
                available_cartelas=list(range(1, MAX_CARTELAS + 1)),
                cartela=None,
                winners=[],
                selections=[],
            )

        rid = room["room_id"]
        status = room["status"]

        remaining = 0
        if status in ("OPEN", "REGISTRATION"):
            end = row_get(room, "selection_ends_at")
            if end:
                remaining = max(0, int(end) - now)
        elif status == "PREPARATION":
            prep_end = row_get(room, "preparation_ends_at")
            if prep_end:
                remaining = max(0, int(prep_end) - now)
        elif status == "COMPLETED":
            comp = conn.execute(
                "SELECT strftime('%s',completed_at) AS t FROM game_rooms WHERE room_id=?",
                (rid,)
            ).fetchone()
            if comp and comp["t"]:
                remaining = max(0, WINNER_SECONDS - (now - int(comp["t"])))

        called_rows = conn.execute(
            "SELECT number FROM called_numbers WHERE room_id=? ORDER BY call_id ASC",
            (rid,)
        ).fetchall()
        called_numbers = [r["number"] for r in called_rows]

        cartela_rows = conn.execute(
            """SELECT c.cartela_no, c.user_id, c.numbers_json, u.first_name, u.username
               FROM cartelas c
               JOIN users u ON u.user_id = c.user_id
               WHERE c.room_id=?
               ORDER BY c.cartela_no ASC""",
            (rid,)
        ).fetchall()

        taken_cartelas = [r["cartela_no"] for r in cartela_rows]
        taken_set = set(taken_cartelas)
        available_cartelas = [i for i in range(1, MAX_CARTELAS + 1) if i not in taken_set]

        my_card = None
        balance = None
        if user:
            balance = balance_for(conn, user["user_id"])
            mine_row = conn.execute(
                "SELECT cartela_no, numbers_json FROM cartelas WHERE room_id=? AND user_id=? LIMIT 1",
                (rid, user["user_id"])
            ).fetchone()
            if mine_row:
                my_card = {
                    "cartela_no": mine_row["cartela_no"],
                    "numbers": json.loads(mine_row["numbers_json"]),
                }

        winners_rows = conn.execute(
            """SELECT gr.room_id, gr.cartela_no, gr.winning_pattern, gr.prize_amount, gr.created_at,
                      u.first_name, u.username
               FROM game_results gr
               JOIN users u ON u.user_id = gr.user_id
               ORDER BY gr.result_id DESC LIMIT 20"""
        ).fetchall()

        winners = [
            {
                "room_id": r["room_id"],
                "cartela_no": r["cartela_no"],
                "winning_pattern": r["winning_pattern"],
                "prize_amount": r["prize_amount"],
                "winner_name": r["first_name"] or r["username"] or "Player",
                "created_at": r["created_at"],
            }
            for r in winners_rows
        ]

        selections = [
            {
                "cartela_no": r["cartela_no"],
                "player_name": r["first_name"] or r["username"] or "Player",
                "numbers": json.loads(r["numbers_json"]),
            }
            for r in cartela_rows
        ]

        winner_name = None
        if row_get(room, "winner_user_id"):
            w_user = conn.execute(
                "SELECT first_name, username FROM users WHERE user_id=?",
                (room["winner_user_id"],)
            ).fetchone()
            if w_user:
                winner_name = w_user["first_name"] or w_user["username"] or "Winner"

        derash = room_pot_prize(conn, rid)

        return jsonify(
            success=True,
            game_id=rid,
            room_id=rid,
            game_status=status,
            remaining_seconds=remaining,
            called_numbers=called_numbers,
            called_count=len(called_numbers),
            taken_cartelas=taken_cartelas,
            available_cartelas=available_cartelas,
            players_count=len(taken_cartelas),
            stake=CARTELA_STAKE,
            cartela_stake=CARTELA_STAKE,
            derash=derash,
            cartela=my_card,
            balance=balance,
            winners=winners,
            selections=selections,
            room={
                "room_id": rid,
                "status": status,
                "winner_user_id": row_get(room, "winner_user_id"),
                "winner_cartela": row_get(room, "winner_cartela"),
                "winner_name": winner_name,
                "prize_amount": row_get(room, "prize_amount", derash),
            },
        )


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
            error_am="የተሳሳተ የካርቴላ ቁጥር።",
        ), 400

    if not (1 <= cartela_no <= MAX_CARTELAS):
        return jsonify(
            success=False,
            error=f"Cartela number must be between 1 and {MAX_CARTELAS}.",
            error_am=f"የካርቴላ ቁጥር ከ1 እስከ {MAX_CARTELAS} መሆን አለበት።",
        ), 400

    with db_transaction() as conn:
        room = conn.execute(
            """SELECT * FROM game_rooms
               WHERE status IN ('OPEN','REGISTRATION')
               ORDER BY room_id DESC LIMIT 1"""
        ).fetchone()

        if not room:
            return jsonify(
                success=False,
                error="Cartela selection is closed for this round.",
                error_am="ለዚህ ዙር የካርቴላ ምርጫ ተዘግቷል።",
            ), 400

        rid = room["room_id"]
        now = int(time.time())
        end = row_get(room, "selection_ends_at")
        if end and now >= int(end):
            return jsonify(
                success=False,
                error="Cartela selection time has ended.",
                error_am="የካርቴላ መምረጫ ጊዜ አብቅቷል።",
            ), 400

        existing_mine = conn.execute(
            "SELECT cartela_no, numbers_json FROM cartelas WHERE room_id=? AND user_id=?",
            (rid, user["user_id"])
        ).fetchone()
        if existing_mine:
            return jsonify(
                success=False,
                error="You have already selected a cartela in this round.",
                error_am="በዚህ ዙር ቀድመው ካርቴላ መርጠዋል።",
            ), 409

        bal = balance_for(conn, user["user_id"])
        if bal < CARTELA_STAKE:
            return jsonify(
                success=False,
                error=f"Insufficient balance. At least {CARTELA_STAKE:.2f} ETB is required.",
                error_am=f"በቂ ሂሳብ የለዎትም። ቢያንስ {CARTELA_STAKE:.2f} ብር ያስፈልጋል።",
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
                error="This cartela has already been taken.",
                error_am="ይህ ካርቴላ ተይዟል።",
            ), 409

        add_ledger_entry(
            conn,
            user["user_id"],
            -CARTELA_STAKE,
            "CARTELA_STAKE",
            f"room_{rid}_cartela_{cartela_no}"
        )

        new_balance = balance_for(conn, user["user_id"])

    return jsonify(
        success=True,
        room_id=rid,
        cartela_no=cartela_no,
        cartela={"cartela_no": cartela_no, "numbers": matrix},
        balance=new_balance,
    )


@app.post("/api/bingo/claim")
def claim_bingo():
    user, error = require_user()
    if error:
        return error

    with db_transaction() as conn:
        room = conn.execute(
            """SELECT * FROM game_rooms
               WHERE status IN ('PLAYING','RUNNING')
               ORDER BY room_id DESC LIMIT 1"""
        ).fetchone()

        if not room:
            return jsonify(
                success=False,
                error="No active game round is currently in progress.",
                error_am="በአሁኑ ጊዜ እየተካሄደ ያለ የጨዋታ ዙር የለም።",
            ), 400

        if row_get(room, "winner_user_id"):
            return jsonify(
                success=False,
                error="This round already has a winner.",
                error_am="ይህ ዙር አሸናፊ አግኝቷል።",
            ), 409

        rid = room["room_id"]
        card_row = conn.execute(
            "SELECT cartela_no, numbers_json FROM cartelas WHERE room_id=? AND user_id=? LIMIT 1",
            (rid, user["user_id"])
        ).fetchone()

        if not card_row:
            return jsonify(
                success=False,
                error="You do not have a cartela in this round.",
                error_am="በዚህ ዙር ካርቴላ የለዎትም።",
            ), 400

        matrix = json.loads(card_row["numbers_json"])
        called = [
            r["number"]
            for r in conn.execute("SELECT number FROM called_numbers WHERE room_id=?", (rid,)).fetchall()
        ]

        patterns = winning_patterns(matrix, called)
        if not patterns:
            return jsonify(
                success=False,
                error="No valid winning line found yet.",
                error_am="እስካሁን ትክክለኛ አሸናፊ መስመር አልተሟላም።",
            ), 400

        prize = room_pot_prize(conn, rid)
        user_row = conn.execute(
            "SELECT phone_number FROM users WHERE user_id=?",
            (user["user_id"],)
        ).fetchone()
        winner_phone = row_get(user_row, "phone_number") or ""

        if not winner_phone:
            recent_dep = conn.execute(
                "SELECT receipt_text FROM provisional_deposits WHERE user_id=? ORDER BY deposit_id DESC LIMIT 1",
                (user["user_id"],)
            ).fetchone()
            if recent_dep:
                winner_phone = extract_telebirr_phone_from_receipt(
                    row_get(recent_dep, "receipt_text") or "",
                    PAYMENT_PHONE
                )
                if winner_phone:
                    save_user_phone(conn, user["user_id"], winner_phone, overwrite=True)

        conn.execute(
            """INSERT INTO game_results(room_id, user_id, cartela_no, winning_pattern, prize_amount, winner_phone)
               VALUES(?,?,?,?,?,?)""",
            (rid, user["user_id"], card_row["cartela_no"], patterns[0], prize, winner_phone)
        )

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

        if prize > 0:
            add_ledger_entry(
                conn,
                user["user_id"],
                prize,
                "PRIZE_WIN",
                f"room_{rid}_user_{user['user_id']}"
            )

        new_balance = balance_for(conn, user["user_id"])

    return jsonify(
        success=True,
        room_id=rid,
        cartela_no=card_row["cartela_no"],
        pattern=patterns[0],
        prize_amount=prize,
        winner_phone=winner_phone,
        balance=new_balance,
    )


@app.get("/api/history")
def history():
    with db_read() as conn:
        rows = conn.execute(
            """SELECT gr.room_id, gr.cartela_no, gr.winning_pattern, gr.prize_amount, gr.created_at,
                      u.first_name, u.username
               FROM game_results gr
               JOIN users u ON u.user_id = gr.user_id
               ORDER BY gr.result_id DESC LIMIT 30"""
        ).fetchall()

    return jsonify(
        success=True,
        history=[
            {
                "room_id": r["room_id"],
                "cartela_no": r["cartela_no"],
                "winning_pattern": r["winning_pattern"],
                "prize_amount": r["prize_amount"],
                "winner_name": r["first_name"] or r["username"] or "Player",
                "created_at": r["created_at"],
            }
            for r in rows
        ],
    )


# ============================================================
# MANAGER PANEL API
# ============================================================

@app.get("/api/manager/overview")
def manager_overview():
    ok, error = require_manager()
    if not ok:
        return error

    with db_read() as conn:
        players_rows = conn.execute(
            """SELECT u.user_id, u.telegram_id, u.first_name, u.username, u.phone_number,
                      COALESCE(SUM(lt.amount), 0) AS balance
               FROM users u
               LEFT JOIN ledger_transactions lt ON lt.user_id = u.user_id
               GROUP BY u.user_id
               ORDER BY u.user_id DESC"""
        ).fetchall()

        players = []
        for r in players_rows:
            phone = row_get(r, "phone_number") or ""
            if not phone:
                dep = conn.execute(
                    "SELECT receipt_text FROM provisional_deposits WHERE user_id=? ORDER BY deposit_id DESC LIMIT 1",
                    (r["user_id"],)
                ).fetchone()
                if dep:
                    phone = extract_telebirr_phone_from_receipt(
                        row_get(dep, "receipt_text") or "",
                        PAYMENT_PHONE
                    )
            players.append({
                "user_id": r["user_id"],
                "telegram_id": r["telegram_id"],
                "first_name": r["first_name"],
                "username": r["username"],
                "phone": phone,
                "phone_number": phone,
                "balance": round(float(r["balance"]), 2),
            })

        deposits_rows = conn.execute(
            """SELECT pd.deposit_id, pd.user_id, pd.amount, pd.payer_reference, pd.receipt_text,
                      pd.status, pd.created_at, u.first_name, u.username, u.phone_number
               FROM provisional_deposits pd
               JOIN users u ON u.user_id = pd.user_id
               ORDER BY pd.deposit_id DESC LIMIT 100"""
        ).fetchall()

        deposits = []
        total_deposits = 0.0
        for r in deposits_rows:
            amt = float(r["amount"] or 0)
            total_deposits += amt
            extracted = extract_telebirr_phone_from_receipt(
                row_get(r, "receipt_text") or "",
                PAYMENT_PHONE
            )
            phone = extracted or (row_get(r, "phone_number") or "")
            deposits.append({
                "deposit_id": r["deposit_id"],
                "user_id": r["user_id"],
                "player_name": r["first_name"] or r["username"] or r["user_id"],
                "telegram_id": r["user_id"],
                "amount": round(amt, 2),
                "reference": r["payer_reference"],
                "phone": phone,
                "phone_number": phone,
                "status": r["status"],
                "created_at": r["created_at"],
            })

        winners_rows = conn.execute(
            """SELECT gr.result_id, gr.room_id, gr.user_id, gr.cartela_no, gr.winning_pattern,
                      gr.prize_amount, gr.winner_phone, gr.created_at,
                      u.first_name, u.username, u.phone_number AS user_phone
               FROM game_results gr
               JOIN users u ON u.user_id = gr.user_id
               ORDER BY gr.result_id DESC LIMIT 100"""
        ).fetchall()

        winners = []
        for idx, r in enumerate(winners_rows, start=1):
            phone = row_get(r, "winner_phone") or row_get(r, "user_phone") or ""
            if not phone:
                dep = conn.execute(
                    "SELECT receipt_text FROM provisional_deposits WHERE user_id=? ORDER BY deposit_id DESC LIMIT 1",
                    (r["user_id"],)
                ).fetchone()
                if dep:
                    phone = extract_telebirr_phone_from_receipt(
                        row_get(dep, "receipt_text") or "",
                        PAYMENT_PHONE
                    )
            winners.append({
                "no": idx,
                "result_id": r["result_id"],
                "room_id": r["room_id"],
                "winner_name": r["first_name"] or r["username"] or "Winner",
                "phone": phone,
                "phone_number": phone,
                "winner_phone": phone,
                "cartela_no": r["cartela_no"],
                "prize_amount": round(float(r["prize_amount"] or 0), 2),
                "created_at": r["created_at"],
            })

        rooms_rows = conn.execute(
            """SELECT r.room_id, r.status, r.created_at,
                      (SELECT COUNT(*) FROM cartelas c WHERE c.room_id = r.room_id) AS selections_count,
                      (SELECT COUNT(*) FROM called_numbers cn WHERE cn.room_id = r.room_id) AS called_count
               FROM game_rooms r
               ORDER BY r.room_id DESC LIMIT 30"""
        ).fetchall()

        rooms = [dict(r) for r in rooms_rows]
        current_room = rooms[0] if rooms else {}

        tx_rows = conn.execute(
            """SELECT lt.txn_id, lt.user_id, lt.amount, lt.txn_type, lt.reference_id, lt.created_at,
                      u.first_name, u.username
               FROM ledger_transactions lt
               LEFT JOIN users u ON u.user_id = lt.user_id
               ORDER BY lt.created_at DESC LIMIT 100"""
        ).fetchall()

        transactions = [
            {
                "txn_id": r["txn_id"],
                "player_name": r["first_name"] or r["username"] or r["user_id"],
                "txn_type": r["txn_type"],
                "amount": round(float(r["amount"] or 0), 2),
                "reference_id": r["reference_id"],
                "created_at": r["created_at"],
            }
            for r in tx_rows
        ]

        total_balance = round(sum(p["balance"] for p in players), 2)

        return jsonify(
            success=True,
            stats={
                "players_count": len(players),
                "deposits_count": len(deposits),
                "winners_count": len(winners),
                "total_deposits": round(total_deposits, 2),
                "total_balance": total_balance,
            },
            room=current_room,
            live_game={
                "room_id": current_room.get("room_id"),
                "status": current_room.get("status"),
                "selections": current_room.get("selections_count", 0),
                "called_numbers": current_room.get("called_count", 0),
            },
            players=players,
            deposits=deposits,
            winners=winners,
            rooms=rooms,
            transactions=transactions,
            system={
                "payment_phone": PAYMENT_PHONE,
                "cartela_stake": CARTELA_STAKE,
                "prize_rate": PRIZE_RATE,
                "database": "connected",
            },
        )


if __name__ == "__main__":
    start_game_engine()
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
