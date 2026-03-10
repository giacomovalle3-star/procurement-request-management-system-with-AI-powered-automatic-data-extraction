"""
Procurement Request Frontend — Streamlit
Run:  streamlit run frontend.py
Expects backend at http://localhost:8000
"""

from datetime import datetime

import requests as http
import streamlit as st

BACKEND = "http://localhost:8000"

# ── Page config ────────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="Procurement Requests",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Session-state bootstrap ────────────────────────────────────────────────────
_DEFAULTS: dict = {
    "page": "home",          # home | create | overview | detail
    "req_id": None,          # selected request for detail view
    "msg_type": None,        # None | loading | success | error
    "msg_text": "",
    # order-line management (unique IDs so removals don't shift indexes)
    "line_ids": [0],
    "next_lid": 1,
    # misc create-form state
    "pdf_bytes": None,
    "pdf_name": "",
    "doc_ref": None,
    "suggested_commodity_group": "",
    "total_cost": 0.0,
    "extracting": False,
    "submitting": False,
    "extraction_warnings": [],
}
for _k, _v in _DEFAULTS.items():
    if _k not in st.session_state:
        st.session_state[_k] = _v


# ── Helpers ────────────────────────────────────────────────────────────────────
def nav(page: str, req_id: str | None = None) -> None:
    st.session_state.page = page
    if req_id is not None:
        st.session_state.req_id = req_id
    st.rerun()


def set_msg(kind: str, text: str) -> None:
    st.session_state.msg_type = kind
    st.session_state.msg_text = text


def clear_msg() -> None:
    st.session_state.msg_type = None
    st.session_state.msg_text = ""


def _fmt_ts(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).strftime("%Y-%m-%d  %H:%M:%S UTC")
    except Exception:
        return ts


def _status_icon(s: str) -> str:
    return {"Open": "🟡", "In Progress": "🔵", "Closed": "🟢"}.get(s, "⚪")


# ── Order-line widget keys ─────────────────────────────────────────────────────
def _lkey(lid: int, field: str) -> str:
    return f"ol_{field}_{lid}"


def _clear_line_keys(lid: int) -> None:
    for f in ("desc", "up", "qty", "unit"):
        k = _lkey(lid, f)
        if k in st.session_state:
            del st.session_state[k]
    tp_k = f"ol_tp_{lid}"
    if tp_k in st.session_state:
        del st.session_state[tp_k]


def _reset_lines(lines: list[dict] | None = None) -> None:
    """Reset order-line state; optionally pre-populate from extracted data."""
    for lid in st.session_state.line_ids:
        _clear_line_keys(lid)
    if lines:
        ids = list(range(len(lines)))
        st.session_state.line_ids = ids
        st.session_state.next_lid = len(lines)
        for lid, ol in zip(ids, lines):
            st.session_state[_lkey(lid, "desc")] = ol.get("description", "")
            st.session_state[_lkey(lid, "up")] = float(ol.get("unit_price", 0.0))
            st.session_state[_lkey(lid, "qty")] = float(ol.get("quantity", 1.0))
            st.session_state[_lkey(lid, "unit")] = ol.get("unit", "")
    else:
        st.session_state.line_ids = [0]
        st.session_state.next_lid = 1
        st.session_state[_lkey(0, "desc")] = ""
        st.session_state[_lkey(0, "up")] = 0.0
        st.session_state[_lkey(0, "qty")] = 1.0
        st.session_state[_lkey(0, "unit")] = ""


def _reset_form() -> None:
    """Reset the entire Create-Request form."""
    for f in ("f_requestor", "f_department", "f_title", "f_vendor", "f_vat"):
        if f in st.session_state:
            del st.session_state[f]
    st.session_state.pdf_bytes = None
    st.session_state.pdf_name = ""
    st.session_state.doc_ref = None
    st.session_state.suggested_commodity_group = ""
    st.session_state.total_cost = 0.0
    st.session_state.extracting = False
    st.session_state.submitting = False
    st.session_state.extraction_warnings = []
    _reset_lines()


def _get_lines() -> list[dict]:
    """Collect current order-line values from widget session state."""
    lines = []
    for lid in st.session_state.line_ids:
        up = float(st.session_state.get(_lkey(lid, "up"), 0.0))
        qty = float(st.session_state.get(_lkey(lid, "qty"), 1.0))
        lines.append(
            {
                "description": st.session_state.get(_lkey(lid, "desc"), ""),
                "unit_price": up,
                "quantity": qty,
                "unit": st.session_state.get(_lkey(lid, "unit"), ""),
                "total_price": round(up * qty, 2),
            }
        )
    return lines


