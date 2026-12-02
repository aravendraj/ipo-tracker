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
SME_TAB_NAME = "SME_IPOs"
START_DATE_STR = "2026-07-01"
DATE_FORMAT = "%d-%b-%Y"

STOP_WORDS = {
    "the", "and", "of", "for", "co", "company", "corp", "corporation",
    "industries", "industry", "solutions", "services", "enterprises",
    "holdings", "ventures", "group",
}

NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}

BSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.bseindia.com",
    "Referer": "https://www.bseindia.com/",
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


def normalize_company_name(name):
    name = str(name).lower()
    name = re.sub(r"\b(ipo|limited|ltd|india|private|pvt)\b", "", name)
    name = re.sub(r"[^a-z0-9\s]", " ", name)
    return re.sub(r"\s+", " ", name).strip()


def significant_tokens(name):
    norm = normalize_company_name(name)
    return {w for w in norm.split() if len(w) >= 3 and w not in STOP_WORDS}


def get_combined_nse_symbol_map():
    urls = [
        ("Mainboard", "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"),
        ("SME", "https://nsearchives.nseindia.com/content/equities/SME_EQUITY_L.csv"),
    ]
    exact_symbols = {}
    name_to_symbol = {}
    token_entries = []

    for segment, url in urls:
        try:
            resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            resp.raise_for_status()
            df = pd.read_csv(StringIO(resp.text))
            df.columns = [c.strip() for c in df.columns]

            for _, row in df.iterrows():
                raw_name = str(row.get("NAME OF COMPANY", "")).strip()
                symbol = str(row.get("SYMBOL", "")).strip().upper()
                series = str(row.get("SERIES", "EQ")).strip().upper()
                if symbol:
                    exact_symbols[symbol] = {
                        "name": raw_name,
                        "segment": segment,
                        "series": "SM" if segment == "SME" else series,
                    }
                    clean_key = normalize_company_name(raw_name)
                    if clean_key:
                        name_to_symbol[clean_key] = symbol
                        token_entries.append((significant_tokens(raw_name), symbol))
        except Exception as e:
            print(f"Warning loading {segment} list: {e}")

    return exact_symbols, name_to_symbol, token_entries


def get_bse_scrip_map(bse_session):
    urls = [
        "https://api.bseindia.com/BseIndiaAPI/api/ListofScripData/w?Group=&Scripcode=&industry=&segment=Equity&status=Active",
        "https://api.bseindia.com/BseIndiaAPI/api/ListofScripData/w?Group=M&Scripcode=&industry=&segment=Equity&status=Active",
        "https://api.bseindia.com/BseIndiaAPI/api/ListofScripData/w?Group=MT&Scripcode=&industry=&segment=Equity&status=Active",
    ]
    scrip_records = []
    seen_codes = set()

    for url in urls:
        try:
            resp = bse_session.get(url, timeout=15)
            if resp.status_code != 200 or not resp.text.strip():
                continue
            data = resp.json()
            rows = data if isinstance(data, list) else data.get("Table", []) or data.get("data", [])
            for item in rows:
                if not isinstance(item, dict):
                    continue
                code = str(
                    item.get("SCRIP_CD")
                    or item.get("Scrip_Cd")
                    or item.get("scrip_cd")
                    or item.get("SC_CODE")
                    or ""
                ).strip().upper()
                name = str(
                    item.get("Scrip_Name")
                    or item.get("Issuer_Name")
                    or item.get("SC_NAME")
                    or item.get("scrip_name")
                    or ""
                ).strip()
                group = str(item.get("GROUP") or item.get("Group") or "").strip().upper()
                segment = "SME" if group in {"M", "MT", "MS", "ST"} else "Mainboard"
                if (code or name) and code not in seen_codes:
                    if code:
                        seen_codes.add(code)
                    scrip_records.append({
                        "code": code,
                        "name": name,
                        "segment": segment,
                        "norm": normalize_company_name(name),
                        "tokens": significant_tokens(name),
                    })
        except Exception:
            continue

    if scrip_records:
        print(f"Loaded {len(scrip_records)} BSE scrip master entries.")
    return scrip_records


