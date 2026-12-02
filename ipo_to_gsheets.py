import json
import os
import re
import time
import warnings
from datetime import datetime, timedelta
from io import StringIO

import gspread
import pandas as pd
import requests
import yfinance as yf
from bs4 import BeautifulSoup
from google.oauth2.service_account import Credentials

warnings.filterwarnings("ignore")

SERVICE_ACCOUNT_FILE = "service_account.json"
GOOGLE_SHEET_NAME = "IPO Anchor Lock-in Tracker"
WORKSHEET_TAB_NAME = "Last_90_Days_IPOs"
LOOKBACK_DAYS = 90

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def normalize_company_name(name):
    name = str(name).lower()
    name = re.sub(r"\b(ipo|limited|ltd|india|private|pvt)\b", "", name)
    name = re.sub(r"[^a-z0-9\s]", "", name)
    return re.sub(r"\s+", " ", name).strip()


def get_combined_nse_symbol_map():
    """
    Returns two maps:
    1. exact_symbols: set of all valid NSE Mainboard & SME symbols (e.g. 'MAHACOAL')
    2. name_to_symbol: full company name -> symbol
    3. symbol_to_full_name: symbol -> official company name (for verification)
    """
    urls = [
        ("Mainboard", "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"),
        ("SME", "https://nsearchives.nseindia.com/content/equities/SME_EQUITY_L.csv"),
    ]
    exact_symbols = set()
    name_to_symbol = {}
    symbol_to_full_name = {}

    for segment, url in urls:
        try:
            resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            resp.raise_for_status()
            df = pd.read_csv(StringIO(resp.text))
            df.columns = [c.strip() for c in df.columns]

            for _, row in df.iterrows():
                raw_name = str(row.get("NAME OF COMPANY", "")).strip()
                symbol = str(row.get("SYMBOL", "")).strip().upper()
                if symbol:
                    exact_symbols.add(symbol)
                    symbol_to_full_name[symbol] = raw_name
                    clean_key = normalize_company_name(raw_name)
                    if clean_key:
                        name_to_symbol[clean_key] = symbol
        except Exception as e:
            print(f"Warning loading {segment} list: {e}")

    return exact_symbols, name_to_symbol, symbol_to_full_name


def fetch_from_nse_api(days=90):
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
    })

    session.get("https://www.nseindia.com/", timeout=15)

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
                    "Exchange": "NSE",
                })
        except Exception as e:
            print(f"NSE endpoint warning ({url}): {e}")

    return pd.DataFrame(records)


def resolve_yahoo_ticker(raw_symbol, company_name, exact_symbols, name_to_symbol):
    # 1. BEST: Direct exact match on the official NSE symbol (e.g. MAHACOAL -> MAHACOAL.NS)
    clean_sym = str(raw_symbol or "").strip().upper()
    if clean_sym and clean_sym in exact_symbols:
        return f"{clean_sym}.NS"

    # If the company name itself is an exact NSE symbol (like 'MAHACOAL' or 'ZETWERK')
    upper_comp = str(company_name or "").strip().upper()
    if upper_comp in exact_symbols:
        return f"{upper_comp}.NS"

    # 2. Exact full company name match (no loose substring guessing!)
    clean_query = normalize_company_name(company_name)
    if clean_query in name_to_symbol:
        return f"{name_to_symbol[clean_query]}.NS"

    # 3. Fallback: Yahoo Finance Search API
    try:
        q = requests.utils.quote(company_name)
        search_url = f"https://query2.finance.yahoo.com/v1/finance/search?q={q}"
        res = requests.get(search_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8).json()
        for quote in res.get("quotes", []):
            sym = quote.get("symbol", "")
            if sym.endswith(".NS") or sym.endswith(".BO"):
                return sym
    except Exception:
        pass

    return None


def fetch_market_prices(ticker, listing_dt):
    if not ticker:
        return None, None, None
    try:
        stock = yf.Ticker(ticker)
        # Fetch strictly starting ON the listing date
        hist = stock.history(start=listing_dt.strftime("%Y-%m-%d"))
        if hist.empty:
            return None, None, None

        # Verify the first bar in Yahoo Finance actually matches the Listing Date (within 3 days)
        first_bar_date = hist.index[0].tz_localize(None)
        if abs((first_bar_date - listing_dt).days) > 4:
            # If Yahoo returned prices from months/years before the IPO, it matched the wrong stock!
            return None, None, None

        listing_open = round(float(hist.iloc[0]["Open"]), 2)
        listing_close = round(float(hist.iloc[0]["Close"]), 2)
        cmp = round(float(hist.iloc[-1]["Close"]), 2)
        return listing_open, listing_close, cmp
    except Exception:
        return None, None, None


def compute_anchor_lockin_dates(allotment_dt, listing_dt):
    base_dt = allotment_dt if pd.notna(allotment_dt) else (listing_dt - timedelta(days=1))
    lockin_50 = base_dt + timedelta(days=30)
    lockin_100 = base_dt + timedelta(days=90)
    return lockin_50.strftime("%Y-%m-%d"), lockin_100.strftime("%Y-%m-%d")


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
    worksheet.update(range_name="A1", values=rows_to_write, value_input_option="USER_ENTERED")


def main():
    exact_symbols, name_to_symbol, symbol_to_full_name = get_combined_nse_symbol_map()
    df_ipos = fetch_from_nse_api(days=LOOKBACK_DAYS)

    output_rows = []
    for _, row in df_ipos.iterrows():
        raw_sym = row.get("Symbol", "")
        company = row["Company Name"]
        ipo_price = row["IPO Price"]
        allotment_dt = row["Allotment Date"]
        listing_dt = row["Listing Date"]

        ticker = resolve_yahoo_ticker(raw_sym, company, exact_symbols, name_to_symbol)
        clean_nse_sym = ticker.replace(".NS", "").replace(".BO", "") if ticker else ""
        official_name = symbol_to_full_name.get(clean_nse_sym, company)

        open_p, close_p, cmp = fetch_market_prices(ticker, listing_dt)
        anchor_50_end, anchor_100_end = compute_anchor_lockin_dates(allotment_dt, listing_dt)

        output_rows.append({
            "Company Name": official_name,
            "Matched Ticker": ticker or "Not Found",
            "IPO Price": ipo_price if pd.notna(ipo_price) else "",
            "Listing Date": listing_dt.strftime("%Y-%m-%d"),
            "IPO Listing Day Open Price": open_p if open_p is not None else "",
            "IPO Listing Day Closure Price": close_p if close_p is not None else "",
            "Current Market Price": cmp if cmp is not None else "",
            "Anchor Investor 50% Lock-in End Date": anchor_50_end,
            "Anchor Investor Remaining 50% Lock-in End Date": anchor_100_end,
        })
        time.sleep(0.3)

    export_to_google_sheets(pd.DataFrame(output_rows))


if __name__ == "__main__":
    main()
