import os
from datetime import datetime
from zoneinfo import ZoneInfo
import requests

TOKEN = os.environ["LINE_CHANNEL_ACCESS_TOKEN"]
USER_ID = os.environ["LINE_USER_ID"]

# 對應你目前只留帶日期檔名的做法（若改回 morning_report.png 再調整這裡）
today = datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y-%m-%d")
filename = os.environ.get("REPORT_FILE") or f"report_{today}.png"
sha = os.environ.get("REPORT_SHA", "").strip()
base_url = f"https://chaohsuankuo.github.io/morning-report/{filename}"
image_url = f"{base_url}?v={sha}" if sha else base_url

url = "https://api.line.me/v2/bot/message/push"
headers = {
    "Content-Type": "application/json",
    "Authorization": f"Bearer {TOKEN}",
}
payload = {
    "to": USER_ID,
    "messages": [
        {
            "type": "image",
            "originalContentUrl": image_url,
            "previewImageUrl": image_url,
        }
    ],
}

resp = requests.post(url, headers=headers, json=payload, timeout=30)
print("Status:", resp.status_code)
print("Response:", resp.text)
resp.raise_for_status()
