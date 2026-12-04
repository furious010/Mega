"""
Telegram -> MEGA uploader (batch mode, Render ready).
1. Saari videos pehle download hoti hain.
2. Jab nayi video aani band ho jaye (IDLE_SECONDS) ya /upload bheja jaye,
   tab ek hi baar MEGA login karke saari videos order me upload hoti hain.
Numbering MEGA folder ke maujooda numbers ke baad se chalti hai.
"""
import os
import time
import uuid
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
IDLE_SECONDS = int(os.environ.get("IDLE_SECONDS", "60"))  # itni der koi nayi video na aaye to upload shuru

# Ek baar me disk par maximum kitna data rahe (MB). Render ke hisaab se badlo.
MAX_BATCH_BYTES = int(os.environ.get("MAX_BATCH_MB", "1000")) * 1024 * 1024

MEGA_FOLDER = "TelegramUploads"
DOWNLOAD_DIR = "downloads"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

client = TelegramClient(StringSession(), API_ID, API_HASH)

download_lock = asyncio.Lock()   # downloads order me
ready = []                       # download ho chuki videos: {"path","name","status"}
pending_downloads = 0
uploading_bytes = 0              # jo files abhi upload ho rahi hain (disk par hain)
last_activity = time.time()
force_upload = False

mega_client = None
folder_id = None


def mega_login():
    """Sirf ek baar login; session dobara use hota hai."""
    global mega_client, folder_id
    if mega_client is not None:
        return
    m = Mega().login(MEGA_EMAIL, MEGA_PASSWORD)
    folder = m.find(MEGA_FOLDER)
    if not folder:
        m.create_folder(MEGA_FOLDER)
        folder = m.find(MEGA_FOLDER)
    mega_client, folder_id = m, folder[0]


def highest_number() -> int:
    highest = 0
    for f in mega_client.get_files().values():
        if f.get("p") != folder_id:
            continue
        prefix = ((f.get("a") or {}).get("n", "")).split("_", 1)[0]
        if prefix.isdigit():
            highest = max(highest, int(prefix))
    return highest


def disk_used() -> int:
    return sum(j["size"] for j in ready) + uploading_bytes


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
    global pending_downloads, last_activity, force_upload
    msg = event.message

    if msg.text and msg.text.startswith("/start"):
        await event.reply(
            "Saari videos bhejo (HD ke liye File ke roop me). Download ke baad "
            f"{IDLE_SECONDS} sec me khud upload hongi, ya /upload bhejo."
        )
        return
    if msg.text and msg.text.startswith("/upload"):
        force_upload = True
        await event.reply(f"Upload shuru hoga. ({len(ready)} video taiyar)")
        return
    if not is_video(msg):
        return

    size = (msg.file.size if msg.file and msg.file.size else 0)
    if size > MAX_BATCH_BYTES:
        await event.reply(
            f"❌ Ye video {size // (1024*1024)} MB ki hai, limit {MAX_BATCH_BYTES // (1024*1024)} MB se badi. "
            "MAX_BATCH_MB badhao ya chhoti video bhejo."
        )
        return

    pending_downloads += 1
    last_activity = time.time()
    status = await event.reply("⏳ Queue me hai...")
    async with download_lock:
        ext = (msg.file.ext if msg.file and msg.file.ext else None) or ".mp4"
        path = os.path.join(DOWNLOAD_DIR, uuid.uuid4().hex + ext)
        try:
            # Limit poori hone wali ho to pehle upload karo, disk khali hone ka wait karo
            if disk_used() > 0 and disk_used() + size > MAX_BATCH_BYTES:
                await status.edit("⏸ Disk limit poori, pehle upload ho raha hai...")
                while disk_used() > 0 and disk_used() + size > MAX_BATCH_BYTES:
                    if ready:
                        force_upload = True
                    await asyncio.sleep(3)
            await status.edit("⬇️ Download ho raha hai...")
            saved = await client.download_media(msg, file=path)
            if not saved or not os.path.exists(saved):
                raise RuntimeError("file save nahi hui")
            path = saved
            ready.append({"path": path, "name": original_name(msg), "status": status, "size": size})
            await status.edit("✅ Download ho gaya, upload ka wait...")
        except Exception as e:
            if os.path.exists(path):
                os.remove(path)
            await status.edit(f"❌ Download error: {e}")
        finally:
            pending_downloads -= 1
            last_activity = time.time()


async def uploader():
    global force_upload, uploading_bytes
    while True:
        await asyncio.sleep(5)
        if not ready or pending_downloads > 0 and not force_upload:
            continue
        idle = time.time() - last_activity
        if not force_upload and idle < IDLE_SECONDS:
            continue
        force_upload = False

        batch = ready[:]
        del ready[:len(batch)]
        uploading_bytes = sum(j["size"] for j in batch)
        try:
            await asyncio.to_thread(mega_login)
            number = await asyncio.to_thread(highest_number)
        except Exception as e:
            for job in batch:
                await job["status"].edit(f"❌ MEGA login error: {e}")
                os.remove(job["path"])
                uploading_bytes -= job["size"]
            continue

        for job in batch:
            number += 1
            new_name = f"{number}_{job['name']}"
            try:
                await job["status"].edit(f"⬆️ Upload ho raha hai: {new_name}")
                await asyncio.to_thread(
                    mega_client.upload, job["path"], folder_id, new_name
                )
                await job["status"].edit(f"✅ Uploaded {number}\n{new_name}")
            except Exception as e:
                number -= 1
                await job["status"].edit(f"❌ Upload error: {e}")
            finally:
                if os.path.exists(job["path"]):
                    os.remove(job["path"])
                uploading_bytes -= job["size"]


async def main():
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="Bot chal raha hai"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()

    await client.start(bot_token=BOT_TOKEN)
    asyncio.create_task(uploader())
    print("Bot chal raha hai...")
    await client.run_until_disconnected()


asyncio.run(main())
