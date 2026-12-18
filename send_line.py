import os
from datetime import datetime
from zoneinfo import ZoneInfo
import requests

TOKEN = os.environ["LINE_CHANNEL_ACCESS_TOKEN"]
USER_ID = os.environ["LINE_USER_ID"]

# 對應你目前只留帶日期檔名的做法（若改回 morning_report.png 再調整這裡）
today = datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y-%m-%d")
image_url = f"https://chaohsuankuo.github.io/morning-report/report_{today}.png"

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