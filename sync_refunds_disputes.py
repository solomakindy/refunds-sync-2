import os
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

import gspread

from sync_redshift_to_gsheet import env, fetch_redshift_rows, get_google_credentials


BASE_QUERY = """
SELECT
    COALESCE(r.transaction_date, d.transaction_date) AS transaction_date,
    COALESCE(r.total_count, 0) + COALESCE(d.total_count, 0) AS total_transactions,
    (COALESCE(r.total_amount, 0) + COALESCE(d.total_amount, 0)) / 100.0 AS total_amount_usd,
    COALESCE(r.total_count, 0) AS refund_count,
    COALESCE(r.total_amount, 0) / 100.0 AS refund_amount_usd,
    COALESCE(d.total_count, 0) AS dispute_count,
    COALESCE(d.total_amount, 0) / 100.0 AS dispute_amount_usd
FROM (
    SELECT
        DATE(TIMESTAMP 'epoch' + created * INTERVAL '1 second') AS transaction_date,
        COUNT(*) AS total_count,
        SUM(amount) AS total_amount
    FROM refunds
    WHERE status = 'succeeded'
    GROUP BY transaction_date
) r
FULL OUTER JOIN (
    SELECT
        DATE(TIMESTAMP 'epoch' + updated * INTERVAL '1 second') AS transaction_date,
        COUNT(*) AS total_count,
        SUM(amount) AS total_amount
    FROM disputes
    WHERE status = 'lost'
    GROUP BY transaction_date
) d ON r.transaction_date = d.transaction_date
"""


def load_env_file(path: str = ".env"):
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ[key.strip()] = value.strip().strip('"').strip("'")


def parse_date(value: str):
    text = (value or "").strip()
    if not text:
        return None

    today = date.today()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue

    # Google Sheets may render dates as DD.MM or DD.MM.YY depending on locale.
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%d.%m"):
        try:
            parsed = datetime.strptime(text, fmt).date()
            if fmt == "%d.%m":
                parsed = parsed.replace(year=today.year)
                # If inferred date is in the future, treat it as previous year.
                if parsed > today + timedelta(days=2):
                    parsed = parsed.replace(year=today.year - 1)
            return parsed
        except ValueError:
            continue
    return None


def format_2dp(value):
    if value is None:
        return 0.00
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def sheet_client():
    return gspread.authorize(get_google_credentials())


def row_is_next_section_header(a_raw: str, az_raw: str):
    az = (az_raw or "").strip()
    if not az:
        return False
    if parse_date(a_raw):
        return False
    return any(ch.isalpha() for ch in az)


def normalize_text(value: str):
    return " ".join((value or "").strip().lower().split())


def extract_target_rows(values):
    target_header = normalize_text(os.getenv("SHEET_AZ_HEADER", "Refund+ Dispute (Stripe)"))
    header_idx = None
    for i, row in enumerate(values):
        az = normalize_text(row[51] if len(row) > 51 else "")
        if target_header and target_header in az:
            header_idx = i
            break

    if header_idx is None:
        return []

    start = header_idx + 1
    selected = []
    for idx in range(start, len(values)):
        row = values[idx]
        a_raw = row[0] if len(row) > 0 else ""
        az_raw = row[51] if len(row) > 51 else ""
        if idx > start and row_is_next_section_header(a_raw, az_raw):
            break
        d = parse_date(a_raw)
        if d:
            az_value = (az_raw or "").strip()
            # Keep the plain numeric Stripe series, skip currency-formatted rows.
            if "$" in az_value:
                continue
            selected.append((d, idx + 1, az_value))
    return selected


def detect_last_real_date(rows):
    today = date.today()
    cutoff = today - timedelta(days=29)
    dated = [(d, az) for d, _, az in rows if d]
    recent = sorted([(d, az) for d, az in dated if d >= cutoff], key=lambda x: x[0])
    # Ignore empty AZ cells and detect the latest repeated streak in the window.
    recent_non_empty = [(d, az) for d, az in recent if az != ""]
    if len(recent_non_empty) < 2:
        return None

    best_start = None
    best_end_date = None
    run_start = 0
    for i in range(1, len(recent_non_empty) + 1):
        run_break = i == len(recent_non_empty) or recent_non_empty[i][1] != recent_non_empty[i - 1][1]
        if not run_break:
            continue
        run_len = i - run_start
        if run_len >= 2:
            end_date = recent_non_empty[i - 1][0]
            if best_end_date is None or end_date > best_end_date:
                best_start = run_start
                best_end_date = end_date
        run_start = i

    if best_start is None:
        return None

    # "Last real date" is the date whose value is the source of repeated forward-fill.
    return recent_non_empty[best_start][0]


def apply_az_format(ws, row_numbers):
    if not row_numbers:
        return
    requests = []
    for row in sorted(set(row_numbers)):
        requests.append(
            {
                "repeatCell": {
                    "range": {
                        "sheetId": ws.id,
                        "startRowIndex": row - 1,
                        "endRowIndex": row,
                        "startColumnIndex": 51,
                        "endColumnIndex": 52,
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "horizontalAlignment": "RIGHT",
                            "textFormat": {"foregroundColor": {"red": 0, "green": 0, "blue": 0}},
                            "numberFormat": {"type": "CURRENCY", "pattern": "$#,##0.00"},
                        }
                    },
                    "fields": "userEnteredFormat(horizontalAlignment,textFormat.foregroundColor,numberFormat)",
                }
            }
        )
    ws.spreadsheet.batch_update({"requests": requests})


def main():
    load_env_file()
    ws = sheet_client().open_by_key(env("GOOGLE_SHEET_ID")).worksheet(env("GOOGLE_WORKSHEET_NAME"))
    values = ws.get("A:AZ")
    if len(values) < 2:
        print("No data rows in sheet")
        return

    sheet_rows = extract_target_rows(values)
    date_to_row = {d: idx for d, idx, _ in sheet_rows if d}
    if not sheet_rows:
        print("No dated rows found under target AZ section")
        return

    last_real_date = detect_last_real_date(sheet_rows)
    if not last_real_date:
        print("No repeating AZ tail in last 30 days; nothing to backfill")
        return

    start_date = last_real_date + timedelta(days=1)
    end_date = date.today() - timedelta(days=2)
    if start_date > end_date:
        print("No completed missing dates to backfill")
        return
    query = (
        f"{BASE_QUERY}\n"
        f"WHERE COALESCE(r.transaction_date, d.transaction_date) BETWEEN DATE '{start_date}' AND DATE '{end_date}'\n"
        "ORDER BY transaction_date ASC"
    )
    _headers, rows = fetch_redshift_rows(query)
    if not rows:
        print("No Redshift rows for missing range")
        return

    updated = 0
    updated_rows = []
    for row in rows:
        tx_date = row[0]
        target_row = date_to_row.get(tx_date)
        az_value = format_2dp(row[2])  # 3rd column: total_amount_usd
        if target_row:
            ws.update(range_name=f"AZ{target_row}:AZ{target_row}", values=[[az_value]])
            updated += 1
            updated_rows.append(target_row)
        else:
            ws.append_row([tx_date.isoformat()] + [""] * 50 + [az_value], value_input_option="USER_ENTERED")
            updated += 1
            updated_rows.append(len(ws.col_values(1)))

    apply_az_format(ws, updated_rows)
    print(f"Backfilled {updated} AZ values from {start_date} to {end_date}")


if __name__ == "__main__":
    main()
