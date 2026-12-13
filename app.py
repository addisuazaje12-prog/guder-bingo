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
BOT_USERNAME = os.environ.get("BOT_USERNAME", "guderbingo_bot").strip().lstrip("@")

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

# 35 numbered targets + priority audience benchmarks
DEFAULT_FINDER_SOURCES = [
    ("#01 Addis Bingo Group", "Telegram Group (21,494)", "High", "Active"),
    ("#02 Bingo Ethiopia N_1", "Telegram Community", "High", "Active"),
    ("#03 Bingobot + Bingo + Bet", "Telegram Channel (13,272)", "High", "Active"),
    ("#04 Ethio Bingo", "Telegram Channel (8,700)", "High", "Active"),
    ("#05 Africa Bingo Channel", "Telegram Channel", "Medium", "Active"),
    ("#06 Melataw Bingo", "Telegram Channel", "Medium", "Active"),
    ("#07 Wana Channel", "Telegram Channel", "Medium", "Active"),
    ("#08 Wana Bingo", "Telegram Channel", "Medium", "Active"),
    ("#09 Shamobingo", "Telegram Channel", "Medium", "Active"),
    ("#10 Odda Bingo", "Telegram Channel", "Medium", "Active"),
    ("#11 National Bingo", "Telegram Channel", "High", "Active"),
    ("#12 DIL Bingo", "Telegram Bot (59,428)", "High", "Active"),
    ("#13 Bingo Habesha", "Telegram Bot", "Medium", "Active"),
    ("#14 Shen Bingo", "Telegram Bot", "Medium", "Active"),
    ("#15 Afro Bingo", "Telegram Bot", "Medium", "Active"),
    ("#16 Flash Bingo", "Telegram Bot", "Medium", "Active"),
    ("#17 Gofere Bingo", "Telegram Bot", "Medium", "Active"),
    ("#18 Hulu Bingo", "Telegram Bot", "Medium", "Active"),
    ("#19 BingoX", "Telegram Bot", "Medium", "Active"),
    ("#20 Ahun Bingo", "Telegram Bot", "Medium", "Active"),
    ("#21 Beteseb Bingo", "Telegram Bot", "Medium", "Active"),
    ("#22 Beya Bingo", "Telegram Bot", "Medium", "Active"),
    ("#23 Beherawi Bingo", "Telegram Bot", "Medium", "Active"),
    ("#24 Vamos Bingo", "Telegram Bot", "Medium", "Active"),
    ("#25 Zare Games", "Telegram Bot", "Low", "Active"),
    ("#26 Habesha Games", "Telegram Bot", "Medium", "Active"),
    ("#27 Hahu Games", "Telegram Bot", "Low", "Active"),
    ("#28 Kana Games", "Telegram Bot", "Low", "Active"),
    ("#29 Habesha Games", "Secondary Gaming Channel", "Low", "Active"),
    ("#30 Habtam Games", "Secondary Gaming Channel", "Low", "Active"),
    ("#31 Jenenu Games", "Secondary Gaming Channel", "Low", "Active"),
    ("#32 Lali Games", "Secondary Gaming Channel", "Low", "Active"),
    ("#33 Jackloot Games", "Secondary Gaming Channel", "Low", "Active"),
    ("#34 Skygames", "Secondary Gaming Channel", "Low", "Active"),
    ("#35 Next Games", "Secondary Gaming Channel", "Low", "Active"),
    ("Hulum Game (Top Audience)", "Telegram Gaming Source (19,664)", "High", "Active"),
    ("Addis Bingo (Top Audience)", "Telegram Channel (5,280)", "High", "Active"),
]

DEFAULT_FINDER_CAMPAIGNS = [
    ("addis_bingo_group", "#01 Addis Bingo Group (21,494)", "https://t.me/guderbingo_bot?start=addis_bingo_group"),
    ("bingo_ethiopia_n1", "#02 Bingo Ethiopia N_1", "https://t.me/guderbingo_bot?start=bingo_ethiopia_n1"),
    ("bingobot_bet", "#03 Bingobot + Bingo + Bet (13,272)", "https://t.me/guderbingo_bot?start=bingobot_bet"),
    ("ethio_bingo", "#04 Ethio Bingo (8,700)", "https://t.me/guderbingo_bot?start=ethio_bingo"),
    ("africa_bingo", "#05 Africa Bingo Channel", "https://t.me/guderbingo_bot?start=africa_bingo"),
    ("melataw_bingo", "#06 Melataw Bingo", "https://t.me/guderbingo_bot?start=melataw_bingo"),
    ("wana_channel", "#07 Wana Channel", "https://t.me/guderbingo_bot?start=wana_channel"),
    ("wana_bingo", "#08 Wana Bingo", "https://t.me/guderbingo_bot?start=wana_bingo"),
    ("shamobingo", "#09 Shamobingo", "https://t.me/guderbingo_bot?start=shamobingo"),
    ("odda_bingo", "#10 Odda Bingo", "https://t.me/guderbingo_bot?start=odda_bingo"),
    ("national_bingo", "#11 National Bingo", "https://t.me/guderbingo_bot?start=national_bingo"),
    ("dil_bingo", "#12 DIL Bingo (59,428)", "https://t.me/guderbingo_bot?start=dil_bingo"),
    ("bingo_habesha", "#13 Bingo Habesha", "https://t.me/guderbingo_bot?start=bingo_habesha"),
    ("shen_bingo", "#14 Shen Bingo", "https://t.me/guderbingo_bot?start=shen_bingo"),
    ("afro_bingo", "#15 Afro Bingo", "https://t.me/guderbingo_bot?start=afro_bingo"),
    ("flash_bingo", "#16 Flash Bingo", "https://t.me/guderbingo_bot?start=flash_bingo"),
    ("gofere_bingo", "#17 Gofere Bingo", "https://t.me/guderbingo_bot?start=gofere_bingo"),
    ("hulu_bingo", "#18 Hulu Bingo", "https://t.me/guderbingo_bot?start=hulu_bingo"),
    ("bingox", "#19 BingoX", "https://t.me/guderbingo_bot?start=bingox"),
    ("ahun_bingo", "#20 Ahun Bingo", "https://t.me/guderbingo_bot?start=ahun_bingo"),
    ("beteseb_bingo", "#21 Beteseb Bingo", "https://t.me/guderbingo_bot?start=beteseb_bingo"),
    ("beya_bingo", "#22 Beya Bingo", "https://t.me/guderbingo_bot?start=beya_bingo"),
    ("beherawi_bingo", "#23 Beherawi Bingo", "https://t.me/guderbingo_bot?start=beherawi_bingo"),
    ("vamos_bingo", "#24 Vamos Bingo", "https://t.me/guderbingo_bot?start=vamos_bingo"),
    ("zare_games", "#25 Zare Games", "https://t.me/guderbingo_bot?start=zare_games"),
    ("habesha_games", "#26 Habesha Games", "https://t.me/guderbingo_bot?start=habesha_games"),
    ("hahu_games", "#27 Hahu Games", "https://t.me/guderbingo_bot?start=hahu_games"),
    ("kana_games", "#28 Kana Games", "https://t.me/guderbingo_bot?start=kana_games"),
    ("habesha_games_ch", "#29 Habesha Games (Channel)", "https://t.me/guderbingo_bot?start=habesha_games_ch"),
    ("habtam_games", "#30 Habtam Games", "https://t.me/guderbingo_bot?start=habtam_games"),
    ("jenenu_games", "#31 Jenenu Games", "https://t.me/guderbingo_bot?start=jenenu_games"),
    ("lali_games", "#32 Lali Games", "https://t.me/guderbingo_bot?start=lali_games"),
    ("jackloot_games", "#33 Jackloot Games", "https://t.me/guderbingo_bot?start=jackloot_games"),
    ("skygames", "#34 Skygames", "https://t.me/guderbingo_bot?start=skygames"),
    ("next_games", "#35 Next Games", "https://t.me/guderbingo_bot?start=next_games"),
    ("hulum_game", "Hulum Game (19,664)", "https://t.me/guderbingo_bot?start=hulum_game"),
    ("addis_bingo", "Addis Bingo (5,280)", "https://t.me/guderbingo_bot?start=addis_bingo"),
]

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


