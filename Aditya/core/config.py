import os

try:  # .env file se settings padho (agar python-dotenv installed ho)
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
STRING_SESSION = os.getenv("STRING_SESSION", "")
LOG_GROUP_ID = int(os.getenv("LOG_GROUP_ID", "0"))
OWNER_ID = int(os.getenv("OWNER_ID", "0"))
PORT = int(os.getenv("PORT", "10000"))

# Start message ke buttons ke links
SUPPORT_URL = os.getenv("SUPPORT_URL", "https://t.me/")
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/")
OWNER_URL = os.getenv("OWNER_URL", "https://t.me/NEXOR_BLAZE")
SOURCE_URL = os.getenv("SOURCE_URL", "https://github.com/")

# /start ke saath jaane wali image/video/gif ka link (khali chhodo to sirf text jayega)
START_IMAGE_URL = os.getenv("START_IMAGE_URL", "")

# ---------------------------------------------------------------------------
# Streaming API — apna khud ka stream_api/ server (is repo mein hai).
# STREAM_API_BASE = us server ka URL, STREAM_API_KEY = apni banayi hui key.
#   audio: {STREAM_API_BASE}/stream/audio/<video_id>?key=<STREAM_API_KEY>
# ---------------------------------------------------------------------------
# Default: bot apni hi API (same service) use karta hai. Alag server ho to env mein URL do.
STREAM_API_BASE = os.getenv("STREAM_API_BASE", f"http://127.0.0.1:{PORT}")
STREAM_API_KEY = os.getenv("STREAM_API_KEY", "")
# True = bot apni hi download engine seedha use karta hai (HTTP ke bina). Alag API ho to STREAM_API_BASE do.
LOCAL_STREAM = not os.getenv("STREAM_API_BASE", "").strip()

# Render apne aap deta hai — bot khud ko ping karke sleep hone se bachata hai
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "")
PING_INTERVAL = int(os.getenv("PING_INTERVAL", "600"))

# Assistant (userbot) ka username — group mein na ho to join karwane ke liye
ASSISTANT_USERNAME = os.getenv("ASSISTANT_USERNAME", "Mitsuriass")

