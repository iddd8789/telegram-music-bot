#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MelodyBot — منصة موسيقى كاملة جوه تليجرام (ملف واحد كامل)
════════════════════════════════════════════════════════════
شغّله بالأمر:  python bot.py

قبل التشغيل:
1) توكن من @BotFather (من ملف .env أو من متغير بيئة BOT_TOKEN)
2) ثبّت المكتبات:
   pip install -U "python-telegram-bot>=21" requests yt-dlp youtube-search
   (ولازم ffmpeg متثبت على الجهاز عشان الصوت)
3) (اختياري) حط رقم تليجرام بتاعك في .env كده:
   ADMIN_IDS = "123456789"
"""

import os
import re
import io
import glob
import html
import json
import time
import uuid
import random
import sqlite3
import logging
import asyncio
import tempfile
import threading
import traceback
from datetime import datetime, date
from pathlib import Path

import requests
import yt_dlp
from youtube_search import YoutubeSearch

from telegram import (
    Update,
    Bot as _Bot,
    InlineKeyboardButton as _BaseInlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.error import BadRequest as _BadRequest
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)


# ══════════════════════════════════════════════════════
# ⚙️  إعدادات البوت
# ══════════════════════════════════════════════════════
APP_DIR = Path(__file__).resolve().parent
DB_PATH = os.getenv("MELODYBOT_DB") or str(APP_DIR / "melodybot.db")

# التوكن الاحتياطي (لو مفيش .env ولا متغير بيئة)
DEFAULT_TOKEN = ""


def _read_env_files():
    """بيقرا .env جنب الملف أو في فولدر التشغيل."""
    data = {}
    for p in (APP_DIR / ".env", Path.cwd() / ".env"):
        try:
            if not p.is_file():
                continue
            for line in p.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'").strip()
                if k and v and k not in data:
                    data[k] = v
        except Exception:
            continue
    return data


_ENV_FILE = _read_env_files()


def cfg(name, default=""):
    v = (os.getenv(name) or "").strip()
    if v:
        return v
    return _ENV_FILE.get(name, default)


BOT_TOKEN = cfg("BOT_TOKEN") or cfg("TOKEN") or DEFAULT_TOKEN


def _parse_ids(raw):
    out = []
    for part in re.split(r"[,\s;]+", raw or ""):
        part = part.strip().lstrip("@")
        if re.fullmatch(r"-?\d{5,20}", part):
            out.append(int(part))
    return out


ADMIN_IDS = set(_parse_ids(cfg("ADMIN_IDS")))

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("melodybot")
try:
    _fh = logging.FileHandler(str(APP_DIR / "melodybot.log"), encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
    logger.addHandler(_fh)
except Exception:
    pass


# ══════════════════════════════════════════════════════
# 🎨 أزرار ملوّنة + ملصقات مميزة (Custom Emoji)
# ══════════════════════════════════════════════════════
class InlineKeyboardButton(_BaseInlineKeyboardButton):
    def __init__(self, *args, style=None, icon_custom_emoji_id=None, **kwargs):
        api_kwargs = dict(kwargs.pop("api_kwargs", None) or {})
        if style is not None:
            api_kwargs["style"] = style
        if icon_custom_emoji_id is not None:
            api_kwargs["icon_custom_emoji_id"] = icon_custom_emoji_id
        super().__init__(*args, api_kwargs=api_kwargs, **kwargs)


FIRE_EFFECT = "5104841245755180586"
WORKING_EMOJI = "5429122009726485671"

EMOJI_POOL = {
    "id":     "5397916757333654639",
    "user":   "5976310790381115423",
    "link":   "5976694588658686266",
    "star":   WORKING_EMOJI,
    "crown":  "5942801442652820939",
    "fire":   FIRE_EFFECT,
    "check":  "5805233236435015267",
    "arrow":  "5807721719011482122",
    "bell":   "5780782082108167841",
    "gear":   "5260687119092817530",
}


def te(key: str, glyph: str = "•") -> str:
    """يرجّع تاج ملصق مميز (custom emoji). لازم parse_mode="HTML"."""
    eid = EMOJI_POOL.get(key, key)
    return f'<tg-emoji emoji-id="{eid}">{glyph}</tg-emoji>'


# ══════════════════════════════════════════════════════
# 🛡️ حماية من Entity_text_invalid لو الـ custom emoji ID غير صالح
# ══════════════════════════════════════════════════════
def _strip_tg_emoji(text):
    if not text:
        return text
    return re.sub(r'<tg-emoji[^>]*>(.*?)</tg-emoji>', r'\1', text, flags=re.DOTALL)


def _strip_all_html(text):
    if not text:
        return text
    return html.unescape(re.sub(r'<[^>]+>', '', text))


def _is_entity_error(e: Exception) -> bool:
    s = str(e)
    return "Entity_text_invalid" in s or "can't parse entities" in s.lower()


def _make_safe(orig_method, text_kw):
    async def _safe(self, *args, **kwargs):
        try:
            return await orig_method(self, *args, **kwargs)
        except _BadRequest as e:
            if not _is_entity_error(e):
                raise
            original = kwargs.get(text_kw)
            if not original:
                raise
            kwargs[text_kw] = _strip_tg_emoji(original)
            try:
                return await orig_method(self, *args, **kwargs)
            except _BadRequest as e2:
                if not _is_entity_error(e2):
                    raise
                kwargs[text_kw] = _strip_all_html(original)
                kwargs["parse_mode"] = None
                return await orig_method(self, *args, **kwargs)
    _safe.__name__ = getattr(orig_method, "__name__", "_safe")
    return _safe


_Bot.send_message = _make_safe(_Bot.send_message, "text")
_Bot.send_photo = _make_safe(_Bot.send_photo, "caption")
_Bot.edit_message_text = _make_safe(_Bot.edit_message_text, "text")
_Bot.edit_message_caption = _make_safe(_Bot.edit_message_caption, "caption")


# ── إعدادات عامة ────────────────────────────────────────
SONG_TRIGGERS = ("بحث", "يوت", "تشغيل")

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # حد تليجرام لرفع البوتات

HR = "┈┈┈┈┈┈┈┈┈┈┈┈┈┈"
BRAND_TEXT = "BY MOT7ARSH MUSIC"

class _YdlLogger:
    """بيحوّل رسايل yt-dlp للوج بتاعنا (quiet=True بيخفيها من الشاشة)."""
    def debug(self, msg):
        pass

    def warning(self, msg):
        logger.warning("yt-dlp: %s", msg)

    def error(self, msg):
        logger.error("yt-dlp: %s", msg)


YT_COMMON_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "retries": 10,
    "fragment_retries": 10,
    "socket_timeout": 30,
    # تقطيع التحميل لأجزاء بيساعد على تخطي الـ throttling بتاع يوتيوب (أسرع)
    "http_chunk_size": 10 * 1024 * 1024,
    # بيقلل فرص الـ 403 من خلال تغيير الـ client
    "extractor_args": {"youtube": {"player_client": ["android", "web"]}},
    "logger": _YdlLogger(),
}

# ── ملف cookies (اختياري): بيخلّي يوتيوب يعامل الطلب كأنه من حساب مسجل ──
_COOKIE_FILE = cfg("COOKIES_FILE") or str(APP_DIR / "cookies.txt")
if os.path.isfile(_COOKIE_FILE):
    YT_COMMON_OPTS["cookiefile"] = _COOKIE_FILE
    logger.info("تم تحميل ملف الكوكيز: %s", _COOKIE_FILE)
else:
    logger.info("مفيش ملف cookies.txt، البوت هيشتغل من غير تسجيل دخول")

# ── كوكيز من متغير بيئة (للاستضافة زي Render) ──
_ck_env = cfg("COOKIES_TXT") or cfg("COOKIES_B64")
if _ck_env and "cookiefile" not in YT_COMMON_OPTS:
    try:
        import base64 as _b64
        _raw = _ck_env
        if "# Netscape" not in _raw and not _raw.lstrip().startswith("#"):
            try:
                _raw = _b64.b64decode(_raw).decode("utf-8", "ignore")
            except Exception:
                pass
        _p = str(APP_DIR / "cookies.txt")
        with open(_p, "w", encoding="utf-8") as _f:
            _f.write(_raw if _raw.endswith("\n") else _raw + "\n")
        YT_COMMON_OPTS["cookiefile"] = _p
        logger.info("تم تحميل الكوكيز من متغير البيئة")
    except Exception as _e:
        logger.warning("فشل تحميل الكوكيز من متغير البيئة: %s", _e)

SONG_YDL_OPTS = {
    **YT_COMMON_OPTS,
    "format": "bestaudio[ext=m4a]/bestaudio/best",
}

VIDEO_YDL_OPTS = {
    **YT_COMMON_OPTS,
    "format": "best[ext=mp4][height<=720]/best[ext=mp4]/best",
}

SEND_TIMEOUTS = dict(
    read_timeout=600,
    write_timeout=600,
    connect_timeout=60,
    pool_timeout=60,
)

# ── المود (الحالة المزاجية) ───────────────────────────
MOODS = {
    "sad": ("حزين", "💔", ["اغاني حزينة عربية", "أغاني حزن 2025", "اغاني حزينة جدا تبكي"]),
    "relax": ("رايق", "🌙", ["اغاني رايقة هادية", "موسيقى هادية للاسترخاء", "اغاني روقان"]),
    "hype": ("حماسي", "🔥", ["اغاني حماسية عربية", "اغاني تحميس للجيم", "اغاني حماس"]),
    "romantic": ("رومانسي", "❤️", ["اغاني رومانسية عربية", "اغاني حب هادية", "اغاني رومانسية 2025"]),
}

SOTD_POOL = [
    "أشهر الأغاني العربية",
    "اجدد الاغاني العربية 2025",
    "أغاني تامر حسني",
    "عمرو دياب اجدد اغاني",
    "شيرين عبد الوهاب",
    "محمد حماقي",
    "كايروكي",
    "اغاني هادية مشهورة",
]


# ══════════════════════════════════════════════════════
# 🗄️  الداتابيز (sqlite) — مستخدمين، مفضلة، سجل، قوائم، إحصائيات
# ══════════════════════════════════════════════════════
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    user_id     INTEGER PRIMARY KEY,
    username    TEXT,
    first_name  TEXT,
    joined_at   TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    banned      INTEGER NOT NULL DEFAULT 0,
    searches    INTEGER NOT NULL DEFAULT 0,
    downloads   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS favourites(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    video_id    TEXT NOT NULL,
    title       TEXT,
    channel     TEXT,
    duration    TEXT,
    added_at    TEXT NOT NULL,
    UNIQUE(user_id, video_id)
);
CREATE TABLE IF NOT EXISTS search_history(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    query       TEXT NOT NULL,
    results     INTEGER DEFAULT 0,
    ts          TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS playlists(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE(user_id, name)
);
CREATE TABLE IF NOT EXISTS playlist_items(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    playlist_id INTEGER NOT NULL,
    video_id    TEXT NOT NULL,
    title       TEXT,
    channel     TEXT,
    duration    TEXT,
    added_at    TEXT NOT NULL,
    UNIQUE(playlist_id, video_id)
);
CREATE TABLE IF NOT EXISTS settings(
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS download_log(
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id  INTEGER,
    video_id TEXT,
    mode     TEXT,
    ok       INTEGER,
    ts       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS errors(
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       TEXT NOT NULL,
    user_id  INTEGER,
    where_   TEXT,
    message  TEXT
);
"""


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_str():
    return date.today().strftime("%Y-%m-%d")