def resolve_bse_info_from_master(company_name, bse_master):
    if not bse_master:
        return None, None
    q = normalize_company_name(company_name)
    if not q:
        return None, None
    for entry in bse_master:
        if entry["norm"] and entry["norm"] == q:
            return entry["code"], entry["segment"]
    q_tokens = significant_tokens(company_name)
    best_code = None
    best_seg = None
    best_score = 0
    for entry in bse_master:
        if len(q) >= 6 and entry["norm"] and (q in entry["norm"] or entry["norm"] in q):
            return entry["code"], entry["segment"]
        e_tokens = entry["tokens"]
        if q_tokens and e_tokens:
            overlap = len(q_tokens & e_tokens)
            if overlap > 0 and (overlap == len(q_tokens) or overlap >= 2):
                score = overlap / max(len(q_tokens), len(e_tokens))
                if score > best_score:
                    best_score = score
                    best_code = entry["code"]
                    best_seg = entry["segment"]
    return best_code, best_seg


def match_nse_symbol_by_tokens(company_name, token_entries):
    q_tokens = significant_tokens(company_name)
    if not q_tokens:
        return None
    best_sym = None
    best_score = 0
    for entry_tokens, sym in token_entries:
        if not entry_tokens:
            continue
        overlap = len(q_tokens & entry_tokens)
        if overlap > 0 and (overlap == len(q_tokens) or overlap >= 2):
            score = overlap / max(len(q_tokens), len(entry_tokens))
            if score > best_score:
                best_score = score
                best_sym = sym
    return best_sym


def fetch_from_nse_api(session, start_dt):
    endpoints = [
        "https://www.nseindia.com/api/all-upcoming-issues?category=ipo",
        "https://www.nseindia.com/api/public-past-issues",
    ]
    today = datetime.now()
    records = []
    seen = set()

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

                raw_symbol = str(item.get("symbol") or "").strip().upper()
                company = str(
                    item.get("companyName")
                    or item.get("comName")
                    or ""
                ).strip()
                if not company:
                    continue
                if re.fullmatch(r"[A-Z0-9]{6,10}", company) and not raw_symbol:
                    raw_symbol = company

                listing_raw = (
                    item.get("listingDate")
                    or item.get("listDate")
                    or item.get("listing_date")
                    or ""
                )
                listing_dt = pd.to_datetime(listing_raw, errors="coerce")
                if pd.isna(listing_dt) or not (start_dt <= listing_dt <= today):
                    continue

                series_hint = str(item.get("series") or item.get("segment") or "").strip().upper()
                seg_hint = "SME" if "SM" in series_hint else ""

                price_raw = str(
                    item.get("issuePrice")
                    or item.get("cutOffPrice")
                    or item.get("priceBand")
                    or ""
                )
                nums = re.findall(r"\d+(?:\.\d+)?", price_raw.replace(",", ""))
                issue_price = float(nums[-1]) if nums else None

                allotment_raw = (
                    item.get("allotmentDate")
                    or item.get("basisOfAllotmentDate")
                    or item.get("allotment_date")
                    or ""
                )
                allotment_dt = pd.to_datetime(allotment_raw, errors="coerce")

                key = (normalize_company_name(company), listing_dt.strftime("%Y-%m-%d"))
                if key in seen:
                    continue
                seen.add(key)

                records.append({
                    "Symbol": raw_symbol,
                    "Company Name": company,
                    "IPO Price": issue_price,
                    "Allotment Date": allotment_dt,
                    "Listing Date": listing_dt,
                    "Segment Hint": seg_hint,
                })
        except Exception as e:
            print(f"NSE IPO endpoint warning: {e}")

    return pd.DataFrame(records)


