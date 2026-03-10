# Procurement Request Management System

A web-based application that allows users to create and manage procurement requests. The system supports automatic data extraction from vendor PDF offers and provides a procurement department overview to track and update request statuses.

---

## What It Does

- Users fill out a procurement request form (manually or by uploading a vendor PDF)
- The system automatically extracts vendor details, order lines, and totals from the PDF
- The commodity group is suggested automatically — no manual selection required
- Every request is saved and visible in the Request Overview
- The procurement department can update the status of each request (Open → In Progress → Closed)
- Every status change is recorded with a timestamp

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Frontend | Streamlit |
| Backend API | FastAPI + Uvicorn |
| Business Logic | Python (regex + OpenAI GPT-4o fallback) |
| Database | SQLite |
| PDF Parsing | pdfplumber, PyMuPDF |

---

## Project Structure

```
PROJECT_ASKLIO/
├── frontend.py        # Streamlit UI — form, overview, detail view
├── backend.py         # FastAPI REST API — endpoints for requests and status
├── businesslogic.py   # PDF extraction pipeline (regex + LLM fallback)
├── dao.py             # Database access — SQLite read/write operations
└── requirements.txt   # Python dependencies
```

### What each file does

**`frontend.py`**
The user interface. Contains three pages:
- **Create Request** — form with all required fields, PDF upload and auto-fill, order line management
- **Request Overview** — table of all submitted requests, filterable by status
- **Request Detail** — full details of a single request, status update dropdown, status history

**`backend.py`**
REST API built with FastAPI. Exposes endpoints to:
- `POST /extract` — extract data from an uploaded PDF
- `POST /requests` — save a new procurement request
- `GET /requests` — list all requests
- `GET /requests/{id}` — get a single request
- `PATCH /requests/{id}/status` — update the status of a request

**`businesslogic.py`**
The PDF extraction engine. Works in two levels:
- **Level 1 (regex)** — deterministic rules to extract vendor name, VAT ID, order lines, totals, and commodity group from German vendor PDFs
- **Level 2 (LLM fallback)** — if Level 1 cannot find critical fields, calls OpenAI GPT-4o to extract the missing data

Supports multiple German invoice formats (Dream in Green, styleGREEN/FlowerArt, Gärtner Gregg, Apple Business Team).

**`dao.py`**
Data Access Object. Handles all database operations:
- Creates the SQLite database and tables on first run
- Saves and retrieves procurement requests
- Records every status update with a UTC timestamp

---

## Requirements

- Python 3.10+
- An OpenAI API key (for LLM fallback — optional, regex works for standard German PDFs)

---

## How to Run

### 1. Activate the virtual environment
```bash
source /home/giacomo/venvs/giacomo_ml/bin/activate
```

### 2. Install dependencies
```bash
pip install -r requirements.txt
```

### 3. Set the OpenAI API key 
```bash
export OPENAI_API_KEY="your-key-here"
```

### 4. Start the backend (Terminal 1)
```bash
cd PROJECT
python backend.py
```
The API will be available at `http://localhost:8000`
## DETAILED INFO TO RUN AT THE BOTTOM

### 5. Start the frontend (Terminal 2)
```bash
cd PROJECT
streamlit run frontend.py
```
The app will be available at `http://localhost:8501`
## DETAILED INFO TO RUN AT THE BOTTOM

---

## PDF Extraction — How It Works

When a user uploads a vendor PDF:

1. The text is extracted using `pdfplumber` (fallback: `PyMuPDF`)
2. **Level 1** regex rules attempt to extract:
   - Vendor name (legal suffix detection, sole proprietor address pattern, Apple-specific pattern)
   - VAT ID (`DE` + 9 digits)
   - Order lines (multiple table formats supported)
   - Alternative/excluded positions (marked "Alt." or "Alternativ")
   - Shipping costs
   - Total cost
3. If any critical field is missing, **Level 2** sends the text to GPT-4o and merges the result
4. The commodity group is suggested automatically based on keywords in the document text

---

## Commodity Groups

The system covers all 50 commodity groups defined in the specification, across 7 categories:
General Services, Facility Management, Publishing Production, Information Technology, Logistics, Marketing & Advertising, Production.


---

## Data Storage

All data is stored in a local SQLite database (`procurement.db`), created automatically on first run. No external database setup required.

## DETAILED INFO TO RUN 

Open Terminal 1
source /home/giacomo/venvs/giacomo_ml/bin/activate

,then

export OPENAI_API_KEY="key"

,then

cd ~/assign/PROJECT && python backend.py

After Open Terminal 2
source /home/giacomo/venvs/giacomo_ml/bin/activate

,then

cd ~/assign/PROJECT && streamlit run frontend.py