def seed_finder_defaults(conn):
    for name, src_type, audience, status in DEFAULT_FINDER_SOURCES:
        exists = conn.execute(
            "SELECT source_id FROM finder_sources WHERE LOWER(name)=LOWER(?)",
            (name,)
        ).fetchone()
        if not exists:
            conn.execute(
                """INSERT INTO finder_sources(name, source_type, audience_level, status)
                   VALUES(?, ?, ?, ?)""",
                (name, src_type, audience, status)
            )

    for code, title, link in DEFAULT_FINDER_CAMPAIGNS:
        formatted_link = f"https://t.me/{BOT_USERNAME}?start={code}" if BOT_USERNAME else link
        exists = conn.execute(
            "SELECT campaign_id FROM finder_campaigns WHERE campaign_code=?",
            (code,)
        ).fetchone()
        if not exists:
            conn.execute(
                """INSERT INTO finder_campaigns(campaign_code, title, invite_link)
                   VALUES(?, ?, ?)""",
                (code, title, formatted_link)
            )


def classify_repeat_frequency(appearance_count):
    count = int(appearance_count or 1)
    if count >= 3:
        return "Frequently announced"
    if count == 2:
        return "Occasionally announced"
    return "Newly observed"


def sync_finder_repeat_counts(conn, observed_handle):
    clean = str(observed_handle or "").strip()
    if not clean:
        return
    rows = conn.execute(
        """SELECT announcement_id FROM finder_announcements
           WHERE LOWER(observed_handle)=LOWER(?)""",
        (clean,)
    ).fetchall()
    total = len(rows)
    if total <= 0:
        return
    label = classify_repeat_frequency(total)
    is_repeat = 1 if total >= 2 else 0
    conn.execute(
        """UPDATE finder_announcements
           SET appearance_count=?, repeat_frequency=?, is_repeat_winner=?
           WHERE LOWER(observed_handle)=LOWER(?)""",
        (total, label, is_repeat, clean)
    )