def fetch_from_chittorgarh_ipo(start_dt):
    today = datetime.now()
    pages = [
        ("Mainboard", "https://www.chittorgarh.com/report/ipo-listing-date-wise-in-india/81/"),
        ("SME", "https://www.chittorgarh.com/report/sme-ipo-listing-date-wise-in-india/126/"),
    ]
    records = []
    seen = set()

    for page_segment, url in pages:
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
                timeout=20,
            )
            if resp.status_code != 200:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
            tables = soup.find_all("table")
            if not tables:
                continue

            for table in tables:
                headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
                if not headers:
                    first_tr = table.find("tr")
                    if first_tr:
                        headers = [td.get_text(" ", strip=True).lower() for td in first_tr.find_all(["td", "th"])]

                name_idx = next((i for i, h in enumerate(headers) if "company" in h or "issuer" in h or "ipo" in h), 0)
                list_idx = next((i for i, h in enumerate(headers) if "listing" in h or "list" in h), None)
                price_idx = next((i for i, h in enumerate(headers) if "issue" in h or "price" in h or "offer" in h), None)

                for tr in table.find_all("tr")[1:]:
                    cols = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                    if len(cols) <= name_idx:
                        continue
                    company = re.sub(r"\s+IPO\s*$", "", cols[name_idx], flags=re.IGNORECASE).strip()
                    if not company:
                        continue

                    listing_dt = pd.NaT
                    if list_idx is not None and list_idx < len(cols):
                        listing_dt = pd.to_datetime(cols[list_idx], errors="coerce")
                    else:
                        for c in cols:
                            dt_try = pd.to_datetime(c, errors="coerce")
                            if pd.notna(dt_try):
                                listing_dt = dt_try
                                break

                    if pd.isna(listing_dt) or not (start_dt <= listing_dt <= today):
                        continue

                    issue_price = None
                    if price_idx is not None and price_idx < len(cols):
                        nums = re.findall(r"\d+(?:\.\d+)?", cols[price_idx].replace(",", ""))
                        if nums:
                            issue_price = float(nums[-1])

                    key = (normalize_company_name(company), listing_dt.strftime("%Y-%m-%d"))
                    if key in seen:
                        continue
                    seen.add(key)

                    records.append({
                        "Symbol": "",
                        "Company Name": company,
                        "IPO Price": issue_price,
                        "Allotment Date": pd.NaT,
                        "Listing Date": listing_dt,
                        "Segment Hint": page_segment,
                    })
        except Exception as e:
            print(f"Chittorgarh IPO fetch warning ({url}): {e}")

    return pd.DataFrame(records)


