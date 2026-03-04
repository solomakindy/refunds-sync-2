import argparse
import json
import os

import gspread
import redshift_connector
from google.oauth2.service_account import Credentials


def env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ValueError(f"Missing required env var: {name}")
    return value


def env_or(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    return value if value else default


def read_query(path: str | None, inline: str | None) -> str:
    if inline:
        return inline
    if not path:
        raise ValueError("Provide --query or --query-file")
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def get_redshift_connection():
    auth_mode = os.getenv("REDSHIFT_AUTH_MODE", "password").lower()
    kwargs = {
        "host": env("REDSHIFT_HOST"),
        "port": int(os.getenv("REDSHIFT_PORT", "5439")),
        "database": env("REDSHIFT_DATABASE"),
    }

    if auth_mode == "iam":
        kwargs["iam"] = True
        kwargs["db_user"] = env("REDSHIFT_USER")
        kwargs["region"] = env("REDSHIFT_REGION")
        cluster_id = env_or("REDSHIFT_CLUSTER_IDENTIFIER")
        profile = env_or("AWS_PROFILE")
        if cluster_id:
            kwargs["cluster_identifier"] = cluster_id
        if profile:
            kwargs["profile"] = profile
    else:
        kwargs["user"] = env("REDSHIFT_USER")
        kwargs["password"] = env("REDSHIFT_PASSWORD")

    return redshift_connector.connect(**kwargs)


def fetch_redshift_rows(query: str):
    conn = get_redshift_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(query)
            headers = [d[0] for d in cur.description]
            rows = cur.fetchall()
        return headers, rows
    finally:
        conn.close()


def get_google_credentials():
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    raw_json = env_or("GOOGLE_SERVICE_ACCOUNT_JSON")
    if raw_json:
        return Credentials.from_service_account_info(json.loads(raw_json), scopes=scopes)
    return Credentials.from_service_account_file(env("GOOGLE_SERVICE_ACCOUNT_FILE"), scopes=scopes)


def write_to_sheet(headers, rows, mode: str):
    creds = get_google_credentials()
    ws = gspread.authorize(creds).open_by_key(env("GOOGLE_SHEET_ID")).worksheet(env("GOOGLE_WORKSHEET_NAME"))
    values = [headers] + [list(r) for r in rows]

    if mode == "replace":
        ws.clear()
        ws.update(values=values, range_name="A1")
    else:
        ws.append_rows(values, value_input_option="USER_ENTERED")


def main():
    parser = argparse.ArgumentParser(description="Sync Redshift query results to Google Sheets.")
    parser.add_argument("--query", help="SQL query string")
    parser.add_argument("--query-file", help="Path to .sql file")
    parser.add_argument("--mode", choices=["replace", "append"], default="replace")
    args = parser.parse_args()

    query = read_query(args.query_file, args.query)
    headers, rows = fetch_redshift_rows(query)
    write_to_sheet(headers, rows, args.mode)
    print(f"Wrote {len(rows)} rows to Google Sheet")


if __name__ == "__main__":
    main()
