import io
import json
import os
import re
import time
import warnings
import zipfile
from datetime import datetime, timedelta
from io import StringIO

import gspread
import pandas as pd
import requests
from bs4 import BeautifulSoup
from google.oauth2.service_account import Credentials

warnings.filterwarnings("ignore")

SERVICE_ACCOUNT_FILE = "service_account.json"
GOOGLE_SHEET_NAME = "IPO Anchor Lock-in Tracker"
MAINBOARD_TAB_NAME = "Mainboard_IPOs"
START_DATE_STR = "2026-07-01"
DATE_FORMAT = "%d-%b-%Y"

# Format: (Company Name, Listing Date, Issue Price, BSE Code, NSE Symbol)
SEED_MAINBOARD_IPOS = [
    ("Foodlink F&B Holdings (India) Ltd.", "03-Dec-2026", None, "545032", ""),
    ("Mahanadi Coalfields Ltd.", "27-Nov-2026", 136.0, "545032", "MAHACOAL"),
    ("Crystal Crop Protection Ltd.", "26-Nov-2026", 272.0, "545031", "CRYSTALCP"),
    ("Bombay Coated & Special Steels Ltd.", "05-Nov-2026", 82.0, "545018", "BCSSL"),
    ("M.K.Sons Fine Jewels Ltd.", "04-Nov-2026", 162.0, "545017", "MKJEWELS"),
    ("SFC Environmental Technologies Ltd.", "03-Nov-2026", 330.0, "545009", "SFCTECH"),
    ("BLS Polymers Ltd.", "03-Nov-2026", 150.0, "545011", "BLSPOLY"),
    ("EAAA India Alternatives Ltd.", "02-Nov-2026", 1665.0, "545008", "EDELALTS"),
    ("Paras Healthcare Ltd.", "28-Oct-2026", 693.0, "545005", "PARASHLTH"),
    ("Jio Platforms Ltd.", "28-Oct-2026", 1119.0, "545004", "JPL"),
    ("Sahajanand Medical Technologies Ltd.", "23-Oct-2026", 344.0, "545001", "SMT"),
    ("Bonfiglioli Transmissions Ltd.", "23-Oct-2026", 586.0, "544996", "BONFIG"),
    ("Zetwerk Manufacturing Business Ltd.", "23-Oct-2026", 151.0, "545000", "ZETWERK"),
    ("Tonbo Imaging India Ltd.", "23-Oct-2026", 700.0, "544999", "TONBO"),
    ("Fusion CX Ltd.", "22-Oct-2026", 289.0, "544995", "FUSIONCX"),
    ("HD Fire Protect Ltd.", "21-Oct-2026", 271.0, "544994", "HDFIRE"),
    ("Vishal Nirmiti Ltd.", "08-Oct-2026", 220.0, "544973", "VNL"),
    ("Nityas Gems & Jewellery Ltd.", "08-Oct-2026", 75.0, "544974", "NITYAS"),
    ("Shah Investor's Home Ltd.", "06-Oct-2026", 167.0, "544963", "SHAHINVEST"),
    ("SRIT India Ltd.", "06-Oct-2026", 130.0, "544965", "SRIT"),
    ("Runwal Enterprises Ltd.", "05-Oct-2026", 305.0, "544959", "RUNWALENTR"),
    ("German Green Steel & Power Ltd.", "05-Oct-2026", 139.0, "544957", "GERMAN"),
    ("Orient Cables (India) Ltd.", "05-Oct-2026", 272.0, "544960", "ORIENTCABL"),
    ("Acevector Ltd.", "05-Oct-2026", 32.0, "544962", "ACEVECTOR"),
    ("A-One Steels India Ltd.", "01-Oct-2026", 405.0, "544952", "AONESTEELS"),
    ("Moneyview Ltd.", "01-Oct-2026", 34.0, "544953", "MONEYVIEW"),
    ("ArMee Infotech Ltd.", "30-Sep-2026", 375.0, "544951", "ARMEE"),
    ("Swastika Infra Ltd.", "30-Sep-2026", 185.0, "544949", "SWASTIKAIN"),
    ("Elevate Campuses Ltd.", "30-Sep-2026", 362.0, "544945", "ELEVATE"),
    ("Adroit Industries (India) Ltd.", "30-Sep-2026", 134.0, "544950", "ADROITIND"),
    ("Varmora Granito Ltd.", "29-Sep-2026", 148.0, "544942", "VARMORA"),
    ("Sonaselection India Ltd.", "24-Sep-2026", 99.0, "544938", "SONA"),
    ("National Stock Exchange of India Ltd.", "24-Sep-2026", 1785.0, "544937", ""),
    ("Hero Motors Ltd.", "23-Sep-2026", 84.0, "544936", "HEROMOTORS"),
    ("Jindal Supreme (India) Ltd.", "23-Sep-2026", 93.0, "544935", "JSIPL"),
    ("SS Retail Ltd.", "23-Sep-2026", 424.0, "544934", "SSRETAIL"),
    ("Manika Plastech Ltd.", "21-Sep-2026", 43.0, "544929", "MANIKA"),
    ("Veegaland Developers Ltd.", "18-Sep-2026", 140.0, "544923", "VEEGALAND"),
    ("Karamtara Engineering Ltd.", "17-Sep-2026", 254.0, "544917", "KARAMTARA"),
    ("LCC Projects Ltd.", "17-Sep-2026", 146.0, "544918", "LCCPROJECT"),
    ("Steamhouse India Ltd.", "17-Sep-2026", 81.0, "544914", "STEAMHOUSE"),
    ("Manipal Payment & Identity Solutions Ltd.", "17-Sep-2026", 339.0, "544916", "MPIMANIPAL"),
    ("Asset Reconstruction Co. (India) Ltd.", "17-Sep-2026", 139.0, "544921", "ARCIL"),
    ("Rentomojo Ltd.", "17-Sep-2026", 404.0, "544915", "RENTOMOJO"),
    ("Glass Wall Systems (India) Ltd.", "16-Sep-2026", 182.0, "544913", "GLASSWALL"),
    ("Prasol Chemicals Ltd.", "16-Sep-2026", 676.0, "544912", "PRASOLCHEM"),
    ("Kanohar Electricals Ltd.", "16-Sep-2026", 632.0, "544911", "KANOHAR"),
    ("Pranav Constructions Ltd.", "15-Sep-2026", 124.0, "544909", "PRANAV"),
    ("Rays of Belief Ltd.", "08-Sep-2026", 239.0, "544906", "MOMSBELIEF"),
    ("Deepa Jewellers Ltd.", "08-Sep-2026", 177.0, "544903", "DEEPA"),
    ("Purple Style Labs Ltd.", "07-Sep-2026", 575.0, "544901", "PERNIASPOP"),
    ("ESDS Software Solution Ltd.", "04-Sep-2026", 429.0, "544898", "ESDS"),
    ("Priority Jewels Ltd.", "04-Sep-2026", 200.0, "544899", "PRIORITY"),
    ("Lumino Industries Ltd.", "03-Sep-2026", 82.0, "544894", "LUMINO"),
    ("Annu Projects Ltd.", "02-Sep-2026", 99.0, "544893", "ANNU"),
    ("Skyways Air Services Ltd.", "01-Sep-2026", 138.0, "544890", "SKYWAYS"),
    ("Hy-Tech Engineers Ltd.", "01-Sep-2026", 53.0, "544891", "HTEL"),
    ("Symbiotec Pharmalab Ltd.", "01-Sep-2026", 988.0, "544889", "SYMBIOTEC"),
    ("Augmont Enterprises Ltd.", "31-Aug-2026", 788.0, "544888", "AUGMONT"),
    ("Tempsens Instruments (India) Ltd.", "28-Aug-2026", 300.0, "544886", "TEMPSENS"),
    ("Gaja Alternative Asset Management Ltd.", "26-Aug-2026", 160.0, "544885", "GAJA"),
    ("Sunshine Pictures Ltd.", "25-Aug-2026", 360.0, "544881", "SUNSHINE"),
    ("Shankesh Jewellers Ltd.", "25-Aug-2026", 93.0, "544882", "SHANKESH"),
    ("Lalithaa Jewellery Mart Ltd.", "24-Aug-2026", 201.0, "544879", "LALITHAA"),
    ("Horizon Industrial Parks Ltd.", "24-Aug-2026", 60.0, "544880", "HORIZONIND"),
    ("Shiprocket Ltd.", "19-Aug-2026", 97.0, "544871", "SHIPROCKET"),
    ("Behari Lal Engineering Ltd.", "19-Aug-2026", 285.0, "544870", "BLEL"),
    ("Milky Mist Dairy Food Ltd.", "18-Aug-2026", 140.0, "544868", "MILKYMIST"),
    ("Molbio Diagnostics Ltd.", "17-Aug-2026", 807.0, "544866", "MOLBIO"),
    ("Dhoot Transmission Ltd.", "17-Aug-2026", 871.0, "544867", "DHOOTTRANS"),
    ("Technocraft Ventures Ltd.", "14-Aug-2026", 212.0, "544864", "TECHNOCRAF"),
    ("LEAP India Ltd.", "14-Aug-2026", 159.0, "544865", "LEAPIND"),
    ("Ardee Industries Ltd.", "12-Aug-2026", 53.0, "544860", "ARDEE"),
    ("Juniper Green Energy Ltd.", "06-Aug-2026", 225.0, "544853", "JNPR"),
    ("MV Electrosystems Ltd.", "06-Aug-2026", 425.0, "544851", "MVELECTRO"),
    ("Manipal Health Enterprises Ltd.", "05-Aug-2026", 590.0, "544847", "MANIPALHOS"),
    ("Lohia Corp Ltd.", "30-Jul-2026", 425.0, "544839", "LCL"),
    ("Indo-MIM Ltd.", "30-Jul-2026", 485.0, "544837", "INDOMIM"),
    ("Xtranet Technologies Ltd.", "30-Jul-2026", 127.0, "544838", "XTRANET"),
    ("Caliber Mining & Logistics Ltd.", "24-Jul-2026", 424.0, "544833", "CMLL"),
    ("Alpine Texworld Ltd.", "21-Jul-2026", 105.0, "544825", "ALPINETEX"),
    ("SBI Funds Management Ltd.", "21-Jul-2026", 574.0, "544829", "SBIFUNDS"),
    ("Laser Power & Infra Ltd.", "16-Jul-2026", 214.0, "544822", "LASERPOWER"),
    ("Kusumgar Ltd.", "15-Jul-2026", 419.0, "544821", "KUSUMGAR"),
    ("Knack Packaging Ltd.", "08-Jul-2026", 170.0, "544814", "KNACK"),
    ("Aastha Spintex Ltd.", "06-Jul-2026", 136.0, "544808", "AASTHA"),
    ("CSM Technologies Ltd.", "02-Jul-2026", 113.0, "544806", "CSM"),
    ("Waterways Leisure Tourism Ltd.", "01-Jul-2026", 808.0, "544802", "CORDELIA"),
    ("Advit Jewels Ltd.", "01-Jul-2026", 138.0, "544803", "RAMBHAJO"),
]

