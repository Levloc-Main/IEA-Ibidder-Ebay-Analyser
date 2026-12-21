#!/usr/bin/env python3
"""
Parse an auction invoice PDF and insert rows into a Google Sheet.

Usage:
    python import_invoice.py <invoice.pdf>

First-time setup:
    1. pip install pdfplumber google-auth-oauthlib google-api-python-client
    2. Google Cloud Console → enable Sheets API → create OAuth 2.0 credentials
       (Desktop app type) → download as credentials.json into this directory.
    3. On first run a browser opens for sign-in; the token is cached in
       token.json for subsequent runs.
    4. Your Google account must have Editor access to the spreadsheet.

Column mapping (edit the constants below to match your sheet layout):
    Auction Title → COL_COMPANY
    Auction Date  → COL_DATE
    Lot No        → COL_LOT
    Description   → COL_DESCRIPTION
    Hammer        → COL_HAMMER
"""

import os
import re
import sys

import pdfplumber
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

# ── Configuration ─────────────────────────────────────────────────────────────
SPREADSHEET_ID    = "1ecOudSBAJzIUb3_zPcCWgF75cRitEhzJncppkg-4DZQ"
SHEET_NAME        = "Sheet1"        # ← update to your tab name if different
CREDENTIALS_FILE  = "credentials.json"
TOKEN_FILE        = "token.json"
INSERT_BEFORE_ROW = 5               # new rows inserted above this row (1-indexed)
SCOPES            = ["https://www.googleapis.com/auth/spreadsheets"]

# Sheet column letters — update to match your actual layout
COL_COMPANY       = "A"   # Auction Title
COL_DATE          = "B"   # Auction Date
COL_LOT           = "C"   # Lot No
COL_DESCRIPTION   = "D"   # Description
COL_HAMMER        = "E"   # Hammer price
# ─────────────────────────────────────────────────────────────────────────────


# ── PDF parsing ───────────────────────────────────────────────────────────────

def parse_invoice(pdf_path: str) -> dict:
    """Return auction metadata and line items extracted from the invoice PDF."""
    with pdfplumber.open(pdf_path) as pdf:
        full_text  = "\n".join(p.extract_text() or "" for p in pdf.pages)
        all_tables = [t for p in pdf.pages for t in (p.extract_tables() or [])]

    # Metadata
    def _find(pattern: str) -> str:
        m = re.search(pattern, full_text)
        return m.group(1).strip() if m else ""

    auction_title = _find(r"Auction Title\s+(.+)")
    auction_date  = _find(r"Auction Date\s+(.+)")

    # Line items — try table extraction first, fall back to text parsing
    items = _items_from_tables(all_tables) or _items_from_text(full_text)

    if not items:
        raise RuntimeError(
            "No line items found in the PDF. "
            "Check that pdfplumber can read the file."
        )

    return {
        "auction_title": auction_title,
        "auction_date":  auction_date,
        "items":         items,
    }


def _items_from_tables(all_tables: list) -> list:
    """Extract items using pdfplumber's structured table cells."""
    items = []
    for table in all_tables:
        if not table or len(table) < 2:
            continue
        header = [str(c or "").lower().strip() for c in table[0]]
        # Identify the items table by "lot" in first or second header cell
        if not any("lot" in h for h in header[:3]):
            continue

        for row in table[1:]:
            if not row or len(row) < 4:
                continue
            lot_no = str(row[0] or "").strip()
            if not re.match(r"^\d+$", lot_no):
                continue  # skip blank rows, sub-totals, etc.

            desc   = re.sub(r"\s+", " ", str(row[2] or "")).strip()
            hammer = str(row[3] or "").strip()
            if hammer and not hammer.startswith("£"):
                hammer = "£" + hammer

            items.append({"lot": lot_no, "description": desc, "hammer": hammer})

    return items


