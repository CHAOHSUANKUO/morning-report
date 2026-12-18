import io
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import yfinance as yf

TW_TZ = ZoneInfo("Asia/Taipei")

# 期交所契約名稱與等值大台權重
TAIFEX_WEIGHTS = {
    "臺股期貨": ("TX", 1.0),
    "小型臺指": ("MTX", 0.25),
    "微型臺指": ("TMF", 0.05),
}


def get_expected_last_tw_date(now: datetime | None = None) -> str:
    """回傳台灣時間『預期』的最近一個可能交易日（排除週六、週日）。"""
    now = now or datetime.now(TW_TZ)
    # 早上 07:30 跑時，預期看到的是『昨天』的收盤；若遇週日或週一早上則往前推到週五
    d = now.date() - timedelta(days=1)
    while d.weekday() >= 5:  # 5=週六, 6=週日
        d -= timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def fetch_taiex_summary() -> dict:
    """抓取加權指數 (^TWII) 最新收盤價、漲跌點數、漲跌 % 與休市判定。"""
    expected_date = get_expected_last_tw_date()
    try:
        df = yf.Ticker("^TWII").history(period="10d", auto_adjust=False)
        df = df.dropna(subset=["Close"])
        if len(df) < 2:
            return {"ok": False, "error": "資料筆數不足"}

        last_row = df.iloc[-1]
        prev_row = df.iloc[-2]

        last_date = last_row.name.strftime("%Y-%m-%d")
        close = float(last_row["Close"])
        prev_close = float(prev_row["Close"])
        diff = close - prev_close
        pct = (diff / prev_close) * 100 if prev_close else 0.0

        # 實際資料日期比預期舊 → 判定為休市（涵蓋週末與國定假日）
        is_closed = last_date < expected_date

        return {
            "ok": True,
            "date": last_date,
            "expected_date": expected_date,
            "is_closed": is_closed,
            "status_label": f"休市｜前收 {last_date[5:]}" if is_closed else f"收盤 {last_date[5:]}",
            "close": round(close, 2),
            "diff": round(diff, 2),
            "pct": round(pct, 2),
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _fetch_taifex_single_day(date_str: str) -> dict | None:
    """
    向期交所下載單日三大法人期貨留倉 CSV (YYYY/MM/DD)。
    若當天休市或尚無資料，回傳 None。
    """
    url = "https://www.taifex.com.tw/cht/3/futContractsDateDown"
    payload = {
        "firstDate": f"{date_str} 00:00",
        "lastDate": f"{date_str} 00:00",
        "queryStartDate": date_str,
        "queryEndDate": date_str,
        "commodityId": "",
    }
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://www.taifex.com.tw/cht/3/futContractsDate",
    }
    resp = requests.post(url, data=payload, headers=headers, timeout=20)
    resp.raise_for_status()

    text = resp.content.decode("cp950", errors="ignore").strip()
    if not text or "查無資料" in text or "日期" not in text:
        return None

    df = pd.read_csv(io.StringIO(text))
    df.columns = [str(c).strip() for c in df.columns]

    # 整理成: result[身份別] = {"eq_net": float, "TX": int, "MTX": int, "TMF": int}
    result = {
        "外資": {"eq_net": 0.0, "TX": 0, "MTX": 0, "TMF": 0},
        "投信": {"eq_net": 0.0, "TX": 0, "MTX": 0, "TMF": 0},
        "自營商": {"eq_net": 0.0, "TX": 0, "MTX": 0, "TMF": 0},
    }

    for _, row in df.iterrows():
        contract = str(row.get("商品名稱", "")).strip()
        if contract not in TAIFEX_WEIGHTS:
            continue
        code, weight = TAIFEX_WEIGHTS[contract]

        raw_role = str(row.get("身份別", "")).strip()
        if "外資" in raw_role:
            role = "外資"
        elif "投信" in raw_role:
            role = "投信"
        elif "自營商" in raw_role:
            role = "自營商"
        else:
            continue

        # 未平倉餘額多空淨額口數
        net_col = "多空未平倉口數淨額"
        raw_val = str(row.get(net_col, "0")).replace(",", "").strip()
        try:
            net_qty = int(float(raw_val))
        except ValueError:
            net_qty = 0

        result[role][code] += net_qty
        result[role]["eq_net"] += net_qty * weight

    # 檢查是否真的抓到有效資料
    total_abs = sum(abs(v["TX"]) + abs(v["MTX"]) + abs(v["TMF"]) for v in result.values())
    if total_abs == 0:
        return None

    return result


