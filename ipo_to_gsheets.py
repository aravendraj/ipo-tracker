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
from google.oauth2.service_account import Credentials

warnings.filterwarnings("ignore")

SERVICE_ACCOUNT_FILE = "service_account.json"
GOOGLE_SHEET_NAME = "IPO Anchor Lock-in Tracker"
WORKSHEET_TAB_NAME = "Last_90_Days_IPOs"
LOOKBACK_DAYS = 90
DATE_FORMAT = "%d-%b-%Y"

STOP_WORDS = {"the", "and", "of", "for", "co", "company", "corp", "corporation", "industries", "industry", "solutions", "services", "enterprises", "holdings", "ventures", "group"}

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


def fetch_from_nse_api(session, days=90):
    endpoints = [
        "https://www.nseindia.com/api/all-upcoming-issues?category=ipo",
        "https://www.nseindia.com/api/public-past-issues",
    ]
    cutoff_date = datetime.now() - timedelta(days=days)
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
                    or raw_symbol
                    or ""
                ).strip()
                if not company:
                    continue

                listing_raw = (
                    item.get("listingDate")
                    or item.get("listDate")
                    or item.get("listing_date")
                    or ""
                )
                listing_dt = pd.to_datetime(listing_raw, errors="coerce")
                if pd.isna(listing_dt) or not (cutoff_date <= listing_dt <= today):
                    continue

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

                key = (raw_symbol or normalize_company_name(company), listing_dt.strftime("%Y-%m-%d"))
                if key in seen:
                    continue
                seen.add(key)

                records.append({
                    "Symbol": raw_symbol,
                    "Company Name": company,
                    "IPO Price": issue_price,
                    "Allotment Date": allotment_dt,
                    "Listing Date": listing_dt,
                })
        except Exception as e:
            print(f"NSE IPO endpoint warning: {e}")

    return pd.DataFrame(records)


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
                    if sym and pd.notna(opn) and pd.notna(cls):
                        price_dict[sym] = (round(float(opn), 2), round(float(cls), 2))
                return price_dict
    except Exception:
        return None


