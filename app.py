import json
import os
import random
import re
import hmac
import sqlite3
import threading
import time
from datetime import datetime, timezone
from flask import Flask, jsonify, make_response, request, send_from_directory

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(BASE_DIR, "guder_bingo.db"))
AUDIO_DIR = os.path.join(BASE_DIR, "bingo_amharic_audio")
MANAGER_PIN = os.environ.get("ADMIN_PIN") or os.environ.get("MANAGER_PIN", "1234")
BOT_API_SECRET = os.environ.get("BOT_API_SECRET", "").strip()
PAYMENT_PHONE = os.environ.get("PAYMENT_PHONE", "0913706670")
CARTELA_STAKE = float(os.environ.get("CARTELA_STAKE", "10"))
PRIZE_RATE = float(os.environ.get("PRIZE_RATE", "0.5"))
ROUND_SECONDS = int(os.environ.get("ROUND_SECONDS", "30"))

app = Flask(__name__)
db_lock = threading.Lock()


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def generate_cartela_matrix(cartela_no):
    rng = random.Random(int(cartela_no) * 7919)
    ranges = [
        range(1, 16),
        range(16, 31),
        range(31, 46),
        range(46, 61),
        range(61, 76),
    ]
    cols = []
    for r in ranges:
        nums = rng.sample(list(r), 5)
        cols.append(nums)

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


