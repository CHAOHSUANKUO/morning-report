import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import yfinance as yf
from bs4 import BeautifulSoup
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

TX_OVERRIDE = None
TX_CACHE_PATH = BASE_DIR / "tx_night_cache.json"


def _prev_trading_day(d):
    prev = d - timedelta(days=1)
    while prev.weekday() >= 5:  # 跳過週六、週日
        prev -= timedelta(days=1)
    return prev


def _parse_taifex_signed_number(text: str) -> float | None:
    cleaned = (
        str(text)
        .replace(",", "")
        .replace("▲", "+")
        .replace("▼", "-")
        .replace("＋", "+")
        .replace("－", "-")
        .strip()
    )
    m = re.search(r"[+-]?\d+(?:\.\d+)?", cleaned)
    return float(m.group(0)) if m else None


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

    now_tw = datetime.now(TW_TZ)
    expected_us_date = _prev_trading_day(now_tw.date()).strftime("%m/%d")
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
        try:
            resp = requests.get(
                url,
                params={"response": "json", "dayDate": ymd, "type": "day"},
                headers=headers,
                timeout=10,
            )
            if not resp.ok:
                continue
            payload = resp.json()
        except Exception as e:
            print(f"[WARN] TWSE BFI82U {ymd} 抓取/解析失敗: {e}")
            continue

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


def _load_tx_cache():
    if not TX_CACHE_PATH.exists():
        return None
    try:
        data = json.loads(TX_CACHE_PATH.read_text(encoding="utf-8"))
        if data.get("price") is not None:
            return data
    except Exception:
        return None
    return None


def _save_tx_cache(payload: dict):
    try:
        TX_CACHE_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        print(f"[WARN] 寫入 tx_night_cache.json 失敗: {e}")


def fetch_taifex_tx_night_report(query_date_slash: str):
    url = "https://www.taifex.com.tw/cht/3/futDailyMarketReport"
    headers = {"User-Agent": "Mozilla/5.0", "Referer": url}
    payload = {
        "queryType": "2",
        "marketCode": "1",
        "commodity_id": "TX",
        "queryDate": query_date_slash,
        "MarketCode": "1",
        "commodity_idt": "TX",
    }

    resp = requests.post(url, data=payload, headers=headers, timeout=15)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    table = soup.find("table", class_=re.compile("table_f|table_a")) or soup.find("table")
    if not table:
        return None

    rows = []
    for tr in table.find_all("tr"):
        cols = [td.get_text(" ", strip=True) for td in tr.find_all(["th", "td"])]
        if len(cols) >= 8 and cols[0].strip() == "TX" and "/" not in cols[1]:
            rows.append(cols)

    if not rows:
        return None

    near = rows[0]
    raw_close = near[5].replace(",", "").strip()
    if raw_close in ("", "-"):
        return None
    close_val = float(raw_close)

    diff_val = _parse_taifex_signed_number(near[6]) or 0.0
    pct_val = _parse_taifex_signed_number(near[7].replace("%", ""))
    if pct_val is None:
        denom = close_val - diff_val
        pct_val = (diff_val / denom * 100) if denom else 0.0

    return {
        "contract": f"TX {near[1].strip()}",
        "price": f"{close_val:,.0f}",
        "diff": diff_val,
        "diff_str": f"{diff_val:+,.0f}",
        "pct_str": f"{pct_val:+.2f}%",
        "source_date": query_date_slash,
        "is_fallback": False,
        "status_label": "盤後收盤",
        "note": f"TAIFEX 盤後（{query_date_slash}）",
    }


def fetch_tx_night(report_date_slash: str):
    if TX_OVERRIDE:
        diff = TX_OVERRIDE["diff"]
        pct = TX_OVERRIDE["pct"]
        return {
            "contract": TX_OVERRIDE["contract"],
            "price": TX_OVERRIDE["price"],
            "diff": diff,
            "diff_str": f"{diff:+,}",
            "pct_str": f"{pct:+.2f}%",
            "source_date": report_date_slash,
            "is_fallback": True,
            "status_label": "手動覆蓋",
            "note": TX_OVERRIDE["note"],
        }

    # 直接查當天日期（例如 2026/12/21）
    try:
        res = fetch_taifex_tx_night_report(report_date_slash)
        if res and res.get("price"):
            _save_tx_cache({
                "contract": res["contract"],
                "price": float(str(res["price"]).replace(",", "")),
                "diff": res["diff"],
                "pct": float(str(res["pct_str"]).replace("%", "")),
                "bar_date": report_date_slash,
                "updated_at": datetime.now(TW_TZ).isoformat(timespec="seconds"),
            })
            return res
    except Exception as e:
        print(f"[WARN] 期交所夜盤 {report_date_slash} 抓取失敗: {e}")

    # 當天還沒出表時，退回快取並明確標示（不偷偷混成當天資料）
    cached = _load_tx_cache()
    if cached:
        last_close = float(cached["price"])
        diff = float(cached.get("diff", 0))
        pct = float(cached.get("pct", 0.0))
        ref_date = cached.get("bar_date") or cached.get("updated_at", "")[:16]
        return {
            "contract": cached.get("contract", "TX 近月"),
            "price": f"{last_close:,.0f}",
            "diff": diff,
            "diff_str": f"{diff:+,.0f}",
            "pct_str": f"{pct:+.2f}%",
            "source_date": ref_date,
            "is_fallback": True,
            "status_label": "沿用快取",
            "note": f"{report_date_slash} 尚未出表，沿用快取（{ref_date}）",
        }

    return {
        "contract": "TX 近月",
        "price": "N/A",
        "diff": 0,
        "diff_str": "+0",
        "pct_str": "+0.00%",
        "source_date": report_date_slash,
        "is_fallback": True,
        "status_label": "未出表",
        "note": f"{report_date_slash} 夜盤尚未出表",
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
    report_date_slash = now_tw.strftime("%Y/%m/%d")

    us_stocks, us_date, prev_us_date, us_is_closed = fetch_us_indices()
    inst_bars, inst_total, inst_date, inst_short_date, inst_is_closed = fetch_twse_institutional()
    futures = fetch_tx_night(report_date_slash)
    tw_index = build_tw_index_context()
    fut_inst = build_fut_inst_context()

    data = {
        "date": now_tw.strftime("%Y.%m.%d"),
        "date_slash": report_date_slash,
        "weekday": WEEKDAYS_ZH[now_tw.weekday()],
        "generated_at": now_tw.strftime("%Y/%m/%d %H:%M"),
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

    print(
        f"完成！早報日期：{report_date_slash} ｜ 美股：{us_date} ｜ "
        f"夜盤：{futures['contract']} {futures['price']} ({futures['status_label']}, {futures['source_date']})"
    )


if __name__ == "__main__":
    build_report()