# InvoiceFlow

InvoiceFlow is a MVP for automated invoice ingestion and review. Users upload invoice PDFs or JPG/PNG photos, the backend extracts structured fields with deterministic parsing and OCR, stores results in PostgreSQL, and exposes a polished server-rendered UI for search, review, correction, and deletion.

## Features

- PDF and JPG/PNG invoice upload from web UI
- Deterministic parser pipeline:
  - Direct PDF text extraction (`pdfplumber`, `pypdf`)
  - Text normalization
  - Regex/heuristic field extraction
  - OCR for photos and scanned PDFs (`pytesseract` + `pdf2image`) when text extraction is weak
- Extracts these fields when available:
  - `vendor_name`, `invoice_number`, `invoice_date`, `due_date`
  - `currency`, `net_amount`, `tax_amount`, `total_amount`
  - `iban`, `vat_id`
- Stores original file on disk under structured upload folders (`uploads/YYYY/MM/DD/...`)
- Stores parse metadata:
  - `parse_status`, `parse_confidence`, `parsing_notes`, `raw_text_excerpt`, `extracted_data`
- Invoice list with search/filter/sorting (HTMX-powered)
- Invoice detail and edit pages (manual correction workflow)
- Invoice deletion, including the uploaded original
- Duplicate flagging based on `invoice_number + vendor_name + total_amount`
- CSV export endpoint
- Dashboard statistics cards
- Alembic migrations and seed script
- Dockerized setup with PostgreSQL
- Pytest coverage for parser behavior, invoice creation flow, and basic routes

## Tech Stack

- Python 3.12
- FastAPI
- SQLAlchemy 2.x
- Alembic
- PostgreSQL
- Jinja2 + HTMX + Tailwind CDN
- pdfplumber + pypdf
- OCR fallback: pytesseract + pdf2image
- Docker + docker-compose
- pytest

## Project Structure

```text
app/
  core/              # settings + logging
  db/                # base + session factory
  models/            # SQLAlchemy models
  repositories/      # DB data access
  routes/            # web routes
  schemas/           # Pydantic schemas
  services/          # invoice + parsing service logic
  templates/         # Jinja templates
  static/            # CSS
alembic/             # migration environment + versions
scripts/             # seed script
tests/               # pytest suite
```

## Setup (Local)

1. Create env file:

```bash
cp .env.example .env
python scripts/hash_admin_password.py
```

Replace the placeholder `ADMIN_PASSWORD_HASH` in `.env` with the generated hash.
Set `SECRET_KEY` and `PREDICTION_API_KEY` to separate random secrets (for example,
using `python -c "import secrets; print(secrets.token_urlsafe(48))"`). Never commit
`.env` or use the example placeholders as production secrets.

2. Install dependencies:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Conda works as well:

```bash
conda create -n invoiceflow python=3.12 -y
conda activate invoiceflow
pip install -r requirements.txt
```

3. Start PostgreSQL (Docker):

```bash
docker compose up -d db
```

For local photo OCR on Windows, install Tesseract OCR and ensure its executable is on `PATH`, then restart the terminal and InvoiceFlow. Docker installs Tesseract automatically.

4. Run migrations:

```bash
alembic upgrade head
```

5. Run app:

```bash
uvicorn app.main:app --reload
```

Open `http://localhost:8000`.

Local development defaults:

- `DATABASE_URL` may point to `localhost` for non-Docker local setups
- `UPLOADS_DIR` should be `uploads`

Docker/VPS deployments should use the internal service host `db` and `/app/uploads`.

## Full Docker Run

```bash
docker compose up --build
```

## Database Migration Commands

```bash
alembic upgrade head
alembic downgrade -1
alembic revision --autogenerate -m "your message"
```

## Seed Data

If you want sample entries without uploading PDFs:

```bash
python scripts/seed_data.py
```

## OCR Dependencies

OCR fallback requires system tools:

- `tesseract-ocr`
- `poppler-utils` (for `pdf2image`)

These are installed in `Dockerfile`. For local non-Docker runs, install them via your OS package manager.

## Test

```bash
pytest
```

## Example UI Screenshot Placeholders

- `docs/screenshots/dashboard.png`
- `docs/screenshots/upload.png`
- `docs/screenshots/invoice-list.png`
- `docs/screenshots/invoice-detail.png`

## Notes

- Parsing is deterministic and intentionally transparent for maintainability.
- You can extend parser rules in `app/services/pdf_parser.py` for new invoice formats.

## MLOps Pipeline