def _recalc_total() -> float:
    total = sum(
        float(st.session_state.get(_lkey(lid, "up"), 0.0))
        * float(st.session_state.get(_lkey(lid, "qty"), 1.0))
        for lid in st.session_state.line_ids
    )
    st.session_state.total_cost = round(total, 2)
    return st.session_state.total_cost


# ── Status message bar ─────────────────────────────────────────────────────────
def _render_msg() -> None:
    t = st.session_state.msg_type
    txt = st.session_state.msg_text
    if t == "loading":
        st.info(f"⏳  {txt}")
    elif t == "success":
        st.success(f"✅  {txt}")
    elif t == "error":
        st.error(f"❌  {txt}")


# ── Sidebar ────────────────────────────────────────────────────────────────────
def _render_sidebar() -> None:
    with st.sidebar:
        st.title("📋 Procurement")
        st.divider()
        if st.button("🏠  Home", use_container_width=True):
            clear_msg()
            nav("home")
        if st.button("➕  Create Request", use_container_width=True):
            _reset_form()
            clear_msg()
            nav("create")
        if st.button("📄  Requests Overview", use_container_width=True):
            clear_msg()
            nav("overview")


# ══════════════════════════════════════════════════════════════════════════════
# HOME
# ══════════════════════════════════════════════════════════════════════════════
def _page_home() -> None:
    st.title("Procurement Request System")
    st.write("Welcome. What would you like to do?")
    st.divider()
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("### ➕  Create new request")
        st.write(
            "Fill a new procurement request. "
            "Upload a German vendor PDF to auto-fill fields."
        )
        if st.button("Create new request", type="primary", use_container_width=True):
            _reset_form()
            clear_msg()
            nav("create")
    with c2:
        st.markdown("### 📄  View requests")
        st.write("Browse all existing requests, check status, open detail view.")
        if st.button("View requests", use_container_width=True):
            clear_msg()
            nav("overview")


