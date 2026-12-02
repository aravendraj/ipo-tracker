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
    urls = [
        ("Mainboard", "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"),
        ("SME", "https://nsearchives.nseindia.com/content/equities/SME_EQUITY_L.csv"),
    ]
    symbol_map = {}

    for segment, url in urls:
        try:
            resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            resp.raise_for_status()
            df = pd.read_csv(StringIO(resp.text))
            df.columns = [c.strip() for c in df.columns]

            for _, row in df.iterrows():
                raw_name = str(row.get("NAME OF COMPANY", ""))
                symbol = str(row.get("SYMBOL", "")).strip()
                clean_key = normalize_company_name(raw_name)
                if clean_key and symbol:
                    symbol_map[clean_key] = {"symbol": symbol, "segment": segment}
        except Exception as e:
            print(f"Warning loading {segment} list: {e}")

    return symbol_map


def fetch_from_nse_api(days=90):
    """
    Fetches recent IPOs from NSE's public issue endpoints using a session cookie.
    """
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
    })

    # Visit main page first to establish session cookies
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

                company = (
                    item.get("companyName")
                    or item.get("comName")
                    or item.get("symbol")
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

                key = (normalize_company_name(company), listing_dt.strftime("%Y-%m-%d"))
                if key in seen:
                    continue
                seen.add(key)

                records.append({
                    "Company Name": company,
                    "IPO Price": issue_price,
                    "Allotment Date": allotment_dt,
                    "Listing Date": listing_dt,
                    "Exchange": "NSE",
                })
        except Exception as e:
            print(f"NSE endpoint warning ({url}): {e}")

    return pd.DataFrame(records)


def scrape_exact_allotment_date(detail_url):
    if not detail_url:
        return None
    try:
        resp = requests.get(detail_url, headers=BROWSER_HEADERS, timeout=12)
        soup = BeautifulSoup(resp.text, "lxml")
        for tr in soup.find_all("tr"):
            cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
            if len(cells) >= 2 and any(k in cells[0].lower() for k in ["basis of allotment", "allotment date"]):
                parsed = pd.to_datetime(cells[1], errors="coerce")
                if pd.notna(parsed):
                    return parsed
    except Exception:
        pass
    return None


def fetch_from_chittorgarh(days=90):
    current_year = datetime.now().year
    url = f"https://www.chittorgarh.com/report/ipo-in-india-list-main-board-sme/82/?year={current_year}"

    resp = requests.get(url, headers=BROWSER_HEADERS, timeout=15)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    target_table = None
    for tbl in soup.find_all("table"):
        header_text = re.sub(r"\s+", " ", tbl.get_text(" ", strip=True).lower())
        if "company" in header_text and ("listing" in header_text or "issue price" in header_text):
            target_table = tbl
            break

    if target_table is None:
        return pd.DataFrame()

    headers = [re.sub(r"\s+", " ", th.get_text(" ", strip=True)).strip().lower() for th in target_table.find_all("th")]
    col_company_idx = next((i for i, h in enumerate(headers) if "company" in h), 0)
    col_listing_idx = next((i for i, h in enumerate(headers) if "listing" in h), None)
    col_price_idx = next((i for i, h in enumerate(headers) if "issue" in h or "price" in h), None)
    col_exchange_idx = next((i for i, h in enumerate(headers) if "exchange" in h), None)

    if col_listing_idx is None:
        return pd.DataFrame()

    cutoff_date = datetime.now() - timedelta(days=days)
    today = datetime.now()
    ipo_records = []

    for tr in target_table.find_all("tr")[1:]:
        tds = tr.find_all("td")
        if len(tds) <= max(col_company_idx, col_listing_idx):
            continue

        listing_dt = pd.to_datetime(tds[col_listing_idx].get_text(" ", strip=True), errors="coerce")
        if pd.isna(listing_dt) or not (cutoff_date <= listing_dt <= today):
            continue

        company_cell = tds[col_company_idx]
        company_name = company_cell.get_text(" ", strip=True).replace(" IPO", "").strip()
        link_tag = company_cell.find("a", href=True)
        detail_url = (
            f"https://www.chittorgarh.com{link_tag['href']}"
            if link_tag and link_tag["href"].startswith("/")
            else (link_tag["href"] if link_tag else None)
        )

        issue_price = None
        if col_price_idx is not None and col_price_idx < len(tds):
            price_raw = tds[col_price_idx].get_text(" ", strip=True).replace(",", "")
            price_nums = re.findall(r"\d+(?:\.\d+)?", price_raw)
            issue_price = float(price_nums[-1]) if price_nums else None

        exchange = tds[col_exchange_idx].get_text(" ", strip=True) if (col_exchange_idx is not None and col_exchange_idx < len(tds)) else "NSE"
        exact_allotment_dt = scrape_exact_allotment_date(detail_url)
        time.sleep(0.25)

        ipo_records.append({
            "Company Name": company_name,
            "IPO Price": issue_price,
            "Allotment Date": exact_allotment_dt,
            "Listing Date": listing_dt,
            "Exchange": exchange,
        })

    return pd.DataFrame(ipo_records)


def fetch_recent_ipos_with_allotment(days=90):
    df_nse = fetch_from_nse_api(days=days)
    if not df_nse.empty:
        print(f"Fetched {len(df_nse)} IPOs from NSE API.")
        return df_nse

    df_ch = fetch_from_chittorgarh(days=days)
    if not df_ch.empty:
        print(f"Fetched {len(df_ch)} IPOs from Chittorgarh.")
        return df_ch

    raise RuntimeError("Unable to fetch IPO list from NSE API or Chittorgarh.")


def resolve_yahoo_ticker(company_name, exchange, nse_map):
    clean_query = normalize_company_name(company_name)

    if clean_query in nse_map:
        return f"{nse_map[clean_query]['symbol']}.NS"

    for key, info in nse_map.items():
        if len(clean_query) >= 6 and (clean_query in key or key in clean_query):
            return f"{info['symbol']}.NS"

    try:
        q = requests.utils.quote(company_name)
        search_url = f"https://query2.finance.yahoo.com/v1/finance/search?q={q}"
        res = requests.get(search_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8).json()
        preferred_suffix = ".BO" if ("bse" in exchange.lower() and "nse" not in exchange.lower()) else ".NS"

        for quote in res.get("quotes", []):
            sym = quote.get("symbol", "")
            if sym.endswith(preferred_suffix):
                return sym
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
        hist = stock.history(start=listing_dt.strftime("%Y-%m-%d"))
        if hist.empty:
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
    nse_map = get_combined_nse_symbol_map()
    df_ipos = fetch_recent_ipos_with_allotment(days=LOOKBACK_DAYS)

    output_rows = []
    for _, row in df_ipos.iterrows():
        company = row["Company Name"]
        ipo_price = row["IPO Price"]
        allotment_dt = row["Allotment Date"]
        listing_dt = row["Listing Date"]
        exchange = row["Exchange"]

        ticker = resolve_yahoo_ticker(company, exchange, nse_map)
        open_p, close_p, cmp = fetch_market_prices(ticker, listing_dt)
        anchor_50_end, anchor_100_end = compute_anchor_lockin_dates(allotment_dt, listing_dt)

        output_rows.append({
            "Company Name": company,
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