def record_finder_event(
    conn,
    event_type,
    campaign_code="",
    referrer_telegram_id="",
    invitee_telegram_id="",
    invitee_name="",
    amount=0.0,
):
    code = re.sub(r"[^A-Za-z0-9_\-]", "", str(campaign_code or "").strip())[:64]
    ref_tid = str(referrer_telegram_id or "").strip()[:40]
    inv_tid = str(invitee_telegram_id or "").strip()[:40]
    inv_name = str(invitee_name or "").strip()[:120]
    amt = round(float(amount or 0.0), 2)

    if not code and not ref_tid and not inv_tid:
        return

    if code:
        camp = conn.execute(
            "SELECT campaign_id FROM finder_campaigns WHERE campaign_code=?",
            (code,)
        ).fetchone()
        if not camp:
            link = f"https://t.me/{BOT_USERNAME}?start={code}" if BOT_USERNAME else f"https://t.me/guderbingo_bot?start={code}"
            conn.execute(
                """INSERT INTO finder_campaigns(campaign_code, title, invite_link)
                   VALUES(?, ?, ?)""",
                (code, code.replace("_", " ").title(), link)
            )

    existing = None
    if inv_tid:
        existing = conn.execute(
            """SELECT * FROM finder_referrals
               WHERE invitee_telegram_id=?
               ORDER BY referral_id DESC LIMIT 1""",
            (inv_tid,)
        ).fetchone()
    elif code and not inv_tid:
        existing = conn.execute(
            """SELECT * FROM finder_referrals
               WHERE campaign_code=? AND invitee_telegram_id=''
               ORDER BY referral_id DESC LIMIT 1""",
            (code,)
        ).fetchone()

    if existing:
        rid = existing["referral_id"]
        next_code = code or existing["campaign_code"] or ""
        next_ref = ref_tid or existing["referrer_telegram_id"] or ""
        next_name = inv_name or existing["invitee_name"] or ""
        clicked = 1 if (existing["clicked"] or event_type in ("CLICK", "START", "REGISTER", "FIRST_DEPOSIT", "FIRST_GAME", "RETURNING")) else 0
        registered = 1 if (existing["registered"] or event_type in ("START", "REGISTER", "FIRST_DEPOSIT", "FIRST_GAME", "RETURNING")) else 0
        first_deposit = 1 if (existing["first_deposit"] or event_type == "FIRST_DEPOSIT") else 0
        first_game = 1 if (existing["first_game"] or event_type == "FIRST_GAME") else 0
        returning_player = 1 if (existing["returning_player"] or event_type == "RETURNING") else 0
        total_dep = round(float(existing["total_deposit_etb"] or 0.0) + (amt if event_type == "FIRST_DEPOSIT" else 0.0), 2)
        games_cnt = int(existing["games_played"] or 0) + (1 if event_type in ("FIRST_GAME", "RETURNING") else 0)
        stage = event_type or existing["stage"]

        conn.execute(
            """UPDATE finder_referrals
               SET campaign_code=?, referrer_telegram_id=?, invitee_name=?,
                   clicked=?, registered=?, first_deposit=?, first_game=?,
                   returning_player=?, total_deposit_etb=?, games_played=?,
                   stage=?, updated_at=CURRENT_TIMESTAMP
               WHERE referral_id=?""",
            (
                next_code, next_ref, next_name,
                clicked, registered, first_deposit, first_game,
                returning_player, total_dep, games_cnt,
                stage, rid
            )
        )
    else:
        clicked = 1 if event_type in ("CLICK", "START", "REGISTER", "FIRST_DEPOSIT", "FIRST_GAME", "RETURNING") else 0
        registered = 1 if event_type in ("START", "REGISTER", "FIRST_DEPOSIT", "FIRST_GAME", "RETURNING") else 0
        first_deposit = 1 if event_type == "FIRST_DEPOSIT" else 0
        first_game = 1 if event_type == "FIRST_GAME" else 0
        returning_player = 1 if event_type == "RETURNING" else 0
        total_dep = amt if event_type == "FIRST_DEPOSIT" else 0.0
        games_cnt = 1 if event_type in ("FIRST_GAME", "RETURNING") else 0

        conn.execute(
            """INSERT INTO finder_referrals(
                   campaign_code, referrer_telegram_id, invitee_telegram_id,
                   invitee_name, clicked, registered, first_deposit,
                   first_game, returning_player, total_deposit_etb,
                   games_played, stage
               ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                code, ref_tid, inv_tid, inv_name,
                clicked, registered, first_deposit, first_game,
                returning_player, total_dep, games_cnt, event_type
            )
        )

    if code:
        conn.execute(
            """UPDATE finder_campaigns
               SET clicks_count = clicks_count + ?,
                   registrations_count = registrations_count + ?,
                   first_deposits_count = first_deposits_count + ?,
                   first_games_count = first_games_count + ?,
                   returning_players_count = returning_players_count + ?
               WHERE campaign_code=?""",
            (
                1 if event_type == "CLICK" else 0,
                1 if event_type in ("START", "REGISTER") else 0,
                1 if event_type == "FIRST_DEPOSIT" else 0,
                1 if event_type == "FIRST_GAME" else 0,
                1 if event_type == "RETURNING" else 0,
                code,
            )
        )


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
                referral_code TEXT NOT NULL DEFAULT '',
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

            """CREATE TABLE IF NOT EXISTS finder_sources (
                source_id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                source_type TEXT NOT NULL DEFAULT 'Telegram Channel / Group',
                audience_level TEXT NOT NULL DEFAULT 'Medium',
                status TEXT NOT NULL DEFAULT 'Active',
                last_seen_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )""",

            """CREATE TABLE IF NOT EXISTS finder_announcements (
                announcement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_name TEXT NOT NULL,
                post_link TEXT NOT NULL DEFAULT '',
                observed_handle TEXT NOT NULL,
                prize_text TEXT NOT NULL DEFAULT '',
                source_mode TEXT NOT NULL DEFAULT 'Text',
                appearance_count INTEGER NOT NULL DEFAULT 1,
                repeat_frequency TEXT NOT NULL DEFAULT 'Newly observed',
                is_repeat_winner INTEGER NOT NULL DEFAULT 0,
                verification_status TEXT NOT NULL DEFAULT 'Observed',
                manager_note TEXT NOT NULL DEFAULT '',
                observed_at TEXT DEFAULT CURRENT_TIMESTAMP,
                reviewed_at TEXT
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
                returning_players_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )""",

            """CREATE TABLE IF NOT EXISTS finder_referrals (
                referral_id INTEGER PRIMARY KEY AUTOINCREMENT,
                campaign_code TEXT NOT NULL DEFAULT '',
                referrer_telegram_id TEXT NOT NULL DEFAULT '',
                invitee_telegram_id TEXT NOT NULL DEFAULT '',
                invitee_name TEXT NOT NULL DEFAULT '',
                clicked INTEGER NOT NULL DEFAULT 0,
                registered INTEGER NOT NULL DEFAULT 0,
                first_deposit INTEGER NOT NULL DEFAULT 0,
                first_game INTEGER NOT NULL DEFAULT 0,
                returning_player INTEGER NOT NULL DEFAULT 0,
                total_deposit_etb REAL NOT NULL DEFAULT 0,
                games_played INTEGER NOT NULL DEFAULT 0,
                stage TEXT NOT NULL DEFAULT 'CLICK',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )""",
        ]

        for sql in statements:
            conn.execute(sql)

        add_column_if_missing(conn, "game_rooms", "prize_amount", "REAL NOT NULL DEFAULT 0")
        add_column_if_missing(conn, "game_results", "prize_amount", "REAL NOT NULL DEFAULT 0")
        add_column_if_missing(conn, "game_results", "winner_phone", "TEXT NOT NULL DEFAULT ''")
        add_column_if_missing(conn, "users", "phone_number", "TEXT NOT NULL DEFAULT ''")
        add_column_if_missing(conn, "users", "referral_code", "TEXT NOT NULL DEFAULT ''")

        seed_finder_defaults(conn)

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
        bot_username=BOT_USERNAME,
        bot_url=f"https://t.me/{BOT_USERNAME}" if BOT_USERNAME else "https://t.me/guderbingo_bot",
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
    user, error = require_user()

    if error:
        return error

    data = request.get_json(silent=True) or {}

    raw_phone = re.sub(r"[\s\-()]", "", str(data.get("phone", "")))
    if not re.fullmatch(r"\+?[0-9]{9,15}", raw_phone):
        return jsonify(
            success=False,
            error="Enter a valid phone number."
        ), 400

    with db_transaction() as conn:
        phone = save_user_phone(conn, user["user_id"], raw_phone, overwrite=True) or raw_phone

    return jsonify(
        success=True,
        phone=phone,
        message="Phone number saved."
    )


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
        phone_number=user.get("phone_number", ""),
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

    user_row = conn.execute(
        "SELECT telegram_id, first_name, username FROM users WHERE user_id=?",
        (user_id,)
    ).fetchone()
    tg_id = str(row_get(user_row, "telegram_id", ""))
    disp_name = row_get(user_row, "first_name") or row_get(user_row, "username") or tg_id

    prev_deposits = conn.execute(
        "SELECT COUNT(*) AS cnt FROM provisional_deposits WHERE user_id=?",
        (user_id,)
    ).fetchone()["cnt"]
    if prev_deposits == 1 and tg_id:
        record_finder_event(
            conn,
            "FIRST_DEPOSIT",
            invitee_telegram_id=tg_id,
            invitee_name=disp_name,
            amount=amount,
        )

    return deposit_id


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
                       first_name=excluded.first_name,
                       username=excluded.username""",
                (
                    telegram_id,
                    str(data.get("first_name", ""))[:100],
                    str(data.get("username", ""))[:100],
                )
            )

            user = conn.execute(
                """SELECT * FROM users
                   WHERE telegram_id=?""",
                (telegram_id,)
            ).fetchone()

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
            error="This transaction reference has already been submitted."
        ), 409

    log.info(
        "Bot deposit immediately credited: telegram_id=%s amount=%s deposit_id=%s",
        telegram_id,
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
        message="Deposit credited immediately. Player can select a cartela and play.",
        message_am="ገንዘቡ ወዲያውኑ ተጨምሯል። ተጫዋቹ ካርቴላ መርጦ መጫወት ይችላል።",
    )