# ══════════════════════════════════════════════════════════════════════════════
# CREATE REQUEST
# ══════════════════════════════════════════════════════════════════════════════
def _page_create() -> None:
    st.title("Create Procurement Request")
    _render_msg()

    disabled = st.session_state.extracting or st.session_state.submitting

    # ── STEP 1: trigger extraction (runs before widgets) ──────────────────────
    if st.session_state.extracting and st.session_state.pdf_bytes:
        try:
            resp = http.post(
                f"{BACKEND}/extract",
                files={
                    "file": (
                        st.session_state.pdf_name,
                        st.session_state.pdf_bytes,
                        "application/pdf",
                    )
                },
                timeout=30,
            )
            if resp.ok:
                d = resp.json()
                # Autofill text fields
                for key, field in [
                    ("f_vendor", "vendor_name"),
                    ("f_vat", "vat_id"),
                    ("f_department", "department"),
                ]:
                    val = d.get(field, "")
                    if val:
                        st.session_state[key] = val
                st.session_state.suggested_commodity_group = d.get(
                    "suggested_commodity_group", ""
                )
                st.session_state.doc_ref = d.get("doc_ref")
                # Autofill order lines
                if d.get("order_lines"):
                    _reset_lines(d["order_lines"])
                    if d.get("total_cost") is not None:
                        st.session_state.total_cost = float(d["total_cost"])
                    else:
                        _recalc_total()
                st.session_state.extraction_warnings = d.get("warnings", [])
                set_msg(
                    "success",
                    f"Data extracted from '{st.session_state.pdf_name}'. "
                    "Review and correct fields below.",
                )
            else:
                set_msg("error", f"Extraction failed ({resp.status_code}): {resp.text}")
        except Exception as e:
            set_msg("error", f"Cannot reach backend: {e}")
        finally:
            st.session_state.extracting = False
            st.rerun()

    # ── STEP 2: trigger submit ────────────────────────────────────────────────
    if st.session_state.submitting:
        lines = _get_lines()
        payload = {
            "requestor_name": st.session_state.get("f_requestor", ""),
            "department": st.session_state.get("f_department", ""),
            "title": st.session_state.get("f_title", ""),
            "vendor_name": st.session_state.get("f_vendor", ""),
            "vat_id": st.session_state.get("f_vat", ""),
            "suggested_commodity_group": st.session_state.suggested_commodity_group,
            "total_cost": st.session_state.total_cost,
            "doc_ref": st.session_state.doc_ref,
            "order_lines": lines,
        }
        try:
            resp = http.post(f"{BACKEND}/requests", json=payload, timeout=15)
            if resp.ok:
                new_id = resp.json()["id"]
                set_msg("success", "Request submitted successfully!")
                _reset_form()
                nav("detail", new_id)
            else:
                set_msg("error", f"Submit failed ({resp.status_code}): {resp.text}")
        except Exception as e:
            set_msg("error", f"Cannot reach backend: {e}")
        finally:
            st.session_state.submitting = False
            st.rerun()

    # ── Section: Requestor details ────────────────────────────────────────────
    st.subheader("Requestor details")
    c1, c2 = st.columns(2)
    with c1:
        st.text_input("Requestor Name *", key="f_requestor", disabled=disabled)
    with c2:
        st.text_input("Department", key="f_department", disabled=disabled)

    # ── Section: Request details ──────────────────────────────────────────────
    st.subheader("Request details")
    st.text_input("Title / Short Description *", key="f_title", disabled=disabled)

    # ── Section: Vendor details ───────────────────────────────────────────────
    st.subheader("Vendor details")
    c1, c2 = st.columns(2)
    with c1:
        st.text_input("Vendor Name *", key="f_vendor", disabled=disabled)
    with c2:
        st.text_input(
            "VAT ID (Umsatzsteuer-Identifikationsnummer)", key="f_vat", disabled=disabled
        )

    # ── Section: PDF upload ───────────────────────────────────────────────────
    st.subheader("Upload vendor offer (PDF)")
    uploaded = st.file_uploader(
        "Select a PDF",
        type=["pdf"],
        disabled=disabled,
        label_visibility="collapsed",
    )
    if uploaded:
        st.caption(f"Selected file: **{uploaded.name}**")
    elif st.session_state.pdf_name:
        st.caption(f"Previously selected: **{st.session_state.pdf_name}**")

    if st.button(
        "🔍  Extract data",
        disabled=disabled or uploaded is None,
    ):
        st.session_state.pdf_bytes = uploaded.getvalue()
        st.session_state.pdf_name = uploaded.name
        st.session_state.extracting = True
        set_msg("loading", f"Extracting data from '{uploaded.name}'…")
        st.rerun()

    # ── Suggested commodity group (read-only) ─────────────────────────────────
    if st.session_state.suggested_commodity_group:
        st.subheader("Suggested commodity group")
        st.info(f"🏷️  {st.session_state.suggested_commodity_group}", icon=None)

    # ── Extraction warnings ────────────────────────────────────────────────────
    if st.session_state.extraction_warnings:
        st.subheader("Extraction notes")
        for w in st.session_state.extraction_warnings:
            st.warning(f"⚠️  {w}")

    # ── Section: Order Lines ──────────────────────────────────────────────────
    st.subheader("Order Lines *")

    # Column headers
    hcols = st.columns([4, 2, 2, 1.5, 2, 0.6])
    for hc, label in zip(
        hcols, ["Description", "Unit Price (€)", "Quantity", "Unit", "Total (€)", ""]
    ):
        hc.markdown(f"**{label}**")

    to_remove: list[int] = []
    for lid in list(st.session_state.line_ids):
        cols = st.columns([4, 2, 2, 1.5, 2, 0.6])
        with cols[0]:
            st.text_input(
                "", key=_lkey(lid, "desc"), label_visibility="collapsed", disabled=disabled
            )
        with cols[1]:
            st.number_input(
                "",
                key=_lkey(lid, "up"),
                min_value=0.0,
                step=0.01,
                format="%.2f",
                label_visibility="collapsed",
                disabled=disabled,
            )
        with cols[2]:
            st.number_input(
                "",
                key=_lkey(lid, "qty"),
                min_value=0.0,
                step=1.0,
                format="%.2f",
                label_visibility="collapsed",
                disabled=disabled,
            )
        with cols[3]:
            st.text_input(
                "", key=_lkey(lid, "unit"), label_visibility="collapsed", disabled=disabled
            )
        with cols[4]:
            up = float(st.session_state.get(_lkey(lid, "up"), 0.0))
            qty = float(st.session_state.get(_lkey(lid, "qty"), 1.0))
            st.text_input(
                f"tp_{lid}",
                value=f"{up * qty:.2f}",
                label_visibility="collapsed",
                disabled=True,
            )
        with cols[5]:
            if not disabled and st.button("✕", key=f"ol_rm_{lid}", help="Remove line"):
                to_remove.append(lid)

    if to_remove:
        for lid in to_remove:
            st.session_state.line_ids.remove(lid)
            _clear_line_keys(lid)
        _recalc_total()
        st.rerun()

    if not disabled:
        if st.button("➕  Add order line"):
            new_lid = st.session_state.next_lid
            st.session_state.line_ids.append(new_lid)
            st.session_state.next_lid += 1
            st.session_state[_lkey(new_lid, "desc")] = ""
            st.session_state[_lkey(new_lid, "up")] = 0.0
            st.session_state[_lkey(new_lid, "qty")] = 1.0
            st.session_state[_lkey(new_lid, "unit")] = ""
            _recalc_total()
            st.rerun()

    total = _recalc_total()
    st.markdown(f"### Total Cost: € {total:.2f}")

    st.divider()

    # ── Validation ────────────────────────────────────────────────────────────
    def _validate() -> list[str]:
        errs: list[str] = []
        if not st.session_state.get("f_requestor", "").strip():
            errs.append("Requestor Name is required.")
        if not st.session_state.get("f_title", "").strip():
            errs.append("Title / Short Description is required.")
        if not st.session_state.get("f_vendor", "").strip():
            errs.append("Vendor Name is required.")
        lines = _get_lines()
        if not lines:
            errs.append("At least one order line is required.")
        for i, ln in enumerate(lines, 1):
            if not ln["description"].strip():
                errs.append(f"Order line {i}: Description is required.")
            if ln["unit_price"] < 0:
                errs.append(f"Order line {i}: Unit Price must be ≥ 0.")
            if ln["quantity"] < 0:
                errs.append(f"Order line {i}: Quantity must be ≥ 0.")
        if st.session_state.total_cost <= 0:
            errs.append("Total Cost must be > 0 (add at least one priced line).")
        return errs

    # ── Submit ────────────────────────────────────────────────────────────────
    if st.button("🚀  Submit request", type="primary", disabled=disabled):
        errs = _validate()
        if errs:
            for e in errs:
                st.error(e)
        else:
            st.session_state.submitting = True
            set_msg("loading", "Submitting request…")
            st.rerun()