STOP_WORDS = {
    "the", "and", "of", "for", "co", "company", "corp", "corporation",
    "industries", "industry", "solutions", "services", "enterprises",
    "holdings", "ventures", "group",
}

NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}

BSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.bseindia.com",
    "Referer": "https://www.bseindia.com/",
}

WEB_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,hi;q=0.8",
    "Referer": "https://www.chittorgarh.com/",
    "Connection": "keep-alive",
}


def create_nse_session():
    session = requests.Session()
    session.headers.update(NSE_HEADERS)
    try:
        session.get("https://www.nseindia.com/", timeout=15)
    except Exception:
        pass
    return session


def create_bse_session():
    session = requests.Session()
    session.headers.update(BSE_HEADERS)
    try:
        session.get("https://www.bseindia.com/", timeout=15)
    except Exception:
        pass
    return session


def create_chittorgarh_session():
    session = requests.Session()
    session.headers.update(WEB_HEADERS)
    try:
        session.get("https://www.chittorgarh.com/", timeout=20)
    except Exception:
        pass
    return session


def normalize_company_name(name):
    name = str(name).lower()
    name = re.sub(r"\b(ipo|limited|ltd|india|private|pvt)\b", "", name)
    name = re.sub(r"[^a-z0-9\s]", " ", name)
    return re.sub(r"\s+", " ", name).strip()