@app.get("/api/deposits/<int:deposit_id>")
def deposit_status(deposit_id):
    user, error = require_user()

    if error:
        return error

    with db_read() as conn:
        row = conn.execute(
            """SELECT deposit_id,amount,payer_reference,status,admin_note,
                      created_at,reviewed_at
               FROM provisional_deposits
               WHERE deposit_id=? AND user_id=?""",
            (deposit_id, user["user_id"])
        ).fetchone()

        balance = balance_for(
            conn,
            user["user_id"]
        )

    if not row:
        return jsonify(
            success=False,
            error="Deposit not found."
        ), 404

    return jsonify(
        success=True,
        status="success",
        deposit=dict(row),
        balance=balance,
    )


# ============================================================
# GAME STATE, CARTELA SELECTION, BINGO CLAIM & HISTORY
# ============================================================

def _current_room_row(conn):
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
    game_engine_once()
    user = authenticated_user()
    now = int(time.time())

    with db_read() as conn:
        room = _current_room_row(conn)
        rid = room["room_id"] if room else 0
        raw_status = row_get(room, "status", "WAITING")
        status = "RUNNING" if raw_status == "PLAYING" else raw_status

        remaining = 0
        if raw_status in ("OPEN", "REGISTRATION"):
            end = row_get(room, "selection_ends_at")
            if end:
                remaining = max(0, int(end) - now)
        elif raw_status == "PREPARATION":
            prep_end = row_get(room, "preparation_ends_at")
            if prep_end:
                remaining = max(0, int(prep_end) - now)
        elif raw_status == "COMPLETED":
            remaining = WINNER_SECONDS

        called_rows = conn.execute(
            """SELECT number FROM called_numbers
               WHERE room_id=? ORDER BY call_id ASC""",
            (rid,)
        ).fetchall()
        called_numbers = [int(r["number"]) for r in called_rows]

        sel_rows = conn.execute(
            """SELECT c.cartela_no, c.user_id, c.numbers_json,
                      u.first_name, u.username
               FROM cartelas c
               JOIN users u ON u.user_id = c.user_id
               WHERE c.room_id=?
               ORDER BY c.cartela_no ASC""",
            (rid,)
        ).fetchall()

        taken_cartelas = [int(r["cartela_no"]) for r in sel_rows]
        taken_set = set(taken_cartelas)
        available_cartelas = [n for n in range(1, MAX_CARTELAS + 1) if n not in taken_set]

        selections = []
        my_cartela = None
        for r in sel_rows:
            try:
                matrix = json.loads(r["numbers_json"])
            except Exception:
                matrix = generate_cartela(rid, r["cartela_no"])
            item = {
                "cartela_no": int(r["cartela_no"]),
                "cartela_number": int(r["cartela_no"]),
                "first_name": r["first_name"] or "",
                "username": r["username"] or "",
                "numbers": matrix,
                "numbers_json": r["numbers_json"],
            }
            selections.append(item)
            if user and int(r["user_id"]) == int(user["user_id"]):
                my_cartela = {
                    "cartela_no": int(r["cartela_no"]),
                    "numbers": matrix,
                    "numbers_json": r["numbers_json"],
                }

        winner_rows = conn.execute(
            """SELECT gr.room_id, gr.cartela_no, gr.winning_pattern,
                      gr.prize_amount, gr.winner_phone, gr.created_at,
                      u.first_name, u.username, u.phone_number
               FROM game_results gr
               JOIN users u ON u.user_id = gr.user_id
               ORDER BY gr.result_id DESC LIMIT 10"""
        ).fetchall()

        winners = []
        for w in winner_rows:
            w_name = (w["first_name"] or w["username"] or "Player").strip()
            winners.append({
                "room_id": int(w["room_id"]),
                "winner_name": w_name,
                "winner": w_name,
                "cartela_no": int(w["cartela_no"]),
                "cartela": int(w["cartela_no"]),
                "winning_pattern": w["winning_pattern"],
                "prize_amount": round(float(w["prize_amount"] or 0), 2),
                "winner_phone": w["winner_phone"] or w["phone_number"] or "",
                "created_at": w["created_at"],
                "date": w["created_at"],
            })

        players_count = len({int(r["user_id"]) for r in sel_rows})
        derash = round(players_count * CARTELA_STAKE * PRIZE_RATE, 2)
        bal = balance_for(conn, user["user_id"]) if user else 0.0

        room_dict = dict(room) if room else {}
        if winners and int(winners[0]["room_id"]) == int(rid):
            room_dict["winner_name"] = winners[0]["winner_name"]
            room_dict["winner_cartela"] = winners[0]["cartela_no"]

        return jsonify(
            success=True,
            status="success",
            room_id=rid,
            game_id=rid,
            game_status=status,
            raw_status=raw_status,
            remaining_seconds=remaining,
            called_numbers=called_numbers,
            called_count=len(called_numbers),
            taken_cartelas=taken_cartelas,
            available_cartelas=available_cartelas,
            selections=selections,
            cartela=my_cartela,
            winners=winners,
            room=room_dict,
            players_count=players_count,
            stake=CARTELA_STAKE,
            derash=derash,
            balance=bal,
        )