def fetch_taifex_institutional_equiv(max_lookback_days: int = 10) -> dict:
    """
    往前找最近兩個有資料的交易日，計算三大法人『等值大台淨口數』與『較前一日增減』。
    """
    now = datetime.now(TW_TZ)
    expected_date = get_expected_last_tw_date(now)

    found_days = []  # [(date_str_dash, data_dict), ...]
    for i in range(1, max_lookback_days + 1):
        d = now.date() - timedelta(days=i)
        if d.weekday() >= 5:
            continue
        date_slash = d.strftime("%Y/%m/%d")
        date_dash = d.strftime("%Y-%m-%d")
        try:
            day_data = _fetch_taifex_single_day(date_slash)
        except Exception:
            day_data = None

        if day_data is not None:
            found_days.append((date_dash, day_data))
            if len(found_days) == 2:
                break

    if not found_days:
        return {"ok": False, "error": "期交所近期查無資料"}

    latest_date, latest_data = found_days[0]
    prev_data = found_days[1][1] if len(found_days) >= 2 else None
    is_closed = latest_date < expected_date

    summary = {}
    for role in ("外資", "投信", "自營商"):
        cur = latest_data[role]
        eq_net = round(cur["eq_net"], 1)
        if prev_data is not None:
            eq_diff = round(cur["eq_net"] - prev_data[role]["eq_net"], 1)
        else:
            eq_diff = None

        summary[role] = {
            "eq_net": eq_net,
            "eq_diff": eq_diff,
            "TX": cur["TX"],
            "MTX": cur["MTX"],
            "TMF": cur["TMF"],
        }

    return {
        "ok": True,
        "date": latest_date,
        "is_closed": is_closed,
        "status_label": f"休市｜前收 {latest_date[5:]}" if is_closed else f"盤後 {latest_date[5:]}",
        "data": summary,
    }


def render_tw_section_html(taiex: dict, taifex: dict) -> str:
    """產出可直接塞進早報 HTML 的台股區塊（紅漲綠跌）。"""
    # --- 加權指數區塊 ---
    if taiex.get("ok"):
        sign = "+" if taiex["diff"] >= 0 else ""
        color = "#d93025" if taiex["diff"] >= 0 else "#188038"  # 台股紅漲綠跌
        taiex_html = f"""
        <div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:8px;">
          <div>
            <span style="font-size:15px;font-weight:700;">加權指數</span>
            <span style="font-size:11px;background:#5f6368;color:#fff;padding:2px 6px;border-radius:4px;margin-left:6px;">
              {taiex["status_label"]}
            </span>
          </div>
          <div style="text-align:right;">
            <span style="font-size:20px;font-weight:700;margin-right:8px;">{taiex["close"]:,.2f}</span>
            <span style="font-size:14px;font-weight:600;color:{color};">
              {sign}{taiex["diff"]:,.2f} ({sign}{taiex["pct"]:.2f}%)
            </span>
          </div>
        </div>
        """
    else:
        taiex_html = f'<div style="color:#888;">加權指數讀取失敗：{taiex.get("error", "")}</div>'

    # --- 三大法人期貨等值大台區塊 ---
    if taifex.get("ok"):
        rows_html = ""
        for role in ("外資", "投信", "自營商"):
            item = taifex["data"][role]
            net_color = "#d93025" if item["eq_net"] >= 0 else "#188038"
            if item["eq_diff"] is not None:
                diff_sign = "+" if item["eq_diff"] >= 0 else ""
                diff_color = "#d93025" if item["eq_diff"] >= 0 else "#188038"
                diff_str = f'<span style="color:{diff_color};font-weight:600;">{diff_sign}{item["eq_diff"]:,.1f}</span>'
            else:
                diff_str = "N/A"

            detail = f"TX {item['TX']:+,} / 小台 {item['MTX']:+,} / 微台 {item['TMF']:+,}"
            rows_html += f"""
            <tr style="border-bottom:1px solid #eee;">
              <td style="padding:6px 4px;font-weight:600;">{role}</td>
              <td style="padding:6px 4px;text-align:right;font-weight:700;color:{net_color};">{item["eq_net"]:+,.1f}</td>
              <td style="padding:6px 4px;text-align:right;">{diff_str}</td>
              <td style="padding:6px 4px;text-align:right;font-size:11px;color:#666;">{detail}</td>
            </tr>
            """
        taifex_html = f"""
        <div style="margin-top:10px;">
          <div style="margin-bottom:4px;">
            <span style="font-size:14px;font-weight:700;">三大法人期貨留倉（等值大台口數）</span>
            <span style="font-size:11px;background:#5f6368;color:#fff;padding:2px 6px;border-radius:4px;margin-left:6px;">
              {taifex["status_label"]}
            </span>
          </div>
          <table style="width:100%;border-collapse:collapse;font-size:13px;">
            <thead>
              <tr style="border-bottom:1.5px solid #333;color:#555;">
                <th style="text-align:left;padding:4px;">法人</th>
                <th style="text-align:right;padding:4px;">等值淨口數</th>
                <th style="text-align:right;padding:4px;">較前日增減</th>
                <th style="text-align:right;padding:4px;">明細 (TX/MTX/TMF)</th>
              </tr>
            </thead>
            <tbody>{rows_html}</tbody>
          </table>
          <div style="font-size:10px;color:#888;margin-top:4px;">
            換算權重：大台(TX)=1.0、小台(MTX)=0.25、微台(TMF)=0.05
          </div>
        </div>
        """
    else:
        taifex_html = f'<div style="color:#888;margin-top:8px;">期交所法人資料讀取失敗：{taifex.get("error", "")}</div>'

    return f'<div style="padding:12px;border:1px solid #e0e0e0;border-radius:8px;margin-top:12px;">{taiex_html}{taifex_html}</div>'


if __name__ == "__main__":
    t_idx = fetch_taiex_summary()
    t_fut = fetch_taifex_institutional_equiv()
    print("加權指數:", t_idx)
    print("三大法人期貨等值:", t_fut)