def fetch_all_recent_ipos(session, start_dt):
    df_nse = fetch_from_nse_api(session, start_dt)
    df_chit = fetch_from_chittorgarh_ipo(start_dt)
    combined = pd.concat([df_nse, df_chit], ignore_index=True)
    if combined.empty:
        return combined

    combined["_norm_key"] = combined["Company Name"].apply(normalize_company_name)
    combined["_date_key"] = pd.to_datetime(combined["Listing Date"]).dt.strftime("%Y-%m-%d")

    seg_map = (
        combined[combined["Segment Hint"].isin(["Mainboard", "SME"])]
        .groupby(["_norm_key", "_date_key"])["Segment Hint"]
        .first()
        .to_dict()
    )

    combined = combined.sort_values(by="IPO Price", ascending=False, na_position="last")
    combined = combined.drop_duplicates(subset=["_norm_key", "_date_key"], keep="first")
    combined["Segment Hint"] = combined.apply(
        lambda r: seg_map.get((r["_norm_key"], r["_date_key"]), r["Segment Hint"]),
        axis=1,
    )
    combined = combined.sort_values(by=["Listing Date", "Company Name"], ascending=[False, True])
    return combined.drop(columns=["_norm_key", "_date_key"]).reset_index(drop=True)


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
    ddmmyy = dt.strftime("%d%m%y")
    ddmmyyyy = dt.strftime("%d%m%Y")
    yyyymmdd = dt.strftime("%Y%m%d")
    candidate_urls = [
        f"https://www.bseindia.com/download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_{yyyymmdd}_F_0000.CSV",
        f"https://www.bseindia.com/download/BhavCopy/Equity/EQ_ISINCODE_{ddmmyy}.csv",
        f"https://www.bseindia.com/download/BhavCopy/Equity/BSE_EQ_BHAVCOPY_{ddmmyyyy}.csv",
    ]
    for url in candidate_urls:
        try:
            resp = bse_session.get(url, timeout=15)
            if resp.status_code != 200 or len(resp.text) < 200:
                continue
            df = pd.read_csv(StringIO(resp.text))
            df.columns = [c.strip().upper() for c in df.columns]

            name_col = next((c for c in ["SC_NAME", "FININSTRMNM", "SECURITY NAME", "NAME"] if c in df.columns), None)
            code_col = next((c for c in ["SC_CODE", "FININSTRMID", "TCKRSYMB", "SCRIP CODE"] if c in df.columns), None)
            group_col = next((c for c in ["SC_GROUP", "SCTYSRS", "GROUP"] if c in df.columns), None)
            open_col = next((c for c in ["OPEN", "OPNPRIC", "OPEN PRICE"] if c in df.columns), None)
            close_col = next((c for c in ["CLOSE", "CLSPRIC", "CLOSE PRICE", "LAST"] if c in df.columns), None)
            prev_col = next((c for c in ["PREVCLOSE", "PRVSCLSGPRIC", "PREV CLOSE"] if c in df.columns), None)

            if not (open_col and close_col and (name_col or code_col)):
                continue

            bse_map = {}
            for _, r in df.iterrows():
                opn = pd.to_numeric(r.get(open_col), errors="coerce")
                cls = pd.to_numeric(r.get(close_col), errors="coerce")
                prev_cls = pd.to_numeric(r.get(prev_col), errors="coerce") if prev_col else None
                if pd.isna(opn) or pd.isna(cls):
                    continue
                raw_name = str(r.get(name_col, "")).strip() if name_col else ""
                code_val = str(r.get(code_col, "")).strip().upper() if code_col else ""
                grp_val = str(r.get(group_col, "")).strip().upper() if group_col else ""
                norm_name = normalize_company_name(raw_name)
                entry = {
                    "open": round(float(opn), 2),
                    "close": round(float(cls), 2),
                    "prev_close": round(float(prev_cls), 2) if (prev_cls is not None and pd.notna(prev_cls)) else None,
                    "code": code_val,
                    "group": grp_val,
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


def match_bse_entry(company_name, bse_map, bse_code_hint=None):
    if not bse_map:
        return None

    if bse_code_hint:
        code_key = f"CODE:{str(bse_code_hint).strip().upper()}"
        if code_key in bse_map:
            return bse_map[code_key]

    q = normalize_company_name(company_name)
    if not q:
        return None
    if q in bse_map:
        return bse_map[q]

    q_tokens = significant_tokens(company_name)
    best_entry = None
    best_score = 0

    for key, val in bse_map.items():
        if key.startswith("CODE:"):
            continue
        if len(q) >= 6 and (q in key or key in q):
            return val
        entry_tokens = val.get("tokens") or set()
        if q_tokens and entry_tokens:
            overlap = len(q_tokens & entry_tokens)
            if overlap > 0 and (overlap == len(q_tokens) or overlap >= 2):
                score = overlap / max(len(q_tokens), len(entry_tokens))
                if score > best_score:
                    best_score = score
                    best_entry = val
    return best_entry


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
                print(f"Loaded NSE Bhavcopy #{len(nse_snapshots)} for {check_dt.strftime(DATE_FORMAT)}.")
        if len(bse_snapshots) < 2:
            bmap = download_bse_bhavcopy_for_date(bse_session, check_dt)
            if bmap:
                bse_snapshots.append((bmap, check_dt))
                print(f"Loaded BSE Bhavcopy #{len(bse_snapshots)} for {check_dt.strftime(DATE_FORMAT)}.")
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


def get_anchor_base_date(allotment_dt, listing_dt):
    if pd.notna(allotment_dt):
        return pd.Timestamp(allotment_dt).normalize()
    return pd.Timestamp(listing_dt).normalize() - timedelta(days=1)


def calc_anchor_unlock_date(base_dt, lockin_days):
    return base_dt + timedelta(days=int(lockin_days))


def compute_anchor_lockin_dates(allotment_dt, listing_dt):
    base_dt = get_anchor_base_date(allotment_dt, listing_dt)
    lockin_50_dt = calc_anchor_unlock_date(base_dt, 30)
    lockin_rem_50_dt = calc_anchor_unlock_date(base_dt, 90)
    window_90_end_dt = pd.Timestamp(listing_dt).normalize() + timedelta(days=90)

    return (
        lockin_50_dt.strftime(DATE_FORMAT),
        lockin_rem_50_dt.strftime(DATE_FORMAT),
        window_90_end_dt.strftime(DATE_FORMAT),
    )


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


def check_valid_record(rec):
    if rec.get("Exchange / Symbol") in ("", None, "Not Found"):
        return False, "Exchange/Symbol Not Found"
    name = str(rec.get("Company Name") or "").strip()
    if not name or re.fullmatch(r"[A-Z0-9]{6,10}", name):
        return False, "Missing or raw symbol Company Name"
    if not rec.get("Listing Date"):
        return False, "Missing Listing Date"
    has_any_price = any(
        rec.get(k) not in ("", None)
        for k in ["Today's Close", "IPO Listing Day Closure Price", "IPO Price"]
    )
    if not has_any_price:
        return False, "Missing all price fields"
    return True, "OK"


def write_df_to_tab(spreadsheet, tab_name, df):
    try:
        worksheet = spreadsheet.worksheet(tab_name)
    except gspread.WorksheetNotFound:
        worksheet = spreadsheet.add_worksheet(title=tab_name, rows="500", cols="20")

    clean_df = df.fillna("")
    rows_to_write = [clean_df.columns.tolist()] + clean_df.values.tolist()

    worksheet.clear()
    worksheet.update(range_name="A1", values=rows_to_write, value_input_option="RAW")


def export_split_sheets(df_mainboard, df_sme):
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

    write_df_to_tab(spreadsheet, MAINBOARD_TAB_NAME, df_mainboard)
    write_df_to_tab(spreadsheet, SME_TAB_NAME, df_sme)


def main():
    start_dt = pd.to_datetime(START_DATE_STR)
    session = create_nse_session()
    bse_session = create_bse_session()
    exact_symbols, name_to_symbol, token_entries = get_combined_nse_symbol_map()
    bse_master = get_bse_scrip_map(bse_session)
    df_ipos = fetch_all_recent_ipos(session, start_dt)

    nse_listing_cache = {}
    bse_listing_cache = {}
    latest_nse, prev_nse, latest_bse, prev_bse = get_two_latest_bhavcopy_maps(bse_session)

    mainboard_rows = []
    sme_rows = []
    sme_candidates = 0
    sme_excluded = []

    for _, row in df_ipos.iterrows():
        raw_sym = str(row.get("Symbol") or "").strip().upper()
        company = row["Company Name"]
        ipo_price = row["IPO Price"]
        allotment_dt = row["Allotment Date"]
        listing_dt = row["Listing Date"]
        seg_hint = str(row.get("Segment Hint") or "").strip()

        nse_symbol = None
        if raw_sym in exact_symbols:
            nse_symbol = raw_sym
        elif company.upper() in exact_symbols:
            nse_symbol = company.upper()
        else:
            clean_q = normalize_company_name(company)
            nse_symbol = name_to_symbol.get(clean_q) or match_nse_symbol_by_tokens(company, token_entries)

        official_name = exact_symbols[nse_symbol]["name"] if nse_symbol in exact_symbols else company
        bse_code_hint, bse_seg_hint = resolve_bse_info_from_master(official_name, bse_master)
        if not bse_code_hint:
            bse_code_hint, bse_seg_hint = resolve_bse_info_from_master(company, bse_master)

        iso_date_key = listing_dt.strftime("%Y-%m-%d")
        if iso_date_key not in nse_listing_cache:
            nse_listing_cache[iso_date_key] = download_nse_bhavcopy_for_date(listing_dt) or {}
            time.sleep(0.2)
        if iso_date_key not in bse_listing_cache:
            bse_listing_cache[iso_date_key] = download_bse_bhavcopy_for_date(bse_session, listing_dt) or {}
            time.sleep(0.2)

        open_p = ""
        close_p = ""
        today_close = ""
        yesterday_close = ""
        exchange_tag = "Not Found"
        bse_group_found = ""

        listing_prices = nse_listing_cache[iso_date_key].get(nse_symbol) if nse_symbol else None
        if listing_prices:
            open_p, close_p = listing_prices["open"], listing_prices["close"]
            exchange_tag = f"NSE:{nse_symbol}"

        live_cmp, live_prev_close = fetch_nse_quote_prices(session, nse_symbol)
        if nse_symbol and nse_symbol in latest_nse:
            today_close = latest_nse[nse_symbol]["close"]
            exchange_tag = f"NSE:{nse_symbol}"
        elif live_cmp is not None:
            today_close = live_cmp
            exchange_tag = f"NSE:{nse_symbol}"

        if nse_symbol and nse_symbol in prev_nse:
            yesterday_close = prev_nse[nse_symbol]["close"]
        elif nse_symbol and nse_symbol in latest_nse and latest_nse[nse_symbol].get("prev_close") is not None:
            yesterday_close = latest_nse[nse_symbol]["prev_close"]
        elif live_prev_close is not None:
            yesterday_close = live_prev_close

        if open_p == "" or close_p == "" or today_close == "" or yesterday_close == "":
            bse_list_match = (
                match_bse_entry(official_name, bse_listing_cache[iso_date_key], bse_code_hint)
                or match_bse_entry(company, bse_listing_cache[iso_date_key], bse_code_hint)
            )
            bse_latest_match = (
                match_bse_entry(official_name, latest_bse, bse_code_hint)
                or match_bse_entry(company, latest_bse, bse_code_hint)
            )
            bse_prev_match = (
                match_bse_entry(official_name, prev_bse, bse_code_hint)
                or match_bse_entry(company, prev_bse, bse_code_hint)
            )

            best_bse = bse_latest_match or bse_prev_match or bse_list_match
            if best_bse:
                bse_group_found = best_bse.get("group", "")

            if open_p == "" and bse_list_match:
                open_p = bse_list_match["open"]
            if close_p == "" and bse_list_match:
                close_p = bse_list_match["close"]
            if today_close == "" and bse_latest_match:
                today_close = bse_latest_match["close"]
            if yesterday_close == "":
                if bse_prev_match:
                    yesterday_close = bse_prev_match["close"]
                elif bse_latest_match and bse_latest_match.get("prev_close") is not None:
                    yesterday_close = bse_latest_match["prev_close"]

            if best_bse:
                bse_code = best_bse.get("code") or bse_code_hint or ""
                exchange_tag = f"BSE:{bse_code}" if bse_code else "BSE"
            elif nse_symbol:
                exchange_tag = f"NSE:{nse_symbol}"
            elif bse_code_hint:
                exchange_tag = f"BSE:{bse_code_hint}"

        if today_close == "" and close_p != "":
            today_close = close_p

        # Segment priority: NSE exact list -> Chittorgarh SME page -> BSE group/master -> Mainboard
        if nse_symbol and nse_symbol in exact_symbols:
            final_segment = exact_symbols[nse_symbol]["segment"]
        elif seg_hint == "SME":
            final_segment = "SME"
        elif bse_group_found in {"M", "MT", "MS", "ST"} or bse_seg_hint == "SME":
            final_segment = "SME"
        elif seg_hint == "Mainboard":
            final_segment = "Mainboard"
        else:
            final_segment = "Mainboard"

        if final_segment == "SME":
            sme_candidates += 1

        ipo_val = round(float(ipo_price), 2) if pd.notna(ipo_price) else ""
        listing_gain_pct = calc_pct_change(close_p, ipo_val)
        today_vs_prev_pct = calc_pct_change(today_close, yesterday_close)
        current_gain_pct = calc_pct_change(today_close, ipo_val)
        anchor_50_end, anchor_rem_50_end, window_90_end = compute_anchor_lockin_dates(allotment_dt, listing_dt)

        record = {
            "_sort_dt": listing_dt,
            "Company Name": official_name,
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
            "90-Day Window End Date": window_90_end,
        }

        is_valid, reason = check_valid_record(record)
        if not is_valid:
            if final_segment == "SME":
                sme_excluded.append(f"{official_name} ({listing_dt.strftime(DATE_FORMAT)}) -> {reason}")
            time.sleep(0.15)
            continue

        if final_segment == "SME":
            sme_rows.append(record)
        else:
            mainboard_rows.append(record)

        time.sleep(0.15)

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
        "90-Day Window End Date",
    ]

    df_main = pd.DataFrame(mainboard_rows)
    if not df_main.empty:
        df_main = df_main.sort_values(by=["_sort_dt", "Company Name"], ascending=[False, True])[columns]
    else:
        df_main = pd.DataFrame(columns=columns)

    df_sme = pd.DataFrame(sme_rows)
    if not df_sme.empty:
        df_sme = df_sme.sort_values(by=["_sort_dt", "Company Name"], ascending=[False, True])[columns]
    else:
        df_sme = pd.DataFrame(columns=columns)

    print(
        f"Exported {len(df_main)} Mainboard IPOs and {len(df_sme)} SME IPOs "
        f"(SME candidates seen: {sme_candidates}, excluded: {len(sme_excluded)})."
    )
    if sme_excluded:
        print("SME exclusion reasons:")
        for item in sme_excluded[:15]:
            print(f"  - {item}")

    export_split_sheets(df_main, df_sme)


if __name__ == "__main__":
    main()