@app.post("/api/cartela/select")
def select_cartela():
    user, error = require_user()
    if error:
        return error

    data = request.get_json(silent=True) or {}
    raw_no = data.get("cartela_no", data.get("cartela_number"))
    try:
        cartela_no = int(raw_no)
    except (TypeError, ValueError):
        return jsonify(
            success=False,
            error="Choose a valid cartela number between 1 and 800.",
            error_am="ከ1 እስከ 800 ያለ ትክክለኛ የካርቴላ ቁጥር ይምረጡ።",
        ), 400

    if not (1 <= cartela_no <= MAX_CARTELAS):
        return jsonify(
            success=False,
            error="Cartela number must be between 1 and 800.",
            error_am="የካርቴላ ቁጥር ከ1 እስከ 800 መሆን አለበት።",
        ), 400

    with db_transaction() as conn:
        room = _current_room_row(conn)
        if not room or row_get(room, "status") not in ("OPEN", "REGISTRATION"):
            return jsonify(
                success=False,
                error="Cartela selection is closed for this round.",
                error_am="የዚህ ዙር የካርቴላ ምርጫ ተዘግቷል።",
            ), 400

        rid = int(room["room_id"])
        existing_user_card = conn.execute(
            "SELECT cartela_no FROM cartelas WHERE room_id=? AND user_id=?",
            (rid, user["user_id"])
        ).fetchone()
        if existing_user_card:
            return jsonify(
                success=False,
                error=f"You already selected Cartela #{existing_user_card['cartela_no']} in this round.",
                error_am=f"በዚህ ዙር አስቀድመው ካርቴላ #{existing_user_card['cartela_no']} መርጠዋል።",
            ), 409

        bal = balance_for(conn, user["user_id"])
        if bal < CARTELA_STAKE:
            return jsonify(
                success=False,
                error=f"Insufficient balance. You need at least {CARTELA_STAKE:.0f} ETB.",
                error_am=f"በቂ ሂሳብ የለዎትም። ቢያንስ {CARTELA_STAKE:.0f} ብር ያስፈልጋል።",
            ), 400

        matrix = generate_cartela(rid, cartela_no)
        try:
            conn.execute(
                """INSERT INTO cartelas(room_id, cartela_no, user_id, numbers_json)
                   VALUES(?, ?, ?, ?)""",
                (rid, cartela_no, user["user_id"], json.dumps(matrix))
            )
        except sqlite3.IntegrityError:
            return jsonify(
                success=False,
                error=f"Cartela #{cartela_no} is already taken.",
                error_am=f"ካርቴላ #{cartela_no} ተይዟል።",
            ), 409

        add_ledger_entry(
            conn,
            user["user_id"],
            -CARTELA_STAKE,
            "CARTELA_STAKE",
            f"room_{rid}_card_{cartela_no}_u_{user['user_id']}"
        )

        total_games = conn.execute(
            "SELECT COUNT(DISTINCT room_id) AS cnt FROM cartelas WHERE user_id=?",
            (user["user_id"],)
        ).fetchone()["cnt"]
        tg_id = str(user.get("telegram_id", ""))
        disp_name = user.get("first_name") or user.get("username") or tg_id
        if tg_id:
            if total_games == 1:
                record_finder_event(conn, "FIRST_GAME", invitee_telegram_id=tg_id, invitee_name=disp_name)
            elif total_games > 1:
                record_finder_event(conn, "RETURNING", invitee_telegram_id=tg_id, invitee_name=disp_name)

        new_bal = balance_for(conn, user["user_id"])

    return jsonify(
        success=True,
        status="success",
        room_id=rid,
        cartela_no=cartela_no,
        balance=new_bal,
        message=f"Cartela #{cartela_no} selected ({CARTELA_STAKE:.0f} ETB).",
        message_am=f"ካርቴላ #{cartela_no} ተመርጧል ({CARTELA_STAKE:.0f} ብር)።",
    )


@app.post("/api/game/claim")
def claim_bingo():
    user, error = require_user()
    if error:
        return error

    with db_transaction() as conn:
        room = _current_room_row(conn)
        if not room:
            return jsonify(success=False, error="No active game room."), 400

        rid = int(room["room_id"])
        status = row_get(room, "status")
        if status == "COMPLETED":
            existing_win = conn.execute(
                "SELECT * FROM game_results WHERE room_id=?",
                (rid,)
            ).fetchone()
            if existing_win and int(existing_win["user_id"]) == int(user["user_id"]):
                return jsonify(
                    success=True,
                    winner=user.get("first_name") or user.get("username") or "Winner",
                    cartela_no=int(existing_win["cartela_no"]),
                    prize_amount=round(float(existing_win["prize_amount"] or 0), 2),
                    message="BINGO verified! Prize credited to your wallet.",
                )
            return jsonify(
                success=False,
                error="This round has already ended.",
                error_am="ይህ ዙር ተጠናቋል።",
            ), 400

        if status not in ("PLAYING", "RUNNING"):
            return jsonify(
                success=False,
                error="BINGO can only be claimed while numbers are being called.",
                error_am="ቢንጎ መጠየቅ የሚቻለው ቁጥሮች በሚጠሩበት ጊዜ ብቻ ነው።",
            ), 400

        card_row = conn.execute(
            "SELECT cartela_no, numbers_json FROM cartelas WHERE room_id=? AND user_id=?",
            (rid, user["user_id"])
        ).fetchone()
        if not card_row:
            return jsonify(
                success=False,
                error="You do not have a cartela in this round.",
                error_am="በዚህ ዙር ካርቴላ የለዎትም።",
            ), 400

        called_rows = conn.execute(
            "SELECT number FROM called_numbers WHERE room_id=?",
            (rid,)
        ).fetchall()
        called_nums = [int(r["number"]) for r in called_rows]

        try:
            matrix = json.loads(card_row["numbers_json"])
        except Exception:
            matrix = generate_cartela(rid, card_row["cartela_no"])

        patterns = winning_patterns(matrix, called_nums)
        if not patterns:
            return jsonify(
                success=False,
                error="No complete winning line found on your cartela yet.",
                error_am="በካርቴላዎ ላይ እስካሁን የተሟላ አሸናፊ መስመር አልተገኘም።",
            ), 400

        prize = room_pot_prize(conn, rid)
        cartela_no = int(card_row["cartela_no"])
        pattern_label = ", ".join(patterns)
        winner_phone = user.get("phone_number") or ""

        try:
            conn.execute(
                """INSERT INTO game_results(
                       room_id, user_id, cartela_no, winning_pattern, prize_amount, winner_phone
                   ) VALUES(?, ?, ?, ?, ?, ?)""",
                (rid, user["user_id"], cartela_no, pattern_label, prize, winner_phone)
            )
        except sqlite3.IntegrityError:
            return jsonify(
                success=False,
                error="Another player already claimed BINGO in this round.",
                error_am="በዚህ ዙር ሌላ ተጫዋች ቢንጎ አሸንፏል።",
            ), 409

        conn.execute(
            """UPDATE game_rooms
               SET status='COMPLETED',
                   winner_user_id=?,
                   winner_cartela=?,
                   prize_amount=?,
                   completed_at=CURRENT_TIMESTAMP
               WHERE room_id=?""",
            (user["user_id"], cartela_no, prize, rid)
        )

        if prize > 0:
            add_ledger_entry(
                conn,
                user["user_id"],
                prize,
                "GAME_PRIZE",
                f"room_{rid}_win_u_{user['user_id']}"
            )

        new_bal = balance_for(conn, user["user_id"])
        winner_name = (user.get("first_name") or user.get("username") or "Player").strip()

    return jsonify(
        success=True,
        status="success",
        room_id=rid,
        winner=winner_name,
        winner_name=winner_name,
        cartela_no=cartela_no,
        winning_pattern=pattern_label,
        prize_amount=prize,
        balance=new_bal,
        message=f"BINGO! You won {prize:.2f} ETB.",
        message_am=f"ቢንጎ! {prize:.2f} ብር አሸንፈዋል።",
    )