def significant_tokens(name):
    norm = normalize_company_name(name)
    return {w for w in norm.split() if len(w) >= 3 and w not in STOP_WORDS}


def parse_flexible_date(val):
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return pd.NaT
    s = str(val).strip()
    if not s:
        return pd.NaT
    s_clean = re.sub(r"-{2,}", "-", s)
    s_clean = re.sub(r"(\d{1,2})([A-Za-z]{3})-(\d{4})", r"\1-\2-\3", s_clean)
    for fmt in ("%d-%b-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%b %d, %Y", "%d %b %Y"):
        try:
            return pd.Timestamp(datetime.strptime(s_clean, fmt))
        except Exception:
            continue
    return pd.to_datetime(s_clean, errors="coerce")


def _extract_dates_from_text(text):
    found = []
    patterns = [
        r"\b\d{1,2}-[A-Za-z]{3}-\d{4}\b",
        r"\b\d{1,2}/\d{1,2}/\d{4}\b",
        r"\b\d{4}-\d{2}-\d{2}\b",
        r"\b\d{1,2}\s+[A-Za-z]{3}\s+\d{4}\b",
        r"\b[A-Za-z]{3}\s+\d{1,2},\s+\d{4}\b",
    ]
    for pat in patterns:
        for m in re.findall(pat, text):
            dt_val = parse_flexible_date(m)
            if pd.notna(dt_val) and 2024 <= dt_val.year <= 2030:
                norm_dt = dt_val.normalize()
                if norm_dt not in found:
                    found.append(norm_dt)
    return found


def _store_lockin_dates(lockin_map, company, d30, d90):
    company_clean = re.sub(r"\s+IPO\s*$", "", str(company), flags=re.IGNORECASE).strip()
    nk = normalize_company_name(company_clean)
    if not nk or nk in {"company", "total records", "issuer name", "ipo name"}:
        return
    if pd.isna(d30) and pd.isna(d90):
        return
    entry = lockin_map.setdefault(nk, {
        "lockin_50_dt": pd.NaT,
        "lockin_rem_50_dt": pd.NaT,
        "tokens": significant_tokens(company_clean),
    })
    if pd.notna(d30) and pd.isna(entry["lockin_50_dt"]):
        entry["lockin_50_dt"] = pd.Timestamp(d30).normalize()
    if pd.notna(d90) and pd.isna(entry["lockin_rem_50_dt"]):
        entry["lockin_rem_50_dt"] = pd.Timestamp(d90).normalize()


def _match_chittorgarh_record(nk, q_tokens, lockin_map):
    if nk in lockin_map:
        return lockin_map[nk]
    for key, val in lockin_map.items():
        if len(nk) >= 7 and (nk in key or key in nk):
            return val
        e_tokens = val.get("tokens") or set()
        if q_tokens and e_tokens and len(q_tokens) >= 2 and q_tokens.issubset(e_tokens):
            return val
    return None