def download_bse_bhavcopy_for_date(dt):
    ddmmyy = dt.strftime("%d%m%y")
    ddmmyyyy = dt.strftime("%d%m%Y")
    candidate_urls = [
        f"https://www.bseindia.com/download/BhavCopy/Equity/EQ_ISINCODE_{ddmmyy}.csv",
        f"https://www.bseindia.com/download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_{dt.strftime('%Y%m%d')}_F_0000.CSV",
        f"https://www.bseindia.com/download/BhavCopy/Equity/BSE_EQ_BHAVCOPY_{ddmmyyyy}.csv",
    ]
    for url in candidate_urls:
        try:
            resp = requests.get(url, headers=BSE_HEADERS, timeout=15)
            if resp.status_code != 200 or len(resp.text) < 200:
                continue
            df = pd.read_csv(StringIO(resp.text))
            df.columns = [c.strip().upper() for c in df.columns]

            name_col = next((c for c in ["SC_NAME", "FININSTRMNM", "SECURITY NAME", "NAME"] if c in df.columns), None)
            code_col = next((c for c in ["SC_CODE", "FININSTRMID", "TCKRSYMB", "SCRIP CODE"] if c in df.columns), None)
            open_col = next((c for c in ["OPEN", "OPNPRIC", "OPEN PRICE"] if c in df.columns), None)
            close_col = next((c for c in ["CLOSE", "CLSPRIC", "CLOSE PRICE", "LAST"] if c in df.columns), None)

            if not (open_col and close_col and (name_col or code_col)):
                continue

            bse_map = {}
            for _, r in df.iterrows():
                opn = pd.to_numeric(r.get(open_col), errors="coerce")
                cls = pd.to_numeric(r.get(close_col), errors="coerce")
                if pd.isna(opn) or pd.isna(cls):
                    continue
                raw_name = str(r.get(name_col, "")).strip() if name_col else ""
                code_val = str(r.get(code_col, "")).strip().upper() if code_col else ""
                norm_name = normalize_company_name(raw_name)
                entry = {
                    "open": round(float(opn), 2),
                    "close": round(float(cls), 2),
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


def match_bse_entry(company_name, bse_map):
    if not bse_map:
        return None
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


def get_latest_bhavcopy_maps():
    latest_nse = {}
    latest_bse = {}
    for offset in range(0, 8):
        check_dt = datetime.now() - timedelta(days=offset)
        if check_dt.weekday() >= 5:
            continue
        if not latest_nse:
            nmap = download_nse_bhavcopy_for_date(check_dt)
            if nmap:
                latest_nse = nmap
                print(f"Loaded latest NSE Bhavcopy for {check_dt.strftime(DATE_FORMAT)}.")
        if not latest_bse:
            bmap = download_bse_bhavcopy_for_date(check_dt)
            if bmap:
                latest_bse = bmap
                print(f"Loaded latest BSE Bhavcopy for {check_dt.strftime(DATE_FORMAT)}.")
        if latest_nse and latest_bse:
            break
    return latest_nse, latest_bse


def fetch_nse_quote_cmp(session, symbol):
    if not symbol:
        return None
    try:
        url = f"https://www.nseindia.com/api/quote-equity?symbol={requests.utils.quote(symbol)}"
        r = session.get(url, timeout=10)
        if r.status_code == 200:
            data = r.json()
            price_info = data.get("priceInfo", {})
            last_price = price_info.get("lastPrice") or price_info.get("close")
            if last_price is not None:
                return round(float(last_price), 2)
    except Exception:
        pass
    return None


def compute_anchor_lockin_dates(allotment_dt, listing_dt):
    base_dt = allotment_dt if pd.notna(allotment_dt) else (listing_dt - timedelta(days=1))
    lockin_50 = base_dt + timedelta(days=30)
    lockin_100 = base_dt + timedelta(days=90)
    days_to_50 = max((lockin_50.date() - datetime.now().date()).days, 0)
    return lockin_50.strftime(DATE_FORMAT), lockin_100.strftime(DATE_FORMAT), days_to_50


def calc_gain_pct(target_price, ipo_price):
    if target_price == "" or target_price is None or ipo_price == "" or ipo_price is None:
        return ""
    try:
        t = float(target_price)
        p = float(ipo_price)
        if p == 0:
            return ""
        return round(((t - p) / p) * 100, 2)
    except Exception:
        return ""


def export_to_google_sheets(df):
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
    try:
        worksheet = spreadsheet.worksheet(WORKSHEET_TAB_NAME)
    except gspread.WorksheetNotFound:
        worksheet = spreadsheet.add_worksheet(title=WORKSHEET_TAB_NAME, rows="500", cols="15")

    clean_df = df.fillna("")
    rows_to_write = [clean_df.columns.tolist()] + clean_df.values.tolist()

    worksheet.clear()
    worksheet.update(range_name="A1", values=rows_to_write, value_input_option="RAW")


def main():
    session = create_nse_session()
    exact_symbols, name_to_symbol, token_entries = get_combined_nse_symbol_map()
    df_ipos = fetch_from_nse_api(session, days=LOOKBACK_DAYS)

    nse_listing_cache = {}
    bse_listing_cache = {}
    latest_nse, latest_bse = get_latest_bhavcopy_maps()

    output_rows = []
    for _, row in df_ipos.iterrows():
        raw_sym = str(row.get("Symbol") or "").strip().upper()
        company = row["Company Name"]
        ipo_price = row["IPO Price"]
        allotment_dt = row["Allotment Date"]
        listing_dt = row["Listing Date"]

        nse_symbol = None
        if raw_sym in exact_symbols:
            nse_symbol = raw_sym
        elif company.upper() in exact_symbols:
            nse_symbol = company.upper()
        else:
            clean_q = normalize_company_name(company)
            nse_symbol = name_to_symbol.get(clean_q) or match_nse_symbol_by_tokens(company, token_entries)

        official_name = exact_symbols[nse_symbol]["name"] if nse_symbol in exact_symbols else company

        iso_date_key = listing_dt.strftime("%Y-%m-%d")
        if iso_date_key not in nse_listing_cache:
            nse_listing_cache[iso_date_key] = download_nse_bhavcopy_for_date(listing_dt) or {}
            time.sleep(0.2)
        if iso_date_key not in bse_listing_cache:
            bse_listing_cache[iso_date_key] = download_bse_bhavcopy_for_date(listing_dt) or {}
            time.sleep(0.2)

        open_p = ""
        close_p = ""
        cmp = ""
        exchange_tag = "Not Found"

        listing_prices = nse_listing_cache[iso_date_key].get(nse_symbol) if nse_symbol else None
        if listing_prices:
            open_p, close_p = listing_prices[0], listing_prices[1]
            exchange_tag = f"NSE:{nse_symbol}"

        live_cmp = fetch_nse_quote_cmp(session, nse_symbol)
        if live_cmp is not None:
            cmp = live_cmp
            exchange_tag = f"NSE:{nse_symbol}"
        elif nse_symbol and nse_symbol in latest_nse:
            cmp = latest_nse[nse_symbol][1]
            exchange_tag = f"NSE:{nse_symbol}"

        if open_p == "" or close_p == "" or cmp == "":
            bse_list_match = match_bse_entry(official_name, bse_listing_cache[iso_date_key]) or match_bse_entry(company, bse_listing_cache[iso_date_key])
            bse_latest_match = match_bse_entry(official_name, latest_bse) or match_bse_entry(company, latest_bse)

            if open_p == "" and bse_list_match:
                open_p = bse_list_match["open"]
            if close_p == "" and bse_list_match:
                close_p = bse_list_match["close"]
            if cmp == "" and bse_latest_match:
                cmp = bse_latest_match["close"]

            if bse_list_match or bse_latest_match:
                bse_code = (bse_latest_match or bse_list_match).get("code") or ""
                exchange_tag = f"BSE:{bse_code}" if bse_code else "BSE"
            elif nse_symbol:
                exchange_tag = f"NSE:{nse_symbol}"

        ipo_val = round(float(ipo_price), 2) if pd.notna(ipo_price) else ""
        listing_gain_pct = calc_gain_pct(close_p, ipo_val)
        current_gain_pct = calc_gain_pct(cmp, ipo_val)
        anchor_50_end, anchor_100_end, days_to_50 = compute_anchor_lockin_dates(allotment_dt, listing_dt)

        output_rows.append({
            "Company Name": official_name,
            "Exchange / Symbol": exchange_tag,
            "IPO Price": ipo_val,
            "Listing Date": listing_dt.strftime(DATE_FORMAT),
            "IPO Listing Day Open Price": open_p,
            "IPO Listing Day Closure Price": close_p,
            "Listing Gain %": listing_gain_pct,
            "Current Market Price": cmp,
            "Current Gain %": current_gain_pct,
            "Anchor Investor 50% Lock-in End Date": anchor_50_end,
            "Anchor Investor Remaining 50% Lock-in End Date": anchor_100_end,
            "Days to 50%": days_to_50,
        })
        time.sleep(0.15)

    export_to_google_sheets(pd.DataFrame(output_rows))


if __name__ == "__main__":
    main()
