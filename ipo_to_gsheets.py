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
    "Referer": "https://www.nseindia.com/market-data/all-upcoming-issues",
}

BSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.bseindia.com",
    "Referer": "https://www.bseindia.com/",
}

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
}


def create_nse_session():
    session = requests.Session()
    session.headers.update(NSE_HEADERS)
    try:
        session.get("https://www.nseindia.com/", timeout=15)
        time.sleep(0.5)
        session.get("https://www.nseindia.com/market-data/all-upcoming-issues", timeout=15)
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


def is_debt_or_invalid_name(name):
    s = str(name).strip()
    if not s or len(s) < 3:
        return True
    if re.fullmatch(r"[A-Z0-9]{5,12}", s) and any(ch.isdigit() for ch in s):
        return True
    if re.search(r"\b(ncd|debenture|bond|g-sec|t-bill|sgb)\b", s, flags=re.IGNORECASE):
        return True
    return False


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


def load_nse_masters(start_dt, end_dt):
    mainboard_symbols = {}
    sme_symbols = set()
    sme_norm_names = set()
    recent_nse_equities = []

    try:
        r_sme = requests.get(
            "https://nsearchives.nseindia.com/content/equities/SME_EQUITY_L.csv",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=20,
        )
        if r_sme.status_code == 200:
            df_sme = pd.read_csv(StringIO(r_sme.text))
            df_sme.columns = [c.strip() for c in df_sme.columns]
            for _, row in df_sme.iterrows():
                sym = str(row.get("SYMBOL", "")).strip().upper()
                cname = str(row.get("NAME OF COMPANY", "")).strip()
                if sym:
                    sme_symbols.add(sym)
                nk = normalize_company_name(cname)
                if nk:
                    sme_norm_names.add(nk)
    except Exception as e:
        print(f"Warning loading NSE SME list: {e}")

    try:
        r_eq = requests.get(
            "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=20,
        )
        r_eq.raise_for_status()
        df_eq = pd.read_csv(StringIO(r_eq.text))
        df_eq.columns = [c.strip() for c in df_eq.columns]

        date_col = next(
            (c for c in df_eq.columns if "DATE" in c.upper() and "LIST" in c.upper()),
            "DATE OF LISTING",
        )

        for _, row in df_eq.iterrows():
            sym = str(row.get("SYMBOL", "")).strip().upper()
            cname = str(row.get("NAME OF COMPANY", "")).strip()
            series = str(row.get("SERIES", "EQ")).strip().upper()
            list_dt = parse_flexible_date(row.get(date_col, ""))

            if not sym or not cname or series in {"SM", "ST", "EM"} or is_debt_or_invalid_name(cname):
                continue

            mainboard_symbols[sym] = {
                "symbol": sym,
                "name": cname,
                "listing_dt": list_dt,
                "norm": normalize_company_name(cname),
                "tokens": significant_tokens(cname),
            }

            if pd.notna(list_dt) and (start_dt <= list_dt <= end_dt):
                recent_nse_equities.append({
                    "Symbol": sym,
                    "Company Name": cname,
                    "Listing Date": list_dt,
                })
    except Exception as e:
        print(f"Warning loading NSE Mainboard master: {e}")

    print(f"NSE EQUITY_L.csv total Mainboard equities listed in window: {len(recent_nse_equities)}.")
    return mainboard_symbols, sme_symbols, sme_norm_names, recent_nse_equities


def load_bse_scrip_master(bse_session):
    url = "https://api.bseindia.com/BseIndiaAPI/api/ListofScripData/w?Group=&Scripcode=&industry=&segment=Equity&status=Active"
    bse_mainboard = []
    bse_sme_names = set()
    bse_sme_codes = set()

    try:
        resp = bse_session.get(url, timeout=20)
        if resp.status_code == 200 and resp.text.strip():
            data = resp.json()
            rows = data if isinstance(data, list) else data.get("Table", []) or data.get("data", [])
            for item in rows:
                if not isinstance(item, dict):
                    continue
                code = str(item.get("SCRIP_CD") or item.get("SC_CODE") or "").strip().upper()
                name = str(item.get("Issuer_Name") or item.get("Scrip_Name") or item.get("SC_NAME") or "").strip()
                group = str(item.get("GROUP") or item.get("Group") or "").strip().upper()
                norm = normalize_company_name(name)

                if group in {"M", "MT", "MS", "ST"}:
                    if code:
                        bse_sme_codes.add(code)
                    if norm:
                        bse_sme_names.add(norm)
                    continue

                if code and name and not is_debt_or_invalid_name(name):
                    bse_mainboard.append({
                        "code": code,
                        "name": name,
                        "group": group,
                        "norm": norm,
                        "tokens": significant_tokens(name),
                    })
    except Exception as e:
        print(f"Warning loading BSE scrip master: {e}")

    return bse_mainboard, bse_sme_names, bse_sme_codes


