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
    "Referer