def init_db():
    with db_lock:
        conn = get_conn()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS players (
                    telegram_id TEXT PRIMARY KEY,
                    first_name TEXT NOT NULL DEFAULT 'Player',
                    phone_number TEXT NOT NULL DEFAULT '',
                    balance REAL NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS rooms (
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
                );

                CREATE TABLE IF NOT EXISTS selections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room_id INTEGER NOT NULL,
                    telegram_id TEXT NOT NULL,
                    cartela_no INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(room_id, cartela_no),
                    UNIQUE(room_id, telegram_id)
                );

                CREATE TABLE IF NOT EXISTS winners (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room_id INTEGER NOT NULL,
                    telegram_id TEXT NOT NULL DEFAULT '',
                    winner_name TEXT NOT NULL DEFAULT '',
                    phone_number TEXT NOT NULL DEFAULT '',
                    cartela_no INTEGER NOT NULL DEFAULT 0,
                    prize_amount REAL NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS deposits (
                    deposit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id TEXT NOT NULL,
                    amount REAL NOT NULL DEFAULT 0,
                    payer_phone TEXT NOT NULL DEFAULT '',
                    payer_reference TEXT NOT NULL DEFAULT '',
                    receipt_text TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'APPROVED',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS transactions (
                    txn_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id TEXT NOT NULL,
                    txn_type TEXT NOT NULL,
                    amount REAL NOT NULL DEFAULT 0,
                    reference_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS finder_sources (
                    source_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    source_type TEXT NOT NULL DEFAULT 'Telegram Channel / Group',
                    audience_level TEXT NOT NULL DEFAULT 'Medium',
                    status TEXT NOT NULL DEFAULT 'Active',
                    last_seen_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS finder_campaigns (
                    campaign_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    campaign_code TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL,
                    invite_link TEXT NOT NULL,
                    clicks_count INTEGER NOT NULL DEFAULT 0,
                    registrations_count INTEGER NOT NULL DEFAULT 0,
                    first_deposits_count INTEGER NOT NULL DEFAULT 0,
                    first_games_count INTEGER NOT NULL DEFAULT 0,
                    returning_players_count INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS finder_announcements (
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
                );

                CREATE TABLE IF NOT EXISTS finder_referrals (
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
                );
                """
            )

            cur = conn.execute(
                "SELECT room_id FROM rooms ORDER BY room_id DESC LIMIT 1"
            ).fetchone()

            if not cur:
                conn.execute(
                    """
                    INSERT INTO rooms
                    (status, stake, round_deadline, called_numbers, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    ("OPEN", CARTELA_STAKE, time.time() + ROUND_SECONDS, "[]", now_iso()),
                )

            conn.commit()
        finally:
            conn.close()


init_db()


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
        """
        INSERT INTO players
        (telegram_id, first_name, phone_number, balance, created_at)
        VALUES (?, ?, '', 0, ?)
        """,
        (telegram_id, first_name or "Player", now_iso()),
    )
    conn.commit()

    row = conn.execute(
        "SELECT * FROM players WHERE telegram_id = ?",
        (telegram_id,),
    ).fetchone()

    return dict(row)


def get_or_create_active_room(conn):
    room = conn.execute(
        """
        SELECT * FROM rooms
        WHERE status IN ('OPEN', 'PREPARING', 'RUNNING')
        ORDER BY room_id DESC LIMIT 1
        """
    ).fetchone()

    if room:
        return dict(room)

    conn.execute(
        """
        INSERT INTO rooms
        (status, stake, round_deadline, called_numbers, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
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
                    """
                    UPDATE rooms
                    SET status = 'PREPARING', round_deadline = ?
                    WHERE room_id = ?
                    """,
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
            """
            UPDATE rooms
            SET status = 'RUNNING', round_deadline = ?
            WHERE room_id = ?
            """,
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
                """
                UPDATE rooms
                SET called_numbers = ?, round_deadline = ?
                WHERE room_id = ?
                """,
                (json.dumps(called), next_call_at, room["room_id"]),
            )
            conn.commit()

        else:
            conn.execute(
                "UPDATE rooms SET status = 'FINISHED' WHERE room_id = ?",
                (room["room_id"],),
            )
            conn.execute(
                """
                INSERT INTO rooms
                (status, stake, round_deadline, called_numbers, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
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


def check_card_bingo(matrix, called_set):
    if not matrix or len(matrix) != 5:
        return False

    def is_hit(val):
        if str(val).upper() == "FREE":
            return True
        return int(val) in called_set

    for r in range(5):
        if all(is_hit(matrix[r][c]) for c in range(5)):
            return True

    for c in range(5):
        if all(is_hit(matrix[r][c]) for r in range(5)):
            return True

    if all(is_hit(matrix[i][i]) for i in range(5)):
        return True

    if all(is_hit(matrix[i][4 - i]) for i in range(5)):
        return True

    return False


def is_authorized_manager():
    provided = (
        request.headers.get("X-Manager-PIN")
        or request.args.get("pin")
        or ""
    ).strip()

    return bool(MANAGER_PIN) and provided == MANAGER_PIN


@app.after_request
def add_cors_headers(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = (
        "Content-Type, X-Manager-PIN, X-Telegram-Init-Data, "
        "X-Telegram-User-Id, X-Bot-Secret"
    )
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


@app.route("/<path:path>", methods=["OPTIONS"])
def options_handler(path):
    return make_response("", 204)


@app.route("/")
def index():
    html_path = os.path.join(BASE_DIR, "index.html")

    if os.path.exists(html_path):
        with open(html_path, "r", encoding="utf-8") as f:
            return make_response(
                f.read(),
                200,
                {"Content-Type": "text/html; charset=utf-8"},
            )

    return make_response(
        "<h1>Guder Bingo</h1><p>index.html not found.</p>",
        200,
        {"Content-Type": "text/html; charset=utf-8"},
    )


@app.route("/bingo_amharic_audio/<path:filename>")
def serve_audio(filename):
    if os.path.isdir(AUDIO_DIR):
        full_path = os.path.join(AUDIO_DIR, filename)
        if os.path.isfile(full_path):
            return send_from_directory(AUDIO_DIR, filename)

    return jsonify({"success": False, "error": "Audio file not found"}), 404


@app.route("/api/health")
def health():
    return jsonify({
        "success": True,
        "status": "ok",
        "time": now_iso(),
    })


def normalize_receipt_reference(receipt_text):
    pattern = (
        r"(?im)\b(?:transaction\s*(?:id|no\.?|number)|"
        r"txn\s*(?:id|no\.?|number)|reference\s*(?:id|no\.?|number)?|"
        r"receipt\s*(?:id|no\.?|number)|ref\s*(?:no\.?|number)?)"
        r"\s*[:#=\-]?\s*([A-Z0-9][A-Z0-9_./-]{4,})"
    )

    match = re.search(pattern, receipt_text)

    return match.group(1).strip(" .,:;#")[:120] if match else ""


def parse_receipt_amount(receipt_text):
    pattern = (
        r"(?im)\b(?:transferred\s*amount|transaction\s*amount|"
        r"payment\s*amount|amount\s*paid|paid\s*amount|amount|total)"
        r"\s*[:=\-]?\s*(?:ETB\s*)?"
        r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*(?:ETB|BIRR)?\b"
    )

    match = re.search(pattern, receipt_text)

    if not match:
        match = re.search(
            r"(?i)(?<![A-Z0-9])([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*(?:ETB|BIRR)\b",
            receipt_text,
        )

    if not match:
        return None

    try:
        amount = float(match.group(1).replace(",", ""))
        return round(amount, 2) if 0 < amount <= 100000 else None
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


def check_bot_secret():
    if not BOT_API_SECRET:
        return False

    supplied_secret = (request.headers.get("X-Bot-Secret") or "").strip()

    return hmac.compare_digest(supplied_secret, BOT_API_SECRET)


@app.route("/api/bot/deposit", methods=["POST"])
def bot_deposit():
    if not BOT_API_SECRET:
        return jsonify({
            "success": False,
            "error": "Deposit service is not configured",
        }), 503

    if not check_bot_secret():
        return jsonify({
            "success": False,
            "error": "Unauthorized bot request",
        }), 401

    body = request.get_json(silent=True) or {}

    telegram_id = str(body.get("user_id") or "").strip()
    first_name = str(body.get("first_name") or "Player").strip()[:100]
    receipt_text = str(
        body.get("receipt") or body.get("receipt_text") or ""
    ).strip()

    if not telegram_id:
        return jsonify({
            "success": False,
            "error": "Telegram user ID is missing",
        }), 400

    if len(receipt_text) < 10 or len(receipt_text) > 5000:
        return jsonify({
            "success": False,
            "error": "Please submit the complete receipt text (10–5000 characters).",
        }), 400

    amount = parse_receipt_amount(receipt_text)
    reference = normalize_receipt_reference(receipt_text)

    if amount is None:
        return jsonify({
            "success": False,
            "error": "Could not identify the payment amount. Please send the complete receipt text.",
        }), 400

    if not reference:
        return jsonify({
            "success": False,
            "error": "Could not identify the transaction/reference number. Please send the complete receipt text.",
        }), 400

    payer_phone = extract_payer_phone(receipt_text)

    with db_lock:
        conn = get_conn()

        try:
            existing = conn.execute(
                "SELECT * FROM deposits WHERE payer_reference = ? LIMIT 1",
                (reference,),
            ).fetchone()

            if existing:
                if str(existing["telegram_id"]) != telegram_id:
                    return jsonify({
                        "success": False,
                        "error": "This transaction reference has already been submitted.",
                    }), 409

                player = ensure_player(conn, telegram_id, first_name)

                return jsonify({
                    "success": True,
                    "amount": float(existing["amount"]),
                    "reference": reference,
                    "status": existing["status"],
                    "balance": float(player["balance"] or 0),
                    "phone_number": player["phone_number"] or "",
                    "duplicate": True,
                })

            player = ensure_player(conn, telegram_id, first_name)
            new_balance = float(player["balance"] or 0) + amount

            conn.execute(
                """
                UPDATE players
                SET balance = ?,
                    first_name = CASE
                        WHEN first_name = 'Player' THEN ?
                        ELSE first_name
                    END
                WHERE telegram_id = ?
                """,
                (new_balance, first_name or "Player", telegram_id),
            )

            conn.execute(
                """
                INSERT INTO deposits
                (telegram_id, amount, payer_phone, payer_reference,
                 receipt_text, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'PROVISIONAL', ?)
                """,
                (
                    telegram_id,
                    amount,
                    payer_phone,
                    reference,
                    receipt_text,
                    now_iso(),
                ),
            )

            conn.execute(
                """
                INSERT INTO transactions
                (telegram_id, txn_type, amount, reference_id, created_at)
                VALUES (?, 'DEPOSIT_PROVISIONAL', ?, ?, ?)
                """,
                (telegram_id, amount, reference, now_iso()),
            )

            conn.commit()

            return jsonify({
                "success": True,
                "amount": amount,
                "reference": reference,
                "status": "PROVISIONAL",
                "balance": new_balance,
                "phone_number": player["phone_number"] or "",
                "duplicate": False,
            })

        except Exception:
            conn.rollback()
            app.logger.exception("Could not process provisional TeleBirr deposit")

            return jsonify({
                "success": False,
                "error": "Could not record the deposit. Please contact support before resubmitting.",
            }), 500

        finally:
            conn.close()


@app.route("/api/bot/phone", methods=["POST"])
def bot_save_phone():
    """
    Saves the phone number typed by the player in Telegram.

    The typed number is saved directly. It is not validated against
    the receipt, merchant number, or Telegram account.
    """
    if not BOT_API_SECRET:
        return jsonify({
            "success": False,
            "error": "Phone service is not configured",
        }), 503

    if not check_bot_secret():
        return jsonify({
            "success": False,
            "error": "Unauthorized bot request",
        }), 401

    body = request.get_json(silent=True) or {}

    telegram_id = str(body.get("user_id") or "").strip()
    phone = str(
        body.get("phone") or body.get("phone_number") or ""
    ).strip()

    if not telegram_id:
        return jsonify({
            "success": False,
            "error": "Telegram user ID is missing",
        }), 400

    if not phone:
        return jsonify({
            "success": False,
            "error": "Phone number is required",
        }), 400

    with db_lock:
        conn = get_conn()

        try:
            ensure_player(conn, telegram_id)

            conn.execute(
                """
                UPDATE players
                SET phone_number = ?
                WHERE telegram_id = ?
                """,
                (phone, telegram_id),
            )

            latest_deposit = conn.execute(
                """
                SELECT deposit_id
                FROM deposits
                WHERE telegram_id = ?
                ORDER BY deposit_id DESC
                LIMIT 1
                """,
                (telegram_id,),
            ).fetchone()

            if latest_deposit:
                conn.execute(
                    """
                    UPDATE deposits
                    SET payer_phone = ?
                    WHERE deposit_id = ?
                    """,
                    (phone, latest_deposit["deposit_id"]),
                )

            conn.commit()

            return jsonify({
                "success": True,
                "phone_number": phone,
                "message": "Phone number saved",
            })

        except Exception:
            conn.rollback()
            app.logger.exception("Could not save player phone number")

            return jsonify({
                "success": False,
                "error": "Could not save the phone number",
            }), 500

        finally:
            conn.close()


@app.route("/api/wallet")
def wallet():
    pid = get_player_id()

    with db_lock:
        conn = get_conn()

        try:
            player = ensure_player(conn, pid)

            return jsonify({
                "success": True,
                "telegram_id": player["telegram_id"],
                "balance": float(player["balance"] or 0),
                "phone_number": player["phone_number"] or "",
            })

        finally:
            conn.close()


@app.route("/api/profile/phone", methods=["POST"])
def save_phone():
    pid = get_player_id()
    body = request.get_json(silent=True) or {}
    phone = str(body.get("phone") or "").strip()

    if not phone:
        return jsonify({
            "success": False,
            "error": "Phone required",
        }), 400

    with db_lock:
        conn = get_conn()

        try:
            ensure_player(conn, pid)

            conn.execute(
                """
                UPDATE players
                SET phone_number = ?
                WHERE telegram_id = ?
                """,
                (phone, pid),
            )

            latest_deposit = conn.execute(
                """
                SELECT deposit_id
                FROM deposits
                WHERE telegram_id = ?
                ORDER BY deposit_id DESC
                LIMIT 1
                """,
                (pid,),
            ).fetchone()

            if latest_deposit:
                conn.execute(
                    """
                    UPDATE deposits
                    SET payer_phone = ?
                    WHERE deposit_id = ?
                    """,
                    (phone, latest_deposit["deposit_id"]),
                )

            conn.commit()

            return jsonify({
                "success": True,
                "phone_number": phone,
            })

        finally:
            conn.close()


@app.route("/api/game/state")
def game_state():
    pid = get_player_id()

    with db_lock:
        conn = get_conn()

        try:
            player = ensure_player(conn, pid)
            room = get_or_create_active_room(conn)
            room = advance_room_state(conn, room)
            rid = room["room_id"]

            sel_rows = conn.execute(
                """
                SELECT telegram_id, cartela_no
                FROM selections
                WHERE room_id = ?
                """,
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
                    """
                    SELECT room_id, winner_name, cartela_no,
                           prize_amount, created_at
                    FROM winners
                    ORDER BY id DESC LIMIT 5
                    """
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

        finally:
            conn.close()


@app.route("/api/cartela/select", methods=["POST"])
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

    if cartela_no < 1 or cartela_no > 800:
        return jsonify({
            "success": False,
            "error": "Cartela must be between 1 and 800",
        }), 400

    with db_lock:
        conn = get_conn()

        try:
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
                """
                SELECT cartela_no
                FROM selections
                WHERE room_id = ? AND telegram_id = ?
                """,
                (room["room_id"], pid),
            ).fetchone()

            if existing:
                return jsonify({
                    "success": False,
                    "error": "You already selected a cartela",
                }), 400

            taken = conn.execute(
                """
                SELECT id
                FROM selections
                WHERE room_id = ? AND cartela_no = ?
                """,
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
                """
                INSERT INTO selections
                (room_id, telegram_id, cartela_no, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (room["room_id"], pid, cartela_no, now_iso()),
            )

            conn.execute(
                """
                INSERT INTO transactions
                (telegram_id, txn_type, amount, reference_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    "CARTELA_STAKE",
                    -stake,
                    f"ROOM-{room['room_id']}-C{cartela_no}",
                    now_iso(),
                ),
            )

            conn.commit()

            return jsonify({
                "success": True,
                "message": f"Cartela #{cartela_no} selected",
                "balance": new_bal,
            })

        finally:
            conn.close()


@app.route("/api/game/claim", methods=["POST"])
def claim_bingo():
    pid = get_player_id()

    with db_lock:
        conn = get_conn()

        try:
            player = ensure_player(conn, pid)
            room = get_or_create_active_room(conn)
            rid = room["room_id"]

            if room["status"] != "RUNNING":
                return jsonify({
                    "success": False,
                    "error": "Game is not currently running",
                }), 400

            sel = conn.execute(
                """
                SELECT cartela_no
                FROM selections
                WHERE room_id = ? AND telegram_id = ?
                """,
                (rid, pid),
            ).fetchone()

            if not sel:
                return jsonify({
                    "success": False,
                    "error": "You do not have a cartela in this round",
                }), 400

            cartela_no = int(sel["cartela_no"])
            matrix = generate_cartela_matrix(cartela_no)
            called_set = set(
                json.loads(room.get("called_numbers") or "[]")
            )

            if not check_card_bingo(matrix, called_set):
                return jsonify({
                    "success": False,
                    "error": "No winning line yet",
                }), 400

            players_count = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM selections
                WHERE room_id = ?
                """,
                (rid,),
            ).fetchone()["cnt"]

            prize = (
                float(players_count)
                * float(room.get("stake") or CARTELA_STAKE)
                * PRIZE_RATE
            )

            winner_name = player["first_name"] or pid
            new_bal = float(player["balance"] or 0) + prize

            conn.execute(
                "UPDATE players SET balance = ? WHERE telegram_id = ?",
                (new_bal, pid),
            )

            conn.execute(
                """
                UPDATE rooms
                SET status = 'FINISHED',
                    winner_telegram_id = ?,
                    winner_name = ?,
                    winner_cartela = ?,
                    winner_prize = ?
                WHERE room_id = ?
                """,
                (pid, winner_name, cartela_no, prize, rid),
            )

            conn.execute(
                """
                INSERT INTO winners
                (room_id, telegram_id, winner_name, phone_number,
                 cartela_no, prize_amount, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    pid,
                    winner_name,
                    player["phone_number"] or "",
                    cartela_no,
                    prize,
                    now_iso(),
                ),
            )

            conn.execute(
                """
                INSERT INTO transactions
                (telegram_id, txn_type, amount, reference_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (pid, "BINGO_PRIZE", prize, f"WIN-ROOM-{rid}", now_iso()),
            )

            conn.execute(
                """
                INSERT INTO rooms
                (status, stake, round_deadline, called_numbers, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                ("OPEN", CARTELA_STAKE, time.time() + ROUND_SECONDS, "[]", now_iso()),
            )

            conn.commit()

            return jsonify({
                "success": True,
                "message": f"BINGO! You won {prize:.2f} ETB!",
                "prize_amount": prize,
                "balance": new_bal,
            })

        finally:
            conn.close()


@app.route("/api/game/history")
def game_history():
    with db_lock:
        conn = get_conn()

        try:
            rows = conn.execute(
                """
                SELECT id, room_id, winner_name, cartela_no,
                       prize_amount, created_at AS date
                FROM winners
                ORDER BY id DESC LIMIT 30
                """
            ).fetchall()

            return jsonify({
                "success": True,
                "history": [dict(r) for r in rows],
            })

        finally:
            conn.close()


@app.route("/api/manager/overview")
def manager_overview():
    if not is_authorized_manager():
        return jsonify({
            "success": False,
            "error": "Unauthorized manager PIN",
        }), 401

    with db_lock:
        conn = get_conn()

        try:
            players_list = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT telegram_id, first_name, phone_number, balance
                    FROM players
                    ORDER BY rowid DESC
                    """
                ).fetchall()
            ]

            deposits = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT *
                    FROM deposits
                    ORDER BY deposit_id DESC LIMIT 50
                    """
                ).fetchall()
            ]

            winners_rows = conn.execute(
                "SELECT * FROM winners ORDER BY id DESC LIMIT 50"
            ).fetchall()

            winners = [
                {
                    "no": idx + 1,
                    "winner_name": w["winner_name"],
                    "phone": w["phone_number"],
                    "session": f"Room #{w['room_id']}",
                    "cartela_no": w["cartela_no"],
                    "prize_amount": w["prize_amount"],
                    "date": w["created_at"],
                }
                for idx, w in enumerate(winners_rows)
            ]

            rooms_rows = conn.execute(
                "SELECT * FROM rooms ORDER BY room_id DESC LIMIT 25"
            ).fetchall()

            rooms = []

            for rm in rooms_rows:
                sel_cnt = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM selections
                    WHERE room_id = ?
                    """,
                    (rm["room_id"],),
                ).fetchone()["cnt"]

                called_list = json.loads(rm["called_numbers"] or "[]")

                rooms.append({
                    "room_id": rm["room_id"],
                    "status": rm["status"],
                    "selections_count": sel_cnt,
                    "called_count": len(called_list),
                    "created_at": rm["created_at"],
                })

            transactions = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT *
                    FROM transactions
                    ORDER BY txn_id DESC LIMIT 50
                    """
                ).fetchall()
            ]

            active_room = get_or_create_active_room(conn)

            active_sel = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM selections
                WHERE room_id = ?
                """,
                (active_room["room_id"],),
            ).fetchone()["cnt"]

            total_deposits = sum(
                float(d.get("amount") or 0) for d in deposits
            )

            total_balance = sum(
                float(p.get("balance") or 0) for p in players_list
            )

            sources = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM finder_sources ORDER BY source_id DESC"
                ).fetchall()
            ]

            campaigns = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM finder_campaigns ORDER BY campaign_id DESC"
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

            repeat_count = sum(
                1 for a in announcements
                if int(a.get("is_repeat_winner") or 0)
            )

            invites_sent = sum(
                int(c.get("clicks_count") or 0) for c in campaigns
            )

            regs_count = sum(
                int(c.get("registrations_count") or 0) for c in campaigns
            )

            first_games = sum(
                int(c.get("first_games_count") or 0) for c in campaigns
            )

            returning_cnt = sum(
                int(c.get("returning_players_count") or 0)
                for c in campaigns
            )

            return jsonify({
                "success": True,
                "players_count": len(players_list),
                "deposits_count": len(deposits),
                "winners_count": len(winners),
                "total_deposits": total_deposits,
                "total_balance": total_balance,
                "current_room": active_room["room_id"],
                "game_status": active_room["status"],
                "live_game": {
                    "room_id": active_room["room_id"],
                    "status": active_room["status"],
                    "selections": active_sel,
                    "called_numbers": json.loads(
                        active_room.get("called_numbers") or "[]"
                    ),
                },
                "players_list": players_list,
                "deposits": deposits,
                "winners": winners,
                "rooms": rooms,
                "transactions": transactions,
                "system": {
                    "app_env": os.environ.get("FLASK_ENV", "production"),
                    "payment_phone": PAYMENT_PHONE,
                    "cartela_stake": CARTELA_STAKE,
                    "prize_rate": PRIZE_RATE,
                },
                "finder": {
                    "summary": {
                        "sources_count": len(sources),
                        "public_winners_count": len(announcements),
                        "repeat_winners_count": repeat_count,
                        "campaigns_count": len(campaigns),
                        "invitations_sent": invites_sent,
                        "new_registrations": regs_count,
                        "first_time_players": first_games,
                        "returning_players": returning_cnt,
                    },
                    "sources": sources,
                    "campaigns": campaigns,
                    "announcements": announcements,
                    "referrals": referrals,
                },
            })

        finally:
            conn.close()


@app.route("/api/finder/campaigns", methods=["POST"])
def create_finder_campaign():
    if not is_authorized_manager():
        return jsonify({
            "success": False,
            "error": "Unauthorized manager PIN",
        }), 401

    body = request.get_json(silent=True) or {}
    code = str(body.get("campaign_code") or "").strip()
    title = str(body.get("title") or code).strip()

    if not code:
        return jsonify({
            "success": False,
            "error": "Campaign code required",
        }), 400

    link = f"https://t.me/guderbingo_bot?start={code}"

    with db_lock:
        conn = get_conn()

        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO finder_campaigns
                (campaign_code, title, invite_link)
                VALUES (?, ?, ?)
                """,
                (code, title, link),
            )

            conn.commit()

            return jsonify({
                "success": True,
                "invite_link": link,
            })

        finally:
            conn.close()


@app.route("/api/finder/announcements", methods=["POST"])
def add_finder_announcement():
    if not is_authorized_manager():
        return jsonify({
            "success": False,
            "error": "Unauthorized manager PIN",
        }), 401

    body = request.get_json(silent=True) or {}

    source_name = str(body.get("source_name") or "Manual").strip()
    handle = str(body.get("observed_handle") or "").strip()
    prize = str(body.get("prize_text") or "").strip()
    mode = str(body.get("source_mode") or "Text").strip()
    link = str(body.get("post_link") or "").strip()

    if not handle:
        return jsonify({
            "success": False,
            "error": "Observed handle required",
        }), 400

    with db_lock:
        conn = get_conn()

        try:
            prev = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM finder_announcements
                WHERE LOWER(observed_handle) = LOWER(?)
                """,
                (handle,),
            ).fetchone()["cnt"]

            count = int(prev) + 1
            is_repeat = 1 if count > 1 else 0

            conn.execute(
                """
                INSERT INTO finder_announcements
                (source_name, observed_handle, prize_text, source_mode,
                 post_link, appearance_count, is_repeat_winner,
                 verification_status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'Observed', ?)
                """,
                (
                    source_name,
                    handle,
                    prize,
                    mode,
                    link,
                    count,
                    is_repeat,
                    now_iso(),
                ),
            )

            conn.commit()

            return jsonify({
                "success": True,
                "appearance_count": count,
                "is_repeat_winner": is_repeat,
            })

        finally:
            conn.close()


@app.route("/api/finder/announcements/<int:ann_id>/review", methods=["POST"])
def review_finder_announcement(ann_id):
    if not is_authorized_manager():
        return jsonify({
            "success": False,
            "error": "Unauthorized manager PIN",
        }), 401

    with db_lock:
        conn = get_conn()

        try:
            conn.execute(
                """
                UPDATE finder_announcements
                SET verification_status = 'Verified'
                WHERE announcement_id = ?
                """,
                (ann_id,),
            )

            conn.commit()

            return jsonify({"success": True})

        finally:
            conn.close()


@app.route("/api/finder/sources", methods=["POST"])
def add_finder_source():
    if not is_authorized_manager():
        return jsonify({
            "success": False,
            "error": "Unauthorized manager PIN",
        }), 401

    body = request.get_json(silent=True) or {}

    name = str(body.get("name") or "").strip()
    stype = str(
        body.get("source_type") or "Telegram Channel / Group"
    ).strip()
    aud = str(body.get("audience_level") or "Medium").strip()

    if not name:
        return jsonify({
            "success": False,
            "error": "Source name required",
        }), 400

    with db_lock:
        conn = get_conn()

        try:
            conn.execute(
                """
                INSERT INTO finder_sources
                (name, source_type, audience_level, status, last_seen_at)
                VALUES (?, ?, ?, 'Active', ?)
                ON CONFLICT(name) DO UPDATE SET
                    source_type = excluded.source_type,
                    audience_level = excluded.audience_level,
                    last_seen_at = excluded.last_seen_at
                """,
                (name, stype, aud, now_iso()),
            )

            conn.commit()

            return jsonify({"success": True})

        finally:
            conn.close()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