@app.get("/api/game/history")
def game_history():
    with db_read() as conn:
        rows = conn.execute(
            """SELECT gr.result_id, gr.room_id, gr.cartela_no, gr.winning_pattern,
                      gr.prize_amount, gr.winner_phone, gr.created_at,
                      u.first_name, u.username, u.phone_number
               FROM game_results gr
               JOIN users u ON u.user_id = gr.user_id
               ORDER BY gr.result_id DESC LIMIT 100"""
        ).fetchall()

    winners = []
    for idx, r in enumerate(rows, start=1):
        w_name = (r["first_name"] or r["username"] or "Player").strip()
        winners.append({
            "no": idx,
            "room_id": int(r["room_id"]),
            "session": int(r["room_id"]),
            "winner_name": w_name,
            "winner": w_name,
            "phone": r["winner_phone"] or r["phone_number"] or "",
            "cartela_no": int(r["cartela_no"]),
            "prize_amount": round(float(r["prize_amount"] or 0), 2),
            "winning_pattern": r["winning_pattern"],
            "created_at": r["created_at"],
            "date": r["created_at"],
        })

    return jsonify(
        success=True,
        status="success",
        winners=winners,
        history=winners,
    )


# ============================================================
# AI PLAYER FINDER ENDPOINTS (PUBLIC SOURCES, WINNERS & REFERRALS)
# ============================================================

def _build_finder_payload(conn):
    sources = [dict(r) for r in conn.execute(
        """SELECT source_id, name, source_type, audience_level, status, last_seen_at, created_at
           FROM finder_sources ORDER BY source_id ASC"""
    ).fetchall()]

    announcements = [dict(r) for r in conn.execute(
        """SELECT announcement_id, source_name, post_link, observed_handle, prize_text,
                  source_mode, appearance_count, repeat_frequency, is_repeat_winner,
                  verification_status, manager_note, observed_at, reviewed_at
           FROM finder_announcements ORDER BY announcement_id DESC LIMIT 200"""
    ).fetchall()]

    campaigns = [dict(r) for r in conn.execute(
        """SELECT campaign_id, campaign_code, title, invite_link, clicks_count,
                  registrations_count, first_deposits_count, first_games_count,
                  returning_players_count, created_at
           FROM finder_campaigns ORDER BY campaign_id ASC"""
    ).fetchall()]

    referrals = [dict(r) for r in conn.execute(
        """SELECT referral_id, campaign_code, referrer_telegram_id, invitee_telegram_id,
                  invitee_name, clicked, registered, first_deposit, first_game,
                  returning_player, total_deposit_etb, games_played, stage,
                  created_at, updated_at
           FROM finder_referrals ORDER BY referral_id DESC LIMIT 200"""
    ).fetchall()]

    repeat_winners = [a for a in announcements if int(a.get("is_repeat_winner") or 0) == 1 or int(a.get("appearance_count") or 1) >= 2]

    total_clicks = sum(int(c.get("clicks_count") or 0) for c in campaigns) + sum(1 for r in referrals if int(r.get("clicked") or 0))
    total_regs = sum(int(c.get("registrations_count") or 0) for c in campaigns) + sum(1 for r in referrals if int(r.get("registered") or 0))
    first_time_players = sum(int(c.get("first_games_count") or 0) for c in campaigns) + sum(1 for r in referrals if int(r.get("first_game") or 0))
    returning_players = sum(int(c.get("returning_players_count") or 0) for c in campaigns) + sum(1 for r in referrals if int(r.get("returning_player") or 0))

    summary = {
        "sources_count": len(sources),
        "public_winners_count": len(announcements),
        "repeat_winners_count": len(repeat_winners),
        "campaigns_count": len(campaigns),
        "invitations_sent": total_clicks,
        "new_registrations": total_regs,
        "first_time_players": first_time_players,
        "returning_players": returning_players,
    }

    return {
        "summary": summary,
        "sources": sources,
        "announcements": announcements,
        "repeat_winners": repeat_winners,
        "campaigns": campaigns,
        "referrals": referrals,
    }


@app.get("/api/finder/overview")
def finder_overview():
    ok, err = require_manager()
    if not ok:
        return err

    with db_read() as conn:
        payload = _build_finder_payload(conn)

    return jsonify(success=True, status="success", **payload)


@app.post("/api/finder/sources")
def finder_add_source():
    ok, err = require_manager()
    if not ok:
        return err

    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()[:120]
    src_type = str(data.get("source_type", "Telegram Channel / Group")).strip()[:80]
    audience = str(data.get("audience_level", "Medium")).strip()[:40]
    status = str(data.get("status", "Active")).strip()[:40]

    if not name:
        return jsonify(success=False, error="Source name is required."), 400

    with db_transaction() as conn:
        existing = conn.execute(
            "SELECT source_id FROM finder_sources WHERE LOWER(name)=LOWER(?)",
            (name,)
        ).fetchone()
        if existing:
            conn.execute(
                """UPDATE finder_sources
                   SET source_type=?, audience_level=?, status=?, last_seen_at=CURRENT_TIMESTAMP
                   WHERE source_id=?""",
                (src_type, audience, status, existing["source_id"])
            )
            sid = existing["source_id"]
        else:
            cur = conn.execute(
                """INSERT INTO finder_sources(name, source_type, audience_level, status, last_seen_at)
                   VALUES(?, ?, ?, ?, CURRENT_TIMESTAMP)""",
                (name, src_type, audience, status)
            )
            sid = cur.lastrowid

    return jsonify(success=True, status="success", source_id=sid, message="Source saved.")