def fetch_nse_ipo_issues(session, start_dt, end_dt):
    """
    Fetches actual Mainboard IPO issues from NSE's public IPO endpoints.
    """
    endpoints = [
        "https://www.nseindia.com/api/public-past-issues",
        "https://www.nseindia.com/api/all-upcoming-issues?category=ipo",
    ]
    ipo_records = []
    meta_by_symbol = {}
    meta_by_name = {}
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

                series = str(item.get("series") or item.get("segment") or item.get("issueCategory") or "").strip().upper()
                if any(tag in series for tag in ("SM", "EM", "DEBT", "NCD", "BOND")):
                    continue

                sym = str(item.get("symbol") or "").strip().upper()
                cname = str(item.get("companyName") or item.get("comName") or item.get("issuerName") or "").strip()
                if not cname or is_debt_or_invalid_name(cname):
                    continue

                price_raw = str(
                    item.get("issuePrice")
                    or item.get("cutOffPrice")
                    or item.get("priceBand")
                    or item.get("issuePriceRange")
                    or ""
                )
                nums = re.findall(r"\d+(?:\.\d+)?", price_raw.replace(",", ""))
                issue_price = float(nums[-1]) if nums else None

                allot_raw = item.get("allotmentDate") or item.get("basisOfAllotmentDate") or ""
                allot_dt = parse_flexible_date(allot_raw)

                list_raw = (
                    item.get("listingDate")
                    or item.get("listDate")
                    or item.get("issueListingDate")
                    or ""
                )
                list_dt = parse_flexible_date(list_raw)

                nk = normalize_company_name(cname)
                info = {
                    "symbol": sym,
                    "company_name": cname,
                    "norm_name": nk,
                    "issue_price": issue_price,
                    "allotment_dt": allot_dt,
                    "listing_dt": list_dt,
                }
                if sym:
                    meta_by_symbol[sym] = info
                if nk:
                    meta_by_name[nk] = info

                if pd.notna(list_dt) and (start_dt <= list_dt <= end_dt):
                    key = (nk, list_dt.strftime("%Y-%m-%d"))
                    if key not in seen:
                        seen.add(key)
                        ipo_records.append(info)
        except Exception as e:
            print(f"NSE IPO endpoint warning ({url}): {e}")

    print(f"NSE IPO APIs found {len(ipo_records)} Mainboard IPOs in window.")
    return ipo_records, meta_by_symbol, meta_by_name


