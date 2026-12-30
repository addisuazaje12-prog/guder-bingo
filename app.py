import json
import os
import random
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("GUDER_BINGO_DB", str(BASE_DIR / "guder_bingo.db")))
AUDIO_DIR = Path(os.environ.get("GUDER_BINGO_AUDIO_DIR", str(BASE_DIR / "bingo_amharic_audio")))

RECEIVER_TARGET = "0913706670"
MIN_STAKE = 10.0
DERASH_RATE = 0.5
SELECTION_SECONDS = 30
CALL_INTERVAL_SECONDS = 4
WINNER_DISPLAY_SECONDS = 5
MAX_RECEIPT_AGE = timedelta(minutes=2)
MAX_CLOCK_SKEW = timedelta(minutes=2)
EAT = timezone(timedelta(hours=3))
MANAGER_PIN = os.environ.get("GUDER_MANAGER_PIN", "1234")

CORNER_CELLS = [(0, 0), (0, 4), (4, 0), (4, 4)]

app = Flask(__name__)
DB_LOCK = threading.RLock()


@app.after_request
def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Headers"] = (
        "Content-Type, X-Telegram-Init-Data, X-Telegram-User-Id, X-Manager-PIN"
    )
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return response


def get_conn():
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS players (
                uid TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT 'Player',
                phone TEXT NOT NULL DEFAULT '',
                balance REAL NOT NULL DEFAULT 0.0,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS receipts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tx_id TEXT NOT NULL UNIQUE,
                uid TEXT NOT NULL,
                receiver TEXT NOT NULL,
                amount REAL NOT NULL,
                paid_at TEXT NOT NULL,
                age_seconds INTEGER NOT NULL,
                raw_text TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS rooms (
                room_id INTEGER PRIMARY KEY AUTOINCREMENT,
                status TEXT NOT NULL DEFAULT 'OPEN',
                created_at REAL NOT NULL,
                selection_ends_at REAL NOT NULL,
                winner_until REAL NOT NULL DEFAULT 0,
                last_call_at REAL NOT NULL DEFAULT 0,
                stake REAL NOT NULL DEFAULT 10.0,
                prize_amount REAL NOT NULL DEFAULT 0.0,
                called_json TEXT NOT NULL DEFAULT '[]',
                winner_json TEXT
            );
            CREATE TABLE IF NOT EXISTS room_cartelas (
                room_id INTEGER NOT NULL,
                cartela_no INTEGER NOT NULL,
                uid TEXT NOT NULL,
                player_name TEXT NOT NULL,
                PRIMARY KEY (room_id, cartela_no)
            );
            CREATE TABLE IF NOT EXISTS winners_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                uid TEXT NOT NULL,
                winner_name TEXT NOT NULL,
                cartela_no INTEGER NOT NULL,
                winning_pattern TEXT NOT NULL,
                prize_amount REAL NOT NULL,
                phone TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            """
        )
        cur.execute("SELECT room_id FROM rooms ORDER BY room_id DESC LIMIT 1")
        if cur.fetchone() is None:
            now_ts = time.time()
            cur.execute(
                """
                INSERT INTO rooms (status, created_at, selection_ends_at, winner_until, last_call_at, stake, prize_amount, called_json, winner_json)
                VALUES ('OPEN', ?, ?, 0, 0, ?, 0, '[]', NULL)
                """,
                (now_ts, now_ts + SELECTION_SECONDS, MIN_STAKE),
            )
        conn.commit()
        conn.close()


def now_eat_iso() -> str:
    return datetime.now(EAT).isoformat()


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) == 12 and digits.startswith("251"):
        return "+" + digits
    if len(digits) == 10 and digits.startswith("09"):
        return "+251" + digits[1:]
    if len(digits) == 9 and digits.startswith("9"):
        return "+251" + digits
    return str(raw or "").strip()


def resolve_uid() -> str:
    q_uid = (request.args.get("uid") or request.args.get("telegram_id") or "").strip()
    h_uid = (request.headers.get("X-Telegram-User-Id") or "").strip()
    body = request.get_json(silent=True) or {}
    b_uid = str(body.get("uid") or body.get("telegram_id") or "").strip()
    return h_uid or q_uid or b_uid or "guest"


def ensure_player(conn, uid: str, name: str = "Player", phone: str = ""):
    clean_name = (name or "Player").strip() or "Player"
    clean_phone = normalize_phone(phone)
    row = conn.execute("SELECT * FROM players WHERE uid = ?", (uid,)).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO players (uid, name, phone, balance, updated_at) VALUES (?, ?, ?, 0.0, ?)",
            (uid, clean_name, clean_phone, now_eat_iso()),
        )
        return conn.execute("SELECT * FROM players WHERE uid = ?", (uid,)).fetchone()
    updates = []
    params = []
    if name and row["name"] == "Player":
        updates.append("name = ?")
        params.append(clean_name)
    if clean_phone and not row["phone"]:
        updates.append("phone = ?")
        params.append(clean_phone)
    if updates:
        updates.append("updated_at = ?")
        params.append(now_eat_iso())
        params.append(uid)
        conn.execute(f"UPDATE players SET {', '.join(updates)} WHERE uid = ?", params)
    return conn.execute("SELECT * FROM players WHERE uid = ?", (uid,)).fetchone()


def build_cartela_matrix(cartela_no: int):
    seed = max(1, min(800, int(cartela_no)))
    ranges = [(1, 15), (16, 30), (31, 45), (46, 60), (61, 75)]
    cols = []
    for ci, (lo, hi) in enumerate(ranges):
        span = hi - lo + 1
        used = set()
        col = []
        for ri in range(5):
            val = lo + ((seed * (ci + 3) * (ri + 5) + ri * 11 + ci * 7) % span)
            while val in used:
                val = lo + ((val - lo + 1) % span)
            used.add(val)
            col.append(val)
        cols.append(col)
    matrix = []
    for r in range(5):
        row = []
        for c in range(5):
            row.append("FREE" if (r == 2 and c == 2) else cols[c][r])
        matrix.append(row)
    return matrix


def evaluate_bingo(matrix, called_numbers):
    called_set = {int(n) for n in called_numbers}

    def is_hit(r, c):
        v = matrix[r][c]
        if isinstance(v, str) and v.upper() == "FREE":
            return True
        return int(v) in called_set

    for r in range(5):
        if all(is_hit(r, c) for c in range(5)):
            return f"horizontal_row_{r + 1}"
    for c in range(5):
        if all(is_hit(r, c) for r in range(5)):
            return f"vertical_col_{c + 1}"
    if all(is_hit(i, i) for i in range(5)):
        return "diagonal_main"
    if all(is_hit(i, 4 - i) for i in range(5)):
        return "diagonal_anti"
    if all(is_hit(r, c) for r, c in CORNER_CELLS):
        return "four_corners"
    return None


def parse_fresh_telebirr_receipt(text: str, now_eat: datetime | None = None):
    raw = str(text or "").strip()
    if not raw:
        return None, "Receipt text is required."
    digits_only = re.sub(r"\D", "", raw)
    if RECEIVER_TARGET not in digits_only:
        return None, f"Receipt must be paid to TeleBirr {RECEIVER_TARGET}."

    tx_match = re.search(
        r"(?:transaction\s*(?:id|no|number)?[:\s#-]*|tx[:\s#-]*)\b([A-Z0-9]{6,24})\b",
        raw,
        re.I,
    ) or re.search(r"\b([A-Z]{2,4}[0-9]{6,16})\b", raw)
    if not tx_match:
        return None, "Could not verify a valid TeleBirr transaction ID."

    amt_match = re.search(r"(\d+(?:\.\d{1,2})?)\s*(?:ETB|Birr|ብር)", raw, re.I)
    if not amt_match:
        return None, "Could not verify the transfer amount in ETB."
    amount = float(amt_match.group(1))
    if amount <= 0:
        return None, "Transfer amount must be greater than 0."

    dt_match = re.search(
        r"(\d{2}[-/]\d{2}[-/]\d{4}|\d{4}-\d{2}-\d{2})[T\s]+(\d{2}:\d{2}(?::\d{2})?)",
        raw,
    )
    if not dt_match:
        return None, "Receipt must include date and time (minutes)."

    date_str, time_str = dt_match.group(1), dt_match.group(2)
    if len(time_str) == 5:
        time_str += ":00"

    parsed_dt = None
    for fmt in ("%d-%m-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            parsed_dt = datetime.strptime(f"{date_str} {time_str}", fmt).replace(tzinfo=EAT)
            break
        except ValueError:
            continue
    if parsed_dt is None:
        return None, "Invalid receipt date/time format."

    ref_now = now_eat or datetime.now(EAT)
    age = ref_now - parsed_dt
    if age > MAX_RECEIPT_AGE:
        return None, "Receipt is older than 2 minutes; only fresh receipts are accepted."
    if age < -MAX_CLOCK_SKEW:
        return None, "Receipt timestamp is ahead of server time."

    return {
        "tx_id": tx_match.group(1).upper(),
        "receiver": RECEIVER_TARGET,
        "amount": amount,
        "paid_at": parsed_dt.isoformat(),
        "age_seconds": int(age.total_seconds()),
    }, None


def advance_room_locked(conn, now_ts: float):
    room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
    if room is None:
        conn.execute(
            """
            INSERT INTO rooms (status, created_at, selection_ends_at, winner_until, last_call_at, stake, prize_amount, called_json, winner_json)
            VALUES ('OPEN', ?, ?, 0, 0, ?, 0, '[]', NULL)
            """,
            (now_ts, now_ts + SELECTION_SECONDS, MIN_STAKE),
        )
        conn.commit()
        return conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()

    status = room["status"]
    called = json.loads(room["called_json"] or "[]")
    taken_count = conn.execute(
        "SELECT COUNT(*) AS cnt FROM room_cartelas WHERE room_id = ?", (room["room_id"],)
    ).fetchone()["cnt"]
    prize = round(taken_count * float(room["stake"]) * DERASH_RATE, 2)
    conn.execute("UPDATE rooms SET prize_amount = ? WHERE room_id = ?", (prize, room["room_id"]))

    if status in ("OPEN", "REGISTRATION") and now_ts >= float(room["selection_ends_at"]):
        if taken_count > 0:
            conn.execute(
                "UPDATE rooms SET status = 'PLAYING', last_call_at = ? WHERE room_id = ?",
                (now_ts, room["room_id"]),
            )
        else:
            conn.execute(
                "UPDATE rooms SET created_at = ?, selection_ends_at = ? WHERE room_id = ?",
                (now_ts, now_ts + SELECTION_SECONDS, room["room_id"]),
            )
        conn.commit()
        room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (room["room_id"],)).fetchone()
        status = room["status"]

    if status == "PLAYING" and (now_ts - float(room["last_call_at"])) >= CALL_INTERVAL_SECONDS:
        used = set(called)
        pool = [n for n in range(1, 76) if n not in used]
        if pool:
            picked = random.choice(pool)
            called.append(picked)
            conn.execute(
                "UPDATE rooms SET called_json = ?, last_call_at = ? WHERE room_id = ?",
                (json.dumps(called), now_ts, room["room_id"]),
            )
            conn.commit()
            room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (room["room_id"],)).fetchone()
        else:
            conn.execute(
                """
                INSERT INTO rooms (status, created_at, selection_ends_at, winner_until, last_call_at, stake, prize_amount, called_json, winner_json)
                VALUES ('OPEN', ?, ?, 0, 0, ?, 0, '[]', NULL)
                """,
                (now_ts, now_ts + SELECTION_SECONDS, MIN_STAKE),
            )
            conn.commit()
            room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()

    if status == "WINNER" and now_ts >= float(room["winner_until"]):
        conn.execute(
            """
            INSERT INTO rooms (status, created_at, selection_ends_at, winner_until, last_call_at, stake, prize_amount, called_json, winner_json)
            VALUES ('OPEN', ?, ?, 0, 0, ?, 0, '[]', NULL)
            """,
            (now_ts, now_ts + SELECTION_SECONDS, MIN_STAKE),
        )
        conn.commit()
        room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()

    return room


def game_loop_worker():
    while True:
        try:
            with DB_LOCK:
                conn = get_conn()
                advance_room_locked(conn, time.time())
                conn.close()
        except Exception:
            pass
        time.sleep(1.0)


@app.route("/")
def serve_index():
    for candidate in (BASE_DIR / "index.html", BASE_DIR / "templates" / "index.html"):
        if candidate.exists():
            return send_from_directory(str(candidate.parent), candidate.name)
    return jsonify({"success": True, "service": "guder-bingo-server", "status": "ok"})


@app.route("/bingo_amharic_audio/<path:filename>")
def serve_audio(filename):
    if not AUDIO_DIR.exists():
        return jsonify({"success": False, "error": "Audio directory not found"}), 404
    return send_from_directory(str(AUDIO_DIR), filename)


@app.route("/api/wallet", methods=["GET", "OPTIONS"])
def api_wallet():
    if request.method == "OPTIONS":
        return ("", 204)
    uid = resolve_uid()
    with DB_LOCK:
        conn = get_conn()
        player = ensure_player(conn, uid)
        conn.commit()
        payload = {
            "success": True,
            "uid": uid,
            "balance": round(float(player["balance"]), 2),
            "phone": player["phone"],
        }
        conn.close()
    return jsonify(payload)


@app.route("/api/profile/phone", methods=["POST", "OPTIONS"])
def api_save_phone():
    if request.method == "OPTIONS":
        return ("", 204)
    uid = resolve_uid()
    body = request.get_json(silent=True) or {}
    phone = normalize_phone(body.get("phone") or body.get("phone_number") or "")
    if not phone:
        return jsonify({"success": False, "error": "Valid phone number is required."}), 400
    with DB_LOCK:
        conn = get_conn()
        ensure_player(conn, uid, name=body.get("name") or "Player", phone=phone)
        conn.execute(
            "UPDATE players SET phone = ?, updated_at = ? WHERE uid = ?",
            (phone, now_eat_iso(), uid),
        )
        conn.commit()
        conn.close()
    return jsonify({"success": True, "phone": phone})


@app.route("/api/deposit/confirm-phone", methods=["POST", "OPTIONS"])
def api_confirm_phone():
    if request.method == "OPTIONS":
        return ("", 204)
    return api_save_phone()


@app.route("/api/deposit/receipt", methods=["POST", "OPTIONS"])
def api_deposit_receipt():
    if request.method == "OPTIONS":
        return ("", 204)
    uid = resolve_uid()
    body = request.get_json(silent=True) or {}
    raw_text = body.get("receipt_text") or body.get("receipt") or ""
    player_name = (body.get("player_name") or "Player").strip() or "Player"
    phone = normalize_phone(body.get("phone") or body.get("phone_number") or "")

    parsed, err = parse_fresh_telebirr_receipt(raw_text)
    if err:
        return jsonify({"success": False, "error": f"invalid receipt — {err}"}), 400

    with DB_LOCK:
        conn = get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            ensure_player(conn, uid, name=player_name, phone=phone)
            if phone:
                conn.execute(
                    "UPDATE players SET phone = ?, updated_at = ? WHERE uid = ?",
                    (phone, now_eat_iso(), uid),
                )

            existing = conn.execute(
                "SELECT id FROM receipts WHERE tx_id = ?", (parsed["tx_id"],)
            ).fetchone()
            if existing is not None:
                conn.rollback()
                return jsonify(
                    {"success": False, "error": "invalid receipt — duplicate transaction ID"}
                ), 409

            credited = round(float(parsed["amount"]), 2)
            conn.execute(
                """
                INSERT INTO receipts (tx_id, uid, receiver, amount, paid_at, age_seconds, raw_text, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    parsed["tx_id"],
                    uid,
                    parsed["receiver"],
                    credited,
                    parsed["paid_at"],
                    parsed["age_seconds"],
                    raw_text,
                    now_eat_iso(),
                ),
            )
            conn.execute(
                "UPDATE players SET balance = ROUND(balance + ?, 2), updated_at = ? WHERE uid = ?",
                (credited, now_eat_iso(), uid),
            )
            room = advance_room_locked(conn, time.time())
            updated_player = conn.execute(
                "SELECT balance, phone FROM players WHERE uid = ?", (uid,)
            ).fetchone()
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            return jsonify(
                {"success": False, "error": "invalid receipt — duplicate transaction ID"}
            ), 409
        except Exception as exc:
            conn.rollback()
            return jsonify({"success": False, "error": f"Deposit failed: {exc}"}), 500
        finally:
            conn.close()

    seconds_left = max(0, int(float(room["selection_ends_at"]) - time.time()))
    return jsonify(
        {
            "success": True,
            "tx_id": parsed["tx_id"],
            "credited_amount": credited,
            "balance": round(float(updated_player["balance"]), 2),
            "phone": updated_player["phone"],
            "age_seconds": parsed["age_seconds"],
            "selection_seconds": min(SELECTION_SECONDS, seconds_left or SELECTION_SECONDS),
        }
    )