@app.post("/api/finder/announcements")
def finder_add_announcement():
    ok, err = require_manager()
    if not ok:
        return err

    data = request.get_json(silent=True) or {}
    source_name = str(data.get("source_name", "#01 Addis Bingo Group")).strip()[:120] or "Public Source"
    post_link = str(data.get("post_link", "")).strip()[:300]
    observed_handle = str(data.get("observed_handle", "")).strip()[:120]
    prize_text = str(data.get("prize_text", "")).strip()[:160]
    source_mode = str(data.get("source_mode", "Text")).strip()[:40] or "Text"
    manager_note = str(data.get("manager_note", "")).strip()[:240]

    if not observed_handle:
        return jsonify(success=False, error="Observed player username or handle is required."), 400

    with db_transaction() as conn:
        cur = conn.execute(
            """INSERT INTO finder_announcements(
                   source_name, post_link, observed_handle, prize_text, source_mode, manager_note
               ) VALUES(?, ?, ?, ?, ?, ?)""",
            (source_name, post_link, observed_handle, prize_text, source_mode, manager_note)
        )
        ann_id = cur.lastrowid
        sync_finder_repeat_counts(conn, observed_handle)

        src = conn.execute(
            "SELECT source_id FROM finder_sources WHERE LOWER(name)=LOWER(?)",
            (source_name,)
        ).fetchone()
        if src:
            conn.execute(
                "UPDATE finder_sources SET last_seen_at=CURRENT_TIMESTAMP WHERE source_id=?",
                (src["source_id"],)
            )

        row = conn.execute(
            "SELECT * FROM finder_announcements WHERE announcement_id=?",
            (ann_id,)
        ).fetchone()

    return jsonify(success=True, status="success", announcement=dict(row))


@app.post("/api/finder/announcements/<int:ann_id>/review")
def finder_review_announcement(ann_id):
    ok, err = require_manager()
    if not ok:
        return err

    data = request.get_json(silent=True) or {}
    action = str(data.get("action", "verify")).strip().lower()
    corrected_handle = str(data.get("observed_handle", "")).strip()[:120]
    corrected_prize = str(data.get("prize_text", "")).strip()[:160]
    note = str(data.get("manager_note", "")).strip()[:240]

    status_map = {
        "verify": "Verified",
        "verified": "Verified",
        "flag": "Flagged / Duplicate",
        "flagged": "Flagged / Duplicate",
        "corrected": "OCR Corrected",
        "correct": "OCR Corrected",
    }
    new_status = status_map.get(action, "Verified")

    with db_transaction() as conn:
        row = conn.execute(
            "SELECT * FROM finder_announcements WHERE announcement_id=?",
            (ann_id,)
        ).fetchone()
        if not row:
            return jsonify(success=False, error="Announcement not found."), 404

        old_handle = row["observed_handle"]
        final_handle = corrected_handle or old_handle
        final_prize = corrected_prize if corrected_prize else row["prize_text"]
        final_note = note if note else row["manager_note"]

        conn.execute(
            """UPDATE finder_announcements
               SET observed_handle=?, prize_text=?, verification_status=?,
                   manager_note=?, reviewed_at=CURRENT_TIMESTAMP
               WHERE announcement_id=?""",
            (final_handle, final_prize, new_status, final_note, ann_id)
        )
        sync_finder_repeat_counts(conn, old_handle)
        if final_handle.lower() != old_handle.lower():
            sync_finder_repeat_counts(conn, final_handle)

        updated = conn.execute(
            "SELECT * FROM finder_announcements WHERE announcement_id=?",
            (ann_id,)
        ).fetchone()

    return jsonify(success=True, status="success", announcement=dict(updated))


@app.post("/api/finder/campaigns")
def finder_create_campaign():
    ok, err = require_manager()
    if not ok:
        return err

    data = request.get_json(silent=True) or {}
    code = re.sub(r"[^A-Za-z0-9_\-]", "", str(data.get("campaign_code", "")).strip())[:64]
    title = str(data.get("title", "")).strip()[:120]

    if not code:
        return jsonify(success=False, error="Campaign code is required."), 400

    clean_title = title or code.replace("_", " ").title()
    link = f"https://t.me/{BOT_USERNAME}?start={code}" if BOT_USERNAME else f"https://t.me/guderbingo_bot?start={code}"

    with db_transaction() as conn:
        existing = conn.execute(
            "SELECT campaign_id FROM finder_campaigns WHERE campaign_code=?",
            (code,)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE finder_campaigns SET title=?, invite_link=? WHERE campaign_id=?",
                (clean_title, link, existing["campaign_id"])
            )
            cid = existing["campaign_id"]
        else:
            cur = conn.execute(
                """INSERT INTO finder_campaigns(campaign_code, title, invite_link)
                   VALUES(?, ?, ?)""",
                (code, clean_title, link)
            )
            cid = cur.lastrowid

        row = conn.execute(
            "SELECT * FROM finder_campaigns WHERE campaign_id=?",
            (cid,)
        ).fetchone()

    return jsonify(success=True, status="success", campaign=dict(row))


@app.post("/api/finder/track")
def finder_track_event():
    bot_secret = request.headers.get("X-Bot-Secret", "")
    is_bot = bool(BOT_API_SECRET and hmac.compare_digest(bot_secret, BOT_API_SECRET))

    user = None
    if not is_bot:
        user, error = require_user()
        if error:
            return error

    data = request.get_json(silent=True) or {}
    event_type = str(data.get("event_type", "CLICK")).strip().upper()
    if event_type not in ("CLICK", "START", "REGISTER", "FIRST_DEPOSIT", "FIRST_GAME", "RETURNING"):
        event_type = "START"

    payload_code = str(data.get("campaign_code", "") or data.get("start_param", "")).strip()
    ref_tid = str(data.get("referrer_telegram_id", "")).strip()
    campaign_code = payload_code

    if payload_code.lower().startswith("ref_") and not ref_tid:
        ref_tid = re.sub(r"[^0-9]", "", payload_code[4:])
        if not campaign_code:
            campaign_code = "player_referral"

    inv_tid = str(data.get("invitee_telegram_id", "") or data.get("user_id", "") or (user["telegram_id"] if user else "")).strip()
    inv_name = str(data.get("invitee_name", "") or data.get("first_name", "") or data.get("username", "") or (user.get("first_name") if user else "") or "").strip()
    amt = data.get("amount", 0.0)

    with db_transaction() as conn:
        record_finder_event(
            conn,
            event_type=event_type,
            campaign_code=campaign_code,
            referrer_telegram_id=ref_tid,
            invitee_telegram_id=inv_tid,
            invitee_name=inv_name,
            amount=amt,
        )

    return jsonify(success=True, status="success", event_type=event_type, campaign_code=campaign_code)


