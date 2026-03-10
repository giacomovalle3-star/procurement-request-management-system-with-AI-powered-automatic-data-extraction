"""
Procurement Backend — FastAPI
In-memory storage; restart clears data.
Endpoints:
  POST /extract              — extract structured data from a German PDF offer
  POST /requests             — create a procurement request
  GET  /requests             — list all requests
  GET  /requests/{id}        — get request detail
  POST /requests/{id}/status — update status
"""

from typing import List, Optional

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from businesslogic import DocumentExtractionService
from dao import RequestDAO

_extraction_service = DocumentExtractionService()
_dao = RequestDAO()

app = FastAPI(title="Procurement Backend")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Pydantic models ────────────────────────────────────────────────────────────
class OrderLine(BaseModel):
    description: str
    unit_price: float
    quantity: float
    unit: str = ""
    total_price: float


class CreateRequestPayload(BaseModel):
    requestor_name: str
    department: str = ""
    title: str
    vendor_name: str
    vat_id: str = ""
    suggested_commodity_group: str = ""
    total_cost: float
    doc_ref: Optional[str] = None
    order_lines: List[OrderLine]


class StatusUpdate(BaseModel):
    status: str


# ── Endpoints ──────────────────────────────────────────────────────────────────
@app.post("/extract")
async def extract(file: UploadFile = File(...)):
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(400, "Only PDF files are accepted.")
    pdf_bytes = await file.read()
    return _extraction_service.extract(pdf_bytes, file.filename or "upload.pdf")


def _validate_request(payload: CreateRequestPayload) -> None:
    """Business-layer validation. Raises HTTPException 422 on failure."""
    errors: list[str] = []

    if not payload.requestor_name.strip():
        errors.append("requestor_name is required.")
    if not payload.title.strip():
        errors.append("title is required.")
    if not payload.vendor_name.strip():
        errors.append("vendor_name is required.")
    if payload.total_cost <= 0:
        errors.append("total_cost must be > 0.")
    if not payload.order_lines:
        errors.append("At least one order line is required.")

    for i, ol in enumerate(payload.order_lines, 1):
        if not ol.description.strip():
            errors.append(f"Order line {i}: description is required.")
        if ol.unit_price < 0:
            errors.append(f"Order line {i}: unit_price must be >= 0.")
        if ol.quantity < 0:
            errors.append(f"Order line {i}: quantity must be >= 0.")

    if errors:
        raise HTTPException(422, detail=errors)

    # Consistency check: sum of lines vs declared total (tolerance for VAT/shipping)
    lines_sum = round(sum(ol.unit_price * ol.quantity for ol in payload.order_lines), 2)
    if abs(lines_sum - payload.total_cost) > max(payload.total_cost * 0.30, 1.0):
        raise HTTPException(
            422,
            detail=[
                f"total_cost ({payload.total_cost:.2f}) is inconsistent with "
                f"sum of order lines ({lines_sum:.2f}). Difference exceeds 30%."
            ],
        )


@app.post("/requests", status_code=201)
def create_request(payload: CreateRequestPayload):
    _validate_request(payload)
    req_id = _dao.create_request(
        data={
            "requestor_name":            payload.requestor_name,
            "department":                payload.department,
            "title":                     payload.title,
            "vendor_name":               payload.vendor_name,
            "vat_id":                    payload.vat_id,
            "suggested_commodity_group": payload.suggested_commodity_group,
            "total_cost":                payload.total_cost,
            "doc_ref":                   payload.doc_ref,
        },
        lines=[ol.model_dump() for ol in payload.order_lines],
    )
    return {"id": req_id, "status": "Open"}


@app.get("/requests")
def list_requests():
    return _dao.list_requests()


@app.get("/requests/{req_id}")
def get_request(req_id: str):
    req = _dao.get_request(req_id)
    if not req:
        raise HTTPException(404, "Request not found.")
    return req


@app.post("/requests/{req_id}/status")
def update_status(req_id: str, payload: StatusUpdate):
    valid = {"Open", "In Progress", "Closed"}
    if payload.status not in valid:
        raise HTTPException(400, f"Invalid status. Must be one of: {sorted(valid)}")
    req = _dao.add_status_update(req_id, payload.status)
    if not req:
        raise HTTPException(404, "Request not found.")
    return req


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