def fetch_chittorgarh_mainboard_ipos(start_dt, end_dt):
    """
    Scrapes Chittorgarh's Mainboard IPO listing & subscription tables with browser headers.
    """
    urls = [
        "https://www.chittorgarh.com/report/ipo-listing-date-wise-in-india/81/",
        "https://www.chittorgarh.com/report/ipo-subscription-listing-details/98/mainboard/10/",
        "https://www.chittorgarh.com/report/mainboard-ipo-list-in-india-bse-nse/83/",
    ]
    records = []
    seen = set()
    sess = requests.Session()
    sess.headers.update(BROWSER_HEADERS)

    for url in urls:
        try:
            resp = sess.get(url, timeout=25)
            if resp.status_code != 200:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
            for table in soup.find_all("table"):
                headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
                if not headers:
                    first_tr = table.find("tr")
                    if first_tr:
                        headers = [td.get_text(" ", strip=True).lower() for td in first_tr.find_all(["td", "th"])]

                name_idx = next((i for i, h in enumerate(headers) if "company" in h or "issuer" in h or "ipo" in h), 0)
                cat_idx = next((i for i, h in enumerate(headers) if "category" in h or "segment" in h), None)
                list_idx = next((i for i, h in enumerate(headers) if "listing" in h or "listed" in h or "list" in h), None)
                price_idx = next((i for i, h in enumerate(headers) if "issue" in h or "price" in h or "offer" in h), None)

                for tr in table.find_all("tr")[1:]:
                    cols = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                    if len(cols) <= name_idx:
                        continue

                    if cat_idx is not None and cat_idx < len(cols):
                        if "sme" in cols[cat_idx].lower():
                            continue

                    company = re.sub(r"\s+IPO\s*$", "", cols[name_idx], flags=re.IGNORECASE).strip()
                    if not company or is_debt_or_invalid_name(company):
                        continue

                    listing_dt = pd.NaT
                    if list_idx is not None and list_idx < len(cols):
                        listing_dt = parse_flexible_date(cols[list_idx])
                    if pd.isna(listing_dt):
                        for c in cols:
                            dt_try = parse_flexible_date(c)
                            if pd.notna(dt_try) and (start_dt <= dt_try <= end_dt):
                                listing_dt = dt_try
                                break

                    if pd.isna(listing_dt) or not (start_dt <= listing_dt <= end_dt):
                        continue

                    issue_price = None
                    if price_idx is not None and price_idx < len(cols):
                        nums = re.findall(r"\d+(?:\.\d+)?", cols[price_idx].replace(",", ""))
                        if nums:
                            candidates = [float(n) for n in nums if 1 <= float(n) <= 25000]
                            if candidates:
                                issue_price = candidates[-1]

                    nk = normalize_company_name(company)
                    key = (nk, listing_dt.strftime("%Y-%m-%d"))
                    if key in seen:
                        continue
                    seen.add(key)

                    records.append({
                        "Company Name": company,
                        "Norm Name": nk,
                        "Listing Date": listing_dt,
                        "Issue Price": issue_price,
                    })
        except Exception as e:
            print(f"Chittorgarh Mainboard warning ({url}): {e}")

    print(f"Chittorgarh Mainboard check found {len(records)} entries in window.")
    return records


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


def resolve_bse_scrip(company_name, bse_mainboard_list):
    q = normalize_company_name(company_name)
    if not q:
        return None
    for entry in bse_mainboard_list:
        if entry["norm"] and entry["norm"] == q:
            return entry
    q_tokens = significant_tokens(company_name)
    best_entry = None
    best_score = 0
    for entry in bse_mainboard_list:
        if len(q) >= 7 and entry["norm"] and (q in entry["norm"] or entry["norm"] in q):
            return entry
        e_tokens = entry["tokens"]
        if q_tokens and e_tokens:
            overlap = len(q_tokens & e_tokens)
            if overlap >= 2 and overlap == len(q_tokens):
                score = overlap / max(len(q_tokens), len(e_tokens))
                if score > best_score:
                    best_score = score
                    best_entry = entry
    return best_entry


def match_bse_bhav_entry(company_name, bse_map, bse_code=None):
    if not bse_map:
        return None
    if bse_code and f"CODE:{bse_code}" in bse_map:
        return bse_map[f"CODE:{bse_code}"]
    q = normalize_company_name(company_name)
    if not q:
        return None
    if q in bse_map:
        return bse_map[q]
    q_tokens = significant_tokens(company_name)
    for key, val in bse_map.items():
        if key.startswith("CODE:"):
            continue
        if len(q) >= 7 and (q in key or key in q):
            return val
        e_tokens = val.get("tokens") or set()
        if q_tokens and e_tokens and len(q_tokens) >= 2 and q_tokens.issubset(e_tokens):
            return val
    return None


def compute_anchor_lockin_dates(allotment_dt, listing_dt):
    if pd.notna(allotment_dt):
        base_dt = pd.Timestamp(allotment_dt).normalize()
    else:
        base_dt = pd.Timestamp(listing_dt).normalize() - timedelta(days=1)

    lockin_50_dt = base_dt + timedelta(days=30)
    lockin_rem_50_dt = base_dt + timedelta(days=90)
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


def write_df_to_tab(spreadsheet, tab_name, df):
    try:
        worksheet = spreadsheet.worksheet(tab_name)
    except gspread.WorksheetNotFound:
        worksheet = spreadsheet.add_worksheet(title=tab_name, rows="500", cols="20")

    clean_df = df.fillna("")
    rows_to_write = [clean_df.columns.tolist()] + clean_df.values.tolist()

    worksheet.clear()
    worksheet.update(range_name="A1", values=rows_to_write, value_input_option="RAW")


