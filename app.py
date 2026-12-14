import hashlib
import hmac
import json
import os
import random
import re
import sqlite3
import threading
import time
from urllib.parse import parse_qsl

from flask import Flask, jsonify, request, send_from_directory

APP_ENV = os.getenv("APP_ENV", "production")
SECRET_KEY = os.getenv("SECRET_KEY", "guder-bingo-secret-change-in-prod")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
MANAGER_PIN = os.getenv("MANAGER_PIN", "1234")
PAYMENT_PHONE = os.getenv("PAYMENT_PHONE", "0913706670")
MIN_STAKE = float(os.getenv("CARTELA_STAKE", "10"))
PRIZE_RATE = float(os.getenv("PRIZE_RATE", "0.5"))
DB_PATH = os.getenv("DB_PATH", "guder_bingo.db")
AUDIO_DIR = os.getenv("AUDIO_DIR", "bingo_amharic_audio")

OPEN_SECONDS = int(os.getenv("OPEN_SECONDS", "30"))
PREP_SECONDS = int(os.getenv("PREP_SECONDS", "6"))
CALL_INTERVAL_SECONDS = float(os.getenv("CALL_INTERVAL_SECONDS", "3.0"))
COMPLETED_SECONDS = int(os.getenv("COMPLETED_SECONDS", "6"))

MERCHANT_RECEIVING_PHONES = {"0913706670", "913706670", "251913706670"}

DEFAULT_SOURCES = [
    (f"#{i:02d} Bingo Target Group {i:02d}", "Telegram Channel / Group", "High" if i <= 10 else "Medium")
    for i in range(1, 36)
]

app = Flask(__name__, static_folder=".", static_url_path="")
app.secret_key = SECRET_KEY
db_lock = threading.RLock()

phase_state = {
    "room_id": None,
    "status": "OPEN",
    "deadline": time.time() + OPEN_SECONDS,
    "last_call_at": 0.0,
}


def now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def normalize_pin(raw: str) -> str:
    s = str(raw or "").strip()
    trans_map = str.maketrans(
        "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹０１２３４５６７８９",
        "0123456789" * 3,
    )
    return s.translate(trans_map).strip()


def normalize_eth_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if digits.startswith("251") and len(digits) == 12:
        digits = "0" + digits[3:]
    elif len(digits) == 9 and digits[0] in ("9", "7"):
        digits = "0" + digits
    if len(digits) == 10 and digits.startswith(("09", "07")):
        return digits
    return ""


def extract_sender_phone_from_receipt(receipt_text: str, merchant_phone: str = PAYMENT_PHONE) -> str:
    text = str(receipt_text or "").strip()
    if not text:
        return ""

    blocked = set(MERCHANT_RECEIVING_PHONES)
    norm_merchant = normalize_eth_phone(merchant_phone)
    if norm_merchant:
        blocked.add(norm_merchant)

    sender_patterns = [
        r"(?:from|sender|payer|ከ)\s*[:\-]?\s*(\+?251[79]\d{8}|0[79]\d{8}|[79]\d{8})",
    ]
    for pat in sender_patterns:
        for match in re.finditer(pat, text, flags=re.IGNORECASE):
            phone = normalize_eth_phone(match.group(1))
            if phone and phone not in blocked:
                return phone

    for raw_phone in re.findall(r"(?:\+?251[79]\d{8}|0[79]\d{8})", text):
        phone = normalize_eth_phone(raw_phone)
        if phone and phone not in blocked:
            return phone

    return ""


def sanitize_player_phone(phone_val: str, receipt_text: str = "") -> str:
    extracted = extract_sender_phone_from_receipt(receipt_text, PAYMENT_PHONE)
    if extracted:
        return extracted
    norm = normalize_eth_phone(phone_val)
    if norm and norm not in MERCHANT_RECEIVING_PHONES:
        return norm
    return ""


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_column(conn: sqlite3.Connection, table: str, col: str, col_def: str) -> None:
    cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")


def generate_cartela_matrix(cartela_no: int) -> list:
    rng = random.Random(int(cartela_no) * 7919 + 104729)
    ranges = [
        range(1, 16),
        range(16, 31),
        range(31, 46),
        range(46, 61),
        range(61, 76),
    ]
    cols = []
    for idx, r in enumerate(ranges):
        nums = rng.sample(list(r), 5)
        if idx == 2:
            nums[2] = "FREE"
        cols.append(nums)
    matrix = []
    for row_i in range(5):
        matrix.append([cols[col_i][row_i] for col_i in range(5)])
    return matrix


def set_room_phase(room_id: int, status: str, duration_seconds: int) -> None:
    now_ts = time.time()
    phase_state["room_id"] = int(room_id)
    phase_state["status"] = status
    phase_state["deadline"] = now_ts + max(0, int(duration_seconds))
    if status == "RUNNING":
        phase_state["last_call_at"] = now_ts


