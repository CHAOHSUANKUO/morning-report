from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import yfinance as yf
from jinja2 import Template
from playwright.sync_api import sync_playwright

from tw_report import (
    fetch_taifex_institutional_equiv,
    fetch_taiex_summary,
    get_expected_last_tw_date,
)

BASE_DIR = Path(__file__).resolve().parent
TW_TZ = ZoneInfo("Asia/Taipei")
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

    # 台灣早上 07:30 預期看到剛收盤的美股交易日（排除週末）
    now_tw = datetime.now(TW_TZ)
    expected_us_date = (now_tw.date() - timedelta(days=1)).strftime("%m/%d")
    us_is_closed = (latest_dt is not None) and (latest_dt.strftime("%m/%d") != expected_us_date)

    return cards, us_date, prev_us_date, us_is_closed


def fetch_twse_institutional():
    headers = {"User-Agent": "Mozilla/5.0"}
    now_tw = datetime.now(TW_TZ)
    expected_tw_ymd = get_expected_last_tw_date(now_tw).replace("-", "")

    for offset in range(0, 10):
        d = now_tw - timedelta(days=offset)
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
        short_date = f"{twse_date[4:6]}/{twse_date[6:8]}"
        inst_is_closed = twse_date < expected_tw_ymd
        return bars, total, formatted_date, short_date, inst_is_closed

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
    return {
        "contract": "TX 近月",
        "price": "N/A",
        "diff": 0,
        "diff_str": "+0",
        "pct_str": "+0.00%",
        "note": "夜盤未自動抓到，請設定 TX_OVERRIDE 或改接券商行情源",
    }


def build_tw_index_context():
    res = fetch_taiex_summary()
    if not res.get("ok"):
        return None
    diff = res["diff"]
    return {
        "date": res["date"][5:].replace("-", "/"),
        "price": f"{res['close']:,.2f}",
        "diff": diff,
        "diff_str": f"{diff:+,.2f}",
        "pct_str": f"{abs(res['pct']):.2f}%",
        "is_closed": res["is_closed"],
    }


def build_fut_inst_context():
    res = fetch_taifex_institutional_equiv()
    if not res.get("ok"):
        return None

    data = res["data"]
    order = ["外資", "投信", "自營商"]
    max_abs = max([abs(data[k]["eq_net"]) for k in order] + [1.0])

    rows = []
    total_eq = 0.0
    notes = []
    for name in order:
        item = data[name]
        eq_net = float(item["eq_net"])
        total_eq += eq_net
        rows.append({
            "name": name,
            "eq_net": eq_net,
            "eq_diff": item["eq_diff"],
            "width": round(min(45.0, abs(eq_net) / max_abs * 45.0), 2),
        })
        notes.append(f"{name} TX {item['TX']:+,}/MTX {item['MTX']:+,}/TMF {item['TMF']:+,}")

    return {
        "date": res["date"][5:].replace("-", "/"),
        "is_closed": res["is_closed"],
        "total_eq": round(total_eq, 1),
        "rows": rows,
        "detail_note": " ｜ ".join(notes),
    }


def build_report():
    now_tw = datetime.now(TW_TZ)
    us_stocks, us_date, prev_us_date, us_is_closed = fetch_us_indices()
    inst_bars, inst_total, inst_date, inst_short_date, inst_is_closed = fetch_twse_institutional()
    futures = fetch_tx_night()
    tw_index = build_tw_index_context()
    fut_inst = build_fut_inst_context()

    data = {
        "date": now_tw.strftime("%Y.%m.%d"),
        "date_slash": now_tw.strftime("%Y/%m/%d"),
        "weekday": WEEKDAYS_ZH[now_tw.weekday()],
        "us_date": us_date,
        "prev_us_date": prev_us_date,
        "us_is_closed": us_is_closed,
        "us_stocks": us_stocks,
        "tw_index": tw_index,
        "futures": futures,
        "inst_bars": inst_bars,
        "inst_total": inst_total,
        "inst_date": inst_short_date,
        "inst_is_closed": inst_is_closed,
        "fut_inst": fut_inst,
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