def main():
    start_dt = pd.Timestamp(START_DATE_STR).normalize()
    end_dt = pd.Timestamp(datetime.now().date()).normalize()

    nse_session = create_nse_session()
    bse_session = create_bse_session()

    mainboard_symbols, sme_symbols, sme_norm_names, recent_nse_equities = load_nse_masters(start_dt, end_dt)
    bse_mainboard_list, bse_sme_names, bse_sme_codes = load_bse_scrip_master(bse_session)
    nse_ipo_records, meta_by_sym, meta_by_name = fetch_nse_ipo_issues(nse_session, start_dt, end_dt)
    chit_mainboard = fetch_chittorgarh_mainboard_ipos(start_dt, end_dt)

    chit_by_norm = {item["Norm Name"]: item for item in chit_mainboard}

    # Build IPO-only candidate pool from NSE IPO issues + Chittorgarh Mainboard IPOs.
    # If both external IPO sources return 0 records in a run, fall back to recent_nse_equities
    # so the sheet is never left blank.
    ipo_source_entries = []
    for rec in nse_ipo_records:
        ipo_source_entries.append({
            "symbol": rec.get("symbol") or "",
            "company_name": rec["company_name"],
            "norm_name": rec["norm_name"],
            "listing_dt": rec["listing_dt"],
            "issue_price": rec.get("issue_price"),
            "allotment_dt": rec.get("allotment_dt", pd.NaT),
        })
    for item in chit_mainboard:
        ipo_source_entries.append({
            "symbol": "",
            "company_name": item["Company Name"],
            "norm_name": item["Norm Name"],
            "listing_dt": item["Listing Date"],
            "issue_price": item.get("Issue Price"),
            "allotment_dt": pd.NaT,
        })

    if not ipo_source_entries:
        print("Warning: NSE IPO API and Chittorgarh both returned 0 entries; using NSE EQUITY_L fallback.")
        for item in recent_nse_equities:
            ipo_source_entries.append({
                "symbol": item["Symbol"],
                "company_name": item["Company Name"],
                "norm_name": normalize_company_name(item["Company Name"]),
                "listing_dt": item["Listing Date"],
                "issue_price": None,
                "allotment_dt": pd.NaT,
            })

    candidates = {}
    seen_norm_dates = set()

    for entry in ipo_source_entries:
        cname = entry["company_name"]
        nk = entry["norm_name"]
        list_dt = pd.Timestamp(entry["listing_dt"]).normalize()
        sym = entry.get("symbol", "").strip().upper()

        if not (start_dt <= list_dt <= end_dt):
            continue
        if not nk or nk in sme_norm_names or nk in bse_sme_names or is_debt_or_invalid_name(cname):
            continue

        # Match to NSE Mainboard symbol if available
        if not sym:
            for m_sym, m_info in mainboard_symbols.items():
                if m_info["norm"] == nk:
                    sym = m_sym
                    break

        if sym in sme_symbols:
            continue

        nd_key = (nk, list_dt.strftime("%Y-%m-%d"))
        if nd_key in seen_norm_dates:
            continue
        seen_norm_dates.add(nd_key)

        if sym:
            key = f"NSE:{sym}"
            candidates[key] = {
                "nse_symbol": sym,
                "company_name": mainboard_symbols[sym]["name"] if sym in mainboard_symbols else cname,
                "norm_name": nk,
                "listing_dt": list_dt,
                "issue_price": entry.get("issue_price"),
                "allotment_dt": entry.get("allotment_dt", pd.NaT),
            }
        else:
            bse_entry = resolve_bse_scrip(cname, bse_mainboard_list)
            bse_code = bse_entry["code"] if bse_entry else ""
            if bse_code in bse_sme_codes:
                continue
            key = f"BSE:{bse_code}" if bse_code else f"NAME:{nk}:{list_dt.strftime('%Y-%m-%d')}"
            candidates[key] = {
                "nse_symbol": None,
                "bse_code_hint": bse_code,
                "company_name": bse_entry["name"] if bse_entry else cname,
                "norm_name": nk,
                "listing_dt": list_dt,
                "issue_price": entry.get("issue_price"),
                "allotment_dt": entry.get("allotment_dt", pd.NaT),
            }

    nse_listing_cache = {}
    bse_listing_cache = {}
    latest_nse, prev_nse, latest_bse, prev_bse = get_two_latest_bhavcopy_maps(bse_session)

    output_rows = []
    seen_final_keys = set()

    for _, cand in candidates.items():
        nse_sym = cand.get("nse_symbol")
        cname = cand["company_name"]
        nk = cand["norm_name"]
        listing_dt = cand["listing_dt"]
        bse_code_hint = cand.get("bse_code_hint")

        if not (start_dt <= listing_dt <= end_dt):
            continue

        final_key = (nk, listing_dt.strftime("%Y-%m-%d"))
        if final_key in seen_final_keys:
            continue

        if not bse_code_hint:
            bse_entry = resolve_bse_scrip(cname, bse_mainboard_list)
            bse_code_hint = bse_entry["code"] if bse_entry else None

        ipo_price = cand.get("issue_price")
        allotment_dt = cand.get("allotment_dt", pd.NaT)

        if ipo_price is None and nse_sym and nse_sym in meta_by_sym:
            ipo_price = meta_by_sym[nse_sym]["issue_price"]
        if pd.isna(allotment_dt) and nse_sym and nse_sym in meta_by_sym:
            allotment_dt = meta_by_sym[nse_sym]["allotment_dt"]
        if ipo_price is None and nk in meta_by_name:
            ipo_price = meta_by_name[nk]["issue_price"]
        if pd.isna(allotment_dt) and nk in meta_by_name:
            allotment_dt = meta_by_name[nk]["allotment_dt"]
        if ipo_price is None and nk in chit_by_norm:
            ipo_price = chit_by_norm[nk]["Issue Price"]

        iso_date_key = listing_dt.strftime("%Y-%m-%d")
        if iso_date_key not in nse_listing_cache:
            nse_listing_cache[iso_date_key] = download_nse_bhavcopy_for_date(listing_dt) or {}
            time.sleep(0.15)
        if iso_date_key not in bse_listing_cache:
            bse_listing_cache[iso_date_key] = download_bse_bhavcopy_for_date(bse_session, listing_dt) or {}
            time.sleep(0.15)

        open_p = ""
        close_p = ""
        today_close = ""
        yesterday_close = ""
        exchange_tag = ""

        if nse_sym:
            exchange_tag = f"NSE:{nse_sym}"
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
            bse_list_m = match_bse_bhav_entry(cname, bse_listing_cache[iso_date_key], bse_code_hint)
            bse_lat_m = match_bse_bhav_entry(cname, latest_bse, bse_code_hint)
            bse_prv_m = match_bse_bhav_entry(cname, prev_bse, bse_code_hint)

            best_bse = bse_lat_m or bse_prv_m or bse_list_m
            if best_bse and not exchange_tag:
                code_found = best_bse.get("code") or bse_code_hint or ""
                exchange_tag = f"BSE:{code_found}" if code_found else "BSE"
            elif bse_code_hint and not exchange_tag:
                exchange_tag = f"BSE:{bse_code_hint}"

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

            if (today_close == "" or yesterday_close == "") and bse_code_hint:
                b_cmp, b_prev = fetch_bse_quote_prices(bse_session, bse_code_hint)
                if today_close == "" and b_cmp is not None:
                    today_close = b_cmp
                if yesterday_close == "" and b_prev is not None:
                    yesterday_close = b_prev

        if today_close == "" and close_p != "":
            today_close = close_p

        if not exchange_tag:
            continue

        seen_final_keys.add(final_key)

        ipo_val = round(float(ipo_price), 2) if pd.notna(ipo_price) and ipo_price is not None else ""
        listing_gain_pct = calc_pct_change(close_p, ipo_val)
        today_vs_prev_pct = calc_pct_change(today_close, yesterday_close)
        current_gain_pct = calc_pct_change(today_close, ipo_val)
        anchor_50_end, anchor_rem_50_end, window_90_end = compute_anchor_lockin_dates(allotment_dt, listing_dt)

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
            "90-Day Window End Date": window_90_end,
        })

        time.sleep(0.1)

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

    df_main = pd.DataFrame(output_rows)
    if not df_main.empty:
        df_main = df_main[
            df_main["_sort_dt"].apply(lambda d: start_dt <= pd.Timestamp(d).normalize() <= end_dt)
        ].sort_values(by=["_sort_dt", "Company Name"], ascending=[False, True])[columns]
    else:
        df_main = pd.DataFrame(columns=columns)

    print(f"Exported {len(df_main)} valid Mainboard IPOs (NSE + BSE) from {START_DATE_STR} to {end_dt.strftime('%Y-%m-%d')}.")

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


if __name__ == "__main__":
    main()