def _items_from_text(full_text: str) -> list:
    """Fallback: parse items from raw extracted text."""
    # Isolate the items block between the table header and the charges section
    block_m = re.search(
        r"Lot No\s+VAT\s+Description.*?Hammer(.*?)(?:Charges|Payments|Invoice Total)",
        full_text, re.DOTALL,
    )
    if not block_m:
        return []

    block = block_m.group(1)

    # Each lot starts: <digits>  VAT[-/+space]  <rest …>
    lot_re = re.compile(
        r"^(\d+)\s+VAT[-+ ]?\s*(.*?)(?=^\d+\s+VAT|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    items = []
    for m in lot_re.finditer(block):
        lot_no = m.group(1).strip()
        body   = re.sub(r"\s+", " ", m.group(2)).strip()

        # Hammer: first £N.NN that is NOT immediately preceded by "RRP "
        price_m = re.search(r"(?<!RRP )£(\d+\.\d{2})", body)
        if price_m:
            desc   = body[: price_m.start()].strip()
            hammer = "£" + price_m.group(1)
        else:
            desc, hammer = body, ""

        items.append({"lot": lot_no, "description": desc, "hammer": hammer})

    return items


# ── Google Sheets helpers ─────────────────────────────────────────────────────

def _col_to_index(col: str) -> int:
    """'A' → 0, 'B' → 1, 'Z' → 25, 'AA' → 26 …"""
    result = 0
    for ch in col.upper():
        result = result * 26 + ord(ch) - ord("A") + 1
    return result - 1


def _index_to_col(idx: int) -> str:
    """0 → 'A', 25 → 'Z', 26 → 'AA' …"""
    result = ""
    idx += 1
    while idx:
        idx, rem = divmod(idx - 1, 26)
        result = chr(ord("A") + rem) + result
    return result


def get_sheets_service():
    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow  = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as fh:
            fh.write(creds.to_json())
    return build("sheets", "v4", credentials=creds)


def _get_sheet_id(service, spreadsheet_id: str, tab_name: str) -> int:
    meta = service.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
    for sheet in meta["sheets"]:
        if sheet["properties"]["title"] == tab_name:
            return sheet["properties"]["sheetId"]
    available = [s["properties"]["title"] for s in meta["sheets"]]
    raise ValueError(
        f"Sheet tab '{tab_name}' not found. Available tabs: {available}"
    )


def push_to_sheet(service, data: dict) -> None:
    n       = len(data["items"])
    sheetid = _get_sheet_id(service, SPREADSHEET_ID, SHEET_NAME)

    # 1. Insert n blank rows above INSERT_BEFORE_ROW
    service.spreadsheets().batchUpdate(
        spreadsheetId=SPREADSHEET_ID,
        body={
            "requests": [{
                "insertDimension": {
                    "range": {
                        "sheetId":    sheetid,
                        "dimension":  "ROWS",
                        "startIndex": INSERT_BEFORE_ROW - 1,       # 0-indexed
                        "endIndex":   INSERT_BEFORE_ROW - 1 + n,
                    },
                    "inheritFromBefore": False,
                }
            }]
        },
    ).execute()

    # 2. Build value grid
    col_map = {
        "company":     _col_to_index(COL_COMPANY),
        "date":        _col_to_index(COL_DATE),
        "lot":         _col_to_index(COL_LOT),
        "description": _col_to_index(COL_DESCRIPTION),
        "hammer":      _col_to_index(COL_HAMMER),
    }
    width = max(col_map.values()) + 1

    rows = []
    for item in data["items"]:
        row = [""] * width
        row[col_map["company"]]     = data["auction_title"]
        row[col_map["date"]]        = data["auction_date"]
        row[col_map["lot"]]         = item["lot"]
        row[col_map["description"]] = item["description"]
        row[col_map["hammer"]]      = item["hammer"]
        rows.append(row)

    end_col   = _index_to_col(width - 1)
    range_str = (
        f"{SHEET_NAME}!A{INSERT_BEFORE_ROW}:"
        f"{end_col}{INSERT_BEFORE_ROW + n - 1}"
    )

    service.spreadsheets().values().update(
        spreadsheetId=SPREADSHEET_ID,
        range=range_str,
        valueInputOption="USER_ENTERED",
        body={"values": rows},
    ).execute()

    print(f"Inserted {n} row(s) starting at row {INSERT_BEFORE_ROW}.")


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    if len(sys.argv) != 2:
        sys.exit(f"Usage: python {os.path.basename(__file__)} <invoice.pdf>")

    pdf_path = sys.argv[1]
    if not os.path.exists(pdf_path):
        sys.exit(f"File not found: {pdf_path}")

    print(f"Parsing {pdf_path} …")
    data = parse_invoice(pdf_path)

    print(f"  Auction : {data['auction_title']}")
    print(f"  Date    : {data['auction_date']}")
    print(f"  Items   : {len(data['items'])}")
    for it in data["items"]:
        print(f"    Lot {it['lot']:>6}  {it['hammer']:>8}  {it['description'][:70]}")

    print("\nConnecting to Google Sheets …")
    service = get_sheets_service()
    push_to_sheet(service, data)


if __name__ == "__main__":
    main()