def seed_finder_defaults(conn: sqlite3.Connection) -> None:
    existing_count = conn.execute("SELECT COUNT(*) AS cnt FROM finder_sources").fetchone()["cnt"]
    if existing_count == 0:
        ts = now_str()
        for idx, (name, stype, aud) in enumerate(DEFAULT_SOURCES, start=1):
            conn.execute(
                """
                INSERT OR IGNORE INTO finder_sources (name, source_type, audience_level, status, last_seen_at, created_at)
                VALUES (?, ?, ?, 'Active', ?, ?)
                """,
                (name, stype, aud, ts, ts),
            )
            code = f"bingo_{idx:02d}"
            link = f"https://t.me/guderbingo_bot?start={code}"
            conn.execute(
                """
                INSERT OR IGNORE INTO finder_campaigns (campaign_code, title, invite_link, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (code, name, link, ts),
            )


def init_db() -> None:
    with db_lock:
        conn = get_conn()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id TEXT UNIQUE NOT NULL,
                    first_name TEXT DEFAULT '',
                    username TEXT DEFAULT '',
                    phone_number TEXT DEFAULT '',
                    balance REAL DEFAULT 0,
                    games_played INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS rooms (
                    room_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    called_numbers TEXT NOT NULL DEFAULT '[]',
                    winner_name TEXT DEFAULT '',
                    winner_cartela INTEGER,
                    winner_prize REAL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS selections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room_id INTEGER NOT NULL,
                    telegram_id TEXT NOT NULL,
                    cartela_no INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(room_id, cartela_no)
                );

                CREATE TABLE IF NOT EXISTS winners (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room_id INTEGER NOT NULL,
                    telegram_id TEXT DEFAULT '',
                    winner_name TEXT NOT NULL,
                    phone_number TEXT DEFAULT '',
                    cartela_no INTEGER NOT NULL,
                    prize_amount REAL NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS deposits (
                    deposit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id TEXT NOT NULL,
                    amount REAL NOT NULL DEFAULT 0,
                    payer_phone TEXT DEFAULT '',
                    payer_reference TEXT DEFAULT '',
                    receipt_text TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'APPROVED',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS transactions (
                    txn_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id TEXT NOT NULL,
                    txn_type TEXT NOT NULL,
                    amount REAL NOT NULL DEFAULT 0,
                    reference_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS finder_sources (
                    source_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL,
                    source_type TEXT DEFAULT 'Telegram Channel / Group',
                    audience_level TEXT DEFAULT 'Medium',
                    status TEXT DEFAULT 'Active',
                    last_seen_at TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS finder_announcements (
                    announcement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_name TEXT NOT NULL,
                    observed_handle TEXT NOT NULL,
                    prize_text TEXT DEFAULT '',
                    source_mode TEXT DEFAULT 'Text',
                    post_link TEXT DEFAULT '',
                    appearance_count INTEGER DEFAULT 1,
                    is_repeat_winner INTEGER DEFAULT 0,
                    repeat_frequency TEXT DEFAULT 'Newly observed',
                    verification_status TEXT DEFAULT 'Observed',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS finder_campaigns (
                    campaign_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    campaign_code TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    invite_link TEXT NOT NULL,
                    clicks_count INTEGER DEFAULT 0,
                    registrations_count INTEGER DEFAULT 0,
                    first_deposits_count INTEGER DEFAULT 0,
                    first_games_count INTEGER DEFAULT 0,
                    returning_players_count INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS finder_referrals (
                    referral_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    invitee_telegram_id TEXT NOT NULL,
                    invitee_name TEXT DEFAULT '',
                    campaign_code TEXT DEFAULT '',
                    referrer_telegram_id TEXT DEFAULT '',
                    stage TEXT DEFAULT 'CLICK',
                    first_deposit INTEGER DEFAULT 0,
                    total_deposit_etb REAL DEFAULT 0,
                    first_game INTEGER DEFAULT 0,
                    returning_player INTEGER DEFAULT 0,
                    games_played INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            ensure_column(conn, "users", "games_played", "INTEGER DEFAULT 0")
            ensure_column(conn, "deposits", "payer_phone", "TEXT DEFAULT ''")
            ensure_column(conn, "deposits", "receipt_text", "TEXT DEFAULT ''")

            placeholders = ",".join("?" for _ in MERCHANT_RECEIVING_PHONES)
            conn.execute(
                f"UPDATE users SET phone_number = '' WHERE phone_number IN ({placeholders})",
                tuple(MERCHANT_RECEIVING_PHONES),
            )
            conn.execute(
                f"UPDATE winners SET phone_number = '' WHERE phone_number IN ({placeholders})",
                tuple(MERCHANT_RECEIVING_PHONES),
            )
            conn.execute(
                f"UPDATE deposits SET payer_phone = '' WHERE payer_phone IN ({placeholders})",
                tuple(MERCHANT_RECEIVING_PHONES),
            )

            seed_finder_defaults(conn)

            room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
            if not room:
                ts = now_str()
                conn.execute(
                    "INSERT INTO rooms (status, called_numbers, created_at, updated_at) VALUES ('OPEN', '[]', ?, ?)",
                    (ts, ts),
                )
                room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
            conn.commit()

            status = room["status"] if room["status"] in ("OPEN", "PREPARING", "RUNNING", "COMPLETED") else "OPEN"
            dur = OPEN_SECONDS if status == "OPEN" else (PREP_SECONDS if status == "PREPARING" else COMPLETED_SECONDS)
            set_room_phase(int(room["room_id"]), status, dur)
        finally:
            conn.close()


def advance_game_clock(conn: sqlite3.Connection) -> sqlite3.Row:
    room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
    if not room:
        ts = now_str()
        conn.execute(
            "INSERT INTO rooms (status, called_numbers, created_at, updated_at) VALUES ('OPEN', '[]', ?, ?)",
            (ts, ts),
        )
        room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
        set_room_phase(int(room["room_id"]), "OPEN", OPEN_SECONDS)

    room_id = int(room["room_id"])
    status = room["status"]
    now_ts = time.time()

    if phase_state["room_id"] != room_id:
        dur = OPEN_SECONDS if status == "OPEN" else (PREP_SECONDS if status == "PREPARING" else COMPLETED_SECONDS)
        set_room_phase(room_id, status, dur)

    if status == "OPEN":
        if now_ts >= phase_state["deadline"]:
            ts = now_str()
            conn.execute("UPDATE rooms SET status = 'PREPARING', updated_at = ? WHERE room_id = ?", (ts, room_id))
            conn.commit()
            set_room_phase(room_id, "PREPARING", PREP_SECONDS)
            room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone()

    elif status == "PREPARING":
        if now_ts >= phase_state["deadline"]:
            ts = now_str()
            conn.execute("UPDATE rooms SET status = 'RUNNING', updated_at = ? WHERE room_id = ?", (ts, room_id))
            conn.commit()
            set_room_phase(room_id, "RUNNING", 0)
            room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone()

    elif status == "RUNNING":
        if now_ts - phase_state["last_call_at"] >= CALL_INTERVAL_SECONDS:
            phase_state["last_call_at"] = now_ts
            called = json.loads(room["called_numbers"] or "[]")
            called_set = set(int(x) for x in called)
            remaining = [n for n in range(1, 76) if n not in called_set]
            if remaining:
                next_num = random.choice(remaining)
                called.append(next_num)
                ts = now_str()
                conn.execute(
                    "UPDATE rooms SET called_numbers = ?, updated_at = ? WHERE room_id = ?",
                    (json.dumps(called), ts, room_id),
                )
                conn.commit()
                room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
            else:
                ts = now_str()
                conn.execute("UPDATE rooms SET status = 'COMPLETED', updated_at = ? WHERE room_id = ?", (ts, room_id))
                conn.execute(
                    "INSERT INTO rooms (status, called_numbers, created_at, updated_at) VALUES ('OPEN', '[]', ?, ?)",
                    (ts, ts),
                )
                conn.commit()
                new_room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
                set_room_phase(int(new_room["room_id"]), "OPEN", OPEN_SECONDS)
                room = new_room

    elif status == "COMPLETED":
        if now_ts >= phase_state["deadline"]:
            ts = now_str()
            conn.execute(
                "INSERT INTO rooms (status, called_numbers, created_at, updated_at) VALUES ('OPEN', '[]', ?, ?)",
                (ts, ts),
            )
            conn.commit()
            new_room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
            set_room_phase(int(new_room["room_id"]), "OPEN", OPEN_SECONDS)
            room = new_room

    return room


def current_remaining_seconds(room_status: str) -> int:
    if room_status in ("OPEN", "PREPARING", "COMPLETED"):
        rem = int(round(phase_state["deadline"] - time.time()))
        return rem if rem > 0 else 0
    return 0


def parse_telegram_user(init_data_header: str) -> dict:
    raw = (init_data_header or "").strip()
    if raw:
        try:
            pairs = dict(parse_qsl(raw, keep_blank_values=True))
            if BOT_TOKEN and "hash" in pairs:
                received_hash = pairs.pop("hash")
                check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
                secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
                computed_hash = hmac.new(secret_key, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(computed_hash, received_hash):
                    return {}
            if "user" in pairs and pairs["user"]:
                u = json.loads(pairs["user"])
                if u.get("id"):
                    return {
                        "telegram_id": str(u["id"]),
                        "first_name": u.get("first_name") or "Player",
                        "username": u.get("username") or "",
                    }
        except Exception:
            pass

    if APP_ENV.lower() != "production":
        demo_id = (request.headers.get("X-Demo-User") or "").strip()
        if demo_id:
            return {"telegram_id": demo_id, "first_name": f"Player {demo_id}", "username": f"player_{demo_id}"}
    return {}


def get_or_create_user(conn: sqlite3.Connection, tg_user: dict) -> sqlite3.Row:
    tid = str(tg_user["telegram_id"])
    row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
    if not row:
        ts = now_str()
        conn.execute(
            """
            INSERT INTO users (telegram_id, first_name, username, phone_number, balance, games_played, created_at)
            VALUES (?, ?, ?, '', 0, 0, ?)
            """,
            (tid, tg_user.get("first_name") or "Player", tg_user.get("username") or "", ts),
        )
        row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
    else:
        clean_existing = sanitize_player_phone(row["phone_number"])
        if clean_existing != (row["phone_number"] or ""):
            conn.execute("UPDATE users SET phone_number = ? WHERE id = ?", (clean_existing, row["id"]))
        if tg_user.get("first_name") and tg_user["first_name"] != row["first_name"]:
            conn.execute("UPDATE users SET first_name = ? WHERE id = ?", (tg_user["first_name"], row["id"]))
        row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
    return row


def resolve_winner_phone(conn: sqlite3.Connection, telegram_id: str, receipt_text: str = "") -> str:
    tid = str(telegram_id or "").strip()
    if tid:
        u = conn.execute("SELECT phone_number FROM users WHERE telegram_id = ?", (tid,)).fetchone()
        if u:
            p = sanitize_player_phone(u["phone_number"])
            if p:
                return p
        dep = conn.execute(
            """
            SELECT payer_phone, receipt_text FROM deposits
            WHERE telegram_id = ?
            ORDER BY deposit_id DESC LIMIT 1
            """,
            (tid,),
        ).fetchone()
        if dep:
            p = sanitize_player_phone(dep["payer_phone"], dep["receipt_text"])
            if p:
                conn.execute("UPDATE users SET phone_number = ? WHERE telegram_id = ?", (p, tid))
                return p
    return sanitize_player_phone("", receipt_text)


def check_bingo_win(matrix: list, called_set: set) -> bool:
    if not isinstance(matrix, list) or len(matrix) != 5:
        return False

    def marked(val) -> bool:
        if str(val).upper() == "FREE":
            return True
        try:
            return int(val) in called_set
        except Exception:
            return False

    for r in range(5):
        if all(marked(matrix[r][c]) for c in range(5)):
            return True
    for c in range(5):
        if all(marked(matrix[r][c]) for r in range(5)):
            return True
    if all(marked(matrix[i][i]) for i in range(5)):
        return True
    if all(marked(matrix[i][4 - i]) for i in range(5)):
        return True
    return False


def get_current_room(conn: sqlite3.Connection) -> sqlite3.Row:
    return advance_game_clock(conn)


def require_manager() -> bool:
    expected_pin = normalize_pin(os.getenv("MANAGER_PIN") or MANAGER_PIN)
    provided_pin = normalize_pin(
        request.headers.get("X-Manager-PIN") or request.args.get("pin") or ""
    )
    return bool(expected_pin) and provided_pin == expected_pin


def background_ticker_loop() -> None:
    while True:
        try:
            with db_lock:
                conn = get_conn()
                try:
                    advance_game_clock(conn)
                finally:
                    conn.close()
        except Exception:
            pass
        time.sleep(1.0)


init_db()
threading.Thread(target=background_ticker_loop, daemon=True).start()


@app.route("/")
def index():
    return send_from_directory(".", "index.html")


@app.route("/bingo_amharic_audio/<path:filename>")
def serve_audio(filename):
    if not os.path.isdir(AUDIO_DIR):
        return jsonify({"success": False, "error": "Audio directory not found"}), 404
    return send_from_directory(AUDIO_DIR, filename)


@app.route("/api/wallet", methods=["GET"])
def api_wallet():
    tg_user = parse_telegram_user(request.headers.get("X-Telegram-Init-Data", ""))
    if not tg_user:
        return jsonify({"success": False, "error": "Telegram session required", "balance": 0}), 401
    with db_lock:
        conn = get_conn()
        try:
            user = get_or_create_user(conn, tg_user)
            conn.commit()
            clean_phone = sanitize_player_phone(user["phone_number"])
            return jsonify(
                {
                    "success": True,
                    "telegram_id": user["telegram_id"],
                    "first_name": user["first_name"],
                    "phone_number": clean_phone,
                    "balance": float(user["balance"] or 0),
                }
            )
        finally:
            conn.close()


@app.route("/api/profile/phone", methods=["POST"])
def api_save_phone():
    tg_user = parse_telegram_user(request.headers.get("X-Telegram-Init-Data", ""))
    if not tg_user:
        return jsonify({"success": False, "error": "Telegram session required"}), 401
    data = request.get_json(silent=True) or {}
    raw_phone = str(data.get("phone") or data.get("phone_number") or "").strip()
    clean_phone = sanitize_player_phone(raw_phone)
    if raw_phone and not clean_phone:
        return jsonify({"success": False, "error": "Invalid sender phone number or merchant number"}), 400
    with db_lock:
        conn = get_conn()
        try:
            user = get_or_create_user(conn, tg_user)
            conn.execute("UPDATE users SET phone_number = ? WHERE id = ?", (clean_phone, user["id"]))
            conn.commit()
            return jsonify({"success": True, "phone_number": clean_phone})
        finally:
            conn.close()


@app.route("/api/deposit/receipt", methods=["POST"])
def api_deposit_receipt():
    data = request.get_json(silent=True) or {}
    receipt_text = str(data.get("receipt_text") or "").strip()
    amount = float(data.get("amount") or 0)
    reference = str(data.get("reference") or data.get("payer_reference") or "").strip()
    explicit_tg_id = str(data.get("telegram_id") or "").strip()

    tg_user = parse_telegram_user(request.headers.get("X-Telegram-Init-Data", ""))
    tid = tg_user.get("telegram_id") or explicit_tg_id
    if not tid:
        return jsonify({"success": False, "error": "Player identifier required"}), 400
    if amount <= 0:
        return jsonify({"success": False, "error": "Amount must be greater than 0"}), 400

    sender_phone = extract_sender_phone_from_receipt(receipt_text, PAYMENT_PHONE)
    if not sender_phone:
        sender_phone = sanitize_player_phone(data.get("sender_phone") or data.get("phone") or "")

    ts = now_str()
    with db_lock:
        conn = get_conn()
        try:
            user = get_or_create_user(conn, {"telegram_id": tid, "first_name": tg_user.get("first_name") or "Player"})
            new_bal = float(user["balance"] or 0) + amount
            updated_phone = sender_phone or sanitize_player_phone(user["phone_number"])

            conn.execute(
                "UPDATE users SET balance = ?, phone_number = ? WHERE id = ?",
                (new_bal, updated_phone, user["id"]),
            )
            conn.execute(
                """
                INSERT INTO deposits (telegram_id, amount, payer_phone, payer_reference, receipt_text, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'APPROVED', ?)
                """,
                (tid, amount, sender_phone, reference, receipt_text, ts),
            )
            conn.execute(
                """
                INSERT INTO transactions (telegram_id, txn_type, amount, reference_id, created_at)
                VALUES (?, 'DEPOSIT', ?, ?, ?)
                """,
                (tid, amount, reference, ts),
            )
            conn.commit()
            return jsonify(
                {
                    "success": True,
                    "balance": new_bal,
                    "sender_phone": sender_phone,
                }
            )
        finally:
            conn.close()


@app.route("/api/game/state", methods=["GET"])
def api_game_state():
    tg_user = parse_telegram_user(request.headers.get("X-Telegram-Init-Data", ""))
    with db_lock:
        conn = get_conn()
        try:
            room = get_current_room(conn)
            room_id = int(room["room_id"])
            status = room["status"]
            rem_sec = current_remaining_seconds(status)
            called_numbers = json.loads(room["called_numbers"] or "[]")
            sel_rows = conn.execute(
                "SELECT telegram_id, cartela_no FROM selections WHERE room_id = ? ORDER BY cartela_no ASC",
                (room_id,),
            ).fetchall()
            taken_cartelas = [int(r["cartela_no"]) for r in sel_rows]
            taken_set = set(taken_cartelas)
            available_cartelas = [n for n in range(1, 801) if n not in taken_set]

            user_balance = 0.0
            my_cartela = None
            if tg_user:
                user = get_or_create_user(conn, tg_user)
                user_balance = float(user["balance"] or 0)
                mine = conn.execute(
                    "SELECT cartela_no FROM selections WHERE room_id = ? AND telegram_id = ? LIMIT 1",
                    (room_id, str(tg_user["telegram_id"])),
                ).fetchone()
                if mine:
                    c_no = int(mine["cartela_no"])
                    my_cartela = {"cartela_no": c_no, "numbers": generate_cartela_matrix(c_no)}

            win_rows = conn.execute(
                "SELECT room_id, winner_name, cartela_no, prize_amount, created_at FROM winners ORDER BY id DESC LIMIT 10"
            ).fetchall()
            winners = [
                {
                    "room_id": int(w["room_id"]),
                    "winner_name": w["winner_name"],
                    "cartela_no": int(w["cartela_no"]),
                    "prize_amount": float(w["prize_amount"] or 0),
                    "date": w["created_at"],
                }
                for w in win_rows
            ]

            conn.commit()
            return jsonify(
                {
                    "success": True,
                    "room_id": room_id,
                    "game_id": room_id,
                    "game_status": status,
                    "remaining_seconds": rem_sec,
                    "called_numbers": called_numbers,
                    "taken_cartelas": taken_cartelas,
                    "available_cartelas": available_cartelas,
                    "players_count": len(taken_cartelas),
                    "stake": MIN_STAKE,
                    "derash": round(len(taken_cartelas) * MIN_STAKE * PRIZE_RATE, 2),
                    "balance": user_balance,
                    "cartela": my_cartela,
                    "winners": winners,
                    "room": {
                        "room_id": room_id,
                        "status": status,
                        "winner_name": room["winner_name"],
                        "winner_cartela": room["winner_cartela"],
                    },
                }
            )
        finally:
            conn.close()


@app.route("/api/cartela/select", methods=["POST"])
def api_select_cartela():
    tg_user = parse_telegram_user(request.headers.get("X-Telegram-Init-Data", ""))
    if not tg_user:
        return jsonify({"success": False, "error": "Telegram session required"}), 401

    data = request.get_json(silent=True) or {}
    cartela_no = int(data.get("cartela_no") or data.get("cartela_number") or 0)
    if cartela_no < 1 or cartela_no > 800:
        return jsonify({"success": False, "error": "Cartela must be between 1 and 800"}), 400

    with db_lock:
        conn = get_conn()
        try:
            room = get_current_room(conn)
            if room["status"] not in ("OPEN", "WAITING"):
                return jsonify({"success": False, "error": "Cartela selection is closed"}), 400

            user = get_or_create_user(conn, tg_user)
            bal = float(user["balance"] or 0)
            if bal < MIN_STAKE:
                return jsonify({"success": False, "error": "Insufficient balance"}), 400

            room_id = int(room["room_id"])
            existing_mine = conn.execute(
                "SELECT cartela_no FROM selections WHERE room_id = ? AND telegram_id = ?",
                (room_id, str(tg_user["telegram_id"])),
            ).fetchone()
            if existing_mine:
                return jsonify({"success": False, "error": "You already selected a cartela in this round"}), 400

            taken = conn.execute(
                "SELECT id FROM selections WHERE room_id = ? AND cartela_no = ?",
                (room_id, cartela_no),
            ).fetchone()
            if taken:
                return jsonify({"success": False, "error": "Cartela already taken"}), 409

            ts = now_str()
            new_bal = bal - MIN_STAKE
            conn.execute("UPDATE users SET balance = ? WHERE id = ?", (new_bal, user["id"]))
            conn.execute(
                "INSERT INTO selections (room_id, telegram_id, cartela_no, created_at) VALUES (?, ?, ?, ?)",
                (room_id, str(tg_user["telegram_id"]), cartela_no, ts),
            )
            conn.execute(
                """
                INSERT INTO transactions (telegram_id, txn_type, amount, reference_id, created_at)
                VALUES (?, 'CARTELA_STAKE', ?, ?, ?)
                """,
                (str(tg_user["telegram_id"]), -MIN_STAKE, f"ROOM-{room_id}-C{cartela_no}", ts),
            )
            conn.commit()
            return jsonify({"success": True, "message": f"Cartela #{cartela_no} selected", "balance": new_bal})
        finally:
            conn.close()


@app.route("/api/game/claim", methods=["POST"])
def api_claim_bingo():
    tg_user = parse_telegram_user(request.headers.get("X-Telegram-Init-Data", ""))
    if not tg_user:
        return jsonify({"success": False, "error": "Telegram session required"}), 401

    with db_lock:
        conn = get_conn()
        try:
            room = get_current_room(conn)
            room_id = int(room["room_id"])
            called_set = set(int(x) for x in json.loads(room["called_numbers"] or "[]"))

            sel = conn.execute(
                "SELECT cartela_no FROM selections WHERE room_id = ? AND telegram_id = ? LIMIT 1",
                (room_id, str(tg_user["telegram_id"])),
            ).fetchone()
            if not sel:
                return jsonify({"success": False, "error": "No cartela selected in current room"}), 400

            cartela_no = int(sel["cartela_no"])
            matrix = generate_cartela_matrix(cartela_no)
            if not check_bingo_win(matrix, called_set):
                return jsonify({"success": False, "error": "No valid winning line found yet"}), 400

            player_count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM selections WHERE room_id = ?", (room_id,)
            ).fetchone()["cnt"]
            prize = round(float(player_count or 1) * MIN_STAKE * PRIZE_RATE, 2)
            user = get_or_create_user(conn, tg_user)
            winner_name = user["first_name"] or user["username"] or f"Player {user['telegram_id']}"
            sender_phone = resolve_winner_phone(conn, str(tg_user["telegram_id"]))
            ts = now_str()

            conn.execute(
                "UPDATE users SET balance = COALESCE(balance, 0) + ?, games_played = COALESCE(games_played, 0) + 1 WHERE id = ?",
                (prize, user["id"]),
            )
            conn.execute(
                """
                INSERT INTO winners (room_id, telegram_id, winner_name, phone_number, cartela_no, prize_amount, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (room_id, str(tg_user["telegram_id"]), winner_name, sender_phone, cartela_no, prize, ts),
            )
            conn.execute(
                """
                INSERT INTO transactions (telegram_id, txn_type, amount, reference_id, created_at)
                VALUES (?, 'WIN_PRIZE', ?, ?, ?)
                """,
                (str(tg_user["telegram_id"]), prize, f"WIN-ROOM-{room_id}", ts),
            )
            conn.execute(
                """
                UPDATE rooms SET status = 'COMPLETED', winner_name = ?, winner_cartela = ?, winner_prize = ?, updated_at = ?
                WHERE room_id = ?
                """,
                (winner_name, cartela_no, prize, ts, room_id),
            )
            conn.execute(
                "INSERT INTO rooms (status, called_numbers, created_at, updated_at) VALUES ('OPEN', '[]', ?, ?)",
                (ts, ts),
            )
            conn.commit()
            next_room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
            set_room_phase(int(next_room["room_id"]), "OPEN", OPEN_SECONDS)
            return jsonify({"success": True, "message": f"BINGO! You won {prize:.2f} ETB!", "prize": prize})
        finally:
            conn.close()


@app.route("/api/game/history", methods=["GET"])
def api_game_history():
    with db_lock:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT room_id, winner_name, cartela_no, prize_amount, created_at FROM winners ORDER BY id DESC LIMIT 50"
            ).fetchall()
            history = [
                {
                    "session": int(r["room_id"]),
                    "room_id": int(r["room_id"]),
                    "winner_name": r["winner_name"],
                    "cartela_no": int(r["cartela_no"]),
                    "prize_amount": float(r["prize_amount"] or 0),
                    "date": r["created_at"],
                }
                for r in rows
            ]
            return jsonify({"success": True, "history": history})
        finally:
            conn.close()