@app.route("/api/game/state", methods=["GET", "OPTIONS"])
def api_game_state():
    if request.method == "OPTIONS":
        return ("", 204)
    uid = resolve_uid()
    now_ts = time.time()
    with DB_LOCK:
        conn = get_conn()
        ensure_player(conn, uid)
        room = advance_room_locked(conn, now_ts)
        room_id = int(room["room_id"])
        taken_rows = conn.execute(
            "SELECT cartela_no, uid, player_name FROM room_cartelas WHERE room_id = ?", (room_id,)
        ).fetchall()
        taken_cartelas = [int(r["cartela_no"]) for r in taken_rows]
        my_row = next((r for r in taken_rows if r["uid"] == uid), None)
        my_cartela = None
        if my_row is not None:
            c_no = int(my_row["cartela_no"])
            my_cartela = {"cartela_no": c_no, "matrix": build_cartela_matrix(c_no)}

        called = json.loads(room["called_json"] or "[]")
        winner = json.loads(room["winner_json"]) if room["winner_json"] else None
        recent = [
            dict(r)
            for r in conn.execute(
                "SELECT room_id, winner_name, cartela_no, winning_pattern, prize_amount FROM winners_history ORDER BY id DESC LIMIT 10"
            ).fetchall()
        ]
        seconds_left = max(0, int(float(room["selection_ends_at"]) - now_ts))
        conn.commit()
        conn.close()

    return jsonify(
        {
            "success": True,
            "room": {
                "room_id": room_id,
                "status": room["status"],
                "stake": float(room["stake"]),
                "prize_amount": float(room["prize_amount"]),
                "selection_ends_at": float(room["selection_ends_at"]),
            },
            "seconds_left": seconds_left,
            "players_count": len(taken_cartelas),
            "taken_cartelas": taken_cartelas,
            "called_numbers": called,
            "cartela": my_cartela,
            "winner": winner,
            "recent_winners": recent,
            "status_message": f"Room #{room_id} • {room['status']}",
        }
    )