def fetch_chittorgarh_anchor_lockins():
    """
    Fetches anchor investor lock-in expiry dates directly from Chittorgarh's
    Mainboard anchor lock-in report pages without calculating fallback dates.
    Supports both standard <table> elements and non-table row/container layouts.
    """
    urls = [
        "https://www.chittorgarh.com/report/mainboard-ipos-anchor-investors/163/mainboard/?year=2026",
        "https://www.chittorgarh.com/report/anchor-investors-lock-in-expiry/156/mainboard/?year=2026",
        "https://www.chittorgarh.com/report/anchor-investors-lock-in-expiry/156/mainboard/",
        "https://www.chittorgarh.com/report/anchor-investors-lock-in-expiry-in-next-30-days/181/mainboard/",
    ]
    session = create_chittorgarh_session()
    lockin_map = {}

    for url in urls:
        try:
            resp = session.get(url, timeout=25)
            soup = BeautifulSoup(resp.text, "html.parser")
            tables = soup.find_all("table")
            title_txt = soup.title.get_text(" ", strip=True) if soup.title else ""
            print(
                f"Chittorgarh URL {url} -> status={resp.status_code}, len={len(resp.text)}, "
                f"tables={len(tables)}, title='{title_txt[:60]}'"
            )
            if resp.status_code != 200:
                continue

            if tables:
                for table in tables:
                    header_cells = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
                    if not header_cells:
                        first_tr = table.find("tr")
                        if first_tr:
                            header_cells = [c.get_text(" ", strip=True).lower() for c in first_tr.find_all(["th", "td"])]

                    cat_idx = next((i for i, h in enumerate(header_cells) if "type" in h or "category" in h or "segment" in h), None)
                    idx_30 = next((i for i, h in enumerate(header_cells) if "30" in h and ("lock" in h or "expir" in h or "date" in h)), None)
                    idx_90 = next((i for i, h in enumerate(header_cells) if "90" in h and ("lock" in h or "expir" in h or "date" in h)), None)
                    idx_exp = next((i for i, h in enumerate(header_cells) if "expir" in h), None)

                    tbody = table.find("tbody")
                    rows = tbody.find_all("tr") if tbody else table.find_all("tr")[1:]

                    for tr in rows:
                        cols = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                        if len(cols) < 2:
                            continue
                        if cat_idx is not None and cat_idx < len(cols) and "sme" in cols[cat_idx].lower():
                            continue

                        d30 = parse_flexible_date(cols[idx_30]) if (idx_30 is not None and idx_30 < len(cols)) else pd.NaT
                        d90 = parse_flexible_date(cols[idx_90]) if (idx_90 is not None and idx_90 < len(cols)) else pd.NaT

                        if pd.isna(d30) and pd.isna(d90):
                            parsed_dates = []
                            for i, c in enumerate(cols[1:], start=1):
                                dt_val = parse_flexible_date(c)
                                if pd.notna(dt_val):
                                    parsed_dates.append((i, dt_val.normalize()))
                            if idx_exp is not None and idx_exp < len(cols):
                                exp_dt = parse_flexible_date(cols[idx_exp])
                                if pd.notna(exp_dt):
                                    d90 = exp_dt.normalize()
                            elif len(parsed_dates) >= 2:
                                d30 = parsed_dates[-2][1]
                                d90 = parsed_dates[-1][1]
                            elif len(parsed_dates) == 1:
                                d90 = parsed_dates[0][1]

                        _store_lockin_dates(lockin_map, cols[0], d30, d90)
            else:
                # Fallback parser when pages render rows/cards via div/li/tr containers
                candidate_containers = soup.find_all(
                    ["tr", "li", "article", "div"],
                    attrs={"class": re.compile(r"(row|item|card|record|report|ipo|anchor|lock)", re.I)},
                )
                for el in candidate_containers:
                    txt = el.get_text(" | ", strip=True)
                    if not txt or len(txt) > 500 or "sme" in txt.lower():
                        continue
                    dates_found = _extract_dates_from_text(txt)
                    if not dates_found:
                        continue
                    link = el.find("a")
                    comp_candidate = ""
                    if link and len(link.get_text(" ", strip=True)) >= 3:
                        comp_candidate = link.get_text(" ", strip=True)
                    else:
                        parts = [p.strip() for p in re.split(r"\s*\|\s*", txt) if p.strip()]
                        if parts:
                            comp_candidate = re.sub(r"\b\d{1,2}[-/][A-Za-z0-9]{2,3}[-/]\d{2,4}\b", "", parts[0]).strip()
                    if not comp_candidate:
                        continue
                    d30 = dates_found[0] if len(dates_found) >= 1 else pd.NaT
                    d90 = dates_found[1] if len(dates_found) >= 2 else pd.NaT
                    _store_lockin_dates(lockin_map, comp_candidate, d30, d90)
        except Exception as exc:
            print(f"Chittorgarh fetch error for {url}: {exc}")
            continue

    return lockin_map


def fetch_nse_ipo_metadata(session):
    endpoints = [
        "https://www.nseindia.com/api/public-past-issues",
        "https://www.nseindia.com/api/all-upcoming-issues?category=ipo",
    ]
    meta_by_symbol = {}
    meta_by_name = {}

    for url in endpoints:
        try:
            r = session.get(url, timeout=15)
            if r.status_code != 200:
                continue
            data = r.json()
            items = data if isinstance(data, list) else data.get("data", []) or data.get("result", [])
            for item in items:
                if not isinstance(item, dict):
                    continue
                sym = str(item.get("symbol") or "").strip().upper()
                cname = str(item.get("companyName") or item.get("comName") or item.get("issuerName") or "").strip()
                price_raw = str(item.get("issuePrice") or item.get("cutOffPrice") or item.get("priceBand") or "")
                nums = re.findall(r"\d+(?:\.\d+)?", price_raw.replace(",", ""))
                issue_price = float(nums[-1]) if nums else None
                allot_dt = parse_flexible_date(item.get("allotmentDate") or item.get("basisOfAllotmentDate") or "")
                list_dt = parse_flexible_date(item.get("listingDate") or item.get("listDate") or "")

                info = {
                    "issue_price": issue_price,
                    "allotment_dt": allot_dt,
                    "listing_dt": list_dt,
                }
                if sym:
                    meta_by_symbol[sym] = info
                nk = normalize_company_name(cname)
                if nk:
                    meta_by_name[nk] = info
        except Exception:
            continue

    return meta_by_symbol, meta_by_name


def fetch_new_mainboard_ipos_after_seed(end_dt):
    """
    Checks Chittorgarh for any brand-new Mainboard IPOs listed strictly after 03-Dec-2026.
    """
    seed_cutoff = pd.Timestamp("2026-12-03").normalize()
    if end_dt <= seed_cutoff:
        return []

    urls = [
        "https://www.chittorgarh.com/report/ipo-listing-date-wise-in-india/81/",
        "https://www.chittorgarh.com/report/mainboard-ipo-list-in-india-bse-nse/83/",
    ]
    extra = []
    seen = set()
    session = create_chittorgarh_session()

    for url in urls:
        try:
            resp = session.get(url, timeout=20)
            if resp.status_code != 200:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
            for table in soup.find_all("table"):
                headers_row = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
                cat_idx = next((i for i, h in enumerate(headers_row) if "category" in h or "segment" in h), None)
                name_idx = next((i for i, h in enumerate(headers_row) if "company" in h or "issuer" in h or "ipo" in h), 0)
                price_idx = next((i for i, h in enumerate(headers_row) if "issue" in h or "price" in h), None)

                for tr in table.find_all("tr")[1:]:
                    cols = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                    if len(cols) <= name_idx:
                        continue
                    if cat_idx is not None and cat_idx < len(cols) and "sme" in cols[cat_idx].lower():
                        continue
                    company = re.sub(r"\s+IPO\s*$", "", cols[name_idx], flags=re.IGNORECASE).strip()
                    if not company:
                        continue
                    list_dt = pd.NaT
                    for c in cols:
                        dt_try = parse_flexible_date(c)
                        if pd.notna(dt_try) and (seed_cutoff < dt_try <= end_dt):
                            list_dt = dt_try
                            break
                    if pd.isna(list_dt):
                        continue
                    issue_price = None
                    if price_idx is not None and price_idx < len(cols):
                        nums = re.findall(r"\d+(?:\.\d+)?", cols[price_idx].replace(",", ""))
                        if nums:
                            issue_price = float(nums[-1])
                    key = (normalize_company_name(company), list_dt.strftime("%Y-%m-%d"))
                    if key not in seen:
                        seen.add(key)
                        extra.append((company, list_dt.strftime(DATE_FORMAT), issue_price, "", ""))
        except Exception:
            continue

    return extra


