#!/usr/bin/env python3
"""
香港樓價八大指數 (CCL) 及青衣區三房以上二手樓盤 (28Hse / 中原地產 / 美聯物業) 資料擷取與釣魚盤分析腳本
"""

from __future__ import annotations

import html as html_lib
import json
import math
import re
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
from concurrent.futures import ThreadPoolExecutor

HKT = timezone(timedelta(hours=8))
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
OUTPUT_PATH = DATA_DIR / "dashboard-data.json"
PUBLIC_DATA_PATH = BASE_DIR / "public" / "data" / "dashboard-data.json"
THUMBS_DIR = BASE_DIR / "public" / "thumbs"
MIN_SALEABLE_AREA = 600.0

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-HK,zh;q=0.9,en;q=0.8",
}

EIGHT_INDICES = [
    {"key": "ccl", "code": "CCL_INDEX", "name": "CCL 中原城市領先指數", "short": "CCL 整體", "color": "#1D4ED8"},
    {"key": "estate", "code": "CCL_MASS_MASSEST", "name": "CCL Mass 大型屋苑", "short": "CCL Mass", "color": "#0F766E"},
    {"key": "normal", "code": "CCL_SMU", "name": "CCL 中小型單位", "short": "中小型單位", "color": "#D97706"},
    {"key": "big", "code": "CCL_LU", "name": "CCL 大型單位", "short": "大型單位", "color": "#7C3AED"},
    {"key": "hk", "code": "CCL_MASS_HK", "name": "港島 CCL Mass", "short": "港島區", "color": "#DC2626"},
    {"key": "kln", "code": "CCL_MASS_KLN", "name": "九龍 CCL Mass", "short": "九龍區", "color": "#EA580C"},
    {"key": "nte", "code": "CCL_MASS_NTE", "name": "新界東 CCL Mass", "short": "新界東", "color": "#16A34A"},
    {"key": "ntw", "code": "CCL_MASS_NTW", "name": "新界西 CCL Mass (青衣所屬)", "short": "新界西(青衣)", "color": "#0891B2"},
]

# 青衣區主要屋苑三房市場參考呎價 (HK$/實用呎，用於當批盤源數少於 2 個時的合理估值基準)
FALLBACK_ESTATE_PSF = {
    "盈翠半島": {"segment": "private", "psf": 16800},
    "灝景灣": {"segment": "private", "psf": 15200},
    "明翹匯": {"segment": "private", "psf": 15500},
    "藍澄灣": {"segment": "private", "psf": 11600},
    "曉峰園": {"segment": "private", "psf": 12200},
    "海欣花園": {"segment": "private", "psf": 13500},
    "翠怡花園": {"segment": "private", "psf": 12600},
    "青怡花園": {"segment": "private", "psf": 12400},
    "美景花園": {"segment": "private", "psf": 11200},
    "綠悠雅苑": {"segment": "hos_paid", "psf": 12200},
    "偉景花園": {"segment": "hos_paid", "psf": 11000},
    "宏福花園": {"segment": "hos_paid", "psf": 11200},
    "海悅花園": {"segment": "hos_paid", "psf": 10800},
    "青華苑": {"segment": "hos_paid", "psf": 10200},
    "青雅苑": {"segment": "hos_paid", "psf": 10400},
    "青泰苑": {"segment": "hos_paid", "psf": 10600},
    "青盛苑": {"segment": "hos_paid", "psf": 10200},
    "青俊苑": {"segment": "hos_paid", "psf": 11200},
    "青宏苑": {"segment": "hos_paid", "psf": 11800},
    "長發邨": {"segment": "prh_unpaid", "psf": 6800},
    "長安邨": {"segment": "prh_unpaid", "psf": 6900},
    "青衣邨": {"segment": "prh_unpaid", "psf": 6600},
}

UNPAID_KEYWORDS = ("未補地價", "未補價", "未補", "綠表", "白居二", "居二")
SPECIAL_REASON_KEYWORDS = (
    "銀主", "法院令", "凶宅", "事故", "無契", "半契", "碎契", "連租約",
    "交吉無期", "不設睇樓", "無樓睇", "未補地價", "未補價", "綠表", "白居二", "居二",
)
CLICKBAIT_KEYWORDS = (
    "最平", "平絕", "全場最平", "急讓", "急賣", "急走", "移民", "蝕讓",
    "劈價", "震撼價", "筍盤", "超級筍", "還價即成", "執平貨", "必睇", "獨家平盤",
)


def now_hkt() -> datetime:
    return datetime.now(HKT)