@app.route("/api/cartela/select", methods=["POST", "OPTIONS"])
def api_cartela_select():
    if request.method == "OPTIONS":
        return ("", 204)
    uid = resolve_uid()
    body = request.get_json(silent=True) or {}
    cartela_no = int(body.get("cartela_no") or 0)
    if not (1 <= cartela_no <= 800):
        return jsonify({"success": False, "error": "Cartela must be between 1 and 800."}), 400

    with DB_LOCK:
        conn = get_conn()
        player = ensure_player(conn, uid, name=body.get("player_name") or "Player")
        room = advance_room_locked(conn, time.time())
        if room["status"] not in ("OPEN", "REGISTRATION"):
            conn.close()
            return jsonify({"success": False, "error": "Cartela selection is closed for this round."}), 400
        stake = float(room["stake"])
        if float(player["balance"]) < stake:
            conn.close()
            return jsonify({"success": False, "error": "Insufficient wallet balance."}), 400

        existing_mine = conn.execute(
            "SELECT cartela_no FROM room_cartelas WHERE room_id = ? AND uid = ?",
            (room["room_id"], uid),
        ).fetchone()
        if existing_mine is not None:
            conn.close()
            return jsonify({"success": False, "error": "You already selected a cartela for this room."}), 409

        taken = conn.execute(
            "SELECT uid FROM room_cartelas WHERE room_id = ? AND cartela_no = ?",
            (room["room_id"], cartela_no),
        ).fetchone()
        if taken is not None:
            conn.close()
            return jsonify({"success": False, "error": "Cartela is already taken."}), 409

        conn.execute(
            "INSERT INTO room_cartelas (room_id, cartela_no, uid, player_name) VALUES (?, ?, ?, ?)",
            (room["room_id"], cartela_no, uid, player["name"]),
        )
        conn.execute(
            "UPDATE players SET balance = balance - ?, updated_at = ? WHERE uid = ?",
            (stake, now_eat_iso(), uid),
        )
        taken_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM room_cartelas WHERE room_id = ?", (room["room_id"],)
        ).fetchone()["cnt"]
        conn.execute(
            "UPDATE rooms SET prize_amount = ? WHERE room_id = ?",
            (round(taken_count * stake * DERASH_RATE, 2), room["room_id"]),
        )
        bal = conn.execute("SELECT balance FROM players WHERE uid = ?", (uid,)).fetchone()["balance"]
        conn.commit()
        conn.close()

    return jsonify(
        {
            "success": True,
            "cartela_no": cartela_no,
            "matrix": build_cartela_matrix(cartela_no),
            "balance": round(float(bal), 2),
        }
    )