def download_nse_bhavcopy_for_date(dt):
    date_str = dt.strftime("%Y%m%d")
    url = f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{date_str}_F_0000.csv.zip"
    try:
        resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        if resp.status_code != 200:
            return None
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            csv_name = zf.namelist()[0]
            with zf.open(csv_name) as f:
                df = pd.read_csv(f)
                df.columns = [c.strip() for c in df.columns]
                price_dict = {}
                for _, r in df.iterrows():
                    sym = str(r.get("TckrSymb", "")).strip().upper()
                    opn = pd.to_numeric(r.get("OpnPric"), errors="coerce")
                    cls = pd.to_numeric(r.get("ClsPric"), errors="coerce")
                    prev_cls = pd.to_numeric(r.get("PrvsClsgPric"), errors="coerce")
                    if sym and pd.notna(opn) and pd.notna(cls):
                        price_dict[sym] = {
                            "open": round(float(opn), 2),
                            "close": round(float(cls), 2),
                            "prev_close": round(float(prev_cls), 2) if pd.notna(prev_cls) else None,
                        }
                return price_dict
    except Exception:
        return None


def download_bse_bhavcopy_for_date(bse_session, dt):
    yyyymmdd = dt.strftime("%Y%m%d")
    ddmmyy = dt.strftime("%d%m%y")
    candidate_urls = [
        f"https://www.bseindia.com/download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_{yyyymmdd}_F_0000.CSV",
        f"https://beta.bseindia.com/download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_{yyyymmdd}_F_0000.CSV",
        f"https://www.bseindia.com/download/BhavCopy/Equity/EQ_ISINCODE_{ddmmyy}.csv",
    ]
    for url in candidate_urls:
        try:
            resp = bse_session.get(url, timeout=15)
            if resp.status_code != 200 or len(resp.text) < 200:
                continue
            df = pd.read_csv(StringIO(resp.text))
            df.columns = [c.strip().upper() for c in df.columns]

            name_col = next((c for c in ["FININSTRMNM", "SC_NAME", "SECURITY NAME", "NAME"] if c in df.columns), None)
            code_col = next((c for c in ["FININSTRMID", "SC_CODE", "SCRIP CODE"] if c in df.columns), None)
            group_col = next((c for c in ["SCTYSRS", "SC_GROUP", "GROUP"] if c in df.columns), None)
            open_col = next((c for c in ["OPNPRIC", "OPEN", "OPEN PRICE"] if c in df.columns), None)
            close_col = next((c for c in ["CLSPRIC", "CLOSE", "CLOSE PRICE", "LAST"] if c in df.columns), None)
            prev_col = next((c for c in ["PRVSCLSGPRIC", "PREVCLOSE", "PREV CLOSE"] if c in df.columns), None)

            if not (open_col and close_col and (name_col or code_col)):
                continue

            bse_map = {}
            for _, r in df.iterrows():
                grp_val = str(r.get(group_col, "")).strip().upper() if group_col else ""
                if grp_val in {"M", "MT", "MS", "ST"}:
                    continue
                opn = pd.to_numeric(r.get(open_col), errors="coerce")
                cls = pd.to_numeric(r.get(close_col), errors="coerce")
                prev_cls = pd.to_numeric(r.get(prev_col), errors="coerce") if prev_col else None
                if pd.isna(opn) or pd.isna(cls):
                    continue
                raw_name = str(r.get(name_col, "")).strip() if name_col else ""
                code_val = str(r.get(code_col, "")).strip().upper() if code_col else ""
                norm_name = normalize_company_name(raw_name)
                entry = {
                    "open": round(float(opn), 2),
                    "close": round(float(cls), 2),
                    "prev_close": round(float(prev_cls), 2) if (prev_cls is not None and pd.notna(prev_cls)) else None,
                    "code": code_val,
                    "name": raw_name,
                    "tokens": significant_tokens(raw_name),
                }
                if norm_name:
                    bse_map[norm_name] = entry
                if code_val:
                    bse_map[f"CODE:{code_val}"] = entry
            if bse_map:
                return bse_map
        except Exception:
            continue
    return None


def get_two_latest_bhavcopy_maps(bse_session):
    nse_snapshots = []
    bse_snapshots = []

    for offset in range(0, 12):
        check_dt = datetime.now() - timedelta(days=offset)
        if check_dt.weekday() >= 5:
            continue
        if len(nse_snapshots) < 2:
            nmap = download_nse_bhavcopy_for_date(check_dt)
            if nmap:
                nse_snapshots.append((nmap, check_dt))
        if len(bse_snapshots) < 2:
            bmap = download_bse_bhavcopy_for_date(bse_session, check_dt)
            if bmap:
                bse_snapshots.append((bmap, check_dt))
        if len(nse_snapshots) >= 2 and len(bse_snapshots) >= 2:
            break

    latest_nse = nse_snapshots[0][0] if len(nse_snapshots) >= 1 else {}
    prev_nse = nse_snapshots[1][0] if len(nse_snapshots) >= 2 else {}
    latest_bse = bse_snapshots[0][0] if len(bse_snapshots) >= 1 else {}
    prev_bse = bse_snapshots[1][0] if len(bse_snapshots) >= 2 else {}
    return latest_nse, prev_nse, latest_bse, prev_bse


