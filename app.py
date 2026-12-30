import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from flask import Flask, jsonify, request, send_from_directory

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("GUDER_DB_PATH", os.path.join(BASE_DIR, "guder_bingo.db"))
AUDIO_DIR = os.path.join(BASE_DIR, "bingo_amharic_audio")

MANAGER_PIN = os.environ.get("GUDER_MANAGER_PIN", "1234").strip()
MIN_STAKE = float(os.environ.get("GUDER_MIN_STAKE", "10.0"))
DERASH_RATE = float(os.environ.get("GUDER_DERASH_RATE", "0.5"))
SELECTION_SECONDS = int(os.environ.get("GUDER_SELECTION_SECONDS", "30"))

app = Flask(__name__)
DB_LOCK = threading.Lock()


def now_ts() -> int:
    return int(time.time())


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with DB_LOCK:
        conn = get_conn()
        try:
            cur = conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS players (
                    uid TEXT PRIMARY KEY,
                    name TEXT NOT NULL DEFAULT 'Player',
                    phone TEXT NOT NULL DEFAULT '',
                    balance REAL NOT NULL DEFAULT 0.0,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS deposits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    uid TEXT NOT NULL,
                    amount REAL NOT NULL,
                    receipt_hash TEXT UNIQUE,
                    status TEXT NOT NULL DEFAULT 'APPROVED',
                    created_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS rooms (
                    room_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    selection_ends_at INTEGER NOT NULL,
                    prize_amount REAL NOT NULL DEFAULT 0.0,
                    called_numbers TEXT NOT NULL DEFAULT '',
                    winner_uid TEXT DEFAULT '',
                    winner_name TEXT DEFAULT '',
                    winner_cartela INTEGER DEFAULT 0,
                    winning_pattern TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS cartela_picks (
                    room_id INTEGER NOT NULL,
                    cartela_no INTEGER NOT NULL,
                    uid TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (room_id, cartela_no)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS winners (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room_id INTEGER NOT NULL,
                    uid TEXT NOT NULL,
                    winner_name TEXT NOT NULL,
                    cartela_no INTEGER NOT NULL,
                    winning_pattern TEXT NOT NULL,
                    prize_amount REAL NOT NULL,
                    phone TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            cur.execute("SELECT room_id FROM rooms ORDER BY room_id DESC LIMIT 1")
            if cur.fetchone() is None:
                cur.execute(
                    """
                    INSERT INTO rooms (status, selection_ends_at, prize_amount, called_numbers, created_at)
                    VALUES ('OPEN', ?, 0.0, '', ?)
                    """,
                    (now_ts() + SELECTION_SECONDS, now_iso()),
                )
            conn.commit()
        finally:
            conn.close()


init_db()


@app.after_request
def add_cors_headers(response):
    origin = request.headers.get("Origin") or "*"
    response.headers["Access-Control-Allow-Origin"] = origin
    response.headers["Vary"] = "Origin"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = (
        "Content-Type, Authorization, X-Manager-PIN, X-Telegram-Init-Data, X-Telegram-User-Id"
    )
    return response


@app.route("/api/<path:subpath>", methods=["OPTIONS"])
def api_options(subpath):
    return ("", 204)


def resolve_uid() -> str:
    uid = (
        request.args.get("uid")
        or request.headers.get("X-Telegram-User-Id")
        or ""
    ).strip()
    if not uid and request.is_json:
        body = request.get_json(silent=True) or {}
        uid = str(body.get("uid") or body.get("telegram_id") or "").strip()
    return uid or "guest"


def ensure_player(conn: sqlite3.Connection, uid: str, name: str = "Player") -> sqlite3.Row:
    row = conn.execute("SELECT * FROM players WHERE uid = ?", (uid,)).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO players (uid, name, phone, balance, updated_at) VALUES (?, ?, '', 0.0, ?)",
            (uid, name or "Player", now_iso()),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM players WHERE uid = ?", (uid,)).fetchone()
    elif name and name != "Player" and row["name"] == "Player":
        conn.execute(
            "UPDATE players SET name = ?, updated_at = ? WHERE uid = ?",
            (name, now_iso(), uid),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM players WHERE uid = ?", (uid,)).fetchone()
    return row


def get_current_room(conn: sqlite3.Connection) -> sqlite3.Row:
    room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
    if room is None:
        conn.execute(
            """
            INSERT INTO rooms (status, selection_ends_at, prize_amount, called_numbers, created_at)
            VALUES ('OPEN', ?, 0.0, '', ?)
            """,
            (now_ts() + SELECTION_SECONDS, now_iso()),
        )
        conn.commit()
        room = conn.execute("SELECT * FROM rooms ORDER BY room_id DESC LIMIT 1").fetchone()
    return room


def parse_called_numbers(raw: str) -> list[int]:
    if not raw:
        return []
    out = []
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            n = int(part)
            if 1 <= n <= 75:
                out.append(n)
    return out


def build_card_matrix(cartela_no: int) -> list[list]:
    seed = max(1, int(cartela_no))
    ranges = [(1, 15), (16, 30), (31, 45), (46, 60), (61, 75)]
    cols = []
    for ci, (low, high) in enumerate(ranges):
        span = high - low + 1
        used = set()
        col = []
        for ri in range(5):
            val = low + ((seed * (ci + 3) * (ri + 5) + ri * 11 + ci * 7) % span)
            while val in used:
                val = low + ((val - low + 1) % span)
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


def check_bingo_win(matrix: list[list], called_set: set[int]) -> str | None:
    def hit(r: int, c: int) -> bool:
        val = matrix[r][c]
        if isinstance(val, str) and val.upper() == "FREE":
            return True
        return int(val) in called_set

    for r in range(5):
        if all(hit(r, c) for c in range(5)):
            return f"horizontal_row_{r + 1}"
    for c in range(5):
        if all(hit(r, c) for r in range(5)):
            return f"vertical_col_{c + 1}"
    if all(hit(i, i) for i in range(5)):
        return "diagonal_main"
    if all(hit(i, 4 - i) for i in range(5)):
        return "diagonal_anti"
    if all(hit(r, c) for r, c in [(0, 0), (0, 4), (4, 0), (4, 4)]):
        return "four_corners"
    return None


def verify_manager_pin() -> bool:
    pin = (
        request.headers.get("X-Manager-PIN")
        or request.args.get("pin")
        or ""
    ).strip()
    return bool(MANAGER_PIN) and pin == MANAGER_PIN


@app.route("/")
def serve_index():
    index_path = os.path.join(BASE_DIR, "index.html")
    if os.path.exists(index_path):
        return send_from_directory(BASE_DIR, "index.html")
    return jsonify({"success": True, "service": "Guder Bingo API"})


@app.route("/bingo_amharic_audio/<path:filename>")
def serve_audio(filename):
    if os.path.isdir(AUDIO_DIR):
        return send_from_directory(AUDIO_DIR, filename)
    return ("Not found", 404)


@app.get("/api/wallet")
def api_wallet():
    uid = resolve_uid()
    with DB_LOCK:
        conn = get_conn()
        try:
            player = ensure_player(conn, uid)
            return jsonify(
                {
                    "success": True,
                    "uid": uid,
                    "balance": float(player["balance"]),
                    "phone": player["phone"],
                }
            )
        finally:
            conn.close()


@app.post("/api/profile/phone")
def api_profile_phone():
    uid = resolve_uid()
    body = request.get_json(silent=True) or {}
    phone = str(body.get("phone") or body.get("phone_number") or "").strip()
    if not phone:
        return jsonify({"success": False, "error": "Phone number is required."}), 400
    with DB_LOCK:
        conn = get_conn()
        try:
            ensure_player(conn, uid)
            conn.execute(
                "UPDATE players SET phone = ?, updated_at = ? WHERE uid = ?",
                (phone, now_iso(), uid),
            )
            conn.commit()
            return jsonify({"success": True, "uid": uid, "phone": phone})
        finally:
            conn.close()


@app.get("/api/game/state")
def api_game_state():
    uid = resolve_uid()
    with DB_LOCK:
        conn = get_conn()
        try:
            room = get_current_room(conn)
            room_id = room["room_id"]
            picks = conn.execute(
                "SELECT cartela_no, uid FROM cartela_picks WHERE room_id = ?",
                (room_id,),
            ).fetchall()
            taken = [int(p["cartela_no"]) for p in picks]
            my_pick = next((p for p in picks if p["uid"] == uid), None)
            my_cartela = None
            if my_pick is not None:
                c_no = int(my_pick["cartela_no"])
                my_cartela = {"cartela_no": c_no, "matrix": build_card_matrix(c_no)}

            called_numbers = parse_called_numbers(room["called_numbers"])
            seconds_left = max(0, int(room["selection_ends_at"]) - now_ts())

            recent_winners = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT room_id, winner_name, cartela_no, winning_pattern, prize_amount, created_at
                    FROM winners ORDER BY id DESC LIMIT 10
                    """
                ).fetchall()
            ]

            winner_payload = None
            if room["winner_cartela"]:
                winner_payload = {
                    "room_id": room_id,
                    "winner_name": room["winner_name"],
                    "cartela_no": room["winner_cartela"],
                    "winning_pattern": room["winning_pattern"],
                    "prize_amount": float(room["prize_amount"]),
                }

            return jsonify(
                {
                    "success": True,
                    "room": {
                        "room_id": room_id,
                        "status": room["status"],
                        "selection_ends_at": room["selection_ends_at"],
                        "prize_amount": float(room["prize_amount"]),
                    },
                    "seconds_left": seconds_left,
                    "players_count": len({p["uid"] for p in picks}),
                    "taken_cartelas": taken,
                    "called_numbers": called_numbers,
                    "cartela": my_cartela,
                    "winner": winner_payload,
                    "recent_winners": recent_winners,
                }
            )
        finally:
            conn.close()


@app.post("/api/cartela/select")
def api_cartela_select():
    uid = resolve_uid()
    body = request.get_json(silent=True) or {}
    try:
        cartela_no = int(body.get("cartela_no") or 0)
    except (TypeError, ValueError):
        cartela_no = 0
    if not (1 <= cartela_no <= 800):
        return jsonify({"success": False, "error": "Invalid cartela number (1-800)."}), 400

    with DB_LOCK:
        conn = get_conn()
        try:
            room = get_current_room(conn)
            if room["status"] not in ("OPEN", "REGISTRATION"):
                return jsonify({"success": False, "error": "Cartela selection is closed."}), 409

            player = ensure_player(conn, uid)
            if float(player["balance"]) < MIN_STAKE:
                return jsonify({"success": False, "error": "Insufficient wallet balance."}), 400

            existing_user_pick = conn.execute(
                "SELECT cartela_no FROM cartela_picks WHERE room_id = ? AND uid = ?",
                (room["room_id"], uid),
            ).fetchone()
            if existing_user_pick is not None:
                c_no = int(existing_user_pick["cartela_no"])
                return jsonify(
                    {
                        "success": True,
                        "cartela_no": c_no,
                        "matrix": build_card_matrix(c_no),
                        "balance": float(player["balance"]),
                    }
                )

            taken = conn.execute(
                "SELECT uid FROM cartela_picks WHERE room_id = ? AND cartela_no = ?",
                (room["room_id"], cartela_no),
            ).fetchone()
            if taken is not None:
                return jsonify({"success": False, "error": "Cartela already taken."}), 409

            new_balance = float(player["balance"]) - MIN_STAKE
            conn.execute(
                "UPDATE players SET balance = ?, updated_at = ? WHERE uid = ?",
                (new_balance, now_iso(), uid),
            )
            conn.execute(
                "INSERT INTO cartela_picks (room_id, cartela_no, uid, created_at) VALUES (?, ?, ?, ?)",
                (room["room_id"], cartela_no, uid, now_iso()),
            )
            picks_count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM cartela_picks WHERE room_id = ?",
                (room["room_id"],),
            ).fetchone()["cnt"]
            prize_amount = picks_count * MIN_STAKE * DERASH_RATE
            conn.execute(
                "UPDATE rooms SET prize_amount = ? WHERE room_id = ?",
                (prize_amount, room["room_id"]),
            )
            conn.commit()
            return jsonify(
                {
                    "success": True,
                    "cartela_no": cartela_no,
                    "matrix": build_card_matrix(cartela_no),
                    "balance": new_balance,
                }
            )
        finally:
            conn.close()


@app.post("/api/deposit/receipt")
def api_deposit_receipt():
    uid = resolve_uid()
    body = request.get_json(silent=True) or {}
    receipt_text = str(body.get("receipt_text") or body.get("receipt") or "").strip()
    player_name = str(body.get("player_name") or "Player").strip() or "Player"
    phone = str(body.get("phone") or body.get("phone_number") or "").strip()
    if not receipt_text:
        return jsonify({"success": False, "error": "Receipt text is required."}), 400

    match = re.search(r"(?:ETB|Birr|\b)\s*(\d+(?:\.\d{1,2})?)", receipt_text, re.IGNORECASE)
    amount = float(match.group(1)) if match else MIN_STAKE
    if amount <= 0:
        amount = MIN_STAKE

    receipt_key = re.sub(r"\s+", " ", receipt_text).lower()
    with DB_LOCK:
        conn = get_conn()
        try:
            if conn.execute("SELECT 1 FROM deposits WHERE receipt_hash = ?", (receipt_key,)).fetchone():
                return jsonify({"success": False, "error": "This receipt has already been used."}), 409

            player = ensure_player(conn, uid, player_name)
            new_balance = float(player["balance"]) + amount
            conn.execute(
                "UPDATE players SET balance = ?, phone = COALESCE(NULLIF(?, ''), phone), updated_at = ? WHERE uid = ?",
                (new_balance, phone, now_iso(), uid),
            )
            conn.execute(
                "INSERT INTO deposits (uid, amount, receipt_hash, status, created_at) VALUES (?, ?, ?, 'APPROVED', ?)",
                (uid, amount, receipt_key, now_iso()),
            )
            conn.commit()
            return jsonify(
                {
                    "success": True,
                    "credited": amount,
                    "balance": new_balance,
                    "selection_seconds": SELECTION_SECONDS,
                }
            )
        finally:
            conn.close()


@app.post("/api/bingo/claim")
def api_bingo_claim():
    uid = resolve_uid()
    body = request.get_json(silent=True) or {}
    cartela_no = int(body.get("cartela_no") or 0)
    with DB_LOCK:
        conn = get_conn()
        try:
            room = get_current_room(conn)
            pick = conn.execute(
                "SELECT * FROM cartela_picks WHERE room_id = ? AND cartela_no = ? AND uid = ?",
                (room["room_id"], cartela_no, uid),
            ).fetchone()
            if pick is None:
                return jsonify({"success": False, "error": "Cartela does not belong to you."}), 400

            called_set = set(parse_called_numbers(room["called_numbers"]))
            pattern = check_bingo_win(build_card_matrix(cartela_no), called_set)
            if not pattern:
                return jsonify({"success": False, "error": "No valid BINGO pattern yet."}), 400

            player = ensure_player(conn, uid)
            prize = float(room["prize_amount"] or MIN_STAKE)
            conn.execute(
                "UPDATE players SET balance = balance + ?, updated_at = ? WHERE uid = ?",
                (prize, now_iso(), uid),
            )
            conn.execute(
                """
                UPDATE rooms
                SET status = 'FINISHED', winner_uid = ?, winner_name = ?, winner_cartela = ?, winning_pattern = ?
                WHERE room_id = ?
                """,
                (uid, player["name"], cartela_no, pattern, room["room_id"]),
            )
            conn.execute(
                """
                INSERT INTO winners (room_id, uid, winner_name, cartela_no, winning_pattern, prize_amount, phone, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (room["room_id"], uid, player["name"], cartela_no, pattern, prize, player["phone"], now_iso()),
            )
            conn.commit()
            return jsonify(
                {
                    "success": True,
                    "winner": {
                        "room_id": room["room_id"],
                        "winner_name": player["name"],
                        "cartela_no": cartela_no,
                        "winning_pattern": pattern,
                        "prize_amount": prize,
                    },
                }
            )
        finally:
            conn.close()


@app.get("/api/history")
def api_history():
    with DB_LOCK:
        conn = get_conn()
        try:
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT room_id, winner_name, cartela_no, winning_pattern, prize_amount, created_at
                    FROM winners ORDER BY id DESC LIMIT 30
                    """
                ).fetchall()
            ]
            return jsonify({"success": True, "results": rows})
        finally:
            conn.close()


@app.get("/api/manager/overview")
def api_manager_overview():
    if not verify_manager_pin():
        return jsonify({"success": False, "error": "Invalid manager PIN."}), 401

    with DB_LOCK:
        conn = get_conn()
        try:
            room = dict(get_current_room(conn))
            players = [
                dict(r)
                for r in conn.execute(
                    "SELECT uid, name, phone, balance FROM players ORDER BY balance DESC, uid ASC"
                ).fetchall()
            ]
            winners = [
                dict(r)
                for r in conn.execute(
                    "SELECT winner_name, cartela_no, prize_amount, phone, created_at FROM winners ORDER BY id DESC LIMIT 50"
                ).fetchall()
            ]
            deposits_summary = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(amount), 0) AS total FROM deposits"
            ).fetchone()
            total_balance = conn.execute(
                "SELECT COALESCE(SUM(balance), 0) AS total FROM players"
            ).fetchone()["total"]
            winners_count = conn.execute("SELECT COUNT(*) AS cnt FROM winners").fetchone()["cnt"]

            return jsonify(
                {
                    "success": True,
                    "room": room,
                    "players_count": len(players),
                    "deposits_count": int(deposits_summary["cnt"]),
                    "winners_count": int(winners_count),
                    "total_deposits": float(deposits_summary["total"]),
                    "total_balance": float(total_balance),
                    "players": players,
                    "winners": winners,
                }
            )
        finally:
            conn.close()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
