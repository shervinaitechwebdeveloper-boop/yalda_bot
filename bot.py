import asyncio
import json
import logging
import math
import random
import sqlite3
import wave
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types
import httpx
from PIL import Image, ImageDraw, ImageFilter
import qrcode
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest

# ==========================================
# تنظیمات مستقیم ربات (بدون نیاز به .env)
# ==========================================
TELEGRAM_BOT_TOKEN = "9262980507:AAGHcPJnskkWcFO2y1GvrqhGMeSyGOCdPjs"
GEMINI_API_KEY = "AQ.Ab8RN6Lk_22GZh9ARzmuDa6bKDU1BsHoL372wNANCVUHfJLoJQ"
BOT_USERNAME = "ShervinAITechYalda_bot"
ADMIN_IDS = {123456789}
HF_TOKEN = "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"
HF_IMAGE_MODEL = "stabilityai/sdxl-turbo"

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = BASE_DIR / "shervin_yalda.db"

QUIZ_PATH = DATA_DIR / "quiz.json"
GANJOOR_CAT_URL = "https://api.ganjoor.net/api/ganjoor/cat/{cat_id}"
GANJOOR_POEM_URL = "https://api.ganjoor.net/api/ganjoor/poem/{poem_id}"
GANJOOR_RANDOM_URL = "https://api.ganjoor.net/api/ganjoor/poem/random"
HAFEZ_API_FALLBACK_URL = "https://api.hafez.rest/"

THEMES = {
    "royal": {
        "name": "سرمه‌ای طلایی",
        "bg": (22, 18, 40),
        "border": (212, 175, 55),
        "title": (245, 215, 110),
        "text": (250, 246, 240),
        "accent": (235, 140, 120),
    },
    "pomegranate": {
        "name": "اناری یلدایی",
        "bg": (58, 14, 24),
        "border": (238, 190, 92),
        "title": (255, 224, 150),
        "text": (255, 245, 240),
        "accent": (255, 155, 140),
    },
    "turquoise": {
        "name": "فیروزه‌ای سنتی",
        "bg": (12, 42, 48),
        "border": (220, 185, 105),
        "title": (175, 240, 230),
        "text": (245, 250, 250),
        "accent": (245, 200, 120),
    },
}

INTENTS = {
    "love": "عشق و عاطفه",
    "study": "تحصیل و دانش",
    "work": "کار و روزی",
    "family": "خانواده و دوستی",
    "future": "آینده و سفر",
    "free": "نیت آزاد",
}

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

WHEEL_PRIZES = [
    ("🌟 ۵۰ امتیاز یلدایی!", 50),
    ("🍉 پیام خوش‌یمن: خبر خوبی در راه است!", 15),
    ("💎 ۱۰۰ امتیاز ویژه شب یلدا!", 100),
    ("🎵 پیشنهاد: امشب با خانواده شعر بخوانید!", 20),
    ("🧿 یک آرزوی زیبا امشب برایت روشن می‌شود!", 30),
]

TEXT_MODELS = [
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
]

_gemini_client = genai.Client(api_key=GEMINI_API_KEY) if (GEMINI_API_KEY or "").strip() else None


# ==========================================
# دیتابیس (SQLite)
# ==========================================
def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                score INTEGER DEFAULT 0,
                is_banned INTEGER DEFAULT 0,
                theme TEXT DEFAULT 'royal',
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS fal_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                fal_id INTEGER NOT NULL,
                fal_title TEXT NOT NULL,
                intent TEXT,
                is_daily INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS time_capsules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                message TEXT NOT NULL,
                open_at TEXT NOT NULL,
                delivered INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS seen_fals (
                user_id INTEGER NOT NULL,
                fal_id INTEGER NOT NULL,
                seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, fal_id)
            );
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                memory_type TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )


def upsert_user(user_id: int, username: str | None, first_name: str | None) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO users (user_id, username, first_name)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                first_name = excluded.first_name
            """,
            (user_id, username or "", first_name or "دوست یلدایی"),
        )


def is_user_banned(user_id: int) -> bool:
    with get_conn() as conn:
        row = conn.execute("SELECT is_banned FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return bool(row and row["is_banned"])


def set_user_ban(user_id: int, banned: bool) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE users SET is_banned = ? WHERE user_id = ?", (1 if banned else 0, user_id))


def get_user_theme(user_id: int) -> str:
    with get_conn() as conn:
        row = conn.execute("SELECT theme FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return row["theme"] if row else "royal"


def set_user_theme(user_id: int, theme: str) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE users SET theme = ? WHERE user_id = ?", (theme, user_id))


def add_score(user_id: int, points: int) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE users SET score = score + ? WHERE user_id = ?", (points, user_id))


def get_leaderboard(limit: int = 10) -> list[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute(
            "SELECT user_id, first_name, score FROM users ORDER BY score DESC LIMIT ?",
            (limit,),
        ).fetchall()


def save_fal(user_id: int, fal_id: int, fal_title: str, intent: str, is_daily: bool = False) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO fal_history (user_id, fal_id, fal_title, intent, is_daily)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, fal_id, fal_title, intent, 1 if is_daily else 0),
        )
        return cur.lastrowid


def has_daily_fal_today(user_id: int) -> bool:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM fal_history WHERE user_id = ? AND is_daily = 1 AND created_at LIKE ? LIMIT 1",
            (user_id, f"{today}%"),
        ).fetchone()
        return bool(row)


def add_time_capsule(user_id: int, message: str, open_at: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO time_capsules (user_id, message, open_at) VALUES (?, ?, ?)",
            (user_id, message, open_at),
        )


def get_due_capsules(now_iso: str) -> list[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM time_capsules WHERE delivered = 0 AND open_at <= ?",
            (now_iso,),
        ).fetchall()


def mark_capsule_delivered(capsule_id: int) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE time_capsules SET delivered = 1 WHERE id = ?", (capsule_id,))


def add_memory(user_id: int, memory_type: str, content: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO memories (user_id, memory_type, content) VALUES (?, ?, ?)",
            (user_id, memory_type, content),
        )


def get_memories(user_id: int, limit: int = 10) -> list[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM memories WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()


def get_stats() -> dict:
    with get_conn() as conn:
        return {
            "total_users": conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
            "total_fals": conn.execute("SELECT COUNT(*) FROM fal_history").fetchone()[0],
            "total_capsules": conn.execute("SELECT COUNT(*) FROM time_capsules").fetchone()[0],
            "total_memories": conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0],
        }


def get_all_user_ids() -> list[int]:
    with get_conn() as conn:
        return [r["user_id"] for r in conn.execute("SELECT user_id FROM users WHERE is_banned = 0").fetchall()]


def mark_fal_seen(user_id: int, fal_id: int) -> None:
    with get_conn() as conn:
        conn.execute("INSERT OR IGNORE INTO seen_fals (user_id, fal_id) VALUES (?, ?)", (user_id, fal_id))


def get_seen_fal_ids(user_id: int) -> set[int]:
    with get_conn() as conn:
        return {int(r["fal_id"]) for r in conn.execute("SELECT fal_id FROM seen_fals WHERE user_id = ?", (user_id,)).fetchall()}


# ==========================================
# کیبوردها
# ==========================================
def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🔮 گرفتن فال حافظ", callback_data="menu:fal"),
                InlineKeyboardButton("☀️ فال روزانه", callback_data="daily_fal"),
            ],
            [
                InlineKeyboardButton("🎯 مسابقه حدس شعر", callback_data="quiz:start"),
                InlineKeyboardButton("🎡 گردونه شانس یلدا", callback_data="wheel:spin"),
            ],
            [
                InlineKeyboardButton("💌 نامه به حافظ", callback_data="letter:start"),
                InlineKeyboardButton("🎁 کپسول زمان", callback_data="capsule:start"),
            ],
            [
                InlineKeyboardButton("🎁 پیشنهاد هدیه یلدا", callback_data="gift:start"),
                InlineKeyboardButton("🌙 آلبوم خاطرات", callback_data="album:view"),
            ],
            [
                InlineKeyboardButton("🎨 انتخاب تم کارت", callback_data="theme:menu"),
                InlineKeyboardButton("🏆 جدول امتیازات", callback_data="leaderboard"),
            ],
        ]
    )


def intents_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(INTENTS["love"], callback_data="intent:love"),
                InlineKeyboardButton(INTENTS["study"], callback_data="intent:study"),
            ],
            [
                InlineKeyboardButton(INTENTS["work"], callback_data="intent:work"),
                InlineKeyboardButton(INTENTS["family"], callback_data="intent:family"),
            ],
            [
                InlineKeyboardButton(INTENTS["future"], callback_data="intent:future"),
                InlineKeyboardButton(INTENTS["free"], callback_data="intent:free"),
            ],
        ]
    )


def fal_actions_kb(fal_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🤖 تفسیر Gemini", callback_data=f"ai_meaning:{fal_id}"),
                InlineKeyboardButton("📖 معنی بیت‌به‌بیت", callback_data=f"verses:{fal_id}"),
            ],
            [
                InlineKeyboardButton("🎙 خواندن صوتی (Gemini TTS)", callback_data=f"voice:{fal_id}"),
                InlineKeyboardButton("🎲 فال جدید", callback_data="menu:fal"),
            ],
            [InlineKeyboardButton("🏠 منوی اصلی", callback_data="home")],
        ]
    )


def themes_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(v["name"], callback_data=f"theme:set:{k}")] for k, v in THEMES.items()]
        + [[InlineKeyboardButton("🏠 بازگشت", callback_data="home")]]
    )


# ==========================================
# سرویس حافظ (صرفاً آنلاین)
# ==========================================
def _headers() -> dict[str, str]:
    return {"User-Agent": "ShervinYaldaBot/4.3", "Accept": "application/json"}


def _parse_poem_payload(data: dict[str, Any], fallback_id: int) -> dict[str, Any] | None:
    verses_raw = data.get("verses") or []
    lines = [str(v.get("text", "")).strip() for v in verses_raw if isinstance(v, dict) and v.get("text")]
    poem_text = "\n".join(lines[:10]) if lines else str(data.get("plainText") or "").strip()
    if not poem_text:
        return None
    pid = int(data.get("id") or fallback_id)
    return {
        "id": pid,
        "title": str(data.get("title") or f"غزل #{pid}").strip(),
        "poem": poem_text,
        "meaning": "تفسیر ادبی این غزل را با دکمه «تفسیر Gemini» دریافت کنید.",
        "verses": lines[:6],
        "mood": "امید و روشنایی",
    }


def _fetch_online_ghazal_strict() -> dict[str, Any]:
    errors: list[str] = []
    with httpx.Client(timeout=15.0, headers=_headers(), follow_redirects=True) as client:
        try:
            resp = client.get(GANJOOR_RANDOM_URL, params={"poetId": 2, "catId": 24})
            if resp.status_code == 200 and isinstance(resp.json(), dict):
                fal = _parse_poem_payload(resp.json(), random.randint(10000, 99999))
                if fal:
                    return fal
            errors.append(f"ganjoor:{resp.status_code}")
        except Exception as exc:
            errors.append(f"ganjoor:{exc}")

        try:
            resp = client.get(HAFEZ_API_FALLBACK_URL)
            if resp.status_code == 200 and isinstance(resp.json(), dict):
                data = resp.json()
                poem_raw = str(data.get("poem") or data.get("RHYTHM") or "").strip()
                if poem_raw:
                    lines = [line.strip() for line in poem_raw.splitlines() if line.strip()]
                    poem_text = "\n".join(lines[:10]) if lines else poem_raw
                    return {
                        "id": abs(hash(poem_text)) % 900000 + 100000,
                        "title": str(data.get("title") or "غزل حافظ").strip(),
                        "poem": poem_text,
                        "meaning": str(data.get("meaning") or "تفسیر را با Gemini بگیرید.").strip(),
                        "verses": lines[:6],
                        "mood": "امید و روشنایی",
                    }
            errors.append(f"hafez.rest:{resp.status_code}")
        except Exception as exc:
            errors.append(f"hafez.rest:{exc}")

    raise RuntimeError("دریافت آنلاین غزل ناموفق بود: " + " | ".join(errors))


def sync_hafez_pool(force_refresh: bool = False) -> list[dict[str, Any]]:
    with httpx.Client(timeout=20.0, headers=_headers(), follow_redirects=True) as client:
        resp = client.get(GANJOOR_CAT_URL.format(cat_id=24))
        if resp.status_code == 200 and isinstance(resp.json(), dict):
            poems = resp.json().get("poems") or []
            if poems:
                return poems
    return [_fetch_online_ghazal_strict()]


def get_fal_by_id(fal_id: int) -> dict[str, Any] | None:
    try:
        with httpx.Client(timeout=15.0, headers=_headers(), follow_redirects=True) as client:
            resp = client.get(GANJOOR_POEM_URL.format(poem_id=int(fal_id)))
            if resp.status_code == 200 and isinstance(resp.json(), dict):
                return _parse_poem_payload(resp.json(), int(fal_id))
    except Exception as exc:
        logger.warning("Online poem fetch failed: %s", exc)
    return _fetch_online_ghazal_strict()


def get_random_fal(exclude_ids: set[int] | None = None) -> tuple[dict[str, Any], bool]:
    seen = {int(x) for x in (exclude_ids or set())}
    for _ in range(4):
        fal = _fetch_online_ghazal_strict()
        if int(fal["id"]) not in seen:
            return fal, False
    return _fetch_online_ghazal_strict(), True


def get_random_quiz() -> dict[str, Any]:
    if QUIZ_PATH.exists():
        try:
            data = json.loads(QUIZ_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return random.choice(data)
        except Exception:
            pass
    return {
        "prompt": "مصرع «که عشق آسان نمود اول ولی افتاد مشکل‌ها» از کیست؟",
        "options": ["حافظ", "سعدی", "مولانا", "فردوسی"],
        "answer": 0,
    }


# ==========================================
# هوش مصنوعی و صدا (Gemini)
# ==========================================
def _ask_gemini(prompt: str, fallback: str) -> str:
    if not _gemini_client:
        return fallback
    for model_name in TEXT_MODELS:
        try:
            resp = _gemini_client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(http_options=types.HttpOptions(timeout=25000)),
            )
            if (resp.text or "").strip():
                return resp.text.strip()
        except Exception as exc:
            logger.warning("Model %s failed: %s", model_name, exc)
    return fallback


def interpret_fal_ai(title: str, poem: str, intent_label: str) -> str:
    return _ask_gemini(
        f"یک تفسیر کوتاه، ادبی و الهام‌بخش برای {title} با نیت «{intent_label}» بنویس.\n{poem}",
        "این فال پیام امید، صبر و روشن‌بینی دارد.",
    )


def verse_by_verse_ai(poem: str) -> str:
    return _ask_gemini(
        f"ابیات زیر را بیت‌به‌بیت و روان معنی کن:\n{poem}",
        "امکان دریافت معنی بیت‌به‌بیت در این لحظه وجود نداشت.",
    )


def letter_to_hafez_ai(letter_text: str) -> str:
    return _ask_gemini(
        f"به عنوان حافظ شیرازی، به این نامه پاسخ کوتاه و شاعرانه بده:\n{letter_text}",
        "ای دل مباش یک دم خالی ز عشق و مستی؛ فردا روشن‌تر است.",
    )


def gift_suggestion_ai(recipient: str) -> str:
    return _ask_gemini(
        f"برای شب یلدا ۳ پیشنهاد هدیه خلاقانه و فرهنگی برای «{recipient}» بده.",
        "انار شب یلدا، دیوان حافظ جیبی و یک یادداشت دست‌نویس.",
    )


def _synthesize_wav_sync(text: str, voice_name: str = "Kore", timeout_sec: int = 90) -> BytesIO:
    api_key = (GEMINI_API_KEY or "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY تنظیم نشده است.")
    clean_text = " ".join(text.split())[:700]
    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=timeout_sec * 1000))

    configs = [
        types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice_name)
                )
            ),
        ),
        types.GenerateContentConfig(response_modalities=["AUDIO"]),
    ]

    response = None
    last_err: Exception | None = None
    for cfg in configs:
        try:
            response = client.models.generate_content(
                model="gemini-2.5-flash-preview-tts",
                contents=clean_text,
                config=cfg,
            )
            break
        except Exception as exc:
            last_err = exc
            if "speechConfig" not in str(exc) and "INVALID_ARGUMENT" not in str(exc):
                raise

    if response is None:
        raise RuntimeError(f"TTS ناموفق بود: {last_err}")

    for cand in getattr(response, "candidates", None) or []:
        for part in getattr(getattr(cand, "content", None), "parts", None) or []:
            inline = getattr(part, "inline_data", None)
            mime = (getattr(inline, "mime_type", "") or "").lower()
            data = getattr(inline, "data", None)
            if not inline or not data or not mime.startswith("audio/"):
                continue

            if "wav" in mime:
                out = BytesIO(data)
                out.name = "hafez_voice.wav"
                return out

            out = BytesIO()
            out.name = "hafez_voice.wav"
            with wave.open(out, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(data)
            out.seek(0)
            return out

    raise RuntimeError("پاسخ صوتی از Gemini TTS دریافت نشد.")


async def text_to_speech_wav(text: str, voice_name: str = "Kore") -> BytesIO:
    return await asyncio.to_thread(_synthesize_wav_sync, text, voice_name, 90)


# ==========================================
# کارت و تصویر
# ==========================================
def _draw_rich_yalda_artwork(theme: dict, seed: int) -> Image.Image:
    width, height = 1080, 1350
    bg, border, accent, title_col = theme["bg"], theme["border"], theme["accent"], theme["title"]
    img = Image.new("RGB", (width, height), color=bg)
    px = img.load()
    for y in range(height):
        glow = math.sin((y / max(height - 1, 1)) * math.pi) * 24
        row_col = (
            min(255, max(0, int(bg[0] + glow * 0.8))),
            min(255, max(0, int(bg[1] + glow * 0.4))),
            min(255, max(0, int(bg[2] + glow * 1.1))),
        )
        for x in range(width):
            px[x, y] = row_col

    glow_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow_layer)
    cx, cy = width // 2, 620
    for rad, alpha in [(420, 26), (310, 40), (210, 58)]:
        gdraw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(title_col[0], title_col[1], title_col[2], alpha))
    img = Image.alpha_composite(img.convert("RGBA"), glow_layer.filter(ImageFilter.GaussianBlur(45))).convert("RGB")
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([40, 40, width - 40, height - 40], radius=36, outline=border, width=6)
    draw.ellipse([cx - 88, cy - 88, cx + 88, cy + 88], fill=(135, 22, 38), outline=title_col, width=4)
    return img


def generate_fal_card(fal_id: int, title: str, theme_key: str = "royal") -> BytesIO:
    theme = THEMES.get(theme_key, THEMES["royal"])
    img: Image.Image | None = None
    if HF_TOKEN and HF_TOKEN.strip():
        try:
            with httpx.Client(timeout=45.0) as client:
                resp = client.post(
                    f"https://router.huggingface.co/hf-inference/models/{HF_IMAGE_MODEL}",
                    headers={"Authorization": f"Bearer {HF_TOKEN}"},
                    json={"inputs": f"Persian Yalda night illustration inspired by Hafez ({title})"},
                )
                if resp.status_code == 200 and resp.headers.get("content-type", "").startswith("image/"):
                    img = Image.open(BytesIO(resp.content)).convert("RGB").resize((1080, 1350))
                else:
                    logger.warning("HF image failed (%s): %s", resp.status_code, resp.text[:200])
        except Exception as exc:
            logger.warning("HF image error: %s", exc)
    if img is None:
        img = _draw_rich_yalda_artwork(theme, seed=fal_id)

    qr = qrcode.make(f"https://t.me/{BOT_USERNAME}?start=fal_{fal_id}").resize((156, 156))
    qr_box = Image.new("RGB", (172, 172), color=(255, 255, 255))
    qr_box.paste(qr, (8, 8))
    img.paste(qr_box, (1080 - 228, 1350 - 228))

    out = BytesIO()
    out.name = f"shervin_yalda_fal_{fal_id}.png"
    img.save(out, format="PNG")
    out.seek(0)
    return out


def generate_opening_gif(theme_key: str = "royal") -> BytesIO:
    theme = THEMES.get(theme_key, THEMES["royal"])
    frames = []
    width, height = 720, 480
    for step in range(8):
        img = Image.new("RGB", (width, height), color=theme["bg"])
        draw = ImageDraw.Draw(img)
        spread = 40 + step * 38
        cx = width // 2
        draw.rounded_rectangle([cx - spread, 80, cx, height - 80], radius=16, fill=(242, 232, 210), outline=theme["border"], width=4)
        draw.rounded_rectangle([cx, 80, cx + spread, height - 80], radius=16, fill=(248, 240, 222), outline=theme["border"], width=4)
        frames.append(img)
    out = BytesIO()
    out.name = "divan_open.gif"
    frames[0].save(out, format="GIF", save_all=True, append_images=frames[1:], duration=160, loop=0)
    out.seek(0)
    return out


# ==========================================
# هندلرها و اجرای ربات
# ==========================================
async def guard_user(update: Update) -> bool:
    user = update.effective_user
    if not user:
        return False
    upsert_user(user.id, user.username, user.first_name)
    if is_user_banned(user.id):
        if update.message:
            await update.message.reply_text("⛔ حساب شما مسدود شده است.")
        return False
    return True


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await guard_user(update):
        return
    if context.args and context.args[0].startswith("fal_"):
        fal = get_fal_by_id(int(context.args[0].split("_")[1]))
        if fal:
            await send_fal_card(update, fal, "لینک اختصاصی")
            return
    await update.message.reply_text(
        "🍉 <b>به Shervin Yalda خوش آمدید!</b>\nاز منوی زیر انتخاب کنید:",
        parse_mode="HTML",
        reply_markup=main_menu_kb(),
    )


async def send_fal_card(
    update: Update,
    fal: dict,
    intent_label: str,
    is_daily: bool = False,
    partner_name: str | None = None,
    cycled: bool = False,
) -> None:
    user = update.effective_user
    theme = get_user_theme(user.id)
    save_fal(user.id, fal["id"], fal["title"], intent_label, is_daily=is_daily)
    mark_fal_seen(user.id, int(fal["id"]))
    add_score(user.id, 10)
    target = update.callback_query.message if update.callback_query else update.message
    card = generate_fal_card(fal["id"], fal["title"], theme)
    pair_line = f" (مشترک با {partner_name})" if partner_name else ""
    cycle_note = "\n♻️ چرخه از نو شروع شد." if cycled else ""
    caption = f"✨ <b>{fal['title']}</b>{pair_line}\n🎯 نیت: {intent_label}\n\n{fal['poem']}{cycle_note}"
    await target.reply_photo(photo=card, caption=caption, parse_mode="HTML", reply_markup=fal_actions_kb(fal["id"]))


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await guard_user(update):
        return
    query = update.callback_query
    if query:
        try:
            await query.answer()
        except BadRequest:
            pass
    data = query.data
    user = update.effective_user

    if data == "home":
        await query.message.reply_text("منوی اصلی Shervin Yalda:", reply_markup=main_menu_kb())
    elif data == "menu:fal":
        await query.message.reply_text("نیت خود را انتخاب کنید:", reply_markup=intents_kb())
    elif data.startswith("intent:"):
        intent_label = INTENTS.get(data.split(":")[1], "نیت آزاد")
        context.user_data["last_intent"] = intent_label
        fal, cycled = get_random_fal(get_seen_fal_ids(user.id))
        await query.message.reply_animation(animation=generate_opening_gif(get_user_theme(user.id)), caption="در حال گشودن دیوان...")
        await send_fal_card(update, fal, intent_label, cycled=cycled)
    elif data == "daily_fal":
        if has_daily_fal_today(user.id):
            await query.message.reply_text("☀️ شما امروز فال روزانه خود را گرفته‌اید.")
        else:
            fal, cycled = get_random_fal(get_seen_fal_ids(user.id))
            await send_fal_card(update, fal, "فال روزانه", is_daily=True, cycled=cycled)
    elif data.startswith("ai_meaning:"):
        fal = get_fal_by_id(int(data.split(":")[1]))
        if fal:
            await query.message.reply_text(interpret_fal_ai(fal["title"], fal["poem"], context.user_data.get("last_intent", "نیت آزاد")))
    elif data.startswith("verses:"):
        fal = get_fal_by_id(int(data.split(":")[1]))
        if fal:
            await query.message.reply_text("📖 " + verse_by_verse_ai(fal["poem"]))
    elif data.startswith("voice:"):
        fal = get_fal_by_id(int(data.split(":")[1]))
        if fal:
            try:
                audio = await text_to_speech_wav(f"{fal['title']}. {fal['poem']}")
                await query.message.reply_audio(audio=audio, title=fal["title"])
            except Exception as e:
                await query.message.reply_text(f"خطا در تولید صدا: {e}")
    elif data == "leaderboard":
        rows = get_leaderboard(10)
        lines = ["🏆 <b>برترین‌ها:</b>"] + [f"{i}. {r['first_name']} — {r['score']}" for i, r in enumerate(rows, 1)]
        await query.message.reply_text("\n".join(lines), parse_mode="HTML")
    elif data == "theme:menu":
        await query.message.reply_text("🎨 تم کارت را انتخاب کنید:", reply_markup=themes_kb())
    elif data.startswith("theme:set:"):
        key = data.split(":")[2]
        if key in THEMES:
            set_user_theme(user.id, key)
            await query.message.reply_text(f"✅ تم روی «{THEMES[key]['name']}» تنظیم شد.")
    elif data == "wheel:spin":
        label, pts = random.choice(WHEEL_PRIZES)
        add_score(user.id, pts)
        await query.message.reply_text(f"🎡 <b>{label}</b>", parse_mode="HTML")
    elif data == "quiz:start":
        q = get_random_quiz()
        context.user_data["quiz_answer"] = q["answer"]
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(opt, callback_data=f"quiz:ans:{i}")] for i, opt in enumerate(q["options"])])
        await query.message.reply_text(f"🎯 {q['prompt']}", reply_markup=kb)
    elif data.startswith("quiz:ans:"):
        if int(data.split(":")[2]) == context.user_data.get("quiz_answer"):
            add_score(user.id, 30)
            await query.message.reply_text("✅ آفرین! (+30 امتیاز)")
        else:
            await query.message.reply_text("❌ اشتباه بود.")
    elif data in ("letter:start", "capsule:start", "gift:start"):
        context.user_data["awaiting"] = data.split(":")[0]
        await query.message.reply_text("متن خود را بنویسید:")
    elif data == "album:view":
        mems = get_memories(user.id, limit=8)
        text = "🌙 <b>آلبوم خاطرات:</b>\n" + "\n".join(f"• {m['content']}" for m in mems) if mems else "🌙 آلبوم خالی است."
        await query.message.reply_text(text, parse_mode="HTML")


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await guard_user(update):
        return
    mode = context.user_data.pop("awaiting", None)
    text = update.message.text.strip()
    user = update.effective_user
    if mode == "letter":
        add_memory(user.id, "letter", f"نامه به حافظ: {text[:80]}")
        await update.message.reply_text(f"💌 {letter_to_hafez_ai(text)}")
    elif mode == "capsule":
        add_time_capsule(user.id, text, (datetime.now(timezone.utc) + timedelta(days=1)).isoformat())
        await update.message.reply_text("🎁 کپسول زمان ثبت شد.")
    elif mode == "gift":
        await update.message.reply_text(f"🎁 {gift_suggestion_ai(text)}")


async def capsule_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    for cap in get_due_capsules(datetime.now(timezone.utc).isoformat()):
        try:
            await context.bot.send_message(chat_id=cap["user_id"], text=f"🎁 کپسول زمان شما باز شد:\n\n{cap['message']}")
            mark_capsule_delivered(cap["id"])
        except Exception as e:
            logger.warning("Capsule error: %s", e)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Error:", exc_info=context.error)


def main() -> None:
    init_db()
    try:
        pool = sync_hafez_pool()
        logger.info("Hafez online pool ready: %s ghazals", len(pool))
    except Exception as exc:
        logger.warning("Pool check failed: %s", exc)

    req = HTTPXRequest(connection_pool_size=20, connect_timeout=30.0, read_timeout=60.0, write_timeout=60.0, pool_timeout=30.0)
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).request(req).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(error_handler)
    if app.job_queue:
        app.job_queue.run_repeating(capsule_job, interval=3600, first=30)
    app.run_polling()


if __name__ == "__main__":
    main()