The project includes an OCR-quality classifier trained on the public
[Voxel51 scanned receipts dataset](https://huggingface.co/datasets/Voxel51/scanned_receipts).
The model predicts whether OCR text is sufficiently readable and complete for extraction.
The training pipeline checks the feature table and uses stratified 70/15/15 train,
validation, and test splits. Only training data is used to establish the drift baseline.

Install the additional dependencies:

```bash
pip install -r requirements.txt
```

Run a full training pipeline:

```bash
python scripts/train_ocr_quality.py --max-samples 712
```

Training logs split metrics to MLflow, registers a candidate in the
`InvoiceFlowOCRQuality` model registry, and does not change the active API model.
Promote a reviewed candidate explicitly:

```bash
python scripts/manage_model_registry.py promote --version 1
```

Each promotion stores the former production version as `previous`. Roll back with:

```bash
python scripts/manage_model_registry.py rollback
```

Restart the web process after promotion or rollback so it loads the active model.
The active model version is recorded with each prediction in a local SQLite history
database (`data/prediction_history.sqlite` by default).

Or run it through Prefect:

```bash
python scripts/prefect_ocr_flow.py
```

MLflow uses a local SQLite registry by default:

```text
mlflow.db
artifacts/ocr_quality.joblib
artifacts/ocr_quality_candidate.joblib
artifacts/ocr_quality_candidate_baseline.json
artifacts/training_report.json
```

Set `MLFLOW_TRACKING_URI` to use a remote MLflow server or another supported backend.

The model endpoint is:

```text
POST /api/predict/ocr-quality
X-API-Key: <PREDICTION_API_KEY>
```

Set `PREDICTION_API_KEY` to a long, unique secret in `.env` before using prediction,
feedback, or model-quality endpoints. Replace the example value in `.env.example`;
requests are rejected if the key is missing or incorrect.

The web UI uses one administrator configured with `ADMIN_EMAIL` and a PBKDF2
`ADMIN_PASSWORD_HASH`. Sessions are signed with `SECRET_KEY`, expire after eight
hours, and are protected by HTTP-only cookies. No default administrator credentials
are shipped. Protected pages redirect to `/login`; use `/logout` to end the session.

Ground-truth labels can be submitted when they become available:

```text
POST /api/predictions/{prediction_id}/feedback
{"actual_label": "extractable"}
```

`GET /api/monitoring/model-quality` reports accuracy, precision, and recall for
labeled predictions from the active model, along with feature-mean drift against
the training baseline. `python scripts/simulate_drift.py` submits synthetic shifted
features for a smoke test; it does not fabricate labels.

Prometheus metrics are exposed at `/metrics`.

## MLOps Operations

```bash
dvc status
dvc repro
docker compose up --build
```

DVC is already initialized for local storage in `.dvc/cache`; configure a DVC
remote with `dvc remote add --default <name> <url>` when shared storage is available.

Docker Compose starts Prometheus on `http://localhost:9090` and Grafana on
`http://localhost:3000` (default Grafana password: `admin`).

GitHub Actions validates tests and builds the Docker image on every push and pull request.
Kubernetes deployment manifests are available in `k8s/`, and Terraform manages the
namespace, deployment, service, and persistent volume claim.
For Kubernetes, create the namespace-scoped `invoiceflow-app` Secret with
`database-url`, `prediction-api-key`, `admin-email`, `admin-password-hash`, and
`secret-key` keys before applying the manifests. The deployment uses one replica
because its prediction history is SQLite-backed; scale-out requires moving that
history store to a shared database.
For a local Kubernetes lab, create a kind cluster with
`kind create cluster --config k8s/kind-config.yaml`, then provision the namespace
and secret and apply `k8s/deployment.yaml`:

```bash
kubectl create namespace invoiceflow
kubectl create secret generic invoiceflow-app -n invoiceflow \
  --from-literal=database-url='<database-url>' \
  --from-literal=prediction-api-key='<prediction-api-key>' \
  --from-literal=admin-email='<admin-email>' \
  --from-literal=admin-password-hash='<generated-password-hash>' \
  --from-literal=secret-key='<random-session-secret>'
kubectl apply -f k8s/deployment.yaml
```

Feast is labeled as an optional complementary path in the reference material and
is not required by the core application.

The required tool categories are covered with Python/pandas/scikit-learn, virtual environments,
GitHub Actions, pytest and Pandas data checks, MLflow Tracking and Model Registry,
DVC, FastAPI, Docker Compose, custom drift/quality metrics, Prometheus/Grafana,
Prefect, Kubernetes, and Terraform.



## Credits
Based on https://github.com/Similly/InvoiceFlow