@app.route("/api/bingo/claim", methods=["POST", "OPTIONS"])
def api_bingo_claim():
    if request.method == "OPTIONS":
        return ("", 204)
    uid = resolve_uid()
    now_ts = time.time()

    with DB_LOCK:
        conn = get_conn()
        player = ensure_player(conn, uid)
        room = advance_room_locked(conn, now_ts)
        if room["status"] == "WINNER" and room["winner_json"]:
            winner = json.loads(room["winner_json"])
            conn.close()
            return jsonify({"success": True, "winner": winner})

        row = conn.execute(
            "SELECT cartela_no FROM room_cartelas WHERE room_id = ? AND uid = ?",
            (room["room_id"], uid),
        ).fetchone()
        if row is None:
            conn.close()
            return jsonify({"success": False, "error": "No cartela registered for this room."}), 400

        cartela_no = int(row["cartela_no"])
        matrix = build_cartela_matrix(cartela_no)
        called = json.loads(room["called_json"] or "[]")
        pattern = evaluate_bingo(matrix, called)
        if not pattern:
            conn.close()
            return jsonify({"success": False, "error": "BINGO pattern not yet verified by called numbers."}), 400

        prize = float(room["prize_amount"] or 0.0)
        winner = {
            "room_id": int(room["room_id"]),
            "uid": uid,
            "winner_name": player["name"],
            "cartela_no": cartela_no,
            "winning_pattern": pattern,
            "prize_amount": prize,
        }
        conn.execute(
            "UPDATE rooms SET status = 'WINNER', winner_until = ?, winner_json = ? WHERE room_id = ?",
            (now_ts + WINNER_DISPLAY_SECONDS, json.dumps(winner), room["room_id"]),
        )
        conn.execute(
            "UPDATE players SET balance = balance + ?, updated_at = ? WHERE uid = ?",
            (prize, now_eat_iso(), uid),
        )
        conn.execute(
            """
            INSERT INTO winners_history (room_id, uid, winner_name, cartela_no, winning_pattern, prize_amount, phone, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(room["room_id"]),
                uid,
                player["name"],
                cartela_no,
                pattern,
                prize,
                player["phone"],
                now_eat_iso(),
            ),
        )
        conn.commit()
        conn.close()

    return jsonify({"success": True, "winner": winner})


@app.route("/api/history", methods=["GET", "OPTIONS"])
def api_history():
    if request.method == "OPTIONS":
        return ("", 204)
    with DB_LOCK:
        conn = get_conn()
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT room_id, winner_name, cartela_no, winning_pattern, prize_amount, created_at FROM winners_history ORDER BY id DESC LIMIT 50"
            ).fetchall()
        ]
        conn.close()
    return jsonify({"success": True, "results": rows})


@app.route("/api/manager/overview", methods=["GET", "OPTIONS"])
def api_manager_overview():
    if request.method == "OPTIONS":
        return ("", 204)
    pin = (request.headers.get("X-Manager-PIN") or request.args.get("pin") or "").strip()
    if pin != MANAGER_PIN:
        return jsonify({"success": False, "error": "Invalid manager PIN."}), 401

    with DB_LOCK:
        conn = get_conn()
        players_count = conn.execute("SELECT COUNT(*) AS c FROM players").fetchone()["c"]
        deposits_count = conn.execute("SELECT COUNT(*) AS c FROM receipts").fetchone()["c"]
        winners_count = conn.execute("SELECT COUNT(*) AS c FROM winners_history").fetchone()["c"]
        total_deposits = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS s FROM receipts"
        ).fetchone()["s"]
        total_balance = conn.execute(
            "SELECT COALESCE(SUM(balance), 0) AS s FROM players"
        ).fetchone()["s"]

        players = [
            dict(r)
            for r in conn.execute(
                """
                SELECT p.uid, p.name, p.phone, ROUND(p.balance, 2) AS balance,
                       COALESCE(SUM(r.amount), 0) AS deposited_total,
                       COUNT(r.id) AS receipt_count
                FROM players p
                LEFT JOIN receipts r ON r.uid = p.uid
                GROUP BY p.uid
                ORDER BY p.balance DESC, p.updated_at DESC
                LIMIT 200
                """
            ).fetchall()
        ]
        winners = [
            dict(r)
            for r in conn.execute(
                """
                SELECT room_id, winner_name, cartela_no, winning_pattern,
                       ROUND(prize_amount, 2) AS prize_amount, phone, created_at
                FROM winners_history
                ORDER BY id DESC
                LIMIT 100
                """
            ).fetchall()
        ]
        room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
        conn.close()

    return jsonify(
        {
            "success": True,
            "players_count": int(players_count),
            "deposits_count": int(deposits_count),
            "winners_count": int(winners_count),
            "total_deposits": round(float(total_deposits), 2),
            "total_balance": round(float(total_balance), 2),
            "room": {
                "room_id": int(room["room_id"]) if room else None,
                "status": room["status"] if room else "NONE",
                "stake": float(room["stake"]) if room else 0.0,
                "prize_amount": float(room["prize_amount"]) if room else 0.0,
            },
            "players": players,
            "winners": winners,
        }
    )


init_db()
threading.Thread(target=game_loop_worker, daemon=True).start()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