def build_finder_payload(conn: sqlite3.Connection) -> dict:
    sources = [dict(r) for r in conn.execute("SELECT * FROM finder_sources ORDER BY source_id ASC").fetchall()]
    announcements = [
        dict(r) for r in conn.execute("SELECT * FROM finder_announcements ORDER BY announcement_id DESC LIMIT 100").fetchall()
    ]
    campaigns = [
        dict(r) for r in conn.execute("SELECT * FROM finder_campaigns ORDER BY campaign_id ASC").fetchall()
    ]
    referrals = [
        dict(r) for r in conn.execute("SELECT * FROM finder_referrals ORDER BY referral_id DESC LIMIT 100").fetchall()
    ]

    repeat_count = sum(1 for a in announcements if int(a.get("is_repeat_winner") or 0) == 1 or int(a.get("appearance_count") or 1) >= 2)
    invites_sent = sum(int(c.get("clicks_count") or 0) for c in campaigns)
    new_regs = sum(int(c.get("registrations_count") or 0) for c in campaigns)
    first_games = sum(int(c.get("first_games_count") or 0) for c in campaigns)
    returning = sum(int(c.get("returning_players_count") or 0) for c in campaigns)

    return {
        "summary": {
            "sources_count": len(sources),
            "public_winners_count": len(announcements),
            "repeat_winners_count": repeat_count,
            "campaigns_count": len(campaigns),
            "invitations_sent": invites_sent,
            "new_registrations": new_regs,
            "first_time_players": first_games,
            "returning_players": returning,
        },
        "sources": sources,
        "announcements": announcements,
        "campaigns": campaigns,
        "referrals": referrals,
    }