def fetch_nse_quote_prices(session, symbol):
    if not symbol:
        return None, None
    try:
        url = f"https://www.nseindia.com/api/quote-equity?symbol={requests.utils.quote(symbol)}"
        r = session.get(url, timeout=10)
        if r.status_code == 200:
            data = r.json()
            price_info = data.get("priceInfo", {})
            last_price = price_info.get("lastPrice") or price_info.get("close")
            prev_close = price_info.get("previousClose")
            cmp_val = round(float(last_price), 2) if last_price is not None else None
            prev_val = round(float(prev_close), 2) if prev_close is not None else None
            return cmp_val, prev_val
    except Exception:
        pass
    return None, None


def fetch_bse_quote_prices(bse_session, scrip_code):
    if not scrip_code:
        return None, None
    try:
        url = f"https://api.bseindia.com/BseIndiaAPI/api/getScripHeaderData/w?Debtflag=&scripcode={scrip_code}&seriesid="
        r = bse_session.get(url, timeout=10)
        if r.status_code == 200:
            data = r.json()
            curr = data.get("CurrRate", {})
            ltp = pd.to_numeric(curr.get("LTP"), errors="coerce")
            prev = pd.to_numeric(curr.get("PrevClose"), errors="coerce")
            cmp_val = round(float(ltp), 2) if pd.notna(ltp) and ltp > 0 else None
            prev_val = round(float(prev), 2) if pd.notna(prev) and prev > 0 else None
            return cmp_val, prev_val
    except Exception:
        pass
    return None, None


def match_bse_bhav_entry(company_name, bse_map, bse_code=None):
    if not bse_map:
        return None
    q = normalize_company_name(company_name)
    q_tokens = significant_tokens(company_name)
    if q:
        if q in bse_map:
            return bse_map[q]
        for key, val in bse_map.items():
            if key.startswith("CODE:"):
                continue
            if len(q) >= 7 and (q in key or key in q):
                return val
            e_tokens = val.get("tokens") or set()
            if q_tokens and e_tokens and len(q_tokens) >= 2 and q_tokens.issubset(e_tokens):
                return val
    if bse_code and f"CODE:{bse_code}" in bse_map:
        return bse_map[f"CODE:{bse_code}"]
    return None


def get_fetched_anchor_lockin_dates(nk, company_name, chittorgarh_lockins):
    """
    Returns fetched lock-in dates from Chittorgarh only; returns "" when not fetched.
    """
    matched = _match_chittorgarh_record(nk, significant_tokens(company_name), chittorgarh_lockins)
    if not matched:
        return "", ""

    d50 = matched.get("lockin_50_dt")
    d90 = matched.get("lockin_rem_50_dt")

    lockin_50_str = pd.Timestamp(d50).strftime(DATE_FORMAT) if pd.notna(d50) else ""
    lockin_rem_50_str = pd.Timestamp(d90).strftime(DATE_FORMAT) if pd.notna(d90) else ""
    return lockin_50_str, lockin_rem_50_str


def calc_pct_change(current_val, base_val):
    if current_val in ("", None) or base_val in ("", None):
        return ""
    try:
        c = float(current_val)
        b = float(base_val)
        if b == 0:
            return ""
        return round(((c - b) / b) * 100, 2)
    except Exception:
        return ""


def clear_existing_tables_and_rules(spreadsheet, worksheet):
    sheet_id = worksheet.id
    meta = spreadsheet.fetch_sheet_metadata({"includeGridData": False})
    table_delete_requests = []
    existing_rule_count = 0

    for sh in meta.get("sheets", []):
        props = sh.get("properties", {})
        if props.get("sheetId") == sheet_id:
            for tbl in sh.get("tables", []):
                tbl_id = tbl.get("tableId")
                if tbl_id:
                    table_delete_requests.append({"deleteTable": {"tableId": tbl_id}})
            existing_rule_count = len(sh.get("conditionalFormats", []))
            break

    if table_delete_requests:
        try:
            spreadsheet.batch_update({"requests": table_delete_requests})
        except Exception:
            pass

    for idx in range(existing_rule_count - 1, -1, -1):
        try:
            spreadsheet.batch_update({
                "requests": [{
                    "deleteConditionalFormatRule": {
                        "sheetId": sheet_id,
                        "index": idx,
                    }
                }]
            })
        except Exception:
            pass