# ══════════════════════════════════════════════════════════════════════════════
# REQUESTS OVERVIEW
# ══════════════════════════════════════════════════════════════════════════════
def _page_overview() -> None:
    st.title("Requests Overview")
    _render_msg()

    with st.spinner("Loading requests…"):
        try:
            resp = http.get(f"{BACKEND}/requests", timeout=10)
        except Exception as e:
            st.error(f"Cannot reach backend: {e}")
            return

    if not resp.ok:
        st.error(f"Failed to load requests ({resp.status_code}): {resp.text}")
        return

    data = resp.json()
    if not data:
        st.info("No requests yet. Create one!")
        return

    # Status filter
    all_statuses = sorted({req.get("status", "") for req in data if req.get("status")})
    filter_options = ["All"] + all_statuses
    selected = st.selectbox("Filter by status", filter_options, index=0)
    if selected != "All":
        data = [r for r in data if r.get("status") == selected]

    if not data:
        st.info(f"No requests with status '{selected}'.")
        return

    # Header row
    hcols = st.columns([1.5, 3, 2, 1.8, 2, 1.8, 1.2])
    for hc, lbl in zip(hcols, ["ID", "Title", "Vendor", "Total (€)", "Department", "Status", ""]):
        hc.markdown(f"**{lbl}**")
    st.divider()

    for req in data:
        cols = st.columns([1.5, 3, 2, 1.8, 2, 1.8, 1.2])
        cols[0].write(f"`{req['id'][:8]}…`")
        cols[1].write(req.get("title", "—"))
        cols[2].write(req.get("vendor_name", "—"))
        cols[3].write(f"{req.get('total_cost', 0):.2f}")
        cols[4].write(req.get("department", "—"))
        s = req.get("status", "—")
        cols[5].write(f"{_status_icon(s)} {s}")
        if cols[6].button("Open →", key=f"ov_{req['id']}"):
            clear_msg()
            nav("detail", req["id"])


