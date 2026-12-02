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

NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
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
    name = re.sub(r"[^a-z0-9\s]", "", name)
    return re.sub(r"\s+", " ", name).strip()


def get_combined_nse_symbol_map():
    urls = [
        ("Mainboard", "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"),
        ("SME", "https://nsearchives.nseindia.com/content/equities/SME_EQUITY_L.csv"),
    ]
    exact_symbols = {}
    name_to_symbol = {}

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
        except Exception as e:
            print(f"Warning loading {segment} list: {e}")

    return exact_symbols, name_to_symbol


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


def get_latest_bhavcopy_map():
    for offset in range(0, 8):
        check_dt = datetime.now() - timedelta(days=offset)
        if check_dt.weekday() >= 5:
            continue
        bmap = download_nse_bhavcopy_for_date(check_dt)
        if bmap:
            print(f"Loaded latest NSE Bhavcopy for {check_dt.strftime(DATE_FORMAT)} ({len(bmap)} symbols).")
            return bmap
    return {}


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
    return lockin_50.strftime(DATE_FORMAT), lockin_100.strftime(DATE_FORMAT)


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
    exact_symbols, name_to_symbol = get_combined_nse_symbol_map()
    df_ipos = fetch_from_nse_api(session, days=LOOKBACK_DAYS)

    listing_bhavcopy_cache = {}
    latest_bhavcopy = get_latest_bhavcopy_map()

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
            nse_symbol = name_to_symbol.get(clean_q)

        official_name = exact_symbols[nse_symbol]["name"] if nse_symbol in exact_symbols else company

        iso_date_key = listing_dt.strftime("%Y-%m-%d")
        if iso_date_key not in listing_bhavcopy_cache:
            listing_bhavcopy_cache[iso_date_key] = download_nse_bhavcopy_for_date(listing_dt) or {}
            time.sleep(0.25)

        listing_prices = listing_bhavcopy_cache[iso_date_key].get(nse_symbol) if nse_symbol else None
        open_p = listing_prices[0] if listing_prices else ""
        close_p = listing_prices[1] if listing_prices else ""

        cmp = fetch_nse_quote_cmp(session, nse_symbol)
        if cmp is None and nse_symbol and nse_symbol in latest_bhavcopy:
            cmp = latest_bhavcopy[nse_symbol][1]
        if cmp is None:
            cmp = ""

        anchor_50_end, anchor_100_end = compute_anchor_lockin_dates(allotment_dt, listing_dt)

        output_rows.append({
            "Company Name": official_name,
            "NSE Symbol": nse_symbol or "Not Found",
            "IPO Price": round(float(ipo_price), 2) if pd.notna(ipo_price) else "",
            "Listing Date": listing_dt.strftime(DATE_FORMAT),
            "IPO Listing Day Open Price": open_p,
            "IPO Listing Day Closure Price": close_p,
            "Current Market Price": cmp,
            "Anchor Investor 50% Lock-in End Date": anchor_50_end,
            "Anchor Investor Remaining 50% Lock-in End Date": anchor_100_end,
        })
        time.sleep(0.2)

    export_to_google_sheets(pd.DataFrame(output_rows))


if __name__ == "__main__":
    main()