def apply_formatting_and_table(spreadsheet, worksheet, headers, num_rows, num_cols):
    """
    1. Applies green (> 0) / red (< 0) conditional formatting to:
       - Column G (index 6): 'Listing Gain %'
       - Column K (index 10): 'Current Gain %'
    2. Converts A1:<last_col><last_row> into a native Google Sheets Table
       with explicit column headers.
    """
    sheet_id = worksheet.id
    end_row_index = max(num_rows + 1, 2)

    pos_format = {
        "backgroundColor": {"red": 0.85, "green": 0.95, "blue": 0.87},
        "textFormat": {
            "foregroundColor": {"red": 0.06, "green": 0.40, "blue": 0.14},
            "bold": True,
        },
    }
    neg_format = {
        "backgroundColor": {"red": 0.99, "green": 0.86, "blue": 0.86},
        "textFormat": {
            "foregroundColor": {"red": 0.60, "green": 0.08, "blue": 0.08},
            "bold": True,
        },
    }

    gain_rules = []
    rule_idx = 0
    for col_idx in (6, 10):  # Column G (Listing Gain %) and Column K (Current Gain %)
        col_range = {
            "sheetId": sheet_id,
            "startRowIndex": 1,
            "endRowIndex": end_row_index,
            "startColumnIndex": col_idx,
            "endColumnIndex": col_idx + 1,
        }
        gain_rules.append({
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [col_range],
                    "booleanRule": {
                        "condition": {
                            "type": "NUMBER_GREATER",
                            "values": [{"userEnteredValue": "0"}],
                        },
                        "format": pos_format,
                    },
                },
                "index": rule_idx,
            }
        })
        rule_idx += 1
        gain_rules.append({
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [col_range],
                    "booleanRule": {
                        "condition": {
                            "type": "NUMBER_LESS",
                            "values": [{"userEnteredValue": "0"}],
                        },
                        "format": neg_format,
                    },
                },
                "index": rule_idx,
            }
        })
        rule_idx += 1

    column_props = [
        {"columnIndex": i, "columnName": str(col_name)}
        for i, col_name in enumerate(headers)
    ]

    table_request = {
        "addTable": {
            "table": {
                "name": "Mainboard_IPOs_Table",
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": 0,
                    "endRowIndex": end_row_index,
                    "startColumnIndex": 0,
                    "endColumnIndex": num_cols,
                },
                "columnProperties": column_props,
                "rowsProperties": {
                    "headerColorStyle": {
                        "rgbColor": {"red": 0.11, "green": 0.27, "blue": 0.49}
                    },
                    "firstBandColorStyle": {
                        "rgbColor": {"red": 1.0, "green": 1.0, "blue": 1.0}
                    },
                    "secondBandColorStyle": {
                        "rgbColor": {"red": 0.96, "green": 0.98, "blue": 1.0}
                    },
                },
            }
        }
    }

    try:
        spreadsheet.batch_update({"requests": gain_rules + [table_request]})
    except Exception:
        spreadsheet.batch_update({"requests": gain_rules})


def write_df_to_tab(spreadsheet, tab_name, df):
    try:
        worksheet = spreadsheet.worksheet(tab_name)
    except gspread.WorksheetNotFound:
        worksheet = spreadsheet.add_worksheet(title=tab_name, rows="500", cols="20")

    clean_df = df.fillna("")
    headers = clean_df.columns.tolist()
    rows_to_write = [headers] + clean_df.values.tolist()

    # Delete any existing Table/rules BEFORE clearing or writing cells
    clear_existing_tables_and_rules(spreadsheet, worksheet)

    worksheet.clear()
    worksheet.update(range_name="A1", values=rows_to_write, value_input_option="RAW")
    apply_formatting_and_table(spreadsheet, worksheet, headers, len(clean_df), len(headers))