# ══════════════════════════════════════════════════════════════════════════════
# REQUEST DETAIL
# ══════════════════════════════════════════════════════════════════════════════
def _page_detail() -> None:
    st.title("Request Detail")
    _render_msg()

    req_id = st.session_state.req_id
    if not req_id:
        st.warning("No request selected.")
        return

    with st.spinner("Loading request…"):
        try:
            resp = http.get(f"{BACKEND}/requests/{req_id}", timeout=10)
        except Exception as e:
            st.error(f"Cannot reach backend: {e}")
            return

    if not resp.ok:
        st.error(f"Cannot load request ({resp.status_code}): {resp.text}")
        return

    req = resp.json()

    # ── Header info ───────────────────────────────────────────────────────────
    c1, c2 = st.columns(2)
    with c1:
        st.markdown(f"**Request ID:** `{req['id']}`")
        st.markdown(f"**Requestor:** {req.get('requestor_name', '—')}")
        st.markdown(f"**Department:** {req.get('department', '—') or '—'}")
        st.markdown(f"**Title:** {req.get('title', '—')}")
    with c2:
        st.markdown(f"**Vendor:** {req.get('vendor_name', '—')}")
        st.markdown(f"**VAT ID:** {req.get('vat_id', '—') or '—'}")
        st.markdown(f"**Total Cost:** € {req.get('total_cost', 0):.2f}")
        if req.get("suggested_commodity_group"):
            st.markdown(f"**Commodity Group:** 🏷️ {req['suggested_commodity_group']}")
        if req.get("doc_ref"):
            st.markdown(f"**Source document:** 📄 {req['doc_ref']}")

    # ── Order Lines ───────────────────────────────────────────────────────────
    st.subheader("Order Lines")
    order_lines = req.get("order_lines", [])
    if order_lines:
        hcols = st.columns([4, 2, 2, 1.5, 2])
        for hc, lbl in zip(hcols, ["Description", "Unit Price (€)", "Quantity", "Unit", "Total (€)"]):
            hc.markdown(f"**{lbl}**")
        for ol in order_lines:
            cols = st.columns([4, 2, 2, 1.5, 2])
            cols[0].write(ol.get("description", ""))
            cols[1].write(f"{ol.get('unit_price', 0):.2f}")
            cols[2].write(f"{ol.get('quantity', 0):.2f}")
            cols[3].write(ol.get("unit", ""))
            cols[4].write(f"{ol.get('total_price', 0):.2f}")
    else:
        st.write("No order lines.")

    st.divider()

    # ── Status management ─────────────────────────────────────────────────────
    st.subheader("Status")
    current = req.get("status", "Open")
    status_options = ["Open", "In Progress", "Closed"]

    c1, c2 = st.columns([3, 1])
    with c1:
        new_status = st.selectbox(
            f"Current: {_status_icon(current)} {current}",
            options=status_options,
            index=status_options.index(current),
            key="det_status_sel",
        )
    with c2:
        st.write("")
        st.write("")
        update_clicked = st.button("Update status", type="primary", key="det_update_btn")

    if update_clicked:
        if new_status == current:
            st.warning("Status is already set to that value.")
        else:
            with st.spinner("Updating status…"):
                try:
                    r = http.post(
                        f"{BACKEND}/requests/{req_id}/status",
                        json={"status": new_status},
                        timeout=10,
                    )
                    if r.ok:
                        set_msg("success", f"Status updated to '{new_status}'.")
                    else:
                        set_msg("error", f"Update failed ({r.status_code}): {r.text}")
                except Exception as e:
                    set_msg("error", f"Cannot reach backend: {e}")
            st.rerun()

    # ── Status History ────────────────────────────────────────────────────────
    st.subheader("Status History")
    history = req.get("status_history", [])
    if history:
        for entry in history:
            st.markdown(
                f"- `{_fmt_ts(entry.get('timestamp', ''))}` — "
                f"{_status_icon(entry.get('status', ''))} **{entry.get('status', '—')}**"
            )
    else:
        st.write("No history.")

    st.divider()
    if st.button("← Back to Overview"):
        clear_msg()
        nav("overview")


# ══════════════════════════════════════════════════════════════════════════════
# ROUTER
# ══════════════════════════════════════════════════════════════════════════════
_render_sidebar()

_PAGE_MAP = {
    "home": _page_home,
    "create": _page_create,
    "overview": _page_overview,
    "detail": _page_detail,
}
_PAGE_MAP.get(st.session_state.page, _page_home)()
