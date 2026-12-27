import os
import re
import tempfile
import httpx
from fastapi import FastAPI, Request, BackgroundTasks, HTTPException
from fastapi.responses import PlainTextResponse
import yt_dlp

app = FastAPI()

VERIFY_TOKEN = os.environ["VERIFY_TOKEN"]
WHATSAPP_TOKEN = os.environ["WHATSAPP_TOKEN"]
PHONE_NUMBER_ID = os.environ["PHONE_NUMBER_ID"]

FB_URL_RE = re.compile(r"https?://(?:www\.|m\.|fb\.)?(?:facebook\.com|fb\.watch)/\S+")

@app.get("/webhook")
async def verify_webhook(request: Request):
    params = request.query_params
    if (
        params.get("hub.mode") == "subscribe"
        and params.get("hub.verify_token") == VERIFY_TOKEN
    ):
        return PlainTextResponse(params.get("hub.challenge", ""), status_code=200)
    raise HTTPException(status_code=403, detail="Verification failed")

def download_fb_mp4(url: str, out_dir: str) -> str:
    out_template = os.path.join(out_dir, "video.%(ext)s")
    opts = {
        "outtmpl": out_template,
        "format": "best[ext=mp4]/best",
        "noplaylist": True,
        "quiet": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        return ydl.prepare_filename(info)

async def send_text(to: str, body: str):
    url = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "text",
        "text": {"body": body},
    }
    async with httpx.AsyncClient(timeout=30) as client:
        await client.post(url, headers=headers, json=payload)

async def process_and_reply(sender: str, fb_url: str):
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = download_fb_mp4(fb_url, tmpdir)
            if not os.path.exists(file_path):
                await send_text(sender, "Couldn't download that video.")
                return

            size_mb = os.path.getsize(file_path) / (1024 * 1024)
            if size_mb > 16:
                await send_text(
                    sender,
                    f"That video is {size_mb:.1f} MB, which is over WhatsApp's 16 MB video limit."
                )
                return

            headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
            async with httpx.AsyncClient(timeout=120) as client:
                with open(file_path, "rb") as f:
                    upload_res = await client.post(
                        f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/media",
                        headers=headers,
                        files={"file": ("video.mp4", f, "video/mp4")},
                        data={"messaging_product": "whatsapp"},
                    )
                upload_res.raise_for_status()
                media_id = upload_res.json()["id"]

                msg_res = await client.post(
                    f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages",
                    headers=headers,
                    json={
                        "messaging_product": "whatsapp",
                        "to": sender,
                        "type": "video",
                        "video": {"id": media_id},
                    },
                )
                msg_res.raise_for_status()
    except Exception:
        await send_text(sender, "Hit an error grabbing that link. Try a public Reel or shorter clip.")

@app.post("/webhook")
async def receive_webhook(request: Request, background_tasks: BackgroundTasks):
    data = await request.json()
    for entry in data.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for msg in value.get("messages", []):
                if msg.get("type") == "text":
                    sender = msg["from"]
                    text = msg["text"]["body"]
                    match = FB_URL_RE.search(text)
                    if match:
                        background_tasks.add_task(process_and_reply, sender, match.group(0))
                    else:
                        background_tasks.add_task(send_text, sender, "Send me a Facebook video link.")
    return {"status": "ok"}