def main():
    start_dt = pd.Timestamp(START_DATE_STR).normalize()
    end_dt = pd.Timestamp(datetime.now().date()).normalize()

    nse_session = create_nse_session()
    bse_session = create_bse_session()

    meta_by_sym, meta_by_name = fetch_nse_ipo_metadata(nse_session)
    chittorgarh_lockins = fetch_chittorgarh_anchor_lockins()
    print(f"Chittorgarh anchor lock-in entries fetched: {len(chittorgarh_lockins)}")
    for sample_key, sample_val in list(chittorgarh_lockins.items())[:5]:
        print("  Sample:", sample_key, sample_val.get("lockin_50_dt"), sample_val.get("lockin_rem_50_dt"))
    extra_ipos = fetch_new_mainboard_ipos_after_seed(end_dt)

    all_ipo_items = list(SEED_MAINBOARD_IPOS) + extra_ipos
    seen = set()
    ipo_list = []

    for row_item in all_ipo_items:
        cname = row_item[0]
        list_str = row_item[1]
        seed_price = row_item[2] if len(row_item) > 2 else None
        bse_code = row_item[3] if len(row_item) > 3 else ""
        nse_sym = row_item[4] if len(row_item) > 4 else ""

        list_dt = parse_flexible_date(list_str)
        if pd.isna(list_dt) or not (start_dt <= list_dt <= end_dt):
            continue
        nk = normalize_company_name(cname)
        key = (nk, list_dt.strftime("%Y-%m-%d"))
        if key in seen:
            continue
        seen.add(key)
        ipo_list.append({
            "company_name": cname,
            "norm_name": nk,
            "listing_dt": list_dt,
            "seed_price": seed_price,
            "bse_code": str(bse_code).strip(),
            "nse_symbol": str(nse_sym).strip().upper(),
        })

    print(f"Tracking {len(ipo_list)} Mainboard IPOs from {START_DATE_STR} to {end_dt.strftime('%Y-%m-%d')}.")

    nse_listing_cache = {}
    bse_listing_cache = {}
    latest_nse, prev_nse, latest_bse, prev_bse = get_two_latest_bhavcopy_maps(bse_session)

    output_rows = []

    for item in ipo_list:
        cname = item["company_name"]
        nk = item["norm_name"]
        listing_dt = item["listing_dt"]
        nse_sym = item["nse_symbol"]
        bse_code = item["bse_code"]

        ipo_price = item["seed_price"]

        if nse_sym and nse_sym in meta_by_sym and ipo_price is None:
            ipo_price = meta_by_sym[nse_sym]["issue_price"]
        if nk in meta_by_name and ipo_price is None:
            ipo_price = meta_by_name[nk]["issue_price"]

        iso_date_key = listing_dt.strftime("%Y-%m-%d")
        if iso_date_key not in nse_listing_cache:
            nse_listing_cache[iso_date_key] = download_nse_bhavcopy_for_date(listing_dt) or {}
            time.sleep(0.1)
        if iso_date_key not in bse_listing_cache:
            bse_listing_cache[iso_date_key] = download_bse_bhavcopy_for_date(bse_session, listing_dt) or {}
            time.sleep(0.1)

        open_p = ""
        close_p = ""
        today_close = ""
        yesterday_close = ""

        if nse_sym and bse_code:
            exchange_tag = f"NSE:{nse_sym} / BSE:{bse_code}"
        elif nse_sym:
            exchange_tag = f"NSE:{nse_sym}"
        elif bse_code:
            exchange_tag = f"BSE:{bse_code}"
        else:
            exchange_tag = "Mainboard"

        if nse_sym:
            list_px = nse_listing_cache[iso_date_key].get(nse_sym)
            if list_px:
                open_p, close_p = list_px["open"], list_px["close"]

            if nse_sym in latest_nse:
                today_close = latest_nse[nse_sym]["close"]
            if nse_sym in prev_nse:
                yesterday_close = prev_nse[nse_sym]["close"]
            elif nse_sym in latest_nse and latest_nse[nse_sym].get("prev_close") is not None:
                yesterday_close = latest_nse[nse_sym]["prev_close"]

            if today_close == "" or yesterday_close == "":
                live_cmp, live_prev = fetch_nse_quote_prices(nse_session, nse_sym)
                if today_close == "" and live_cmp is not None:
                    today_close = live_cmp
                if yesterday_close == "" and live_prev is not None:
                    yesterday_close = live_prev

        if open_p == "" or close_p == "" or today_close == "" or yesterday_close == "":
            bse_list_m = match_bse_bhav_entry(cname, bse_listing_cache[iso_date_key], bse_code)
            bse_lat_m = match_bse_bhav_entry(cname, latest_bse, bse_code)
            bse_prv_m = match_bse_bhav_entry(cname, prev_bse, bse_code)

            if open_p == "" and bse_list_m:
                open_p = bse_list_m["open"]
            if close_p == "" and bse_list_m:
                close_p = bse_list_m["close"]
            if today_close == "" and bse_lat_m:
                today_close = bse_lat_m["close"]
            if yesterday_close == "":
                if bse_prv_m:
                    yesterday_close = bse_prv_m["close"]
                elif bse_lat_m and bse_lat_m.get("prev_close") is not None:
                    yesterday_close = bse_lat_m["prev_close"]

            if (today_close == "" or yesterday_close == "") and bse_code:
                b_cmp, b_prev = fetch_bse_quote_prices(bse_session, bse_code)
                if today_close == "" and b_cmp is not None:
                    today_close = b_cmp
                if yesterday_close == "" and b_prev is not None:
                    yesterday_close = b_prev

        if today_close == "" and close_p != "":
            today_close = close_p

        ipo_val = round(float(ipo_price), 2) if pd.notna(ipo_price) and ipo_price is not None else ""
        listing_gain_pct = calc_pct_change(close_p, ipo_val)
        today_vs_prev_pct = calc_pct_change(today_close, yesterday_close)
        current_gain_pct = calc_pct_change(today_close, ipo_val)
        anchor_50_end, anchor_rem_50_end = get_fetched_anchor_lockin_dates(
            nk, cname, chittorgarh_lockins
        )

        output_rows.append({
            "_sort_dt": listing_dt,
            "Company Name": cname,
            "Exchange / Symbol": exchange_tag,
            "IPO Price": ipo_val,
            "Listing Date": listing_dt.strftime(DATE_FORMAT),
            "IPO Listing Day Open Price": open_p,
            "IPO Listing Day Closure Price": close_p,
            "Listing Gain %": listing_gain_pct,
            "Today's Close": today_close,
            "Yesterday's Close": yesterday_close,
            "Today vs Yesterday %": today_vs_prev_pct,
            "Current Gain %": current_gain_pct,
            "Anchor 50% Lock-in End Date": anchor_50_end,
            "Anchor Remaining 50% Lock-in End Date": anchor_rem_50_end,
        })

    columns = [
        "Company Name",
        "Exchange / Symbol",
        "IPO Price",
        "Listing Date",
        "IPO Listing Day Open Price",
        "IPO Listing Day Closure Price",
        "Listing Gain %",
        "Today's Close",
        "Yesterday's Close",
        "Today vs Yesterday %",
        "Current Gain %",
        "Anchor 50% Lock-in End Date",
        "Anchor Remaining 50% Lock-in End Date",
    ]

    df_main = pd.DataFrame(output_rows)
    if not df_main.empty:
        df_main = df_main.sort_values(by=["_sort_dt", "Company Name"], ascending=[False, True])[columns]
    else:
        df_main = pd.DataFrame(columns=columns)

    print(f"Exported {len(df_main)} Mainboard IPOs to '{MAINBOARD_TAB_NAME}'.")

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    raw_secret = os.environ.get("GCP_SERVICE_ACCOUNT_JSON")
    if raw_secret:
        creds = Credentials.from_service_account_info(json.loads(raw_secret), scopes=scopes)
    else:
        creds = Credentials.from_service_account_file(SERVICE_ACCOUNT_FILE, scopes=scopes)

    client = gspread.authorize(creds)
    spreadsheet = client.open(GOOGLE_SHEET_NAME)
    write_df_to_tab(spreadsheet, MAINBOARD_TAB_NAME, df_main)

    date_tag = end_dt.strftime("%Y-%m-%d")
    csv_filename = f"{MAINBOARD_TAB_NAME}_{date_tag}.csv"
    xlsx_filename = f"{MAINBOARD_TAB_NAME}_{date_tag}.xlsx"

    df_main.to_csv(csv_filename, index=False)
    with pd.ExcelWriter(xlsx_filename, engine="openpyxl") as writer:
        df_main.to_excel(writer, sheet_name=MAINBOARD_TAB_NAME, index=False)

    print(f"Saved local exports: {csv_filename} and {xlsx_filename}")


if __name__ == "__main__":
    main()