# ============================================================
# MANAGER OVERVIEW & DEPOSIT REVIEW
# ============================================================

@app.get("/api/manager/overview")
def manager_overview():
    ok, err = require_manager()
    if not ok:
        return err

    with db_read() as conn:
        players_count = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        deposits_row = conn.execute(
            """SELECT COUNT(*) AS cnt, COALESCE(SUM(amount), 0) AS total
               FROM provisional_deposits"""
        ).fetchone()
        winners_count = conn.execute("SELECT COUNT(*) AS n FROM game_results").fetchone()["n"]
        total_balance = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS total FROM ledger_transactions"
        ).fetchone()["total"]

        room = _current_room_row(conn)
        rid = int(room["room_id"]) if room else 0
        raw_status = row_get(room, "status", "WAITING")
        game_status = "RUNNING" if raw_status == "PLAYING" else raw_status

        called_rows = conn.execute(
            "SELECT number FROM called_numbers WHERE room_id=? ORDER BY call_id ASC",
            (rid,)
        ).fetchall()
        called_numbers = [int(r["number"]) for r in called_rows]

        sel_count = conn.execute(
            "SELECT COUNT(*) AS n FROM cartelas WHERE room_id=?",
            (rid,)
        ).fetchone()["n"]

        players = [dict(r) for r in conn.execute(
            """SELECT u.user_id, u.telegram_id, u.first_name, u.username, u.phone_number,
                      COALESCE((SELECT SUM(amount) FROM ledger_transactions l WHERE l.user_id = u.user_id), 0) AS balance
               FROM users u ORDER BY u.user_id DESC LIMIT 100"""
        ).fetchall()]

        deposits = [dict(r) for r in conn.execute(
            """SELECT d.deposit_id, d.user_id, d.amount, d.payer_reference, d.status,
                      d.admin_note, d.created_at, d.reviewed_at,
                      u.first_name, u.username, u.telegram_id
               FROM provisional_deposits d
               LEFT JOIN users u ON u.user_id = d.user_id
               ORDER BY d.deposit_id DESC LIMIT 100"""
        ).fetchall()]

        winners_rows = conn.execute(
            """SELECT gr.result_id, gr.room_id, gr.cartela_no, gr.winning_pattern,
                      gr.prize_amount, gr.winner_phone, gr.created_at,
                      u.first_name, u.username, u.phone_number
               FROM game_results gr
               LEFT JOIN users u ON u.user_id = gr.user_id
               ORDER BY gr.result_id DESC LIMIT 100"""
        ).fetchall()

        winners = []
        for idx, w in enumerate(winners_rows, start=1):
            w_name = (w["first_name"] or w["username"] or "Player").strip()
            winners.append({
                "no": idx,
                "winner_name": w_name,
                "phone": w["winner_phone"] or w["phone_number"] or "",
                "session": int(w["room_id"]),
                "cartela_no": int(w["cartela_no"]),
                "prize_amount": round(float(w["prize_amount"] or 0), 2),
                "date": w["created_at"],
            })

        rooms_rows = conn.execute(
            "SELECT * FROM game_rooms ORDER BY room_id DESC LIMIT 50"
        ).fetchall()
        rooms = []
        for rm in rooms_rows:
            r_id = int(rm["room_id"])
            s_cnt = conn.execute("SELECT COUNT(*) AS n FROM cartelas WHERE room_id=?", (r_id,)).fetchone()["n"]
            c_cnt = conn.execute("SELECT COUNT(*) AS n FROM called_numbers WHERE room_id=?", (r_id,)).fetchone()["n"]
            rooms.append({
                "room_id": r_id,
                "status": rm["status"],
                "selections_count": int(s_cnt),
                "called_count": int(c_cnt),
                "created_at": rm["created_at"],
            })

        txns = [dict(r) for r in conn.execute(
            """SELECT l.txn_id, l.user_id, l.amount, l.txn_type, l.reference_id, l.created_at,
                      u.first_name, u.username, u.telegram_id
               FROM ledger_transactions l
               LEFT JOIN users u ON u.user_id = l.user_id
               ORDER BY l.created_at DESC LIMIT 100"""
        ).fetchall()]

        finder = _build_finder_payload(conn)

    return jsonify(
        success=True,
        status="success",
        players=int(players_count),
        players_count=int(players_count),
        deposit_count=int(deposits_row["cnt"] or 0),
        deposits_count=int(deposits_row["cnt"] or 0),
        winners_count=int(winners_count),
        total_deposits=round(float(deposits_row["total"] or 0), 2),
        total_balance=round(float(total_balance or 0), 2),
        current_room=rid,
        game_status=game_status,
        live_game={
            "room_id": rid,
            "status": game_status,
            "selections": int(sel_count),
            "called_numbers": called_numbers,
        },
        players_list=players,
        deposits=deposits,
        winners=winners,
        rooms=rooms,
        transactions=txns,
        system={
            "app_env": APP_ENV,
            "payment_phone": PAYMENT_PHONE,
            "cartela_stake": CARTELA_STAKE,
            "prize_rate": PRIZE_RATE,
            "db_path": os.path.basename(DB_PATH),
        },
        finder=finder,
    )


@app.post("/api/manager/deposit/<int:deposit_id>/<action>")
def manager_review_deposit(deposit_id, action):
    ok, err = require_manager()
    if not ok:
        return err

    act = str(action or "").strip().lower()
    if act not in ("verify", "reject"):
        return jsonify(success=False, error="Invalid action."), 400

    data = request.get_json(silent=True) or {}
    note = str(data.get("note", "")).strip()[:200]

    with db_transaction() as conn:
        dep = conn.execute(
            "SELECT * FROM provisional_deposits WHERE deposit_id=?",
            (deposit_id,)
        ).fetchone()
        if not dep:
            return jsonify(success=False, error="Deposit not found."), 404

        new_status = "VERIFIED" if act == "verify" else "REJECTED"
        conn.execute(
            """UPDATE provisional_deposits
               SET status=?, admin_note=?, reviewed_at=CURRENT_TIMESTAMP
               WHERE deposit_id=?""",
            (new_status, note or f"Reviewed ({act})", deposit_id)
        )

    return jsonify(
        success=True,
        status="success",
        deposit_id=deposit_id,
        deposit_status=new_status,
    )


if __name__ == "__main__":
    start_game_engine()
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