class Store:
    """طبقة الداتابيز — كل العمليات هنا."""

    def __init__(self, path):
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA journal_mode=WAL")
        except Exception:
            pass
        with self._lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    # ── أدوات ──────────────────────────────────────────
    def _exec(self, sql, params=()):
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    def _rows(self, sql, params=()):
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    def _one(self, sql, params=()):
        rows = self._rows(sql, params)
        return rows[0] if rows else None

    # ── المستخدمين ─────────────────────────────────────
    def touch_user(self, user):
        ts = now_str()
        self._exec(
            """INSERT INTO users(user_id, username, first_name, joined_at, last_seen)
               VALUES(?,?,?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET
                 username=excluded.username,
                 first_name=excluded.first_name,
                 last_seen=excluded.last_seen""",
            (user.id, user.username or "", user.first_name or "", ts, ts),
        )

    def is_new_user(self, user_id):
        return self._one("SELECT 1 FROM users WHERE user_id=?", (user_id,)) is None

    def is_banned(self, user_id):
        row = self._one("SELECT banned FROM users WHERE user_id=?", (user_id,))
        return bool(row and row["banned"])

    def set_ban(self, user_id, banned):
        cur = self._exec(
            "UPDATE users SET banned=? WHERE user_id=?", (1 if banned else 0, user_id)
        )
        return cur.rowcount > 0

    def user_count(self):
        row = self._one("SELECT COUNT(*) c FROM users")
        return int(row["c"]) if row else 0

    def banned_count(self):
        row = self._one("SELECT COUNT(*) c FROM users WHERE banned=1")
        return int(row["c"]) if row else 0

    def recent_users(self, limit=8, offset=0):
        return self._rows(
            "SELECT * FROM users ORDER BY last_seen DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )

    def all_user_ids(self):
        return [r["user_id"] for r in self._rows("SELECT user_id FROM users")]

    def find_user(self, user_id):
        return self._one("SELECT * FROM users WHERE user_id=?", (user_id,))

    def bump(self, user_id, field):
        if field not in ("searches", "downloads"):
            return
        self._exec(f"UPDATE users SET {field}={field}+1 WHERE user_id=?", (user_id,))

    # ── سجل البحث ──────────────────────────────────────
    def add_history(self, user_id, query, results):
        self._exec(
            "INSERT INTO search_history(user_id, query, results, ts) VALUES(?,?,?,?)",
            (user_id, (query or "")[:200], int(results or 0), now_str()),
        )
        self.bump(user_id, "searches")

    def history(self, user_id, limit=10):
        return self._rows(
            "SELECT * FROM search_history WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        )

    def history_item(self, user_id, hid):
        return self._one(
            "SELECT * FROM search_history WHERE id=? AND user_id=?", (hid, user_id)
        )

    def clear_history(self, user_id):
        self._exec("DELETE FROM search_history WHERE user_id=?", (user_id,))

    def search_count(self):
        row = self._one("SELECT COUNT(*) c FROM search_history")
        return int(row["c"]) if row else 0

    def today_searches(self):
        row = self._one(
            "SELECT COUNT(*) c FROM search_history WHERE ts LIKE ?", (today_str() + "%",)
        )
        return int(row["c"]) if row else 0

    def top_queries(self, limit=5):
        return self._rows(
            """SELECT query, COUNT(*) c FROM search_history
               GROUP BY LOWER(query) ORDER BY c DESC LIMIT ?""",
            (limit,),
        )

    # ── المفضلة ────────────────────────────────────────
    def is_fav(self, user_id, video_id):
        return self._one(
            "SELECT 1 FROM favourites WHERE user_id=? AND video_id=?",
            (user_id, video_id),
        ) is not None

    def add_fav(self, user_id, item):
        try:
            self._exec(
                """INSERT OR IGNORE INTO favourites
                   (user_id, video_id, title, channel, duration, added_at)
                   VALUES(?,?,?,?,?,?)""",
                (
                    user_id,
                    item["id"],
                    item.get("title") or "",
                    item.get("channel") or "",
                    item.get("duration") or "",
                    now_str(),
                ),
            )
            return True
        except Exception as e:
            logger.warning("add_fav: %s", e)
            return False

    def del_fav(self, user_id, video_id):
        self._exec(
            "DELETE FROM favourites WHERE user_id=? AND video_id=?", (user_id, video_id)
        )

    def fav_count(self, user_id):
        row = self._one("SELECT COUNT(*) c FROM favourites WHERE user_id=?", (user_id,))
        return int(row["c"]) if row else 0

    def list_favs(self, user_id, limit=20):
        return self._rows(
            "SELECT * FROM favourites WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        )

    def get_fav(self, user_id, fav_id):
        return self._one(
            "SELECT * FROM favourites WHERE id=? AND user_id=?", (fav_id, user_id)
        )

    # ── قوائم التشغيل ──────────────────────────────────
    def playlists(self, user_id):
        return self._rows(
            """SELECT p.*, (SELECT COUNT(*) FROM playlist_items i
                            WHERE i.playlist_id=p.id) n
               FROM playlists p WHERE p.user_id=? ORDER BY p.id DESC""",
            (user_id,),
        )

    def playlist_count(self, user_id):
        row = self._one("SELECT COUNT(*) c FROM playlists WHERE user_id=?", (user_id,))
        return int(row["c"]) if row else 0

    def create_playlist(self, user_id, name):
        name = (name or "").strip()[:60]
        if not name:
            return None, "الاسم فاضي."
        if self.playlist_count(user_id) >= 20:
            return None, "وصلت لحد 20 قائمة. امسح قائمة الأول."
        try:
            cur = self._exec(
                "INSERT INTO playlists(user_id, name, created_at) VALUES(?,?,?)",
                (user_id, name, now_str()),
            )
            return cur.lastrowid, None
        except sqlite3.IntegrityError:
            row = self._one(
                "SELECT id FROM playlists WHERE user_id=? AND name=?", (user_id, name)
            )
            return (row["id"] if row else None), "عندك قائمة بالاسم ده بالفعل."

    def get_playlist(self, user_id, pl_id):
        return self._one(
            "SELECT * FROM playlists WHERE id=? AND user_id=?", (pl_id, user_id)
        )

    def delete_playlist(self, user_id, pl_id):
        if not self.get_playlist(user_id, pl_id):
            return False
        self._exec("DELETE FROM playlist_items WHERE playlist_id=?", (pl_id,))
        self._exec("DELETE FROM playlists WHERE id=? AND user_id=?", (pl_id, user_id))
        return True

    def playlist_items(self, pl_id):
        return self._rows(
            "SELECT * FROM playlist_items WHERE playlist_id=? ORDER BY id", (pl_id,)
        )

    def add_playlist_item(self, pl_id, item):
        row = self._one(
            "SELECT COUNT(*) c FROM playlist_items WHERE playlist_id=?", (pl_id,)
        )
        if row and int(row["c"]) >= 100:
            return False, "القائمة وصلت 100 أغنية."
        cur = self._exec(
            """INSERT OR IGNORE INTO playlist_items
               (playlist_id, video_id, title, channel, duration, added_at)
               VALUES(?,?,?,?,?,?)""",
            (
                pl_id,
                item["id"],
                item.get("title") or "",
                item.get("channel") or "",
                item.get("duration") or "",
                now_str(),
            ),
        )
        if cur.rowcount == 0:
            return False, "الأغنية موجودة في القائمة بالفعل."
        return True, None

    def remove_playlist_item(self, pl_id, item_id):
        self._exec(
            "DELETE FROM playlist_items WHERE id=? AND playlist_id=?", (item_id, pl_id)
        )

    # ── الإعدادات ──────────────────────────────────────
    def get_setting(self, key, default=None):
        row = self._one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else default

    def set_setting(self, key, value):
        self._exec(
            """INSERT INTO settings(key, value) VALUES(?,?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
            (key, str(value)),
        )

    def pref_results(self, user_id):
        v = self.get_setting(f"pref_results:{user_id}", "10")
        return 5 if str(v) == "5" else 10

    def set_pref_results(self, user_id, n):
        self.set_setting(f"pref_results:{user_id}", 5 if int(n) == 5 else 10)

    # ── التحميلات والإحصائيات ─────────────────────────
    def log_download(self, user_id, video_id, mode, ok):
        self._exec(
            "INSERT INTO download_log(user_id, video_id, mode, ok, ts) VALUES(?,?,?,?,?)",
            (user_id, video_id or "", mode, 1 if ok else 0, now_str()),
        )
        if ok:
            self.bump(user_id, "downloads")

    def download_count(self, ok_only=True):
        sql = "SELECT COUNT(*) c FROM download_log" + (" WHERE ok=1" if ok_only else "")
        row = self._one(sql)
        return int(row["c"]) if row else 0

    def today_downloads(self):
        row = self._one(
            "SELECT COUNT(*) c FROM download_log WHERE ok=1 AND ts LIKE ?",
            (today_str() + "%",),
        )
        return int(row["c"]) if row else 0

    # ── الأخطاء ────────────────────────────────────────
    def log_error(self, user_id, where, message):
        self._exec(
            "INSERT INTO errors(ts, user_id, where_, message) VALUES(?,?,?,?)",
            (now_str(), user_id, (where or "")[:120], (message or "")[:800]),
        )

    def recent_errors(self, limit=10):
        return self._rows("SELECT * FROM errors ORDER BY id DESC LIMIT ?", (limit,))

    def error_count(self):
        row = self._one("SELECT COUNT(*) c FROM errors")
        return int(row["c"]) if row else 0


store = Store(DB_PATH)


# ── حالة تشغيل ────────────────────────────────────────
active_downloads = set()
download_semaphore = asyncio.Semaphore(3)

song_search_cache = {}
_song_cache_counter = 0

result_cache = {}
_result_cache_counter = 0


def _song_cache_put(data):
    global _song_cache_counter
    _song_cache_counter += 1
    key = str(_song_cache_counter)
    data["key"] = key
    song_search_cache[key] = data
    if len(song_search_cache) > 500:
        oldest_key = next(iter(song_search_cache))
        song_search_cache.pop(oldest_key, None)
    return key


def _result_cache_put(data):
    global _result_cache_counter
    _result_cache_counter += 1
    key = "r" + str(_result_cache_counter)
    data["key"] = key
    result_cache[key] = data
    if len(result_cache) > 200:
        oldest_key = next(iter(result_cache))
        result_cache.pop(oldest_key, None)
    return key


# ══════════════════════════════════════════════════════
# 🧰 أدوات مساعدة
# ══════════════════════════════════════════════════════
def _safe_song_filename(name: str) -> str:
    name = re.sub(r'[\\/*?:"<>|]', "", name or "")
    return name.strip() or "song"


def _extract_song_query(raw_text: str):
    parts = (raw_text or "").strip().split(maxsplit=1)
    if not parts:
        return None, None
    if parts[0] in SONG_TRIGGERS:
        return parts[0], (parts[1] if len(parts) > 1 else "")
    return None, None


def _parse_duration(duration_str) -> int:
    """بيحوّل '3:45' لثواني. لو القيمة غريبة (زي LIVE أو فاضية) بيرجّع 0."""
    total, mul = 0, 1
    try:
        for part in reversed(str(duration_str or "").split(":")):
            total += int(float(part)) * mul
            mul *= 60
    except (ValueError, TypeError):
        return 0
    return total


def _fmt_dur(seconds) -> str:
    try:
        sec = int(seconds)
    except (TypeError, ValueError):
        return "?"
    if sec <= 0:
        return "?"
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _thumb(video_id):
    return f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"


def _clip(text, n):
    text = (text or "").replace("\n", " ").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def _watch_url(video_id):
    return f"https://www.youtube.com/watch?v={video_id}"


YT_URL_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?(?:[^\s]*&)?v=|shorts/|embed/|live/)|youtu\.be/)"
    r"([A-Za-z0-9_-]{11})"
)


def is_admin(user_id) -> bool:
    if user_id in ADMIN_IDS:
        return True
    owner = store.get_setting("owner_id")
    return bool(owner) and str(owner) == str(user_id)


# ══════════════════════════════════════════════════════
# 🔍 البحث في يوتيوب (مصدرين: youtube-search وبعده yt-dlp)
# ══════════════════════════════════════════════════════
def _norm_ys(raw):
    items = []
    for r in raw or []:
        vid = (r.get("id") or "").strip()
        if not vid:
            continue
        thumbs = r.get("thumbnails") or []
        items.append(
            {
                "id": vid,
                "title": r.get("title") or "بدون عنوان",
                "channel": r.get("channel") or r.get("uploader") or "",
                "duration": r.get("duration") or "?",
                "thumb": (thumbs[0] if thumbs else _thumb(vid)),
            }
        )
    return items


def _norm_ydl(raw):
    items = []
    for r in raw or []:
        vid = (r.get("id") or "").strip()
        if not vid:
            continue
        items.append(
            {
                "id": vid,
                "title": r.get("title") or "بدون عنوان",
                "channel": r.get("channel") or r.get("uploader") or "",
                "duration": _fmt_dur(r.get("duration")),
                "thumb": _thumb(vid),
            }
        )
    return items


def _search_sync(query, limit):
    """بحث متزامن (بيتندّه في ثريد). بيرجع list من dicts."""
    items = []
    try:
        raw = YoutubeSearch(query, max_results=limit).to_dict()
        if isinstance(raw, dict):
            raw = raw.get("videos") or []
        items = _norm_ys(raw)
    except Exception as e:
        logger.warning("youtube-search فشل: %s", e)
    if not items:
        try:
            opts = {
                "quiet": True,
                "no_warnings": True,
                "extract_flat": True,
                "skip_download": True,
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
            items = _norm_ydl(info.get("entries") or [])
        except Exception as e:
            logger.warning("yt-dlp search فشل: %s", e)
    return items[:limit]


async def search_songs(query, limit=10):
    return await asyncio.to_thread(_search_sync, query, limit)


def _oembed_sync(video_id):
    """بديل خفيف (oEmbed) لو يوتيوب رفض يفتح الفيديو من السيرفر."""
    url = f"https://www.youtube.com/oembed?url={_watch_url(video_id)}&format=json"
    r = requests.get(url, timeout=15)
    if r.status_code != 200:
        raise ValueError(f"oembed HTTP {r.status_code}")
    d = r.json()
    return {
        "id": video_id,
        "title": d.get("title") or "بدون عنوان",
        "channel": d.get("author_name") or "",
        "duration": "?",
        "thumb": d.get("thumbnail_url") or _thumb(video_id),
    }


def _video_info_sync(video_id):
    """بيجيب بيانات فيديو واحد من اللينك."""
    try:
        opts = {**YT_COMMON_OPTS, "skip_download": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(_watch_url(video_id), download=False)
        return {
            "id": info.get("id") or video_id,
            "title": info.get("title") or "بدون عنوان",
            "channel": info.get("channel") or info.get("uploader") or "",
            "duration": _fmt_dur(info.get("duration")),
            "thumb": info.get("thumbnail") or _thumb(video_id),
        }
    except Exception as e:
        logger.warning("yt-dlp info فشل، بجرب oEmbed: %s", str(e)[:120])
        return _oembed_sync(video_id)


async def fetch_video_info(video_id):
    return await asyncio.to_thread(_video_info_sync, video_id)


# ══════════════════════════════════════════════════════
# 🎵 تحويل نتيجة/صف داتابيز لكارت أغنية (كاش)
# ══════════════════════════════════════════════════════
def info_from_item(item, res_key=None):
    raw_title = item.get("title") or "بدون عنوان"
    data = {
        "link": _watch_url(item["id"]),
        "title": raw_title[:40],
        "full_title": html.escape(raw_title),
        "video_id": item["id"],
        "thumbnail_url": item.get("thumb") or _thumb(item["id"]),
        "duration_str": item.get("duration") or "?",
        "channel": item.get("channel") or "",
        "res_key": res_key,
    }
    _song_cache_put(data)
    return data


def info_from_row(row, res_key=None):
    item = {
        "id": row["video_id"],
        "title": row["title"] or "بدون عنوان",
        "channel": row["channel"] or "",
        "duration": row["duration"] or "?",
        "thumb": _thumb(row["video_id"]),
    }
    return info_from_item(item, res_key=res_key)


def card_text(info, note=None):
    channel = info.get("channel") or "غير معروف"
    text = (
        f"{te('star', '🎵')} <b>{info['full_title']}</b>\n"
        f"{te('user', '▸')} <b>القناة</b> : {html.escape(channel)}\n"
        f"{te('arrow', '▸')} <b>المدة</b> : {info.get('duration_str') or '?'}\n"
        f"{HR}\n"
    )
    if note:
        text += f"{note}\n{HR}\n"
    text += f"{te('gear', '▸')} اختار نوع التحميل:"
    return text


def card_keyboard(info, user_id):
    key = info["key"]
    vid = info["video_id"]
    rows = [
        [
            InlineKeyboardButton(
                "تحميل فيديو",
                callback_data=f"dlv_{key}",
                style="danger",
                icon_custom_emoji_id=EMOJI_POOL["gear"],
            ),
            InlineKeyboardButton(
                "تحميل الصوت",
                callback_data=f"dla_{key}",
                style="success",
                icon_custom_emoji_id=EMOJI_POOL["bell"],
            ),
        ]
    ]
    if store.is_fav(user_id, vid):
        fav_btn = InlineKeyboardButton("❌ شيل من المفضلة", callback_data=f"fav:rm:{key}")
    else:
        fav_btn = InlineKeyboardButton(
            "⭐ أضف للمفضلة",
            callback_data=f"fav:add:{key}",
            style="success",
            icon_custom_emoji_id=EMOJI_POOL["star"],
        )
    rows.append([fav_btn, InlineKeyboardButton("➕ ضيف لقائمة", callback_data=f"pl:add:{key}")])
    nav = [InlineKeyboardButton("🎯 أغاني مشابهة", callback_data=f"sim:{key}")]
    if info.get("res_key"):
        nav.append(
            InlineKeyboardButton("🔙 نتايج البحث", callback_data=f"sres:{info['res_key']}")
        )
    nav.append(InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main"))
    rows.append(nav)
    if info.get("more_query"):
        rows.insert(len(rows) - 1, [InlineKeyboardButton("🔍 نتايج أكتر", callback_data=f"more:{key}")])
    return InlineKeyboardMarkup(rows)


async def send_card(chat_id, context, info, user_id, delete_msg=None, note=None):
    """بيبعت كارت الأغنية (صورة الغلاف + الأزرار)."""
    text = card_text(info, note=note)
    kb = card_keyboard(info, user_id)
    sent = None
    if info.get("thumbnail_url"):
        try:
            sent = await context.bot.send_photo(
                chat_id=chat_id,
                photo=info["thumbnail_url"],
                caption=text,
                parse_mode="HTML",
                reply_markup=kb,
            )
        except Exception as e:
            logger.warning("send_card photo: %s", e)
            sent = None
    if sent is None:
        sent = await context.bot.send_message(
            chat_id=chat_id, text=text, parse_mode="HTML", reply_markup=kb
        )
    if delete_msg is not None:
        try:
            await delete_msg.delete()
        except Exception:
            pass
    return sent


async def _answer(q, text=None, alert=False):
    try:
        if text:
            await q.answer(text=text, show_alert=alert)
        else:
            await q.answer()
    except Exception:
        pass


async def _edit_status(query_cb, text: str, kb=None):
    """بيعدّل الرسالة سواء كانت صورة (caption) أو نص عادي."""
    try:
        if query_cb.message.photo:
            await query_cb.edit_message_caption(
                caption=text, parse_mode="HTML", reply_markup=kb
            )
        else:
            await query_cb.edit_message_text(
                text=text, parse_mode="HTML", reply_markup=kb
            )
    except Exception:
        pass


async def _edit_panel(q, text, kb):
    """بيعدّل رسالة الشاشات (نص) — ولو الرسالة صورة بيبعت رسالة جديدة ويكمّل عليها."""
    fb = getattr(q, "_fallback_msg", None)
    if fb is not None:
        try:
            await fb.edit_text(text=text, parse_mode="HTML", reply_markup=kb)
            return
        except Exception:
            pass
    try:
        await q.edit_message_text(text=text, parse_mode="HTML", reply_markup=kb)
        return
    except Exception:
        pass
    try:
        q._fallback_msg = await q.message.chat.send_message(
            text=text, parse_mode="HTML", reply_markup=kb
        )
    except Exception:
        pass


class FileTooBig(Exception):
    pass


# ══════════════════════════════════════════════════════
# ⬇️ التحميل الفعلي (فيديو أو صوت) وإرساله للمستخدم
# ══════════════════════════════════════════════════════
async def perform_song_download(query_cb, context: ContextTypes.DEFAULT_TYPE, info: dict, mode: str, key=None):
    user_id = query_cb.from_user.id
    chat_id = query_cb.message.chat_id
    label = "الفيديو" if mode == "video" else "الأغنية"
    await _edit_status(query_cb, f"{te('fire', '▸')} <b>جاري تحميل {label}...</b>")

    work_dir = tempfile.gettempdir()
    video_id = _safe_song_filename(info["video_id"])
    link = info["link"]
    title = info["title"]
    full_title = info["full_title"]

    # بادئة فريدة عشان تحميلين لنفس الفيديو ما يتداخلوش
    prefix = os.path.join(work_dir, f"{uuid.uuid4().hex[:8]}_{video_id}_{mode}")
    thumb_name = prefix + ".jpg"
    media_file = None
    thumb_ok = False
    ok = False
    try:
        def _fetch_thumb_sync():
            url = info.get("thumbnail_url")
            if not url:
                return False
            try:
                r = requests.get(url, allow_redirects=True, timeout=15)
                if r.status_code == 200 and r.content:
                    with open(thumb_name, "wb") as f:
                        f.write(r.content)
                    return os.path.getsize(thumb_name) > 0
            except Exception as e:
                logger.warning("thumbnail download error: %s", e)
            return False

        thumb_task = asyncio.create_task(asyncio.to_thread(_fetch_thumb_sync))

        ydl_opts = dict(VIDEO_YDL_OPTS if mode == "video" else SONG_YDL_OPTS)
        ydl_opts["outtmpl"] = prefix + ".%(ext)s"

        def _blocking_download():
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                dl_info = ydl.extract_info(link, download=True)
                path = None
                rd = dl_info.get("requested_downloads")
                if rd:
                    path = rd[0].get("filepath")
                if not path:
                    path = ydl.prepare_filename(dl_info)
                return path, dl_info

        media_file, dl_info = await asyncio.to_thread(_blocking_download)
        thumb_ok = await thumb_task

        if not media_file or not os.path.exists(media_file) or os.path.getsize(media_file) == 0:
            raise ValueError("الملف المحمّل فاضي أو مش موجود")
        if os.path.getsize(media_file) > MAX_UPLOAD_BYTES:
            raise FileTooBig()

        duration_sec = int(dl_info.get("duration") or _parse_duration(info.get("duration_str")))

        bot_un = context.bot.username
        if mode == "video":
            caption = f"▸ <b>{BRAND_TEXT}</b>\n➤ @{bot_un}"
        else:
            caption = f"▸ <b>{full_title}</b>\n➤ @{bot_un}"

        tf = open(thumb_name, "rb") if thumb_ok else None
        try:
            with open(media_file, "rb") as mf:
                if mode == "video":
                    await context.bot.send_video(
                        chat_id=chat_id,
                        video=mf,
                        caption=caption,
                        parse_mode="HTML",
                        thumbnail=tf,
                        duration=duration_sec,
                        width=dl_info.get("width") or None,
                        height=dl_info.get("height") or None,
                        supports_streaming=True,
                        **SEND_TIMEOUTS,
                    )
                else:
                    await context.bot.send_audio(
                        chat_id=chat_id,
                        audio=mf,
                        caption=caption,
                        parse_mode="HTML",
                        thumbnail=tf,
                        title=title,
                        duration=duration_sec,
                        **SEND_TIMEOUTS,
                    )
        finally:
            if tf:
                tf.close()
        ok = True

        try:
            await query_cb.message.delete()
        except Exception:
            pass

    except FileTooBig:
        kb = None
        if mode == "video" and key:
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "جرّب تحميل الصوت بدل الفيديو",
                            callback_data=f"dla_{key}",
                            style="success",
                            icon_custom_emoji_id=EMOJI_POOL["bell"],
                        )
                    ],
                    [InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")],
                ]
            )
        await _edit_status(
            query_cb,
            f"{te('star', '✕')} الملف أكبر من 50MB وتليجرام مش بيسمح للبوتات ترفعه.",
            kb,
        )
    except Exception as e:
        logger.exception("song download error: %s", e)
        store.log_error(user_id, "download:" + str(info.get("video_id")), str(e))
        await _edit_status(
            query_cb, f"{te('star', '✕')} حصل خطأ أثناء التحميل، جرب تاني."
        )
    finally:
        try:
            store.log_download(user_id, info.get("video_id"), mode, ok)
        except Exception:
            pass
        # مسح الملف الأساسي + أي ملفات جزئية (.part) أو وسيطة
        leftovers = set(glob.glob(glob.escape(prefix) + ".*"))
        if media_file:
            leftovers.add(media_file)
        for f in leftovers:
            if os.path.exists(f):
                try:
                    os.remove(f)
                except Exception as e:
                    logger.warning("cleanup error: %s", e)


# ══════════════════════════════════════════════════════
# 🖥️  الشاشات (نص + أزرار) — كل شاشة فيها زرار رجوع
# ══════════════════════════════════════════════════════
def main_menu_view(user_id):
    text = (
        f"{te('star', '🎧')} <b>MelodyBot</b>\n"
        f"<b>موسيقى، بحث، مفضلة وقوائم — كله جوه تليجرام</b>\n"
        f"{HR}\n"
        f"{te('user', '▸')} اكتب اسم الأغنية أو جزء من كلماتها في أي وقت.\n"
        f"{te('gear', '▸')} مثال: <code>بحث تامر حسني</code>\n"
        f"{te('link', '▸')} أو ابعت لينك يوتيوب وأنا أطلعلك الأغنية.\n"
    )
    rows = [
        [
            InlineKeyboardButton(
                "🔍 بحث",
                callback_data="s:search",
                style="success",
                icon_custom_emoji_id=EMOJI_POOL["star"],
            ),
            InlineKeyboardButton("⭐ المفضلة", callback_data="s:fav"),
        ],
        [
            InlineKeyboardButton("📂 قوائم التشغيل", callback_data="s:pl"),
            InlineKeyboardButton("🎭 المود", callback_data="s:mood"),
        ],
        [
            InlineKeyboardButton("🎵 أغنية اليوم", callback_data="s:sotd"),
            InlineKeyboardButton("📜 سجل البحث", callback_data="s:hist"),
        ],
        [
            InlineKeyboardButton("⚙️ الإعدادات", callback_data="s:set"),
            InlineKeyboardButton("❓ مساعدة", callback_data="s:help"),
        ],
    ]
    if is_admin(user_id):
        rows.append(
            [
                InlineKeyboardButton(
                    "👑 لوحة الأدمن",
                    callback_data="s:admin",
                    style="danger",
                    icon_custom_emoji_id=EMOJI_POOL["crown"],
                )
            ]
        )
    return text, InlineKeyboardMarkup(rows)


def search_prompt_view():
    text = (
        f"{te('star', '🔍')} <b>بحث جديد</b>\n"
        f"{HR}\n"
        f"▸ ابعت اسم الأغنية أو اسم المطرب أو الألبوم.\n"
        f"▸ لو مش فاكر الاسم: ابعت جزء من الكلمات.\n"
        f"{HR}\n"
        f"▸ مثال: <code>تامر حسني</code>"
    )
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🔤 بحث بكلمات الأغنية", callback_data="s:lyrics")],
            [InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")],
        ]
    )
    return text, kb


def results_view(res_key, page, user_id):
    data = result_cache.get(res_key)
    if not data:
        return None
    items = data["items"]
    if not items:
        return None
    per = store.pref_results(user_id)
    pages = max(1, (len(items) + per - 1) // per)
    page = max(0, min(page, pages - 1))
    start = page * per
    chunk = items[start : start + per]

    lines = [
        f"{te('star', '🔍')} <b>{html.escape(data['title'])}</b>",
        HR,
        f"▸ النتائج: <b>{len(items)}</b> · صفحة <b>{page + 1}/{pages}</b>",
        HR,
    ]
    for i, it in enumerate(chunk):
        num = start + i + 1
        lines.append(
            f"<b>{num}.</b> {html.escape(_clip(it['title'], 45))}\n"
            f"     {it.get('duration') or '?'} · {html.escape(_clip(it.get('channel') or 'غير معروف', 30))}"
        )
    lines.append(HR)
    lines.append("▸ اختار أغنية من الأزرار تحت:")

    rows = []
    for i in range(0, len(chunk), 2):
        row = []
        for j in (i, i + 1):
            if j >= len(chunk):
                break
            num = start + j + 1
            row.append(
                InlineKeyboardButton(
                    f"{num} · {_clip(chunk[j]['title'], 24)}",
                    callback_data=f"sr:{res_key}:{start + j}",
                )
            )
        rows.append(row)

    nav = []
    if pages > 1:
        nav.append(
            InlineKeyboardButton(
                "◀️ السابق", callback_data=f"srp:{res_key}:{page - 1}" if page > 0 else f"srp:{res_key}:{pages - 1}"
            )
        )
        nav.append(
            InlineKeyboardButton(
                "التالي ▶️",
                callback_data=f"srp:{res_key}:{page + 1}" if page < pages - 1 else f"srp:{res_key}:0",
            )
        )
        rows.append(nav)
    rows.append(
        [
            InlineKeyboardButton("🔍 بحث جديد", callback_data="s:search", style="success"),
            InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main"),
        ]
    )
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def favs_view(user_id):
    rows = store.list_favs(user_id, limit=20)
    if not rows:
        text = (
            f"{te('star', '⭐')} <b>المفضلة</b>\n"
            f"{HR}\n"
            f"مفيش أغاني في المفضلة لسه.\n"
            f"▸ ابحث عن أغنية واضغط <b>أضف للمفضلة</b>."
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("🔍 ابحث دلوقتي", callback_data="s:search", style="success")],
                [InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")],
            ]
        )
        return text, kb

    text = (
        f"{te('star', '⭐')} <b>المفضلة</b> ({len(rows)})\n"
        f"{HR}\n"
        f"▸ اضغط على الأغنية عشان تحمّلها أو تشيلها."
    )
    btns = []
    for r in rows:
        btns.append(
            [
                InlineKeyboardButton(
                    f"🎵 {_clip(r['title'], 34)}",
                    callback_data=f"fv:{r['id']}",
                )
            ]
        )
    btns.append([InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")])
    return text, InlineKeyboardMarkup(btns)


def playlists_view(user_id):
    rows = store.playlists(user_id)
    if not rows:
        text = (
            f"{te('bell', '📂')} <b>قوائم التشغيل</b>\n"
            f"{HR}\n"
            f"مفيش قوائم لسه. اعمل قائمة وضيف فيها أغانيك."
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("➕ قائمة جديدة", callback_data="pl:new:", style="success")],
                [InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")],
            ]
        )
        return text, kb

    text = (
        f"{te('bell', '📂')} <b>قوائم التشغيل</b> ({len(rows)})\n"
        f"{HR}\n"
        f"▸ اضغط على قائمة عشان تشوف أغانيها وتصدّرها."
    )
    btns = []
    for r in rows:
        btns.append(
            [
                InlineKeyboardButton(
                    f"📂 {_clip(r['name'], 26)} ({r['n']})", callback_data=f"pl:{r['id']}"
                )
            ]
        )
    btns.append(
        [InlineKeyboardButton("➕ قائمة جديدة", callback_data="pl:new:", style="success")]
    )
    btns.append([InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")])
    return text, InlineKeyboardMarkup(btns)


def playlist_view(user_id, pl_id):
    pl = store.get_playlist(user_id, pl_id)
    if not pl:
        return None
    items = store.playlist_items(pl_id)
    if not items:
        text = (
            f"{te('bell', '📂')} <b>{html.escape(pl['name'])}</b>\n"
            f"{HR}\n"
            f"القائمة فاضية.\n"
            f"▸ دوّر على أغنية واضغط <b>ضيف لقائمة</b>."
        )
    else:
        text = (
            f"{te('bell', '📂')} <b>{html.escape(pl['name'])}</b> ({len(items)})\n"
            f"{HR}\n"
            f"▸ اضغط على الأغنية تحمّلها، أو ❌ تشيلها من القائمة."
        )
    rows = []
    for i, it in enumerate(items, 1):
        rows.append(
            [
                InlineKeyboardButton(
                    f"{i}. {_clip(it['title'], 28)}",
                    callback_data=f"pli:{pl_id}:{it['id']}",
                ),
                InlineKeyboardButton("❌", callback_data=f"plx:{pl_id}:{it['id']}"),
            ]
        )
    rows.append(
        [
            InlineKeyboardButton("📤 تصدير القائمة", callback_data=f"pl:exp:{pl_id}"),
            InlineKeyboardButton("🗑 حذف القائمة", callback_data=f"pl:del:{pl_id}", style="danger"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton("🔙 القوائم", callback_data="s:pl"),
            InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main"),
        ]
    )
    return text, InlineKeyboardMarkup(rows)


def pl_add_view(user_id, key):
    rows = store.playlists(user_id)
    text = (
        f"{te('bell', '📂')} <b>ضيف الأغنية لقائمة</b>\n"
        f"{HR}\n"
        f"▸ اختار القائمة اللي تحب تضيف فيها الأغنية."
    )
    btns = []
    for r in rows:
        btns.append(
            [
                InlineKeyboardButton(
                    f"➕ {_clip(r['name'], 30)} ({r['n']})",
                    callback_data=f"pl:put:{r['id']}:{key}",
                )
            ]
        )
    btns.append(
        [InlineKeyboardButton("🆕 قائمة جديدة", callback_data=f"pl:new:{key}", style="success")]
    )
    btns.append(
        [
            InlineKeyboardButton("🔙 رجوع", callback_data=f"card:{key}"),
            InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main"),
        ]
    )
    return text, InlineKeyboardMarkup(btns)


def mood_view():
    text = (
        f"{te('fire', '🎭')} <b>DJ المود</b>\n"
        f"{HR}\n"
        f"▸ اختار الحالة المزاجية وأنا أجيبلك قائمة أغاني مناسبة."
    )
    mood_btns = [
        InlineKeyboardButton(f"{emoji} {label}", callback_data=f"mo:{code}", style="success")
        for code, (label, emoji, _q) in MOODS.items()
    ]
    btns = [mood_btns[i : i + 2] for i in range(0, len(mood_btns), 2)]
    btns.append([InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")])
    return text, InlineKeyboardMarkup(btns)


def settings_view(user_id):
    n = store.pref_results(user_id)
    text = (
        f"{te('gear', '⚙️')} <b>الإعدادات</b>\n"
        f"{HR}\n"
        f"▸ عدد النتائج في صفحة البحث: <b>{n}</b>\n"
        f"{HR}\n"
        f"▸ المفضلة: <b>{store.fav_count(user_id)}</b> أغنية\n"
        f"▸ القوائم: <b>{store.playlist_count(user_id)}</b> قائمة\n"
        f"▸ بحثت: <b>{store.find_user(user_id)['searches'] if store.find_user(user_id) else 0}</b> مرة"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "5 نتايج", callback_data="set:res:5", style="success" if n == 5 else None
                ),
                InlineKeyboardButton(
                    "10 نتايج", callback_data="set:res:10", style="success" if n == 10 else None
                ),
            ],
            [InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")],
        ]
    )
    return text, kb


def help_view(user_id):
    text = (
        f"{te('star', '❓')} <b>مساعدة MelodyBot</b>\n"
        f"{HR}\n"
        f"<b>البحث</b>\n"
        f"▸ <code>بحث اسم الأغنية</code>\n"
        f"▸ <code>يوت اسم المطرب</code>\n"
        f"▸ <code>تشغيل اسم الألبوم</code>\n"
        f"▸ ابعت لينك يوتيوب على طول.\n"
        f"{HR}\n"
        f"<b>الأزرار</b>\n"
        f"▸ 🔍 بحث: 10 نتايج بصور ومدة، تختار منها.\n"
        f"▸ ⭐ المفضلة: احفظ أغانيك.\n"
        f"▸ 📂 قوائم التشغيل: اعمل قوايم وصدّرها ملف.\n"
        f"▸ 🎭 المود: قوائم حسب الحالة المزاجية.\n"
        f"▸ 🎵 أغنية اليوم: أغنية كل يوم.\n"
        f"{HR}\n"
        f"<b>أوامر</b>\n"
        f"<code>/start</code> · <code>/menu</code> · <code>/help</code> · <code>/cancel</code>\n"
        f"{HR}\n"
        f"▸ البوت بيبعت الملف كفيديو أو صوت. تشغيل جوه الشات مش متاح لتليجرام.\n"
        f"▸ حد الرفع 50MB لكل ملف."
    )
    rows = [[InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")]]
    if is_admin(user_id):
        rows.insert(0, [InlineKeyboardButton("👑 لوحة الأدمن", callback_data="s:admin")])
    return text, InlineKeyboardMarkup(rows)


def history_view(user_id):
    rows = store.history(user_id, limit=10)
    if not rows:
        text = (
            f"{te('link', '📜')} <b>سجل البحث</b>\n"
            f"{HR}\n"
            f"لسه مفيش بحث."
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("🔍 ابحث", callback_data="s:search", style="success")],
                [InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")],
            ]
        )
        return text, kb
    text = (
        f"{te('link', '📜')} <b>سجل البحث</b>\n"
        f"{HR}\n"
        f"▸ اضغط على أي بحث تشغّله تاني."
    )
    btns = []
    for r in rows:
        btns.append(
            [
                InlineKeyboardButton(
                    f"🔁 {_clip(r['query'], 34)}", callback_data=f"hs:{r['id']}"
                )
            ]
        )
    btns.append(
        [
            InlineKeyboardButton("🗑 امسح السجل", callback_data="hs:clear", style="danger"),
            InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main"),
        ]
    )
    return text, InlineKeyboardMarkup(btns)


# ── شاشات الأدمن ──────────────────────────────────────
def admin_panel_view():
    text = (
        f"{te('crown', '👑')} <b>لوحة الأدمن</b>\n"
        f"{HR}\n"
        f"▸ المستخدمين: <b>{store.user_count()}</b>\n"
        f"▸ البحث: <b>{store.search_count()}</b>\n"
        f"▸ التحميلات: <b>{store.download_count()}</b>\n"
        f"▸ الأخطاء: <b>{store.error_count()}</b>"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📊 إحصائيات", callback_data="adm:stats"),
                InlineKeyboardButton("👥 المستخدمين", callback_data="adm:users:0"),
            ],
            [
                InlineKeyboardButton("🧾 آخر الأخطاء", callback_data="adm:err"),
                InlineKeyboardButton("📣 رسالة جماعية", callback_data="adm:bc", style="danger"),
            ],
            [InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")],
        ]
    )
    return text, kb


def admin_stats_view():
    top = store.top_queries(5)
    top_txt = "\n".join(
        f"  {i}. {html.escape(_clip(r['query'], 30))} — {r['c']}" for i, r in enumerate(top, 1)
    ) or "  مفيش بحث لسه"
    text = (
        f"{te('crown', '📊')} <b>إحصائيات البوت</b>\n"
        f"{HR}\n"
        f"▸ المستخدمين: <b>{store.user_count()}</b> (محظور: {store.banned_count()})\n"
        f"▸ إجمالي البحث: <b>{store.search_count()}</b> · النهاردة: {store.today_searches()}\n"
        f"▸ إجمالي التحميلات: <b>{store.download_count()}</b> · النهاردة: {store.today_downloads()}\n"
        f"▸ الأخطاء: <b>{store.error_count()}</b>\n"
        f"{HR}\n"
        f"<b>أكتر بحث:</b>\n{top_txt}"
    )
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🔙 لوحة الأدمن", callback_data="s:admin")],
            [InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")],
        ]
    )
    return text, kb


def admin_users_view(page=0, per=8):
    total = store.user_count()
    page = max(0, page)
    rows = store.recent_users(limit=per, offset=page * per)
    text = (
        f"{te('user', '👥')} <b>المستخدمين</b> ({total})\n"
        f"{HR}\n"
        f"▸ اضغط على المستخدم عشان تحظره أو تفك الحظر."
    )
    btns = []
    for r in rows:
        mark = "✅" if r["banned"] else "🚫"
        name = _clip(r["first_name"] or r["username"] or "مستخدم", 18)
        btns.append(
            [
                InlineKeyboardButton(
                    f"{mark} {name} · {r['user_id']}",
                    callback_data=f"adm:ban:{r['user_id']}",
                )
            ]
        )
    pages = max(1, (total + per - 1) // per)
    nav = []
    if pages > 1:
        nav.append(
            InlineKeyboardButton(
                "◀️", callback_data=f"adm:users:{max(0, page - 1)}"
            )
        )
        nav.append(
            InlineKeyboardButton(
                "▶️", callback_data=f"adm:users:{min(pages - 1, page + 1)}"
            )
        )
        btns.append(nav)
    btns.append([InlineKeyboardButton("🔙 لوحة الأدمن", callback_data="s:admin")])
    return text, InlineKeyboardMarkup(btns)


def admin_errors_view():
    rows = store.recent_errors(8)
    if not rows:
        body = "مفيش أخطاء مسجلة."
    else:
        body = "\n".join(
            f"▸ <b>{r['ts']}</b> · {html.escape(r['where_'] or '-')}\n"
            f"  {html.escape(_clip(r['message'], 160))}"
            for r in rows
        )
    text = f"{te('gear', '🧾')} <b>آخر الأخطاء</b>\n{HR}\n{body}"
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🔙 لوحة الأدمن", callback_data="s:admin")],
            [InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")],
        ]
    )
    return text, kb


# ══════════════════════════════════════════════════════
# 🔁 حالة المحادثة (لما البوت يستنى رد من المستخدم)
# ══════════════════════════════════════════════════════
STATE_TTL = 900  # 15 دقيقة

BANNED_TEXT = "🚫 حسابك محظور من استخدام البوت."


def _set_state(context, name, extra=None):
    context.user_data["state"] = {"name": name, "ts": time.time(), "extra": extra}


def _get_state(context):
    st = context.user_data.get("state")
    if not st:
        return None
    if time.time() - st.get("ts", 0) > STATE_TTL:
        context.user_data.pop("state", None)
        return None
    return st


def _clear_state(context):
    context.user_data.pop("state", None)


class _MsgPanel:
    """بيدّي رسالة عادية نفس واجهة الـ CallbackQuery عشان نستخدم نفس شاشات العرض."""

    def __init__(self, message):
        self.message = message

    async def edit_message_text(self, text=None, parse_mode=None, reply_markup=None, **kw):
        return await self.message.edit_text(
            text=text, parse_mode=parse_mode, reply_markup=reply_markup
        )


def item_from_info(info):
    return {
        "id": info["video_id"],
        "title": info.get("title") or "",
        "channel": info.get("channel") or "",
        "duration": info.get("duration_str") or "",
    }


async def _edit_card(q, info, uid, note=None):
    """بيعدّل كارت الأغنية (صورة أو نص) بعد إضافة/شيل من المفضلة."""
    text = card_text(info, note=note)
    kb = card_keyboard(info, uid)
    try:
        if q.message.photo:
            await q.edit_message_caption(caption=text, parse_mode="HTML", reply_markup=kb)
        else:
            await q.edit_message_text(text=text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass


# ══════════════════════════════════════════════════════
# 🔍 البحث وعرض النتائج
# ══════════════════════════════════════════════════════
def _loading_kb():
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")]]
    )


async def do_search_and_show(q, context, user_id, query, title=None, limit=10, exclude_id=None):
    await _edit_panel(q, f"{te('gear', '▸')} <b>جاري البحث...</b>", None)
    items = await search_songs(query, limit)
    if exclude_id:
        items = [i for i in items if i["id"] != exclude_id]
    try:
        store.add_history(user_id, query, len(items))
    except Exception:
        pass
    if not items:
        await _edit_panel(
            q,
            f"{te('star', '✕')} معلش، ما لقيتش نتيجة.\n{HR}\n▸ جرب اسم تاني أو جزء من الكلمات.",
            InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🔍 بحث تاني", callback_data="s:search", style="success")],
                    [InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")],
                ]
            ),
        )
        return
    rk = _result_cache_put({"query": query, "title": title or query, "items": items})
    view = results_view(rk, 0, user_id)
    if not view:
        await _edit_panel(q, f"{te('star', '✕')} حصل خطأ في العرض، جرب تاني.", _loading_kb())
        return
    text, kb = view
    await _edit_panel(q, text, kb)


async def do_search_from_text(message, context, user_id, query, title=None):
    m = await message.reply_text(
        f"{te('gear', '▸')} <b>جاري البحث...</b>", parse_mode="HTML"
    )
    await do_search_and_show(_MsgPanel(m), context, user_id, query, title=title)


async def download_song(update: Update, context: ContextTypes.DEFAULT_TYPE, query: str):
    """الوظيفة القديمة: أفضل نتيجة واحدة + أزرار تحميل فيديو/صوت (زي الأول)."""
    msg = update.effective_message
    user_id = update.effective_user.id
    m = await msg.reply_text(
        f"{te('gear', '▸')} <b>جاري البحث...</b>", parse_mode="HTML"
    )
    try:
        items = await search_songs(query, 1)
        try:
            store.add_history(user_id, query, len(items))
        except Exception:
            pass
        if not items:
            await m.edit_text(
                f"{te('star', '✕')} معلش، ما لقيتش نتيجة. جرب اسم تاني.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")]]
                ),
            )
            return
        info = info_from_item(items[0])
        info["more_query"] = query
        await send_card(msg.chat_id, context, info, user_id, delete_msg=m)
    except Exception as e:
        logger.exception("song search error: %s", e)
        store.log_error(user_id, "download_song", str(e))
        try:
            await m.edit_text(
                f"{te('star', '✕')} حصل خطأ أثناء البحث، جرب تاني.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")]]
                ),
            )
        except Exception:
            pass


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE, video_id):
    """لينك يوتيوب → كارت الأغنية على طول."""
    msg = update.effective_message
    user_id = update.effective_user.id
    m = await msg.reply_text(
        f"{te('gear', '▸')} <b>بجيب بيانات اللينك...</b>", parse_mode="HTML"
    )
    try:
        item = await fetch_video_info(video_id)
        info = info_from_item(item)
        await send_card(msg.chat_id, context, info, user_id, delete_msg=m)
    except Exception as e:
        logger.warning("handle_link: %s", e)
        store.log_error(user_id, "handle_link", str(e))
        try:
            await m.edit_text(
                f"{te('star', '✕')} مش قدرت أقرا اللينك ده. اتأكد إنه لينك يوتيوب شغال.",
                parse_mode="HTML",
                reply_markup=_loading_kb(),
            )
        except Exception:
            pass


async def song_of_day(q, context, user_id):
    await _edit_panel(q, f"{te('gear', '▸')} <b>بجيب أغنية النهاردة...</b>", None)
    try:
        d = today_str()
        cached = store.get_setting(f"sotd:{d}")
        item = json.loads(cached) if cached else None
        if not item:
            seed = date.today().toordinal()
            query = SOTD_POOL[seed % len(SOTD_POOL)]
            items = await search_songs(query, 6)
            if not items:
                await _edit_panel(
                    q,
                    f"{te('star', '✕')} مش لاقي أغنية النهاردة دلوقتي، جرب تاني بعد شوية.",
                    _loading_kb(),
                )
                return
            item = items[seed % len(items)]
            store.set_setting(f"sotd:{d}", json.dumps(item, ensure_ascii=False))
        info = info_from_item(item)
        await send_card(
            q.message.chat_id,
            context,
            info,
            user_id,
            delete_msg=q.message,
            note="🎵 أغنية اليوم",
        )
    except Exception as e:
        logger.exception("song_of_day: %s", e)
        store.log_error(user_id, "song_of_day", str(e))
        await _edit_panel(q, f"{te('star', '✕')} حصل خطأ، جرب تاني.", _loading_kb())


# ══════════════════════════════════════════════════════
# 🖲️  هاندلر الأزرار (كل حاجة بتعدي من هنا)
# ══════════════════════════════════════════════════════
async def cb_screen(q, context, data):
    user_id = q.from_user.id
    what = data.split(":", 1)[1] if ":" in data else "main"
    if what == "admin" and not is_admin(user_id):
        await _answer(q, f"لوحة الأدمن للأدمن بس.\nالـ ID بتاعك: {user_id}", True)
        return
    await _answer(q)

    if what == "main":
        text, kb = main_menu_view(user_id)
        await _edit_panel(q, text, kb)
    elif what == "search":
        _set_state(context, "search")
        text, kb = search_prompt_view()
        await _edit_panel(q, text, kb)
    elif what == "lyrics":
        _set_state(context, "search_lyrics")
        await _edit_panel(
            q,
            f"{te('star', '🔤')} <b>بحث بكلمات الأغنية</b>\n{HR}\n"
            f"▸ ابعت الجزء اللي فاكره من الكلمات.",
            _loading_kb(),
        )
    elif what == "fav":
        text, kb = favs_view(user_id)
        await _edit_panel(q, text, kb)
    elif what == "pl":
        _clear_state(context)
        text, kb = playlists_view(user_id)
        await _edit_panel(q, text, kb)
    elif what == "mood":
        text, kb = mood_view()
        await _edit_panel(q, text, kb)
    elif what == "sotd":
        await song_of_day(q, context, user_id)
    elif what == "set":
        text, kb = settings_view(user_id)
        await _edit_panel(q, text, kb)
    elif what == "help":
        text, kb = help_view(user_id)
        await _edit_panel(q, text, kb)
    elif what == "hist":
        text, kb = history_view(user_id)
        await _edit_panel(q, text, kb)
    elif what == "admin":
        if not is_admin(user_id):
            await _answer(
                q, f"لوحة الأدمن للأدمن بس.\nالـ ID بتاعك: {user_id}", True
            )
            return
        text, kb = admin_panel_view()
        await _edit_panel(q, text, kb)


async def cb_result(q, context, data):
    user_id = q.from_user.id
    parts = data.split(":")
    if len(parts) != 3:
        await _answer(q)
        return
    rk, idx = parts[1], parts[2]
    cached = result_cache.get(rk)
    if not cached:
        await _answer(q, "انتهت صلاحية النتائج، ابحث تاني.", True)
        return
    try:
        item = cached["items"][int(idx)]
    except (IndexError, ValueError):
        await _answer(q, "النتيجة دي مش موجودة، ابحث تاني.", True)
        return
    await _answer(q)
    info = info_from_item(item, res_key=rk)
    await send_card(q.message.chat_id, context, info, user_id, delete_msg=q.message)


async def cb_page(q, context, data):
    user_id = q.from_user.id
    parts = data.split(":")
    if len(parts) != 3:
        await _answer(q)
        return
    rk = parts[1]
    try:
        page = int(parts[2])
    except ValueError:
        page = 0
    view = results_view(rk, page, user_id)
    if not view:
        await _answer(q, "انتهت صلاحية النتائج، ابحث تاني.", True)
        return
    await _answer(q)
    text, kb = view
    await _edit_panel(q, text, kb)


async def cb_sres(q, context, data):
    user_id = q.from_user.id
    rk = data.split(":", 1)[1] if ":" in data else ""
    view = results_view(rk, 0, user_id)
    if not view:
        await _answer(q, "انتهت صلاحية النتائج، ابحث تاني.", True)
        return
    await _answer(q)
    text, kb = view
    await _edit_panel(q, text, kb)


async def cb_card(q, context, data):
    user_id = q.from_user.id
    key = data.split(":", 1)[1] if ":" in data else ""
    info = song_search_cache.get(key)
    if not info:
        await _answer(q, "انتهت صلاحية النتيجة، ابحث تاني.", True)
        return
    await _answer(q)
    await send_card(q.message.chat_id, context, info, user_id, delete_msg=q.message)


async def cb_more(q, context, data):
    user_id = q.from_user.id
    key = data.split(":", 1)[1] if ":" in data else ""
    info = song_search_cache.get(key)
    if not info:
        await _answer(q, "انتهت صلاحية النتيجة، ابحث تاني.", True)
        return
    await _answer(q)
    await do_search_and_show(
        q, context, user_id, info.get("more_query") or info.get("title") or "", limit=10
    )


async def cb_download(q, context):
    data = q.data or ""
    user_id = q.from_user.id
    mode = "video" if data.startswith("dlv_") else "audio"
    key = data.split("_", 1)[1]
    info = song_search_cache.get(key)
    if not info:
        await _answer(q, "انتهت صلاحية النتيجة، ابحث تاني.", True)
        return
    if user_id in active_downloads:
        await _answer(q, "عندك تحميل شغال بالفعل، استنى يخلص الأول.", True)
        return
    if download_semaphore.locked():
        await _answer(q, "في زحمة تحميلات دلوقتي، استنى شوية وحاول تاني.", True)
        return

    active_downloads.add(user_id)
    try:
        # لازم نرد على الكولباك عشان علامة التحميل تفضل على الزرار
        try:
            await q.answer()
        except Exception:
            pass
        async with download_semaphore:
            await perform_song_download(q, context, info, mode, key=key)
    finally:
        active_downloads.discard(user_id)


async def cb_fav(q, context, data):
    user_id = q.from_user.id
    parts = data.split(":")
    if len(parts) != 3:
        await _answer(q)
        return
    action, key = parts[1], parts[2]
    info = song_search_cache.get(key)
    if not info:
        await _answer(q, "انتهت صلاحية النتيجة، ابحث تاني.", True)
        return
    if action == "add":
        store.add_fav(user_id, item_from_info(info))
        note = "⭐ اتضافت للمفضلة"
    else:
        store.del_fav(user_id, info["video_id"])
        note = "❌ شيلناها من المفضلة"
    await _answer(q, note)
    await _edit_card(q, info, user_id, note=note)


async def cb_fv(q, context, data):
    user_id = q.from_user.id
    parts = data.split(":")
    if len(parts) != 2:
        await _answer(q)
        return
    try:
        fav_id = int(parts[1])
    except ValueError:
        await _answer(q)
        return
    row = store.get_fav(user_id, fav_id)
    if not row:
        await _answer(q, "الأغنية مش في المفضلة.", True)
        return
    await _answer(q)
    info = info_from_row(row)
    await send_card(q.message.chat_id, context, info, user_id, delete_msg=q.message)


async def cb_pl(q, context, data):
    user_id = q.from_user.id
    parts = data.split(":")
    if len(parts) < 2:
        await _answer(q)
        return
    action = parts[1]

    if action == "new":
        key = parts[2] if len(parts) > 2 else ""
        _set_state(context, "pl_new", extra=key or None)
        await _answer(q)
        await _edit_panel(
            q,
            f"{te('bell', '➕')} <b>قائمة جديدة</b>\n{HR}\n▸ ابعت اسم القائمة دلوقتي.",
            InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🔙 القوائم", callback_data="s:pl")],
                    [InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")],
                ]
            ),
        )
        return

    if action == "add":
        key = parts[2] if len(parts) > 2 else ""
        if key not in song_search_cache:
            await _answer(q, "انتهت صلاحية النتيجة، ابحث تاني.", True)
            return
        await _answer(q)
        text, kb = pl_add_view(user_id, key)
        await _edit_panel(q, text, kb)
        return

    if action == "put":
        if len(parts) != 4:
            await _answer(q)
            return
        try:
            pl_id = int(parts[2])
        except ValueError:
            await _answer(q)
            return
        key = parts[3]
        info = song_search_cache.get(key)
        if not info:
            await _answer(q, "انتهت صلاحية النتيجة، ابحث تاني.", True)
            return
        if not store.get_playlist(user_id, pl_id):
            await _answer(q, "القائمة مش موجودة.", True)
            return
        ok, err = store.add_playlist_item(pl_id, item_from_info(info))
        await _answer(q, "✅ اتضافت للقائمة" if ok else (err or "مش قدرت أضيف"))
        view = playlist_view(user_id, pl_id)
        if view:
            await _edit_panel(q, *view)
        return

    if action == "exp":
        if len(parts) != 3:
            await _answer(q)
            return
        try:
            pl_id = int(parts[2])
        except ValueError:
            await _answer(q)
            return
        pl = store.get_playlist(user_id, pl_id)
        if not pl:
            await _answer(q, "القائمة مش موجودة.", True)
            return
        items = store.playlist_items(pl_id)
        if not items:
            await _answer(q, "القائمة فاضية.", True)
            return
        lines = [
            f"MelodyBot — {pl['name']}",
            f"عدد الأغاني: {len(items)}",
            f"تاريخ التصدير: {now_str()}",
            "-" * 40,
        ]
        for i, it in enumerate(items, 1):
            lines.append(f"{i}. {it['title']} — {it['channel']} ({it['duration']})")
            lines.append(f"   {_watch_url(it['video_id'])}")
        buf = io.BytesIO("\n".join(lines).encode("utf-8"))
        buf.name = f"playlist-{pl_id}.txt"
        await _answer(q, "📤 بجهز الملف...")
        try:
            await context.bot.send_document(
                chat_id=q.message.chat_id,
                document=buf,
                filename=buf.name,
                caption=f"📂 {pl['name']} — {len(items)} أغنية",
            )
        except Exception as e:
            logger.warning("export: %s", e)
            store.log_error(user_id, "export_playlist", str(e))
        return

    if action == "del":
        if len(parts) != 3:
            await _answer(q)
            return
        try:
            pl_id = int(parts[2])
        except ValueError:
            await _answer(q)
            return
        if store.delete_playlist(user_id, pl_id):
            await _answer(q, "🗑 القائمة اتمسحت")
        else:
            await _answer(q, "القائمة مش موجودة.", True)
        text, kb = playlists_view(user_id)
        await _edit_panel(q, text, kb)
        return

    # pl:<plid>
    try:
        pl_id = int(action)
    except ValueError:
        await _answer(q)
        return
    view = playlist_view(user_id, pl_id)
    if not view:
        await _answer(q, "القائمة مش موجودة.", True)
        return
    await _answer(q)
    await _edit_panel(q, *view)


async def cb_pli(q, context, data):
    user_id = q.from_user.id
    parts = data.split(":")
    if len(parts) != 3:
        await _answer(q)
        return
    try:
        pl_id, item_id = int(parts[1]), int(parts[2])
    except ValueError:
        await _answer(q)
        return
    if not store.get_playlist(user_id, pl_id):
        await _answer(q, "القائمة مش موجودة.", True)
        return
    row = None
    for it in store.playlist_items(pl_id):
        if it["id"] == item_id:
            row = it
            break
    if not row:
        await _answer(q, "الأغنية مش في القائمة.", True)
        return
    await _answer(q)
    info = info_from_row(row)
    await send_card(q.message.chat_id, context, info, user_id, delete_msg=q.message)


async def cb_plx(q, context, data):
    user_id = q.from_user.id
    parts = data.split(":")
    if len(parts) != 3:
        await _answer(q)
        return
    try:
        pl_id, item_id = int(parts[1]), int(parts[2])
    except ValueError:
        await _answer(q)
        return
    if not store.get_playlist(user_id, pl_id):
        await _answer(q, "القائمة مش موجودة.", True)
        return
    store.remove_playlist_item(pl_id, item_id)
    await _answer(q, "🗑 اتشالت من القائمة")
    view = playlist_view(user_id, pl_id)
    if view:
        await _edit_panel(q, *view)


async def cb_mood(q, context, data):
    user_id = q.from_user.id
    code = data.split(":", 1)[1] if ":" in data else ""
    mood = MOODS.get(code)
    if not mood:
        await _answer(q)
        return
    label, emoji, queries = mood
    await _answer(q, f"{emoji} بجهزلك قائمة {label}")
    await do_search_and_show(
        q, context, user_id, random.choice(queries), title=f"{emoji} مود {label}", limit=10
    )


async def cb_sim(q, context, data):
    user_id = q.from_user.id
    key = data.split(":", 1)[1] if ":" in data else ""
    info = song_search_cache.get(key)
    if not info:
        await _answer(q, "انتهت صلاحية النتيجة، ابحث تاني.", True)
        return
    channel = (info.get("channel") or "").strip()
    if channel:
        query = channel
    else:
        words = re.sub(r"[\[\]()|]", " ", info.get("title") or "").split()
        query = " ".join(words[:4]) or info.get("title") or ""
    await _answer(q)
    await do_search_and_show(
        q,
        context,
        user_id,
        query,
        title=f"🎯 مشابه لـ {_clip(info.get('title') or '', 30)}",
        limit=8,
        exclude_id=info["video_id"],
    )


async def cb_set(q, context, data):
    user_id = q.from_user.id
    parts = data.split(":")
    if len(parts) == 3 and parts[1] == "res":
        try:
            store.set_pref_results(user_id, int(parts[2]))
        except ValueError:
            pass
        await _answer(q, "✅ اتظبط")
    else:
        await _answer(q)
    text, kb = settings_view(user_id)
    await _edit_panel(q, text, kb)


async def cb_hist(q, context, data):
    user_id = q.from_user.id
    parts = data.split(":")
    arg = parts[1] if len(parts) > 1 else ""
    if arg == "clear":
        store.clear_history(user_id)
        await _answer(q, "🗑 السجل اتمسح")
        text, kb = history_view(user_id)
        await _edit_panel(q, text, kb)
        return
    try:
        hid = int(arg)
    except ValueError:
        await _answer(q)
        return
    row = store.history_item(user_id, hid)
    if not row:
        await _answer(q, "البحث ده مش موجود في السجل.", True)
        return
    await _answer(q)
    await do_search_and_show(q, context, user_id, row["query"], title=row["query"])


# ══════════════════════════════════════════════════════
# 👑  لوحة الأدمن
# ══════════════════════════════════════════════════════
async def run_broadcast(update, context, text):
    """بيبعت رسالة لكل المستخدمين (غير المحظورين)."""
    admin_id = update.effective_user.id
    if not is_admin(admin_id):
        return
    ids = store.all_user_ids()
    sent = failed = skipped = 0
    for tid in ids:
        if store.is_banned(tid):
            skipped += 1
            continue
        try:
            await context.bot.send_message(chat_id=tid, text=text, parse_mode="HTML")
            sent += 1
        except Exception as e:
            failed += 1
            logger.warning("broadcast -> %s: %s", tid, e)
        await asyncio.sleep(0.05)
    await update.effective_message.reply_text(
        f"📣 <b>خلصت</b>\n{HR}\n"
        f"▸ اتبعتت: <b>{sent}</b>\n"
        f"▸ فشلت: <b>{failed}</b>\n"
        f"▸ محظورين اتخطّوا: <b>{skipped}</b>",
        parse_mode="HTML",
    )


async def cb_adm(q, context, data):
    user_id = q.from_user.id
    if not is_admin(user_id):
        await _answer(q, "لوحة الأدمن للأدمن بس.", True)
        return
    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else "panel"

    if action == "stats":
        await _answer(q)
        text, kb = admin_stats_view()
        await _edit_panel(q, text, kb)
        return

    if action == "users":
        page = 0
        if len(parts) > 2:
            try:
                page = max(0, int(parts[2]))
            except ValueError:
                page = 0
        await _answer(q)
        text, kb = admin_users_view(page)
        await _edit_panel(q, text, kb)
        return

    if action == "ban":
        if len(parts) != 3:
            await _answer(q)
            return
        try:
            target = int(parts[2])
        except ValueError:
            await _answer(q, "الـ ID غلط.", True)
            return
        row = store.find_user(target)
        if not row:
            await _answer(q, "المستخدم مش موجود في الداتابيز.", True)
            return
        if target == user_id:
            await _answer(q, "مش هتحظر نفسك 🙂", True)
            return
        new_state = not bool(row["banned"])
        store.set_ban(target, new_state)
        await _answer(q, "🚫 اتحظر" if new_state else "✅ اتفك الحظر")
        text, kb = admin_users_view(0)
        await _edit_panel(q, text, kb)
        return

    if action == "err":
        await _answer(q)
        text, kb = admin_errors_view()
        await _edit_panel(q, text, kb)
        return

    if action == "bc":
        _set_state(context, "broadcast")
        await _answer(q)
        await _edit_panel(
            q,
            f"{te('bell', '📣')} <b>رسالة جماعية</b>\n{HR}\n"
            f"▸ ابعت نص الرسالة دلوقتي وهتتبعت لكل المستخدمين.\n"
            f"▸ /cancel للإلغاء.",
            InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🔙 لوحة الأدمن", callback_data="s:admin")],
                    [InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")],
                ]
            ),
        )
        return

    await _answer(q)
    text, kb = admin_panel_view()
    await _edit_panel(q, text, kb)


# ══════════════════════════════════════════════════════
# 🧭  راوتر الأزرار
# ══════════════════════════════════════════════════════
ROUTES = {
    "s": cb_screen,
    "sr": cb_result,
    "srp": cb_page,
    "sres": cb_sres,
    "card": cb_card,
    "more": cb_more,
    "fav": cb_fav,
    "fv": cb_fv,
    "pl": cb_pl,
    "pli": cb_pli,
    "plx": cb_plx,
    "mo": cb_mood,
    "sim": cb_sim,
    "set": cb_set,
    "hs": cb_hist,
    "adm": cb_adm,
}


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    user_id = update.effective_user.id
    try:
        store.touch_user(update.effective_user)
    except Exception:
        pass
    _bootstrap_owner(update.effective_user)
    if store.is_banned(user_id):
        await _answer(q, BANNED_TEXT, True)
        return
    try:
        if data.startswith("dlv_") or data.startswith("dla_"):
            await cb_download(q, context)
            return
        head = data.split(":", 1)[0]
        handler = ROUTES.get(head)
        if handler is None:
            await _answer(q)
            return
        await handler(q, context, data)
    except Exception as e:
        logger.exception("callback error (%s): %s", data[:40], e)
        store.log_error(user_id, "callback:" + data[:40], traceback.format_exc(limit=3))
        await _answer(q, "حصل خطأ، جرب تاني.", True)


# ══════════════════════════════════════════════════════
# ⌨️  هاندلر الرسائل النصية
# ══════════════════════════════════════════════════════
async def handle_song_trigger(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> bool:
    song_trigger, song_query = _extract_song_query(text)
    if song_trigger:
        if not song_query:
            await update.effective_message.reply_text(
                f"{te('user', '▸')} اكتب اسم الأغنية بعد الكلمة كده:\n"
                f"<code>{song_trigger} اسم الأغنية</code>",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")]]
                ),
            )
            return True
        await download_song(update, context, song_query)
        return True
    return False


async def handle_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    msg = update.effective_message
    text = (msg.text or "").strip()
    if not text:
        return
    try:
        store.touch_user(user)
    except Exception:
        pass
    _bootstrap_owner(user)
    if store.is_banned(user.id):
        await msg.reply_text(BANNED_TEXT)
        return

    # لينك يوتيوب؟
    m = YT_URL_RE.search(text)
    if m:
        await handle_link(update, context, m.group(1))
        return

    # في حالة مستنية رد؟
    state = _get_state(context)
    if state:
        name = state["name"]
        if name == "search":
            _clear_state(context)
            q = text
            trig, rest = _extract_song_query(q)
            if trig and rest:
                q = rest
            await do_search_from_text(msg, context, user.id, q)
            return
        if name == "search_lyrics":
            _clear_state(context)
            await do_search_from_text(msg, context, user.id, text + " lyrics", title=text)
            return
        if name == "pl_new":
            _clear_state(context)
            key = state.get("extra")
            pl_id, err = store.create_playlist(user.id, text)
            if not pl_id:
                await msg.reply_text(
                    f"{te('star', '✕')} {err or 'مش قدرت أعمل القائمة.'}",
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup(
                        [[InlineKeyboardButton("🔙 القوائم", callback_data="s:pl")]]
                    ),
                )
                return
            if key and key in song_search_cache:
                store.add_playlist_item(pl_id, item_from_info(song_search_cache[key]))
            view = playlist_view(user.id, pl_id) or playlists_view(user.id)
            await msg.reply_text(view[0], parse_mode="HTML", reply_markup=view[1])
            return
        if name == "broadcast":
            _clear_state(context)
            if not is_admin(user.id):
                return
            await run_broadcast(update, context, text)
            return
        _clear_state(context)

    # الكلمات القديمة (بحث/يوت/تشغيل) — زي الأول بالظبط
    if await handle_song_trigger(update, context, text):
        return

    # أي نص تاني = بحث مباشر
    await do_search_from_text(msg, context, user.id, text)


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        f"{te('star', '✕')} التعرف على الأغنية من مقطع صوتي محتاج خدمة مدفوعة (زي Shazam) "
        f"ومش متاح في البوت.\n{HR}\n▸ اكتب اسم الأغنية أو جزء من كلماتها وأنا أجيبها.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🏠 الرئيسية", callback_data="s:main")]]
        ),
    )


# ══════════════════════════════════════════════════════
# 📌 الأوامر
# ══════════════════════════════════════════════════════
def _bootstrap_owner(user):
    """أول مستخدم يتعامل مع البوت يبقى صاحبه (لو مفيش ADMIN_IDS في .env)."""
    try:
        if ADMIN_IDS or store.get_setting("owner_id"):
            return
        store.set_setting("owner_id", user.id)
        logger.info("اتسجل صاحب البوت: %s", user.id)
    except Exception as e:
        logger.warning("bootstrap owner: %s", e)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    try:
        store.touch_user(user)
    except Exception as e:
        logger.warning("start touch: %s", e)
    _bootstrap_owner(user)
    _clear_state(context)
    text, kb = main_menu_view(user.id)
    await update.effective_message.reply_text(text, parse_mode="HTML", reply_markup=kb)


async def menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start_command(update, context)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text, kb = help_view(update.effective_user.id)
    await update.effective_message.reply_text(text, parse_mode="HTML", reply_markup=kb)


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    _clear_state(context)
    text, kb = main_menu_view(update.effective_user.id)
    await update.effective_message.reply_text(
        f"{te('check', '✅')} تمام، لغيت العملية.\n{HR}\n" + text,
        parse_mode="HTML",
        reply_markup=kb,
    )


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        await update.effective_message.reply_text(
            f"{te('star', '✕')} لوحة الأدمن للأدمن بس.\n"
            f"▸ الـ ID بتاعك: <code>{user.id}</code>",
            parse_mode="HTML",
        )
        return
    text, kb = admin_panel_view()
    await update.effective_message.reply_text(text, parse_mode="HTML", reply_markup=kb)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Unhandled exception", exc_info=context.error)
    try:
        uid = None
        if isinstance(update, Update) and update.effective_user:
            uid = update.effective_user.id
        store.log_error(uid, "unhandled", traceback.format_exc(limit=4))
    except Exception:
        pass


# ══════════════════════════════════════════════════════
# 🤖 تشغيل البوت
# ══════════════════════════════════════════════════════
def build_app() -> Application:
    app: Application = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .read_timeout(600)
        .write_timeout(600)
        .connect_timeout(60)
        .pool_timeout(60)
        .build()
    )

    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("menu", menu_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("cancel", cancel_command))
    app.add_handler(CommandHandler("admin", admin_command))
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND & filters.UpdateType.MESSAGE,
            handle_text_message,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.VOICE | filters.AUDIO | filters.VIDEO_NOTE,
            handle_voice,
        )
    )
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_error_handler(error_handler)
    return app


def main():
    if not re.fullmatch(r"\d+:[\w-]{30,}", BOT_TOKEN or ""):
        raise SystemExit(
            "BOT_TOKEN شكله غلط.\n"
            "حط التوكن في ملف .env جنب الملف بالشكل ده:\n"
            'TOKEN = "123456:ABC..."'
        )

    app = build_app()
    logger.info("MelodyBot شغال دلوقتي...")
    app.run_polling(allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY])


if __name__ == "__main__":
    main()
