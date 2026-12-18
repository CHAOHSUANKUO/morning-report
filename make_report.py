from datetime import datetime, timedelta
from pathlib import Path
import requests
import yfinance as yf
from jinja2 import Template
from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent
WEEKDAYS_ZH = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]

# 若期交所夜盤暫時抓不到，可填這裡當備援；留 None 則走自動抓值
TX_OVERRIDE = None  # 例如: {"contract": "TX 2027年1月", "price": "40,075", "diff": 1538, "pct": 3.99, "note": "夜盤備援數據"}


def fetch_us_indices():
    tickers = [
        ("^DJI", "道瓊工業"),
        ("^GSPC", "標普 500"),
        ("^IXIC", "NQ"),
        ("^SOX", "費城半導體"),
    ]
    cards = []
    latest_dt = None
    prev_dt = None

    for symbol, name in tickers:
        hist = yf.Ticker(symbol).history(period="7d", auto_adjust=False).dropna(subset=["Close"])
        if len(hist) < 2:
            raise RuntimeError(f"{symbol} 歷史資料不足")
        prev_close = float(hist["Close"].iloc[-2])
        last_close = float(hist["Close"].iloc[-1])
        diff = last_close - prev_close
        pct = (diff / prev_close) * 100

        idx_last = hist.index[-1]
        idx_prev = hist.index[-2]
        if latest_dt is None or idx_last > latest_dt:
            latest_dt = idx_last
            prev_dt = idx_prev

        cards.append({
            "name": name,
            "price": f"{last_close:,.2f}",
            "diff": diff,
            "diff_str": f"{diff:+,.2f}",
            "pct_str": f"{pct:+.2f}%",
        })

    us_date = latest_dt.strftime("%m/%d") if latest_dt is not None else "--/--"
    prev_us_date = prev_dt.strftime("%m/%d") if prev_dt is not None else "--/--"
    return cards, us_date, prev_us_date


def fetch_twse_institutional():
    headers = {"User-Agent": "Mozilla/5.0"}
    now = datetime.now()

    for offset in range(0, 10):
        d = now - timedelta(days=offset)
        ymd = d.strftime("%Y%m%d")
        url = "https://www.twse.com.tw/rwd/zh/fund/BFI82U"
        resp = requests.get(
            url,
            params={"response": "json", "dayDate": ymd, "type": "day"},
            headers=headers,
            timeout=10,
        )
        if not resp.ok:
            continue
        payload = resp.json()
        if payload.get("stat") != "OK":
            continue
        rows = payload.get("data") or []
        if not rows:
            continue

        buckets = {"foreign": 0.0, "trust": 0.0, "dealer": 0.0}
        official_total = None

        for r in rows:
            label = str(r[0]).replace(" ", "").replace("\u3000", "")
            raw_diff = str(r[3]).replace(",", "").strip()
            try:
                val_yi = float(raw_diff) / 1e8
            except (IndexError, ValueError):
                continue

            if label == "合計":
                official_total = round(val_yi, 2)
            elif "外資" in label:
                buckets["foreign"] += val_yi
            elif "投信" in label:
                buckets["trust"] += val_yi
            elif "自營商" in label:
                buckets["dealer"] += val_yi

        bars = [
            {"name": "外資及陸資", "val": round(buckets["foreign"], 2)},
            {"name": "投信", "val": round(buckets["trust"], 2)},
            {"name": "自營商", "val": round(buckets["dealer"], 2)},
        ]
        max_abs = max(abs(x["val"]) for x in bars) or 1
        for x in bars:
            x["width"] = round(abs(x["val"]) / max_abs * 45, 2)

        total = official_total if official_total is not None else round(sum(x["val"] for x in bars), 2)
        twse_date = payload.get("date", ymd)
        formatted_date = f"{twse_date[:4]}/{twse_date[4:6]}/{twse_date[6:8]}"
        return bars, total, formatted_date

    raise RuntimeError("查無近 10 日上市三大法人資料")


def fetch_tx_night():
    if TX_OVERRIDE:
        diff = TX_OVERRIDE["diff"]
        pct = TX_OVERRIDE["pct"]
        return {
            "contract": TX_OVERRIDE["contract"],
            "price": TX_OVERRIDE["price"],
            "diff": diff,
            "diff_str": f"{diff:+,}",
            "pct_str": f"{pct:+.2f}%",
            "note": TX_OVERRIDE["note"],
        }
    # 期交所夜盤結構變動較頻密，建議改接群益/券商報價或手動填入 TX_OVERRIDE
    return {
        "contract": "TX 近月",
        "price": "N/A",
        "diff": 0,
        "diff_str": "+0",
        "pct_str": "+0.00%",
        "note": "夜盤未自動抓到，請設定 TX_OVERRIDE 或改接券商行情源",
    }


def build_report():
    now = datetime.now()
    us_stocks, us_date, prev_us_date = fetch_us_indices()
    inst_bars, inst_total, inst_date = fetch_twse_institutional()
    futures = fetch_tx_night()

    data = {
        "date": now.strftime("%Y.%m.%d"),
        "date_slash": now.strftime("%Y/%m/%d"),
        "weekday": WEEKDAYS_ZH[now.weekday()],
        "us_date": us_date,
        "prev_us_date": prev_us_date,
        "us_stocks": us_stocks,
        "futures": futures,
        "inst_bars": inst_bars,
        "inst_total": round(sum(x["val"] for x in inst_bars), 2),
    }

    template_text = (BASE_DIR / "template.html").read_text(encoding="utf-8")
    rendered_html = Template(template_text).render(**data)
    (BASE_DIR / "output.html").write_text(rendered_html, encoding="utf-8")

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 800, "height": 1000}, device_scale_factor=2)
        page.set_content(rendered_html)
        page.screenshot(path=str(BASE_DIR / "morning_report.png"), full_page=True)
        browser.close()

    print(f"完成！法人資料日期：{inst_date}，已產出 morning_report.png")


if __name__ == "__main__":
    build_report()