@app.route("/api/finder/sources", methods=["POST"])
def api_finder_sources():
    if not require_manager():
        return jsonify({"success": False, "error": "Invalid manager PIN"}), 401
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    stype = str(data.get("source_type") or "Telegram Channel / Group").strip()
    audience = str(data.get("audience_level") or "Medium").strip()
    if not name:
        return jsonify({"success": False, "error": "Source name required"}), 400
    ts = now_str()
    with db_lock:
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO finder_sources (name, source_type, audience_level, status, last_seen_at, created_at)
                VALUES (?, ?, ?, 'Active', ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    source_type = excluded.source_type,
                    audience_level = excluded.audience_level,
                    last_seen_at = excluded.last_seen_at
                """,
                (name, stype, audience, ts, ts),
            )
            conn.commit()
            return jsonify({"success": True})
        finally:
            conn.close()


@app.route("/api/finder/announcements", methods=["POST"])
def api_finder_announcements():
    if not require_manager():
        return jsonify({"success": False, "error": "Invalid manager PIN"}), 401
    data = request.get_json(silent=True) or {}
    source_name = str(data.get("source_name") or "").strip() or "#01 Bingo Target Group 01"
    handle = str(data.get("observed_handle") or "").strip()
    prize_text = str(data.get("prize_text") or "").strip()
    mode = str(data.get("source_mode") or "Text").strip()
    post_link = str(data.get("post_link") or "").strip()
    if not handle:
        return jsonify({"success": False, "error": "Observed handle required"}), 400

    ts = now_str()
    with db_lock:
        conn = get_conn()
        try:
            prev = conn.execute(
                "SELECT appearance_count FROM finder_announcements WHERE LOWER(observed_handle) = LOWER(?)",
                (handle,),
            ).fetchone()
            count = (int(prev["appearance_count"]) if prev else 0) + 1
            is_rep = 1 if count >= 2 else 0
            freq = "Repeat winner" if count >= 2 else "Newly observed"
            conn.execute(
                """
                INSERT INTO finder_announcements
                (source_name, observed_handle, prize_text, source_mode, post_link, appearance_count, is_repeat_winner, repeat_frequency, verification_status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Observed', ?)
                """,
                (source_name, handle, prize_text, mode, post_link, count, is_rep, freq, ts),
            )
            conn.commit()
            return jsonify({"success": True})
        finally:
            conn.close()


@app.route("/api/finder/announcements/<int:ann_id>/review", methods=["POST"])
def api_finder_review(ann_id: int):
    if not require_manager():
        return jsonify({"success": False, "error": "Invalid manager PIN"}), 401
    with db_lock:
        conn = get_conn()
        try:
            conn.execute(
                "UPDATE finder_announcements SET verification_status = 'Verified' WHERE announcement_id = ?",
                (ann_id,),
            )
            conn.commit()
            return jsonify({"success": True})
        finally:
            conn.close()


@app.route("/api/finder/campaigns", methods=["POST"])
def api_finder_campaigns():
    if not require_manager():
        return jsonify({"success": False, "error": "Invalid manager PIN"}), 401
    data = request.get_json(silent=True) or {}
    code = re.sub(r"[^a-zA-Z0-9_-]", "_", str(data.get("campaign_code") or "").strip())
    title = str(data.get("title") or code).strip()
    if not code:
        return jsonify({"success": False, "error": "Campaign code required"}), 400
    ts = now_str()
    invite_link = f"https://t.me/guderbingo_bot?start={code}"
    with db_lock:
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO finder_campaigns (campaign_code, title, invite_link, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(campaign_code) DO UPDATE SET title = excluded.title, invite_link = excluded.invite_link
                """,
                (code, title, invite_link, ts),
            )
            conn.commit()
            return jsonify({"success": True, "invite_link": invite_link})
        finally:
            conn.close()


@app.route("/api/manager/overview", methods=["GET"])
def api_manager_overview():
    if not require_manager():
        return jsonify({"success": False, "error": "Invalid manager PIN"}), 401

    with db_lock:
        conn = get_conn()
        try:
            room = get_current_room(conn)
            room_id = int(room["room_id"])
            called_numbers = json.loads(room["called_numbers"] or "[]")
            sel_count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM selections WHERE room_id = ?", (room_id,)
            ).fetchone()["cnt"]

            users_rows = conn.execute("SELECT * FROM users ORDER BY id DESC").fetchall()
            players_list = []
            total_balance = 0.0
            for u in users_rows:
                bal = float(u["balance"] or 0)
                total_balance += bal
                clean_p = sanitize_player_phone(u["phone_number"])
                players_list.append(
                    {
                        "telegram_id": u["telegram_id"],
                        "first_name": u["first_name"],
                        "username": u["username"],
                        "phone_number": clean_p,
                        "balance": bal,
                    }
                )

            dep_rows = conn.execute("SELECT * FROM deposits ORDER BY deposit_id DESC LIMIT 100").fetchall()
            total_deposits = 0.0
            deposits = []
            for d in dep_rows:
                amt = float(d["amount"] or 0)
                if d["status"] == "APPROVED":
                    total_deposits += amt
                sender_p = extract_sender_phone_from_receipt(d["receipt_text"], PAYMENT_PHONE) or sanitize_player_phone(
                    d["payer_phone"]
                )
                deposits.append(
                    {
                        "deposit_id": d["deposit_id"],
                        "telegram_id": d["telegram_id"],
                        "amount": amt,
                        "payer_phone": sender_p,
                        "payer_reference": d["payer_reference"],
                        "status": d["status"],
                        "created_at": d["created_at"],
                    }
                )

            win_rows = conn.execute("SELECT * FROM winners ORDER BY id DESC LIMIT 100").fetchall()
            winners = []
            for idx, w in enumerate(win_rows, start=1):
                sender_phone = resolve_winner_phone(conn, w["telegram_id"])
                if not sender_phone:
                    sender_phone = sanitize_player_phone(w["phone_number"])
                winners.append(
                    {
                        "no": idx,
                        "winner_name": w["winner_name"],
                        "phone": sender_phone,
                        "session": int(w["room_id"]),
                        "cartela_no": int(w["cartela_no"]),
                        "prize_amount": float(w["prize_amount"] or 0),
                        "date": w["created_at"],
                    }
                )

            room_rows = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 50").fetchall()
            rooms = []
            for rm in room_rows:
                r_id = int(rm["room_id"])
                r_calls = json.loads(rm["called_numbers"] or "[]")
                r_sels = conn.execute("SELECT COUNT(*) AS cnt FROM selections WHERE room_id = ?", (r_id,)).fetchone()["cnt"]
                rooms.append(
                    {
                        "room_id": r_id,
                        "status": rm["status"],
                        "selections_count": int(r_sels),
                        "called_count": len(r_calls),
                        "created_at": rm["created_at"],
                    }
                )

            txn_rows = conn.execute("SELECT * FROM transactions ORDER BY txn_id DESC LIMIT 100").fetchall()
            transactions = [
                {
                    "txn_id": t["txn_id"],
                    "telegram_id": t["telegram_id"],
                    "txn_type": t["txn_type"],
                    "amount": float(t["amount"] or 0),
                    "reference_id": t["reference_id"],
                    "created_at": t["created_at"],
                }
                for t in txn_rows
            ]

            conn.commit()
            return jsonify(
                {
                    "success": True,
                    "players_count": len(players_list),
                    "deposits_count": len(deposits),
                    "winners_count": len(winners),
                    "total_deposits": round(total_deposits, 2),
                    "total_balance": round(total_balance, 2),
                    "current_room": room_id,
                    "game_status": room["status"],
                    "live_game": {
                        "room_id": room_id,
                        "status": room["status"],
                        "selections": int(sel_count),
                        "called_numbers": called_numbers,
                    },
                    "players_list": players_list,
                    "deposits": deposits,
                    "winners": winners,
                    "rooms": rooms,
                    "transactions": transactions,
                    "system": {
                        "app_env": APP_ENV,
                        "payment_phone": PAYMENT_PHONE,
                        "cartela_stake": MIN_STAKE,
                        "prize_rate": PRIZE_RATE,
                    },
                    "finder": build_finder_payload(conn),
                }
            )
        finally:
            conn.close()


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8080"))
    app.run(host="0.0.0.0", port=port)
