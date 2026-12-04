"""
Telegram -> MEGA video uploader (Render Web Service ready).
Numbering MEGA folder se hi nikalta hai, isliye restart par bhi nahi tutta.
"""
import os
import asyncio
from aiohttp import web
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from mega import Mega

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ["BOT_TOKEN"]
MEGA_EMAIL = os.environ["MEGA_EMAIL"]
MEGA_PASSWORD = os.environ["MEGA_PASSWORD"]
PORT = int(os.environ.get("PORT", "10000"))

MEGA_FOLDER = "TelegramUploads"
DOWNLOAD_DIR = "downloads"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

client = TelegramClient(StringSession(), API_ID, API_HASH)

m = Mega().login(MEGA_EMAIL, MEGA_PASSWORD)
folder = m.find(MEGA_FOLDER)
if not folder:
    m.create_folder(MEGA_FOLDER)
    folder = m.find(MEGA_FOLDER)
folder_id = folder[0]

lock = asyncio.Lock()  # ek time par ek video, taaki numbering sahi rahe
last_number = None  # memory me cache, har upload par MEGA se dobara na poochna pade


def next_count() -> int:
    """MEGA folder me maujood files ke number prefix se agla number."""
    highest = 0
    for f in m.get_files().values():
        if f.get("p") != folder_id:
            continue
        name = (f.get("a") or {}).get("n", "")
        prefix = name.split("_", 1)[0]
        if prefix.isdigit():
            highest = max(highest, int(prefix))
    return highest + 1


def is_video(msg) -> bool:
    if msg.video:
        return True
    doc = msg.document
    return bool(doc and doc.mime_type and doc.mime_type.startswith("video/"))


def original_name(msg) -> str:
    ext = (msg.file.ext if msg.file else None) or ".mp4"
    if msg.file and msg.file.name:
        return msg.file.name
    if msg.text:
        return msg.text.strip()[:60] + ext
    return "video" + ext


@client.on(events.NewMessage)
async def handler(event):
    msg = event.message
    if msg.text and msg.text.startswith("/start"):
        await event.reply("Video bhejo (HD ke liye File ke roop me), main MEGA par upload kar dunga.")
        return
    if not is_video(msg):
        return

    status = await event.reply("⏳ Queue me hai...")
    async with lock:
        path = None
        try:
            await status.edit("Download ho raha hai...")
            global last_number
            if last_number is None:
                last_number = await asyncio.to_thread(next_count) - 1
            count = last_number + 1
            new_name = f"{count}_{original_name(msg)}"
            path = os.path.join(DOWNLOAD_DIR, new_name)
            await client.download_media(msg, file=path)
            await status.edit(f"MEGA par upload ho raha hai: {new_name}")
            await asyncio.to_thread(m.upload, path, folder_id)
            last_number = count
            await status.edit(f"✅ Uploaded {count}\n{new_name}")
        except Exception as e:
            await status.edit(f"❌ Error: {e}")
        finally:
            if path and os.path.exists(path):
                os.remove(path)


async def main():
    # Render ko port chahiye (health check) + UptimeRobot isi ko ping karega
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="Bot chal raha hai"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()

    await client.start(bot_token=BOT_TOKEN)
    print("Bot chal raha hai...")
    await client.run_until_disconnected()


asyncio.run(main())
