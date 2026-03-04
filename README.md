# Redshift -> Google Sheets Sync

## 1) Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Copy `.env copy.example` to `.env` and fill values.

## 2) Google permissions

1. Create a Google service account and download JSON key.
2. Put key path into `GOOGLE_SERVICE_ACCOUNT_FILE` (local) or JSON into `GOOGLE_SERVICE_ACCOUNT_JSON` (cloud).
3. Share your target Google Sheet with the service account email as **Editor**.

## 3) Run

Inline query:

```bash
set -a; source .env; set +a
python3 sync_redshift_to_gsheet.py --query "select * from your_table limit 100"
```

From SQL file:

```bash
set -a; source .env; set +a
python3 sync_redshift_to_gsheet.py --query-file query.sql
```

Dedicated refunds/disputes sync:

```bash
python3 sync_refunds_disputes.py
```

Optional mode:

- `--mode replace` (default): clear worksheet then write fresh data
- `--mode append`: append data after existing rows

## 4) Redshift auth modes

Use `REDSHIFT_AUTH_MODE`:

- `password`: requires `REDSHIFT_USER` + `REDSHIFT_PASSWORD`
- `iam`: requires:
  - `REDSHIFT_USER` (database user)
  - `REDSHIFT_REGION`
  - `REDSHIFT_CLUSTER_IDENTIFIER`
  - optional `AWS_PROFILE` (if not default)

## 5) Run unattended (Cloud Run Job + Scheduler)

Build image:

```bash
gcloud auth login
gcloud config set project YOUR_PROJECT_ID
gcloud builds submit --tag gcr.io/YOUR_PROJECT_ID/refunds-sync
```

Create secrets (example):

```bash
printf '%s' 'YOUR_JSON_CONTENT' | gcloud secrets create GOOGLE_SERVICE_ACCOUNT_JSON --data-file=-
printf '%s' 'web2web.chgoszbmj8ep.us-east-1.redshift.amazonaws.com' | gcloud secrets create REDSHIFT_HOST --data-file=-
```

Create job:

```bash
gcloud run jobs create refunds-sync-job \
  --image gcr.io/YOUR_PROJECT_ID/refunds-sync \
  --region us-east1 \
  --set-secrets REDSHIFT_HOST=REDSHIFT_HOST:latest \
  --set-secrets REDSHIFT_PORT=REDSHIFT_PORT:latest \
  --set-secrets REDSHIFT_DATABASE=REDSHIFT_DATABASE:latest \
  --set-secrets REDSHIFT_USER=REDSHIFT_USER:latest \
  --set-secrets REDSHIFT_PASSWORD=REDSHIFT_PASSWORD:latest \
  --set-secrets GOOGLE_SHEET_ID=GOOGLE_SHEET_ID:latest \
  --set-secrets GOOGLE_WORKSHEET_NAME=GOOGLE_WORKSHEET_NAME:latest \
  --set-secrets GOOGLE_SERVICE_ACCOUNT_JSON=GOOGLE_SERVICE_ACCOUNT_JSON:latest
```

Run once:

```bash
gcloud run jobs execute refunds-sync-job --region us-east1
```

Schedule daily:

```bash
gcloud scheduler jobs create http refunds-sync-schedule \
  --location us-east1 \
  --schedule "0 7 * * *" \
  --uri "https://us-east1-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/YOUR_PROJECT_NUMBER/jobs/refunds-sync-job:run" \
  --http-method POST \
  --oauth-service-account-email YOUR_SCHEDULER_SA@YOUR_PROJECT_ID.iam.gserviceaccount.com
```
