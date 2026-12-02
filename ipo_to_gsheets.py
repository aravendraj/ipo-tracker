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
    """
    Loads NSE Mainboard (EQUITY_L.csv) and NSE Emerge SME (SME_EQUITY_L.csv) master lists.
    """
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
    """
    Downloads NSE's official EOD UDiFF Bhavcopy CSV for a given date.
    Contains Open and Close for all Mainboard (EQ/BE) and SME (SM/ST) stocks.
    """
    date_str = dt.strftime("%Y%m%d")
    url = f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{date_str}_F_0000.csv.zip"
    try:
        resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        if resp.status_code != 200:
            return None
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