def strip_tags(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    txt = html_lib.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def normalize_estate(name: str) -> str:
    if not name:
        return "青衣屋苑"
    s = name.strip()
    s = re.sub(r"\s*[第0-9一二三四五六七八九十]+期.*$", "", s)
    s = re.sub(r"\s*[A-Za-z0-9一二三四五六七八九十]+座.*$", "", s)
    s = re.sub(r"\s+", "", s)
    return s or name.strip()


def classify_zones(price_hkd: float | None, area_sqft: float | None, psf: float | None,
                   bedrooms: int, bathrooms: int | None, text_blob: str) -> dict[str, Any]:
    # 1. Total price zone
    p = price_hkd or 0
    if p <= 0:
        price_zone = {"tier": "unknown", "label": "價格待詢", "color": "#64748B", "bg": "#F1F5F9", "border": "#CBD5E1"}
    elif p < 7_000_000:
        price_zone = {"tier": "tier1", "label": "700萬以下", "color": "#047857", "bg": "#ECFDF5", "border": "#6EE7B7"}
    elif p < 9_000_000:
        price_zone = {"tier": "tier2", "label": "700萬 – 900萬", "color": "#0369A1", "bg": "#F0F9FF", "border": "#7DD3FC"}
    elif p < 12_000_000:
        price_zone = {"tier": "tier3", "label": "900萬 – 1,200萬", "color": "#B45309", "bg": "#FFFBEB", "border": "#FCD34D"}
    else:
        price_zone = {"tier": "tier4", "label": "1,200萬以上", "color": "#BE123C", "bg": "#FFF1F2", "border": "#FDA4AF"}

    # 2. Saleable area zone
    a = area_sqft or 0
    if a <= 0:
        area_zone = {"tier": "unknown", "label": "面積待詢", "color": "#64748B", "bg": "#F1F5F9", "border": "#CBD5E1"}
    elif a < 600:
        area_zone = {"tier": "tier1", "label": "600呎以下", "color": "#0F766E", "bg": "#F0FDFA", "border": "#5EEAD4"}
    elif a < 750:
        area_zone = {"tier": "tier2", "label": "600 – 750呎", "color": "#4338CA", "bg": "#EEF2FF", "border": "#A5B4FC"}
    elif a < 900:
        area_zone = {"tier": "tier3", "label": "750 – 900呎", "color": "#7E22CE", "bg": "#FAF5FF", "border": "#D8B4FE"}
    else:
        area_zone = {"tier": "tier4", "label": "900呎以上", "color": "#334155", "bg": "#F8FAFC", "border": "#94A3B8"}

    # 3. PSF zone
    u = psf or 0
    if u <= 0:
        psf_zone = {"tier": "unknown", "label": "呎價待詢", "color": "#64748B", "bg": "#F1F5F9", "border": "#CBD5E1"}
    elif u < 11500:
        psf_zone = {"tier": "tier1", "label": "$11,500/呎以下", "color": "#15803D", "bg": "#F0FDF4", "border": "#86EFAC"}
    elif u < 13500:
        psf_zone = {"tier": "tier2", "label": "$11,500 – $13,500/呎", "color": "#1D4ED8", "bg": "#EFF6FF", "border": "#93C5FD"}
    elif u < 15500:
        psf_zone = {"tier": "tier3", "label": "$13,500 – $15,500/呎", "color": "#C2410C", "bg": "#FFF7ED", "border": "#FDBA74"}
    else:
        psf_zone = {"tier": "tier4", "label": "$15,500/呎以上", "color": "#B91C1C", "bg": "#FEF2F2", "border": "#FCA5A5"}

    # 4. Layout & helper room
    blob = text_blob or ""
    has_helper = any(k in blob for k in ("工人房", "工人套", "傭人房", "女傭房", "多用途房連廁", "連工人"))
    has_storeroom = any(k in blob for k in ("儲物房", "儲物室", "士多房", "工作間", "多用途房"))
    has_ensuite = any(k in blob for k in ("套房", "3房套", "三房套", "3房1套", "4房套", "1套房", "雙套")) or (bathrooms or 0) >= 2

    if has_helper:
        layout_tier = "helper"
        layout_label = f"{bedrooms}房 · 連工人房" + (" (套)" if has_ensuite else "")
        layout_color, layout_bg, layout_border = "#6D28D9", "#F5F3FF", "#C4B5FD"
        helper_note = "明確標示連工人房"
    elif has_storeroom:
        layout_tier = "storeroom"
        layout_label = f"{bedrooms}房 · 連儲物/多用途房"
        layout_color, layout_bg, layout_border = "#0E7490", "#ECFEFF", "#67E8F9"
        helper_note = "設儲物室 / 多用途房"
    elif has_ensuite:
        layout_tier = "ensuite"
        layout_label = f"{bedrooms}房連套房"
        layout_color, layout_bg, layout_border = "#9A3412", "#FFF7ED", "#FDBA74"
        helper_note = "三房套(大型屋苑750呎+部分設工人房，建議查詢)" if a >= 750 else "未註明工人房"
    else:
        layout_tier = "standard"
        layout_label = f"{bedrooms}房標準間隔"
        layout_color, layout_bg, layout_border = "#3F3F46", "#F4F4F5", "#D4D4D8"
        helper_note = "未註明工人房"

    layout_zone = {
        "tier": layout_tier,
        "label": layout_label,
        "bedrooms": bedrooms,
        "bathrooms": bathrooms,
        "hasHelperRoom": has_helper,
        "hasStoreRoom": has_storeroom,
        "hasEnsuite": has_ensuite,
        "helperNote": helper_note,
        "color": layout_color,
        "bg": layout_bg,
        "border": layout_border,
    }

    return {
        "priceZone": price_zone,
        "areaZone": area_zone,
        "psfZone": psf_zone,
        "layoutZone": layout_zone,
    }


def fetch_eight_indices() -> dict[str, Any]:
    """抓取中原城市領先指數 (CCL) 八大指數最新數據及 5 年每週走勢"""
    summary_url = "https://hk.centanet.com/CCI/api/Index/CCL"
    history_url = "https://hk.centanet.com/CCI/api/Index/HistoricalDataSearch"

    s_resp = requests.get(summary_url, headers=HEADERS, timeout=20)
    s_resp.raise_for_status()
    summary_raw = s_resp.json()

    end_date = now_hkt().strftime("%Y-%m-%d")
    start_date = (now_hkt() - timedelta(days=365 * 5 + 30)).strftime("%Y-%m-%d")

    date_map: dict[str, dict[str, float | None]] = {}
    cards = []

    for idx_cfg in EIGHT_INDICES:
        key = idx_cfg["key"]
        code = idx_cfg["code"]
        s_item = summary_raw.get(key, {})

        payload = {
            "IndexType": code,
            "DateTimeRange": {"Start": start_date, "End": end_date},
            "Offset": 0,
            "Size": 400,
        }
        h_resp = requests.post(
            history_url,
            json=payload,
            headers={**HEADERS, "Content-Type": "application/json"},
            timeout=20,
        )
        h_resp.raise_for_status()
        rows = h_resp.json().get("data", [])

        for row in rows:
            vd = (row.get("voteDate") or "")[:10]
            val = row.get("index")
            if vd and val is not None:
                date_map.setdefault(vd, {})[key] = round(float(val), 2)

        cards.append({
            "key": key,
            "code": code,
            "name": idx_cfg["name"],
            "short": idx_cfg["short"],
            "color": idx_cfg["color"],
            "index": s_item.get("index"),
            "trendChangeWeek": s_item.get("trendChangeWeek"),
            "trendChangeMonth": s_item.get("trendChangeMonth"),
            "voteDate": (s_item.get("voteDate") or "")[:10],
            "publishDate": (s_item.get("publishDate") or "")[:10],
            "isLocalHighlight": key == "ntw",
        })

    sorted_dates = sorted(date_map.keys())
    series = {cfg["key"]: [date_map[d].get(cfg["key"]) for d in sorted_dates] for cfg in EIGHT_INDICES}

    date_range = summary_raw.get("dateRange") or {}
    return {
        "latestPublishDate": (summary_raw.get("ccl", {}).get("publishDate") or "")[:10],
        "latestVoteDate": (summary_raw.get("ccl", {}).get("voteDate") or "")[:10],
        "dateRange": {
            "start": (date_range.get("start") or "")[:10],
            "end": (date_range.get("end") or "")[:10],
        },
        "cards": cards,
        "history": {
            "dates": sorted_dates,
            "series": series,
        },
    }


def parse_28hse_rel_time(text: str, ref_dt: datetime) -> tuple[datetime | None, bool]:
    """將 28Hse 相對時間轉換為 HKT datetime 並判斷是否於過去 24 小時內"""
    t = text.strip()
    if "剛剛" in t:
        return ref_dt, True
    m_min = re.search(r"(\d+)\s*分鐘前", t)
    if m_min:
        dt = ref_dt - timedelta(minutes=int(m_min.group(1)))
        return dt, True
    m_hr = re.search(r"(\d+)\s*小時前", t)
    if m_hr:
        hrs = int(m_hr.group(1))
        dt = ref_dt - timedelta(hours=hrs)
        return dt, hrs <= 24
    if "今天" in t or "今日" in t:
        return ref_dt, True
    m_day = re.search(r"(\d+)\s*日前", t)
    if m_day:
        days = int(m_day.group(1))
        return ref_dt - timedelta(days=days), False
    m_date = re.search(r"(202\d-\d{2}-\d{2})", t)
    if m_date:
        dt = datetime.strptime(m_date.group(1), "%Y-%m-%d").replace(tzinfo=HKT)
        return dt, (ref_dt - dt) <= timedelta(hours=24)
    return None, False


def fetch_28hse(ref_dt: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """抓取 28Hse 過去 24 小時青衣區三房以上二手樓盤"""
    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    status = {"source": "28hse", "name": "28Hse", "ok": False, "rawScanned": 0, "matched24h": 0, "error": None}

    try:
        for page in range(1, 7):
            url = (
                "https://www.28hse.com/buy/residential/a3/dg51/di51-123"
                if page == 1
                else f"https://www.28hse.com/buy/residential/a3/dg51/di51-123/page-{page}"
            )
            resp = requests.get(url, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            page_html = resp.text

            blocks = page_html.split('<div class="item property_item')
            if len(blocks) <= 1:
                break

            page_has_24h = False
            for blk in blocks[1:]:
                status["rawScanned"] += 1

                # Listing ID & URL
                m_id = re.search(r'href="(https://www\.28hse\.com/buy/[^"]*property-(\d+))"', blk)
                if not m_id:
                    continue
                detail_url, prop_id = m_id.group(1), m_id.group(2)
                if prop_id in seen_ids:
                    continue

                # Update time
                m_time = re.search(r'<i class="clock outline icon"></i>\s*([^<]+)', blk)
                time_str = m_time.group(1).strip() if m_time else ""
                upd_dt, is_24h = parse_28hse_rel_time(time_str, ref_dt)
                if not is_24h:
                    continue
                page_has_24h = True

                # Room count from tagLabels
                m_room = re.search(r"(\d+)\s*房", blk)
                bedrooms = int(m_room.group(1)) if m_room else 0
                if bedrooms < 3:
                    continue

                seen_ids.add(prop_id)
                m_bath = re.search(r"(\d+)\s*浴室", blk)
                bathrooms = int(m_bath.group(1)) if m_bath else None

                # Title
                m_title = re.search(
                    r'<div class="header wHoverBlue">\s*<a[^>]*>([\s\S]*?)</a>',
                    blk,
                )
                title = strip_tags(m_title.group(1)) if m_title else f"28Hse 盤 #{prop_id}"

                # Image
                m_img = re.search(r'<img[^>]*class="[^"]*detail_page_img[^"]*"[^>]*src="([^"]+)"', blk)
                thumb_url = m_img.group(1) if m_img else ""
                photo_url = thumb_url.replace("_thumb.", "_large.") if "_thumb." in thumb_url else thumb_url

                m_cnt = re.search(r'<div class="ui labels myimage_count">\s*<span[^>]*>\s*(\d+)', blk)
                photo_count = int(m_cnt.group(1)) if m_cnt else (1 if photo_url else 0)

                m_grade = re.search(r'grade_label">([^<]+)<', blk)
                grade = m_grade.group(1).strip() if m_grade else ""

                # District / Estate / Unit
                m_area_blk = re.search(r'<div class="district_area[^"]*">([\s\S]*?)</div>', blk)
                estate_name = ""
                unit_desc = ""
                if m_area_blk:
                    links = re.findall(r"<a[^>]*>([^<]+)</a>", m_area_blk.group(1))
                    if len(links) >= 2:
                        estate_name = strip_tags(links[1])
                    elif links:
                        estate_name = strip_tags(links[0])
                    m_ud = re.search(r'class="unit_desc"[^>]*>([^<]+)<', m_area_blk.group(1))
                    unit_desc = strip_tags(m_ud.group(1)) if m_ud else ""
                if not estate_name:
                    estate_name = normalize_estate(title.split("｜")[0].split(" ")[0])

                # Saleable area & PSF
                m_sa = re.search(r"實用面積:\s*([\d,]+)\s*呎", blk)
                area_sqft = float(m_sa.group(1).replace(",", "")) if m_sa else None
                if not area_sqft or area_sqft < MIN_SALEABLE_AREA:
                    continue
                m_psf = re.search(r"@([\d,]+)\s*元", blk)
                psf = float(m_psf.group(1).replace(",", "")) if m_psf else None

                # Price (萬元)
                m_price = re.search(r"售\s*\$([\d,.]+)\s*萬元", blk)
                price_hkd = float(m_price.group(1).replace(",", "")) * 10000 if m_price else None
                if price_hkd and area_sqft and not psf:
                    psf = round(price_hkd / area_sqft)

                # Agency
                m_co = re.search(r'<i class="address card icon"></i>\s*([^<]+)', blk)
                agency = strip_tags(m_co.group(1)) if m_co else ""

                # Tags
                m_tags_blk = re.search(r'<div class="tagLabels">([\s\S]*?)</div>\s*</div>\s*</div>', blk)
                tags = [strip_tags(t) for t in re.findall(r'<div class="ui label">([^<]+)</div>', blk)]
                is_unpaid = any(k in (title + " " + " ".join(tags)) for k in UNPAID_KEYWORDS)

                results.append({
                    "id": f"28hse-{prop_id}",
                    "propId": prop_id,
                    "source": "28hse",
                    "sourceName": "28Hse",
                    "title": title,
                    "estateRaw": estate_name,
                    "estate": normalize_estate(estate_name),
                    "unitDesc": unit_desc,
                    "priceHkd": price_hkd,
                    "areaSqft": area_sqft,
                    "psf": psf,
                    "bedrooms": bedrooms,
                    "bathrooms": bathrooms,
                    "isUnpaidHos": is_unpaid,
                    "photoUrl": photo_url,
                    "fallbackPhotoUrl": thumb_url,
                    "photoCount": photo_count,
                    "detailUrl": detail_url,
                    "agency": agency,
                    "grade": grade,
                    "refNo": f"28Hse#{prop_id}",
                    "licenseNo": "",
                    "hasVrOrVideo": "VR" in blk or "影片" in blk,
                    "isSoleAgent": "獨家" in blk,
                    "hasKey": "鎖匙" in blk,
                    "updatedAt": upd_dt.isoformat() if upd_dt else ref_dt.isoformat(),
                    "firstPublishedAt": None,
                    "relTimeText": time_str.replace("刊登", "").strip(),
                    "rawTags": tags,
                    "description": "",
                })

            if not page_has_24h and page >= 2:
                break
            time.sleep(0.25)

        # Enrich up to 25 listings from detail pages (for helper room, license, full photo)
        for item in results[:25]:
            try:
                dr = requests.get(item["detailUrl"], headers=HEADERS, timeout=15)
                if dr.status_code == 200:
                    dhtml = dr.text
                    m_og = re.search(r'<meta[^>]*property="og:image"[^>]*content="([^"]+)"', dhtml)
                    if m_og and m_og.group(1):
                        item["photoUrl"] = m_og.group(1)
                    m_lic = re.search(r"牌照號碼:\s*([A-Z]-\d{5,7})", dhtml)
                    if m_lic:
                        item["licenseNo"] = m_lic.group(1)
                    m_desc = re.search(r'<div[^>]*class="[^"]*detail_desc[^"]*"[^>]*>([\s\S]*?)</div>', dhtml)
                    desc_txt = strip_tags(m_desc.group(1)) if m_desc else ""
                    if not desc_txt:
                        m_meta = re.search(r'<meta[^>]*name="description"[^>]*content="([^"]+)"', dhtml)
                        desc_txt = html_lib.unescape(m_meta.group(1)) if m_meta else ""
                    item["description"] = desc_txt[:500]
                    if any(k in desc_txt for k in UNPAID_KEYWORDS):
                        item["isUnpaidHos"] = True
                time.sleep(0.15)
            except Exception:
                pass

        status["ok"] = True
        status["matched24h"] = len(results)
    except Exception as exc:
        status["error"] = str(exc)

    return results, status


def parse_centanet_dt(val: str | None) -> datetime | None:
    if not val:
        return None
    try:
        clean = val.split(".")[0].rstrip("Z")
        return datetime.strptime(clean, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=HKT)
    except Exception:
        return None


def fetch_centanet(ref_dt: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """抓取中原地產過去 24 小時青衣區三房以上二手樓盤"""
    results: list[dict[str, Any]] = []
    status = {"source": "centanet", "name": "中原地產", "ok": False, "rawScanned": 0, "matched24h": 0, "error": None}
    cutoff = ref_dt - timedelta(hours=24)

    try:
        api_url = "https://hk.centanet.com/findproperty/api/post/Search"
        hdrs = {
            **HEADERS,
            "Content-Type": "application/json",
            "Referer": "https://hk.centanet.com/findproperty/list/buy/%E9%9D%92%E8%A1%A3",
        }
        all_raw: list[dict[str, Any]] = []
        offset = 0
        size = 48
        while offset < 240:
            payload = {
                "postType": "Sale",
                "sort": "PublishDate",
                "order": "Descending",
                "size": size,
                "offset": offset,
                "keyword": "青衣",
                "pageSource": "search",
                "bedroomCount": ["3", "4", "5", "6"],
            }
            resp = requests.post(api_url, json=payload, headers=hdrs, timeout=20)
            resp.raise_for_status()
            data = resp.json()
            batch = data.get("data") or []
            if not batch:
                break
            all_raw.extend(batch)
            offset += len(batch)
            if offset >= int(data.get("count") or 0):
                break
            time.sleep(0.2)

        status["rawScanned"] = len(all_raw)

        candidates = []
        for x in all_raw:
            line2_raw = ((x.get("displayText") or {}).get("addr") or {}).get("line2") or ""
            m_bed = re.search(r"(\d+)\s*房", line2_raw)
            bed = int(m_bed.group(1)) if m_bed else int(x.get("bedroomCount") or 0)
            if bed < 3:
                continue
            raw_area = x.get("nSize") or (x.get("areaInfo") or {}).get("nSize")
            if not raw_area or float(raw_area) < MIN_SALEABLE_AREA:
                continue
            upd_dt = parse_centanet_dt(x.get("updateDate"))
            pub_dt = parse_centanet_dt(x.get("publishDate"))
            is_pub_24h = bool(pub_dt and pub_dt >= cutoff)
            is_upd_24h = bool(upd_dt and upd_dt >= cutoff)
            if not (is_pub_24h or is_upd_24h):
                continue
            candidates.append((is_pub_24h, upd_dt or pub_dt or cutoff, pub_dt, bed, x))

        # 若中原集體刷新大量舊盤 updateDate，優先保留 24h 新刊登盤，其餘按最新更新排序取前 35 條
        candidates.sort(key=lambda t: (t[0], t[1]), reverse=True)
        for is_pub_24h, upd_dt, pub_dt, bed, x in candidates[:35]:
            disp_addr = (x.get("displayText") or {}).get("addr") or {}
            line1 = (disp_addr.get("line1") or "").strip()
            line2 = (disp_addr.get("line2") or "").strip()
            big_est = (x.get("bigEstateName") or "").strip()
            est_sub = (x.get("estateName") or "").strip()
            bldg = (x.get("buildingName") or "").strip()

            estate_raw = big_est or est_sub or (line1.split(" ")[0] if line1 else "青衣屋苑")
            unit_parts = [p for p in [est_sub if big_est and est_sub != big_est else "", bldg, x.get("yAxis") or "", x.get("xAxis") or ""] if p]
            unit_desc = " ".join(unit_parts) if unit_parts else line2

            pinfo = x.get("priceInfo") or {}
            uinfo = x.get("unitPriceInfo") or {}
            is_unpaid = False
            price_hkd = pinfo.get("price") or pinfo.get("paidPrice")
            psf = uinfo.get("nUnitPrice") or uinfo.get("paidNUnitPrice")
            if not price_hkd and pinfo.get("unpaidPrice"):
                price_hkd = pinfo.get("unpaidPrice")
                psf = uinfo.get("unpaidNUnitPrice") or psf
                is_unpaid = True
            elif pinfo.get("unpaidPrice") and not pinfo.get("price") and not pinfo.get("paidPrice"):
                is_unpaid = True

            area_sqft = x.get("nSize") or (x.get("areaInfo") or {}).get("nSize")
            if price_hkd and area_sqft and not psf:
                psf = round(float(price_hkd) / float(area_sqft))

            pic = (x.get("picture") or {}).get("thumbnailPath") or x.get("thumbnail") or ""
            durl = x.get("detailUrl") or ""
            if durl and not durl.startswith("http"):
                durl = "https://hk.centanet.com" + durl

            dlabel = x.get("displayLabel") or {}
            tags = [t.get("name") for t in ((x.get("labelGroup") or {}).get("tags") or []) if t.get("name")]
            if x.get("withLease"):
                tags.append("連租約")
            if (dlabel.get("foreclosure") or {}).get("show"):
                tags.append("銀主盤")
            if (dlabel.get("soleAgent") or {}).get("show"):
                tags.append("獨家代理")
            if (dlabel.get("hasKey") or {}).get("show"):
                tags.append("鎖匙盤")
            if is_unpaid:
                tags.append("未補地價")
            if is_pub_24h:
                tags.append("24小時新刊登")

            mins_ago = max(1, int((ref_dt - upd_dt).total_seconds() // 60))
            rel_txt = f"{mins_ago} 分鐘前" if mins_ago < 60 else f"{mins_ago // 60} 小時前"

            title = f"{estate_raw} {unit_desc}".strip()
            results.append({
                "id": f"centanet-{x.get('refNo') or x.get('id')}",
                "propId": str(x.get("refNo") or x.get("id")),
                "source": "centanet",
                "sourceName": "中原地產",
                "title": title,
                "estateRaw": estate_raw,
                "estate": normalize_estate(estate_raw),
                "unitDesc": unit_desc,
                "priceHkd": float(price_hkd) if price_hkd else None,
                "areaSqft": float(area_sqft) if area_sqft else None,
                "psf": float(psf) if psf else None,
                "bedrooms": bed,
                "bathrooms": 2 if "套房" in line2 else 1,
                "isUnpaidHos": is_unpaid,
                "photoUrl": pic,
                "fallbackPhotoUrl": pic,
                "photoCount": 3 if pic else 0,
                "detailUrl": durl or "https://hk.centanet.com/findproperty/list/buy/%E9%9D%92%E8%A1%A3",
                "agency": "中原地產",
                "grade": "獨家" if (dlabel.get("soleAgent") or {}).get("show") else "",
                "refNo": x.get("refNo") or "",
                "licenseNo": "C-000227",
                "hasVrOrVideo": bool(x.get("hasVrGuide")),
                "isSoleAgent": bool((dlabel.get("soleAgent") or {}).get("show")),
                "hasKey": bool((dlabel.get("hasKey") or {}).get("show")),
                "updatedAt": upd_dt.isoformat(),
                "firstPublishedAt": pub_dt.isoformat() if pub_dt else None,
                "isNewWithin24h": is_pub_24h,
                "relTimeText": rel_txt,
                "rawTags": tags + ([line2] if line2 else []),
                "description": f"{line1} {line2}".strip(),
            })

        status["ok"] = True
        status["matched24h"] = len(results)
    except Exception as exc:
        status["error"] = str(exc)

    return results, status


def fetch_midland(ref_dt: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """抓取美聯物業過去 24 小時青衣區三房以上二手樓盤"""
    results: list[dict[str, Any]] = []
    status = {"source": "midland", "name": "美聯物業", "ok": False, "rawScanned": 0, "matched24h": 0, "error": None}
    cutoff = ref_dt - timedelta(hours=24)

    try:
        sess = requests.Session()
        boot = sess.get("https://www.midland.com.hk/zh-hk/list/buy", headers=HEADERS, timeout=20)
        boot.raise_for_status()
        tok = boot.cookies.get("token")
        if not tok:
            raise RuntimeError("無法取得美聯認證 token")

        mh = {
            **HEADERS,
            "Authorization": f"Bearer {tok}",
            "Origin": "https://www.midland.com.hk",
            "Referer": "https://www.midland.com.hk/",
        }

        for page in range(1, 9):
            resp = sess.get(
                "https://data.midland.com.hk/search/v2/properties",
                params={
                    "tx_type": "S",
                    "smdist_ids": "130ND30009",
                    "sort": "latest",
                    "lang": "zh-hk",
                    "limit": 48,
                    "page": page,
                },
                headers=mh,
                timeout=20,
            )
            resp.raise_for_status()
            rows = resp.json().get("result") or []
            if not rows:
                break

            page_has_24h = False
            for x in rows:
                status["rawScanned"] += 1
                upd_str = x.get("update_date") or ""
                try:
                    upd_dt = datetime.fromisoformat(upd_str.replace("Z", "+00:00")).astimezone(HKT)
                except Exception:
                    continue

                if upd_dt < cutoff:
                    continue
                page_has_24h = True

                bed = int(x.get("bedroom") or 0)
                if bed < 3:
                    continue

                est_name = ((x.get("estate") or {}).get("name") or "").strip()
                bldg_name = ((x.get("building") or {}).get("name") or "").strip()
                flr_name = ((x.get("floor_level") or {}).get("name") or "").strip()
                unit_desc = " ".join([p for p in [bldg_name, flr_name] if p])

                is_hos = bool(x.get("hos"))
                price_hkd = x.get("price_hkd")
                is_unpaid = False
                if (not price_hkd or float(price_hkd) <= 0) and is_hos and x.get("price_hos_hkd"):
                    price_hkd = x.get("price_hos_hkd")
                    is_unpaid = True

                area_sqft = x.get("net_area")
                if not area_sqft or float(area_sqft) < MIN_SALEABLE_AREA:
                    continue
                psf = x.get("price_over_net_area")
                if price_hkd and area_sqft and not psf:
                    psf = round(float(price_hkd) / float(area_sqft))

                photos = x.get("outlook_photos") or []
                photo_url = photos[0].get("wan_doc_path") if photos and isinstance(photos[0], dict) else (x.get("s3_outlook_wan_doc_path") or "")

                misc_sell = [m.get("name") for m in ((x.get("misc") or {}).get("sell") or []) if m.get("name")]
                raw_tags = list(x.get("tags") or []) + misc_sell
                if is_unpaid:
                    raw_tags.append("未補地價")
                if x.get("tenancy"):
                    raw_tags.append("連租約")

                mins_ago = max(1, int((ref_dt - upd_dt).total_seconds() // 60))
                rel_txt = f"{mins_ago} 分鐘前" if mins_ago < 60 else f"{mins_ago // 60} 小時前"
                serial = x.get("serial_no") or ""

                results.append({
                    "id": f"midland-{serial}",
                    "propId": serial,
                    "source": "midland",
                    "sourceName": "美聯物業",
                    "title": f"{est_name} {unit_desc}".strip(),
                    "estateRaw": est_name or "青衣屋苑",
                    "estate": normalize_estate(est_name),
                    "unitDesc": unit_desc,
                    "priceHkd": float(price_hkd) if price_hkd else None,
                    "areaSqft": float(area_sqft) if area_sqft else None,
                    "psf": float(psf) if psf else None,
                    "bedrooms": bed,
                    "bathrooms": int(x.get("bathroom")) if x.get("bathroom") else None,
                    "isUnpaidHos": is_unpaid,
                    "photoUrl": photo_url,
                    "fallbackPhotoUrl": photo_url,
                    "photoCount": len(photos),
                    "detailUrl": x.get("url_desc") or "https://www.midland.com.hk/zh-hk/list/buy",
                    "agency": "美聯物業",
                    "grade": "獨家" if "sole" in (x.get("tags") or []) else "",
                    "refNo": serial,
                    "licenseNo": "C-000982",
                    "hasVrOrVideo": bool(x.get("has_photo360") or x.get("has_video") or x.get("has_agent_video")),
                    "isSoleAgent": "sole" in (x.get("tags") or []),
                    "hasKey": "key" in (x.get("tags") or []),
                    "updatedAt": upd_dt.isoformat(),
                    "firstPublishedAt": None,
                    "isNewWithin24h": True,
                    "relTimeText": rel_txt,
                    "rawTags": raw_tags,
                    "description": " ".join(raw_tags),
                })

            if not page_has_24h:
                break
            time.sleep(0.2)

        status["ok"] = True
        status["matched24h"] = len(results)
    except Exception as exc:
        status["error"] = str(exc)

    return results, status


def fetch_ricacorp(ref_dt: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """抓取利嘉閣過去 24 小時青衣區三房以上及實用 600 呎以上二手樓盤"""
    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    status = {"source": "ricacorp", "name": "利嘉閣", "ok": False, "rawScanned": 0, "matched24h": 0, "error": None}
    cutoff = ref_dt - timedelta(hours=24)

    try:
        base_url = (
            "https://www.ricacorp.com/zh-hk/property/list/buy/"
            "%E9%9D%92%E8%A1%A3;roomFrom=3;saleableAreaFrom=600;orderby=overallDateModified%20desc"
        )
        for page in range(1, 5):
            url = base_url if page == 1 else f"{base_url};page={page}"
            resp = requests.get(url, headers=HEADERS, timeout=25)
            resp.raise_for_status()

            m_state = re.search(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', resp.text, re.S)
            if not m_state:
                raise RuntimeError("利嘉閣頁面未包含 TransferState 數據")

            raw_json = (
                m_state.group(1)
                .replace("&q;", '"')
                .replace("&a;", "&")
                .replace("&l;", "<")
                .replace("&g;", ">")
                .replace("&s;", "'")
            )
            state = json.loads(raw_json)
            posts = state.get("POSTS") or []
            if not posts:
                break

            hit_older = False
            for p in posts:
                status["rawScanned"] += 1
                ts_ms = p.get("overallDateModified")
                if not ts_ms:
                    continue
                upd_dt = datetime.fromtimestamp(float(ts_ms) / 1000.0, HKT)
                if upd_dt < cutoff:
                    hit_older = True
                    continue

                bed = int(p.get("room") or 0)
                area_raw = p.get("saleableArea")
                if bed < 3 or not area_raw or float(area_raw) < MIN_SALEABLE_AREA:
                    continue

                post_no = str(p.get("postNo") or p.get("id") or "")
                if not post_no or post_no in seen_ids:
                    continue
                seen_ids.add(post_no)

                disp_hk = (p.get("displayTextHk") or p.get("displayText") or "").strip()
                estate = normalize_estate(disp_hk)
                suffix = disp_hk[len(estate):].strip() if disp_hk.startswith(estate) else ""
                unit_parts = [
                    part
                    for part in [
                        suffix,
                        (p.get("floorZoneText") or "").strip(),
                        (p.get("flatZoneTextHk") or p.get("flatZoneText") or "").strip(),
                        (p.get("directionText") or "").strip(),
                    ]
                    if part
                ]
                unit_desc = " ".join(unit_parts)

                is_unpaid = False
                price_hkd = p.get("marketPrice")
                if (not price_hkd or float(price_hkd) <= 0) and p.get("landPremiumPrice"):
                    price_hkd = p.get("landPremiumPrice")
                    is_unpaid = True

                area_sqft = float(area_raw)
                psf = round(float(p["unitPrice"])) if p.get("unitPrice") else (round(float(price_hkd) / area_sqft) if price_hkd else None)

                attachments = p.get("attachments") or []
                img_urls = [
                    a.get("webCdnUrl")
                    for a in attachments
                    if isinstance(a, dict)
                    and a.get("webCdnUrl")
                    and (a.get("file") or {}).get("mimeType", "").startswith("image/")
                ]
                indoor_urls = [
                    a.get("webCdnUrl")
                    for a in attachments
                    if isinstance(a, dict)
                    and a.get("webCdnUrl")
                    and "indoor" in (a.get("systemTags") or [])
                ]
                raw_photo = p.get("thumbnail") or p.get("thumbnailDesktop") or (indoor_urls[0] if indoor_urls else (img_urls[0] if img_urls else ""))
                photo_url = f"{raw_photo}?width=640" if ("resourcecdn.ricacorp.com" in raw_photo and "?" not in raw_photo) else raw_photo
                fallback_photo = img_urls[0] if img_urls else raw_photo

                alias = p.get("aliasV4") or p.get("alias") or ""
                detail_url = (
                    f"https://www.ricacorp.com/zh-hk/property/detail/{quote(alias, safe='-/')}"
                    if alias
                    else "https://www.ricacorp.com/zh-hk/property/list/buy/%E9%9D%92%E8%A1%A3"
                )

                raw_tags: list[str] = [str(t) for t in (p.get("postTags") or []) if t]
                for tl in p.get("tagList") or []:
                    if isinstance(tl, str):
                        raw_tags.append(tl)
                    elif isinstance(tl, dict) and tl.get("name"):
                        raw_tags.append(str(tl["name"]))

                slogans_raw = p.get("slogans")
                slogan_texts: list[str] = []
                if isinstance(slogans_raw, dict):
                    for v in slogans_raw.values():
                        if isinstance(v, str) and v.strip():
                            slogan_texts.append(v.strip())
                elif isinstance(slogans_raw, list):
                    for v in slogans_raw:
                        if isinstance(v, str) and v.strip():
                            slogan_texts.append(v.strip())

                tag_blob = " ".join(raw_tags + slogan_texts)
                if "未補" in tag_blob or "綠表" in tag_blob or "居二" in tag_blob:
                    is_unpaid = True

                mins_ago = max(1, int((ref_dt - upd_dt).total_seconds() // 60))
                rel_txt = f"{mins_ago} 分鐘前" if mins_ago < 60 else f"{mins_ago // 60} 小時前"

                results.append({
                    "id": f"ricacorp-{post_no}",
                    "propId": post_no,
                    "source": "ricacorp",
                    "sourceName": "利嘉閣",
                    "title": f"{disp_hk} {unit_desc}".strip() if not slogan_texts else f"{disp_hk} · {slogan_texts[0]}",
                    "estateRaw": estate,
                    "estate": estate,
                    "unitDesc": unit_desc,
                    "priceHkd": float(price_hkd) if price_hkd else None,
                    "areaSqft": area_sqft,
                    "psf": float(psf) if psf else None,
                    "bedrooms": bed,
                    "bathrooms": 2 if "套房" in tag_blob else None,
                    "isUnpaidHos": is_unpaid,
                    "photoUrl": photo_url,
                    "fallbackPhotoUrl": fallback_photo,
                    "photoCount": max(len(img_urls), 1 if photo_url else 0),
                    "detailUrl": detail_url,
                    "agency": "利嘉閣地產",
                    "grade": "獨家" if "獨家" in tag_blob else "",
                    "refNo": post_no,
                    "licenseNo": "C-002504",
                    "hasVrOrVideo": bool(p.get("displayVrIcon") or p.get("displayPlayIcon") or "vr360" in tag_blob or "havervd" in tag_blob),
                    "isSoleAgent": "獨家" in tag_blob,
                    "hasKey": "有匙" in tag_blob or "鎖匙" in tag_blob,
                    "updatedAt": upd_dt.isoformat(),
                    "firstPublishedAt": None,
                    "isNewWithin24h": True,
                    "relTimeText": rel_txt,
                    "rawTags": raw_tags,
                    "description": " ".join(slogan_texts + raw_tags)[:500],
                })

            if hit_older or len(posts) < 10:
                break
            time.sleep(0.25)

        status["ok"] = True
        status["matched24h"] = len(results)
    except Exception as exc:
        status["error"] = str(exc)

    return results, status


def analyze_authenticity_and_enrich(listings: list[dict[str, Any]], ref_dt: datetime) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """計算各屋苑基準呎價、交叉核對跨平台盤源，並評分分辨真盤與釣魚盤"""
    # 1. Build dynamic estate PSF benchmarks (private vs unpaid HOS separated)
    estate_psfs: dict[tuple[str, bool], list[float]] = {}
    seg_psfs: dict[bool, list[float]] = {False: [], True: []}

    for item in listings:
        psf = item.get("psf")
        if psf and 3000 <= psf <= 35000:
            unpaid = bool(item.get("isUnpaidHos"))
            estate_psfs.setdefault((item["estate"], unpaid), []).append(psf)
            seg_psfs[unpaid].append(psf)

    private_global_med = statistics.median(seg_psfs[False]) if seg_psfs[False] else 13500.0
    unpaid_global_med = statistics.median(seg_psfs[True]) if seg_psfs[True] else 8200.0

    benchmarks_out = []
    seen_est = set()
    for (est, unpaid), vals in sorted(estate_psfs.items()):
        med = round(statistics.median(vals))
        benchmarks_out.append({
            "estate": est,
            "isUnpaidHos": unpaid,
            "medianPsf": med,
            "sampleCount": len(vals),
            "source": "當日盤源中位數" if len(vals) >= 2 else "參考估值基準",
        })
        seen_est.add((est, unpaid))

    for est, info in FALLBACK_ESTATE_PSF.items():
        unpaid = info["segment"] == "prh_unpaid"
        if (est, unpaid) not in seen_est:
            benchmarks_out.append({
                "estate": est,
                "isUnpaidHos": unpaid,
                "medianPsf": info["psf"],
                "sampleCount": 0,
                "source": "青衣區基準參考",
            })

    # 2. Detect reused photos across different estates/listings
    photo_counts: dict[str, int] = {}
    for item in listings:
        pu = (item.get("photoUrl") or "").split("?")[0]
        if pu and "loadingphoto" not in pu:
            photo_counts[pu] = photo_counts.get(pu, 0) + 1

    # 3. Cross-portal corroboration
    cross_matches: dict[str, list[str]] = {}
    for i, a in enumerate(listings):
        matches = []
        for j, b in enumerate(listings):
            if i == j or a["source"] == b["source"]:
                continue
            if a["estate"] != b["estate"]:
                continue
            if a.get("areaSqft") and b.get("areaSqft") and abs(a["areaSqft"] - b["areaSqft"]) <= 10:
                if a.get("priceHkd") and b.get("priceHkd"):
                    diff_ratio = abs(a["priceHkd"] - b["priceHkd"]) / max(a["priceHkd"], 1)
                    if diff_ratio <= 0.05:
                        matches.append(b["sourceName"])
        cross_matches[a["id"]] = sorted(set(matches))

    # 4. Score each listing
    enriched = []
    for item in listings:
        est = item["estate"]
        unpaid = bool(item.get("isUnpaidHos"))
        vals = estate_psfs.get((est, unpaid), [])
        if len(vals) >= 2:
            bench_psf = statistics.median(vals)
            bench_src = f"{est}即時中位數"
        elif est in FALLBACK_ESTATE_PSF and (FALLBACK_ESTATE_PSF[est]["segment"] == "prh_unpaid") == unpaid:
            bench_psf = FALLBACK_ESTATE_PSF[est]["psf"]
            bench_src = f"{est}參考呎價"
        else:
            bench_psf = unpaid_global_med if unpaid else private_global_med
            bench_src = "青衣同類盤源中位數"

        psf = item.get("psf")
        psf_diff_pct = round(((psf - bench_psf) / bench_psf) * 100, 1) if (psf and bench_psf) else None

        blob = " ".join([
            item.get("title") or "",
            item.get("unitDesc") or "",
            item.get("description") or "",
            " ".join(item.get("rawTags") or []),
        ])

        has_special_reason = any(k in blob for k in SPECIAL_REASON_KEYWORDS)
        clickbait_hits = [k for k in CLICKBAIT_KEYWORDS if k in blob]

        score = 62
        reasons: list[dict[str, str]] = []

        # Positive signals
        if item["source"] in ("centanet", "midland", "ricacorp") and item.get("refNo"):
            score += 15
            reasons.append({"type": "pro", "text": f"大行實盤編號核實 ({item['refNo']})"})
        elif item["source"] == "28hse" and item.get("licenseNo"):
            score += 10
            reasons.append({"type": "pro", "text": f"持牌代理放盤 ({item['licenseNo']})"})

        if item.get("hasVrOrVideo"):
            score += 10
            reasons.append({"type": "pro", "text": "附設實景 VR / 睇樓影片"})

        if item.get("isSoleAgent") or item.get("hasKey"):
            score += 8
            lbl = "獨家代理" if item.get("isSoleAgent") else "鎖匙盤"
            reasons.append({"type": "pro", "text": f"代理標註「{lbl}」"})

        matched_portals = cross_matches.get(item["id"], [])
        if matched_portals:
            score += 12
            reasons.append({"type": "pro", "text": f"跨平台吻合 ({'、'.join(matched_portals)} 亦有同面積近似開價)"})

        if item.get("unitDesc") and any(c in item["unitDesc"] for c in ("座", "樓", "層", "室")):
            score += 6
            reasons.append({"type": "pro", "text": f"提供清晰座數/樓層資料 ({item['unitDesc']})"})
        else:
            score -= 12
            reasons.append({"type": "con", "text": "欠缺明確座數或樓層單位資料"})

        if (item.get("photoCount") or 0) >= 4:
            score += 5
            reasons.append({"type": "pro", "text": f"附設 {item['photoCount']} 張實景相片"})

        # Photo missing or duplicated
        clean_photo = (item.get("photoUrl") or "").split("?")[0]
        if not clean_photo or "loadingphoto" in clean_photo:
            score -= 18
            reasons.append({"type": "con", "text": "欠缺單位實景相片"})
        elif photo_counts.get(clean_photo, 0) > 2:
            score -= 15
            reasons.append({"type": "con", "text": "首圖與多個不同放盤重複，疑似罐頭相片"})

        # Price anomaly vs market
        severe_anomaly = False
        if psf_diff_pct is not None:
            if psf_diff_pct <= -20 and not has_special_reason:
                score -= 35
                severe_anomaly = True
                reasons.append({"type": "con", "text": f"實用呎價低於{bench_src} {abs(psf_diff_pct):.1f}% 且無特殊說明 (高危釣魚價)"})
            elif psf_diff_pct <= -12 and not has_special_reason:
                score -= 18
                reasons.append({"type": "con", "text": f"實用呎價低於{bench_src} {abs(psf_diff_pct):.1f}% (明顯偏低)"})
            elif -12 < psf_diff_pct <= 18:
                score += 6
                reasons.append({"type": "pro", "text": f"開價貼近{bench_src} ({psf_diff_pct:+.1f}%)"})

        if clickbait_hits:
            penalty = 18 if (psf_diff_pct is not None and psf_diff_pct <= -12) else 8
            score -= penalty
            reasons.append({"type": "con", "text": f"標題含吸睛字眼 ({'、'.join(clickbait_hits[:3])})"})

        if item.get("firstPublishedAt"):
            try:
                fdt = datetime.fromisoformat(item["firstPublishedAt"])
                if (ref_dt - fdt).days > 180:
                    score -= 8
                    reasons.append({"type": "con", "text": f"首刊於 {fdt.strftime('%Y-%m-%d')}，屬長期重推盤"})
            except Exception:
                pass

        score = max(0, min(100, score))
        if score >= 70 and not severe_anomaly:
            verdict = "genuine"
            verdict_label = "真盤"
        elif score >= 45 and not (severe_anomaly and clickbait_hits):
            verdict = "caution"
            verdict_label = "待核實"
        else:
            verdict = "fishing"
            verdict_label = "疑似釣魚盤"

        zones = classify_zones(
            item.get("priceHkd"),
            item.get("areaSqft"),
            psf,
            item.get("bedrooms", 3),
            item.get("bathrooms"),
            blob,
        )

        item_out = {
            **item,
            **zones,
            "benchmarkPsf": round(bench_psf),
            "benchmarkSource": bench_src,
            "psfDiffPct": psf_diff_pct,
            "crossMatchedPortals": matched_portals,
            "authenticity": {
                "verdict": verdict,
                "label": verdict_label,
                "score": score,
                "reasons": reasons[:5],
            },
        }
        enriched.append(item_out)

    # Sort newest first
    enriched.sort(key=lambda x: x.get("updatedAt") or "", reverse=True)
    return enriched, benchmarks_out


def download_thumbnails(listings: list[dict[str, Any]]) -> int:
    """下載每個樓盤的第一張相片至 public/thumbs/，供 GitHub Pages 靜態網頁直接載入"""
    THUMBS_DIR.mkdir(parents=True, exist_ok=True)
    for old_file in THUMBS_DIR.iterdir():
        if old_file.is_file():
            try:
                old_file.unlink()
            except OSError:
                pass

    def _fetch_one(item: dict[str, Any]) -> bool:
        item["localPhoto"] = ""
        urls = [u for u in (item.get("photoUrl"), item.get("fallbackPhotoUrl")) if u]
        if not urls:
            return False

        src = item.get("source")
        referer = "https://www.28hse.com/"
        if src == "centanet":
            referer = "https://hk.centanet.com/"
        elif src == "midland":
            referer = "https://www.midland.com.hk/"
        elif src == "ricacorp":
            referer = ""

        req_headers = {**HEADERS, "Accept": "image/webp,image/apng,image/*,*/*;q=0.8"}
        if referer:
            req_headers["Referer"] = referer

        safe_id = re.sub(r"[^A-Za-z0-9_-]+", "_", item["id"])
        for url in urls:
            try:
                resp = requests.get(
                    url,
                    headers=req_headers,
                    timeout=15,
                )
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if resp.status_code == 200 and ctype.startswith("image/") and len(resp.content) > 1024:
                    ext = ".jpg"
                    if "webp" in ctype:
                        ext = ".webp"
                    elif "png" in ctype:
                        ext = ".png"
                    out_file = THUMBS_DIR / f"{safe_id}{ext}"
                    out_file.write_bytes(resp.content)
                    item["localPhoto"] = f"thumbs/{safe_id}{ext}"
                    return True
            except Exception:
                continue
        return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_fetch_one, listings))
    return sum(1 for ok in results if ok)


def main() -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PUBLIC_DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    ref_dt = now_hkt()
    print(f"[{ref_dt.strftime('%Y-%m-%d %H:%M:%S')} HKT] 開始擷取香港樓價八大指數及青衣過去24小時三房以上盤源...")

    indices = fetch_eight_indices()
    print(f"  [CCL] 已取得 {len(indices['cards'])} 個指數及 {len(indices['history']['dates'])} 週歷史走勢 (最新: {indices['latestVoteDate']})")

    list_28, st_28 = fetch_28hse(ref_dt)
    print(f"  [28Hse] ok={st_28['ok']} scanned={st_28['rawScanned']} matched24h_3bed={st_28['matched24h']} err={st_28['error']}")

    list_ct, st_ct = fetch_centanet(ref_dt)
    print(f"  [中原] ok={st_ct['ok']} scanned={st_ct['rawScanned']} matched24h_3bed={st_ct['matched24h']} err={st_ct['error']}")

    list_ml, st_ml = fetch_midland(ref_dt)
    print(f"  [美聯] ok={st_ml['ok']} scanned={st_ml['rawScanned']} matched24h_3bed={st_ml['matched24h']} err={st_ml['error']}")

    list_rc, st_rc = fetch_ricacorp(ref_dt)
    print(f"  [利嘉閣] ok={st_rc['ok']} scanned={st_rc['rawScanned']} matched24h_3bed={st_rc['matched24h']} err={st_rc['error']}")

    combined = list_28 + list_ct + list_ml + list_rc
    enriched, benchmarks = analyze_authenticity_and_enrich(combined, ref_dt)
    thumbs_ok = download_thumbnails(enriched)
    print(f"  [縮圖] 已緩存 {thumbs_ok}/{len(enriched)} 張首圖至 {THUMBS_DIR}")

    auth_stats = {
        "total": len(enriched),
        "genuine": sum(1 for x in enriched if x["authenticity"]["verdict"] == "genuine"),
        "caution": sum(1 for x in enriched if x["authenticity"]["verdict"] == "caution"),
        "fishing": sum(1 for x in enriched if x["authenticity"]["verdict"] == "fishing"),
        "withHelperRoom": sum(1 for x in enriched if x["layoutZone"]["hasHelperRoom"]),
    }
    valid_psfs = [x["psf"] for x in enriched if x.get("psf") and not x.get("isUnpaidHos")]
    median_psf = round(statistics.median(valid_psfs)) if valid_psfs else None

    payload = {
        "meta": {
            "generatedAt": ref_dt.isoformat(),
            "generatedAtDisplay": ref_dt.strftime("%Y-%m-%d %H:%M HKT"),
            "windowHours": 24,
            "district": "青衣",
            "minBedrooms": 3,
            "minAreaSqft": int(MIN_SALEABLE_AREA),
            "defaultEstates": ["灝景灣", "盈翠半島"],
            "scheduleHoursHkt": ["09:00", "18:00"],
            "medianPrivatePsf": median_psf,
            "sources": [st_28, st_ct, st_ml, st_rc],
        },
        "indices": indices,
        "authenticityStats": auth_stats,
        "estateBenchmarks": benchmarks,
        "listings": enriched,
    }

    json_text = json.dumps(payload, ensure_ascii=False, indent=2)
    OUTPUT_PATH.write_text(json_text, encoding="utf-8")
    PUBLIC_DATA_PATH.write_text(json_text, encoding="utf-8")
    print(f"  [完成] 已寫入 {OUTPUT_PATH} 及 {PUBLIC_DATA_PATH} (總盤源: {auth_stats['total']}, 真盤: {auth_stats['genuine']}, 待核實: {auth_stats['caution']}, 疑似釣魚盤: {auth_stats['fishing']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
