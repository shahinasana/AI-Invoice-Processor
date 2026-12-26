import json

import frappe
from frappe import _
from frappe.utils import flt, getdate, sbool
from frappe.utils.file_manager import get_file

from ai_invoice_processor.services.invoice_extractor import compute_pdf_hash
from ai_invoice_processor.services.invoice_processor import process_invoice


# ===========================================================================
# GRAND TOTAL CONSISTENCY
# ===========================================================================

def _computed_grand_total(doc, meta):
    """Compute expected grand total from items + taxes.

    - Item amount: prefer stored `amount`; fall back to qty * rate.
    - Tax amount:  prefer stored `amount`; fall back to items_total * rate / 100.
    """
    items_total = 0.0
    for row in (doc.get("items") or []):
        amt = flt(row.get("amount"))
        if not amt:
            amt = flt(row.get("quantity")) * flt(row.get("rate"))
        items_total += amt

    taxes_total = 0.0
    for row in (doc.get("taxes") or []):
        amt = flt(row.get("amount"))
        if not amt:
            rate = flt(row.get("rate"))
            if rate:
                amt = items_total * rate / 100.0
        taxes_total += amt

    return items_total + taxes_total


def _grand_total_state(doc, meta, tolerance=1.00):
    """Return (stored, computed, mismatch_bool) for grand_total.

    Tolerance of ₹1 allows normal round-off to the nearest rupee.
    """
    stored = flt(doc.get("grand_total"))
    items = doc.get("items") or []
    if stored <= 0 or not items:
        return stored, 0.0, False  # missing_grand_total / missing_items handle these

    computed = _computed_grand_total(doc, meta)
    if computed <= 0:
        return stored, 0.0, False

    return stored, computed, abs(stored - computed) > tolerance


# ===========================================================================
# VALIDATION REFRESH
# ===========================================================================

def _basic_validation(doc, meta):
    """Authoritative validator for the readiness gate. Re-checks exactly the
    fields/values PI creation needs so that once the user maps items or
    selects a supplier, validation_status flips back to Valid."""
    errors = []

    for field, label in (
        ("supplier", _("Supplier")),
        ("supplier_invoice_no", _("Supplier Invoice Number")),
        ("invoice_date", _("Invoice Date")),
        ("currency", _("Currency")),
    ):
        if meta.has_field(field) and not doc.get(field):
            errors.append(_("{0} is missing").format(label))

    items = doc.get("items") or []
    if not items:
        errors.append(_("No invoice items were extracted"))
    else:
        for row in items:
            if not (row.get("matched_item") or row.get("item_code")):
                errors.append(_("Row {0}: item is not matched").format(row.idx))
            if row.get("quantity") is None or flt(row.get("quantity")) <= 0:
                errors.append(_("Row {0}: quantity is missing or invalid").format(row.idx))
            if row.get("rate") is None or row.get("rate") == "":
                errors.append(_("Row {0}: rate is missing").format(row.idx))

        # --- Grand total consistency ---
        stored, computed, mismatch = _grand_total_state(doc, meta)
        if mismatch:
            errors.append(
                _("Grand total {0} does not match items + taxes {1}").format(
                    "{:,.2f}".format(stored),
                    "{:,.2f}".format(computed),
                )
            )

    status = "Valid" if not errors else "Invalid"
    return status, "\n".join(errors), ""


def _try_real_validator(doc):
    """Probe common validator entry points. Returns (status, errors, warnings)
    or None when nothing is callable."""
    for import_path, func_name in (
        ("ai_invoice_processor.services.validator", "validate_invoice"),
        ("ai_invoice_processor.services.invoice_processor", "validate_invoice"),
        ("ai_invoice_processor.services.invoice_processor", "validate_invoice_data"),
    ):
        try:
            mod = __import__(import_path, fromlist=[func_name])
            validator = getattr(mod, func_name, None)
            if validator is None:
                continue

            result = validator(doc) or {}

            if isinstance(result, dict):
                status = result.get("status") or result.get("validation_status")
                errors = result.get("errors") or result.get("validation_errors") or ""
                warnings = result.get("warnings") or result.get("validation_warnings") or ""
                if status is not None:
                    return status, errors, warnings

            elif isinstance(result, tuple) and len(result) >= 2:
                status = "Valid" if result[0] else "Invalid"
                errors = result[1] or ""
                warnings = result[2] if len(result) > 2 else ""
                return status, errors, warnings

        except Exception:
            continue

    return None


def _refresh_validation_status(doc_name):
    """Re-run validation for one Extracted Invoice and persist the result."""
    if not frappe.db.exists("Extracted Invoice", doc_name):
        return

    doc = frappe.get_doc("Extracted Invoice", doc_name)
    meta = frappe.get_meta("Extracted Invoice")
    if not meta.has_field("validation_status"):
        return

    prev_status = (doc.get("validation_status") or "").strip()
    prev_errors = (doc.get("validation_errors") or "").strip()

    status, errors, warnings = _basic_validation(doc, meta)

    real_status = None
    real_errors = ""
    real_warnings = ""
    real = _try_real_validator(doc)
    if real:
        r_status, r_errors, r_warnings = real
        real_status = str(r_status).strip() if r_status else ""
        if isinstance(r_errors, (list, tuple)):
            r_errors = "\n".join(str(e) for e in r_errors if e)
        if isinstance(r_warnings, (list, tuple)):
            r_warnings = "\n".join(str(w) for w in r_warnings if w)
        real_errors = str(r_errors or "").strip()
        real_warnings = str(r_warnings or "").strip()

    if real_warnings:
        warnings = (warnings + "\n" + real_warnings).strip() if warnings else real_warnings

    if status == "Invalid" and real_errors:
        errors = (errors + "\n" + real_errors).strip() if errors else real_errors

    status_norm = (str(status) if status else "").strip()
    if status_norm.lower() in ("valid", "ok", "passed", "success"):
        status_norm = "Valid"
    elif status_norm.lower() in ("invalid", "failed", "error"):
        status_norm = "Invalid"

    if prev_status == "Valid" and status_norm == "Invalid" and not errors:
        status_norm = "Valid"

    updates = {}
    if (doc.get("validation_status") or "") != status_norm:
        updates["validation_status"] = status_norm
    if (doc.get("validation_errors") or "") != errors:
        updates["validation_errors"] = errors
    if (
        meta.has_field("validation_warnings")
        and (doc.get("validation_warnings") or "") != warnings
    ):
        updates["validation_warnings"] = warnings

    if updates:
        try:
            frappe.db.set_value(
                "Extracted Invoice", doc_name, updates, update_modified=False
            )
            frappe.clear_document_cache("Extracted Invoice", doc_name)
        except Exception:
            frappe.log_error(
                frappe.get_traceback(),
                f"Could not save validation status for {doc_name}",
            )


# ===========================================================================
# REVIEW FLAG REFRESH
# ===========================================================================

def _compute_needs_review(doc, meta):
    if meta.has_field("supplier") and not doc.get("supplier"):
        return True
    if meta.has_field("processing_status") and doc.get("processing_status") != "Completed":
        return True
    if meta.has_field("validation_status") and doc.get("validation_status") != "Valid":
        return True
    if meta.has_field("duplicate_status") and doc.get("duplicate_status") == "Duplicate":
        return True

    items = doc.get("items") or []
    if not items:
        return True
    for row in items:
        if not (row.get("matched_item") or row.get("item_code")):
            return True
        if row.get("quantity") is None or flt(row.get("quantity")) <= 0:
            return True
        if row.get("rate") is None or row.get("rate") == "":
            return True

    return False


def _refresh_review_flag(doc_name):
    if not frappe.db.exists("Extracted Invoice", doc_name):
        return

    meta = frappe.get_meta("Extracted Invoice")
    if not meta.has_field("review_required"):
        return

    doc = frappe.get_doc("Extracted Invoice", doc_name)
    if not doc.get("review_required"):
        return

    if _compute_needs_review(doc, meta):
        return

    try:
        frappe.db.set_value(
            "Extracted Invoice", doc_name, "review_required", 0, update_modified=False
        )
        frappe.clear_document_cache("Extracted Invoice", doc_name)
    except Exception:
        frappe.log_error(
            frappe.get_traceback(),
            f"Could not clear review_required for {doc_name}",
        )


@frappe.whitelist()
def mark_reviewed(doc_name):
    if not doc_name:
        frappe.throw(_("Extracted Invoice name is required."))

    doc = frappe.get_doc("Extracted Invoice", doc_name)
    doc.check_permission("write")

    frappe.db.set_value(
        "Extracted Invoice", doc_name, "review_required", 0, update_modified=False
    )
    frappe.clear_document_cache("Extracted Invoice", doc_name)

    return get_invoice_readiness(doc_name)


# ===========================================================================
# GRAND TOTAL RECALCULATION
# ===========================================================================

@frappe.whitelist()
def recalculate_grand_total(doc_name):
    """Set grand_total to items + taxes computed value. User-initiated
    reconciliation from a form button — never called automatically."""
    if not doc_name:
        frappe.throw(_("Extracted Invoice name is required."))

    doc = frappe.get_doc("Extracted Invoice", doc_name)
    doc.check_permission("write")
    meta = frappe.get_meta("Extracted Invoice")

    items = doc.get("items") or []
    if not items:
        frappe.throw(_("Cannot compute grand total — no items on this invoice."))

    computed = _computed_grand_total(doc, meta)
    if computed <= 0:
        frappe.throw(_("Cannot compute grand total — items or taxes are empty."))

    frappe.db.set_value(
        "Extracted Invoice", doc_name, "grand_total", computed, update_modified=False
    )
    frappe.clear_document_cache("Extracted Invoice", doc_name)

    _refresh_validation_status(doc_name)
    _refresh_review_flag(doc_name)
    return get_invoice_readiness(doc_name)


# ===========================================================================
# HOOKS AND MANUAL REFRESH
# ===========================================================================

def refresh_validation_on_update(doc, method=None):
    try:
        _refresh_validation_status(doc.name)
        _refresh_review_flag(doc.name)
    except Exception:
        frappe.log_error(
            frappe.get_traceback(),
            f"refresh_validation_on_update failed for {doc.name}",
        )


@frappe.whitelist()
def refresh_statuses(doc_name):
    if not doc_name:
        frappe.throw(_("Extracted Invoice name is required."))

    from ai_invoice_processor.services.duplicate_checker import (
        refresh_duplicate_status as _refresh_dup,
    )

    _refresh_validation_status(doc_name)
    _refresh_dup(doc_name)
    _refresh_review_flag(doc_name)
    return get_invoice_readiness(doc_name)


@frappe.whitelist()
def debug_validation(doc_name):
    if not doc_name or not frappe.db.exists("Extracted Invoice", doc_name):
        frappe.throw(_("Extracted Invoice not found."))

    doc = frappe.get_doc("Extracted Invoice", doc_name)
    meta = frappe.get_meta("Extracted Invoice")

    basic_status, basic_errors, basic_warnings = _basic_validation(doc, meta)
    stored, computed, mismatch = _grand_total_state(doc, meta)
    real = _try_real_validator(doc)

    return {
        "doc_name": doc_name,
        "current": {
            "validation_status": doc.get("validation_status"),
            "validation_errors": doc.get("validation_errors"),
            "grand_total": doc.get("grand_total"),
        },
        "basic_validation": {
            "status": basic_status,
            "errors": basic_errors,
            "warnings": basic_warnings,
        },
        "grand_total_check": {
            "stored": flt(stored),
            "computed": flt(computed),
            "mismatch": mismatch,
        },
        "real_validator": (
            {
                "available": True,
                "status": str(real[0]) if real[0] else None,
                "errors": str(real[1])[:2000] if real[1] else "",
                "warnings": str(real[2])[:2000] if real[2] else "",
            }
            if real is not None
            else {"available": False}
        ),
    }


# ===========================================================================
# EXISTING HELPERS
# ===========================================================================

def _resolve_company_for_doc(doc):
    if getattr(doc, "company", None):
        return doc.company
    return (
        frappe.defaults.get_user_default("Company")
        or frappe.db.get_single_value("Global Defaults", "default_company")
        or (
            frappe.db.get_value(
                "Party Account",
                {"parenttype": "Supplier", "parent": doc.supplier},
                "company",
            )
            if getattr(doc, "supplier", None)
            else None
        )
    )


def _get_pdf_bytes_from_doc(doc):
    file_url = (
        getattr(doc, "pdf_attachment", None)
        or getattr(doc, "invoice_pdf", None)
        or getattr(doc, "attached_file", None)
        or getattr(doc, "pdf_file", None)
    )
    file_doc = None

    if file_url:
        file_doc = frappe.db.get_value(
            "File",
            {"file_url": file_url, "attached_to_doctype": doc.doctype, "attached_to_name": doc.name},
            "name",
        ) or frappe.db.get_value("File", {"file_url": file_url}, "name")
    else:
        file_doc = frappe.db.get_value(
            "File",
            {"attached_to_doctype": doc.doctype, "attached_to_name": doc.name},
            "name",
            order_by="creation desc",
        )

    if not file_doc:
        frappe.throw(_("Attach a PDF to {0} before processing.").format(doc.name))

    fdoc = frappe.get_doc("File", file_doc)
    content = fdoc.get_content()
    if isinstance(content, str):
        content = content.encode("utf-8")
    if not content:
        _, content = get_file(fdoc.file_url)
    return content


def _find_existing_hash_matches(pdf_hash, exclude_name=None):
    meta = frappe.get_meta("Extracted Invoice")
    if not pdf_hash or not meta.has_field("pdf_hash"):
        return []

    filters = {"pdf_hash": pdf_hash}
    if exclude_name:
        filters["name"] = ["!=", exclude_name]

    return frappe.get_all(
        "Extracted Invoice",
        filters=filters,
        fields=["name", "supplier_invoice_no", "duplicate_status", "creation"],
        order_by="creation asc",
    )


def _populate_ai_invoice_doc(target_doc, invoice_result, pdf_hash=None, batch_id=None):
    meta = frappe.get_meta("Extracted Invoice")
    inv = invoice_result.get("invoice_data") or {}
    matching = invoice_result.get("matching") or {}
    validation = invoice_result.get("validation") or {}

    supplier_info = matching.get("supplier") or {}
    raw_supplier_name = (
        inv.get("supplier_name")
        or inv.get("supplier")
        or matching.get("supplier_name")
        or (supplier_info if isinstance(supplier_info, str) else supplier_info.get("supplier"))
    )
    supplier_matched = bool(invoice_result.get("supplier_matched"))
    if isinstance(supplier_info, str):
        candidate_supplier = supplier_info
    else:
        candidate_supplier = supplier_info.get("supplier") if supplier_matched else None

    matched_supplier = (
        candidate_supplier
        if candidate_supplier and frappe.db.exists("Supplier", candidate_supplier)
        else None
    )

    field_values = {
        "supplier": matched_supplier,
        "supplier_name": raw_supplier_name,
        "supplier_invoice_no": inv.get("supplier_invoice_no"),
        "invoice_date": inv.get("invoice_date"),
        "due_date": inv.get("due_date"),
        "currency": inv.get("currency"),
        "grand_total": flt(inv.get("grand_total")),
        "processing_status": "Completed" if invoice_result.get("success") else "Failed",
        "validation_status": "Valid" if validation.get("valid") else "Invalid",
        "duplicate_status": invoice_result.get("duplicate_status") or "Not Checked",
        "review_required": 1 if invoice_result.get("requires_review", True) else 0,
        "extracted_data": json.dumps(inv, default=str),
        "pdf_hash": pdf_hash,
        "batch_id": batch_id,
        "source_pages": ", ".join(str(p) for p in (inv.get("source_pages") or [])),
    }

    for fieldname, value in field_values.items():
        if value is not None and meta.has_field(fieldname):
            setattr(target_doc, fieldname, value)

    if meta.has_field("supplier") and not matched_supplier:
        target_doc.supplier = None
        supplier_err = invoice_result.get("supplier_error")
        if supplier_err and meta.has_field("validation_errors"):
            existing_errors = (target_doc.get("validation_errors") or "").strip()
            if supplier_err not in existing_errors:
                target_doc.validation_errors = (
                    f"{existing_errors}\n{supplier_err}".strip()
                    if existing_errors
                    else supplier_err
                )
        if meta.has_field("review_required"):
            target_doc.review_required = 1
        _apply_supplier_or_record_error(target_doc, raw_supplier_name)

    if meta.has_field("items"):
        target_doc.set("items", [])
        matched_items = matching.get("items") or []
        for idx, item in enumerate(inv.get("items") or []):
            row = {
                "item_name": item.get("item_name"),
                "description": item.get("description") or item.get("item_name"),
                "quantity": flt(item.get("quantity")),
                "uom": item.get("uom"),
                "rate": flt(item.get("rate")),
                "amount": flt(item.get("amount")),
                "discount_percentage": flt(item.get("discount_percentage")),
            }
            if idx < len(matched_items) and isinstance(matched_items[idx], dict):
                match_info = matched_items[idx].get("match") or {}
                if match_info.get("status") == "matched" and match_info.get("item_code"):
                    row["matched_item"] = match_info.get("item_code")
            target_doc.append("items", row)

    if meta.has_field("taxes"):
        target_doc.set("taxes", [])
        for tax in inv.get("taxes") or []:
            target_doc.append(
                "taxes",
                {
                    "description": tax.get("description"),
                    "rate": flt(tax.get("rate")),
                    "amount": flt(tax.get("amount")),
                },
            )


@frappe.whitelist()
def get_batch_siblings(doc_name):
    if not doc_name:
        return {"batch_id": None, "siblings": []}

    meta = frappe.get_meta("Extracted Invoice")
    has_upload_batch = meta.has_field("upload_batch")
    has_batch_id = meta.has_field("batch_id")

    fields = ["name", "creation"]
    for candidate in ("supplier_invoice_no", "supplier_name", "duplicate_status", "grand_total", "purchase_invoice"):
        if meta.has_field(candidate):
            fields.append(candidate)
    if has_upload_batch:
        fields.append("upload_batch")
    if has_batch_id:
        fields.append("batch_id")

    if frappe.db.exists("Invoice Upload", doc_name):
        batch_id = doc_name
        filters = {"upload_batch": batch_id} if has_upload_batch else {"name": "__none__"}
        rows = frappe.get_all("Extracted Invoice", filters=filters, fields=fields, order_by="creation asc")
        return {"batch_id": batch_id, "siblings": rows}

    doc = frappe.get_doc("Extracted Invoice", doc_name)
    batch_id = (getattr(doc, "upload_batch", None) if has_upload_batch else None) or (
        getattr(doc, "batch_id", None) if has_batch_id else None
    )
    if not batch_id:
        return {"batch_id": None, "siblings": []}

    if has_upload_batch and getattr(doc, "upload_batch", None):
        filters = {"upload_batch": doc.upload_batch, "name": ["!=", doc.name]}
    elif has_batch_id and getattr(doc, "batch_id", None):
        filters = {"batch_id": doc.batch_id, "name": ["!=", doc.name]}
    else:
        return {"batch_id": batch_id, "siblings": []}

    rows = frappe.get_all("Extracted Invoice", filters=filters, fields=fields, order_by="creation asc")
    return {"batch_id": batch_id, "siblings": rows}


# ===========================================================================
# READINESS
# ===========================================================================

@frappe.whitelist()
def get_invoice_readiness(doc_name):
    if not doc_name:
        frappe.throw(_("Extracted Invoice name is required."))

    from ai_invoice_processor.services.duplicate_checker import (
        refresh_duplicate_status as _refresh_dup
    )

    _refresh_dup(doc_name)
    _refresh_validation_status(doc_name)
    _refresh_review_flag(doc_name)

    doc = frappe.get_doc("Extracted Invoice", doc_name)
    doc.check_permission("read")
    meta = frappe.get_meta("Extracted Invoice")

    blockers = []
    warnings = []

    def add_blocker(code, label, **extra):
        blockers.append({"code": code, "label": label, **extra})

    existing_pi = doc.get("purchase_invoice")
    duplicate_status = doc.get("duplicate_status")
    upload_batch = doc.get("upload_batch")

    # 1. Company
    company = doc.get("company") if meta.has_field("company") else None
    if not company and upload_batch and frappe.db.exists("Invoice Upload", upload_batch):
        company = frappe.db.get_value("Invoice Upload", upload_batch, "company")
    if not company:
        company = frappe.defaults.get_global_default("company")
    if not company:
        add_blocker("missing_company", _("Company is missing"))

    # 2. Processing status
    if doc.get("processing_status") != "Completed":
        add_blocker("processing_incomplete", _("Invoice extraction is not completed"))

    # 3. Required invoice information
    required_fields = [
        ("supplier", _("Supplier")),
        ("supplier_invoice_no", _("Supplier Invoice Number")),
        ("invoice_date", _("Invoice Date")),
        ("currency", _("Currency")),
        ("grand_total", _("Grand Total")),
    ]
    for fieldname, label in required_fields:
        value = doc.get(fieldname)
        if fieldname == "grand_total" and (value is None or value == "" or value == 0):
            try:
                value = json.loads(doc.get("extracted_data") or "{}").get("grand_total")
            except Exception:
                value = None
        if value is None or str(value).strip() == "":
            add_blocker("missing_" + fieldname, _("{0} is missing").format(label))

    # 4. Validation status and errors
    if doc.get("validation_status") != "Valid":
        add_blocker("validation_not_valid", _("Invoice validation failed"))

    validation_errors = doc.get("validation_errors")
    if validation_errors:
        add_blocker(
            "validation_errors",
            _("Validation errors: {0}").format(str(validation_errors))
        )

    validation_warnings = doc.get("validation_warnings")
    if validation_warnings:
        warnings.append({"code": "validation_warnings", "label": str(validation_warnings)})

    # 4a. Grand total consistency (also covered by validation_errors above;
    #     surfaced separately so the UI can offer a recalculate action)
    stored_gt, computed_gt, gt_mismatch = _grand_total_state(doc, meta)
    if gt_mismatch:
        add_blocker(
            "grand_total_mismatch",
            _("Grand total ({0}) does not match items + taxes ({1})").format(
                "{:,.2f}".format(stored_gt), "{:,.2f}".format(computed_gt)
            ),
            stored=flt(stored_gt),
            computed=flt(computed_gt),
        )

    # 5. Duplicate check
    if duplicate_status == "Duplicate":
        add_blocker(
            "duplicate_invoice",
            _("Duplicate invoice detected. Resolve before proceeding.")
        )
    elif duplicate_status != "Unique":
        add_blocker("duplicate_not_checked", _("Duplicate verification is pending."))

    # 6. Manual review
    review_required = bool(doc.get("review_required"))
    if review_required:
        add_blocker("manual_review", _("Manual review is required"))

    # 7. Item matching and required item values
    unmatched_items = []
    invalid_items = []
    items = doc.get("items") or []
    if not items:
        add_blocker("missing_items", _("No invoice items were extracted"))

    for row in items:
        description = (
            row.get("item_name")
            or row.get("description")
            or _("Row {0}").format(row.idx)
        )
        matched = row.get("matched_item") or row.get("item_code")
        item_info = {
            "row_name": row.name,
            "idx": row.idx,
            "description": description,
            "qty": row.get("quantity"),
            "rate": row.get("rate"),
        }
        if not matched:
            unmatched_items.append(item_info)
        if row.get("quantity") is None or flt(row.get("quantity")) <= 0:
            invalid_items.append({**item_info, "problem": _("Quantity is missing or invalid")})
        if row.get("rate") is None or row.get("rate") == "":
            invalid_items.append({**item_info, "problem": _("Rate is missing")})

    if unmatched_items:
        add_blocker(
            "unmatched_items",
            _("{0} item(s) are not matched with ERPNext Items").format(len(unmatched_items)),
            rows=unmatched_items
        )
    if invalid_items:
        add_blocker(
            "invalid_items",
            _("{0} item row(s) have missing or invalid values").format(len(invalid_items)),
            rows=invalid_items
        )

    # 8. Tax warnings
    for row in doc.get("taxes") or []:
        if not (row.get("description") or "").strip():
            warnings.append({
                "code": "tax_description",
                "label": _("Tax row {0} has no description").format(row.idx)
            })

    # 9. Final readiness
    if existing_pi:
        state = "pi_created"
        label = _("PI Created")
    elif blockers:
        state = "blocked"
        label = _("Needs Attention")
    else:
        state = "ready"
        label = _("Ready for Draft PI")

    return {
        "name": doc.name,
        "company": company,
        "upload_batch": upload_batch,
        "supplier": doc.get("supplier"),
        "supplier_invoice_no": doc.get("supplier_invoice_no"),
        "invoice_date": doc.get("invoice_date"),
        "currency": doc.get("currency"),
        "grand_total": doc.get("grand_total"),
        "computed_grand_total": flt(computed_gt),
        "grand_total_mismatch": gt_mismatch,
        "processing_status": doc.get("processing_status"),
        "validation_status": doc.get("validation_status"),
        "duplicate_status": duplicate_status,
        "review_required": review_required,
        "purchase_invoice": existing_pi,
        "state": state,
        "label": label,
        "can_create_pi": bool(not existing_pi and not blockers),
        "blockers": blockers,
        "warnings": warnings,
        "unmatched_items": unmatched_items,
        "invalid_items": invalid_items,
    }


# ===========================================================================
# BATCH REVIEW QUEUE
# ===========================================================================

@frappe.whitelist()
def get_batch_review_queue(upload_batch=None, state_filter=None):
    meta = frappe.get_meta("Extracted Invoice")
    filters = {}
    if upload_batch and meta.has_field("upload_batch"):
        filters["upload_batch"] = upload_batch

    names = frappe.get_all(
        "Extracted Invoice",
        filters=filters,
        pluck="name",
        order_by="creation desc",
        limit_page_length=100,
    )

    items = []
    summary = {"total": 0, "blocked": 0, "ready": 0, "pi_created": 0}
    for name in names:
        info = get_invoice_readiness(name)
        summary["total"] += 1
        summary[info["state"]] = summary.get(info["state"], 0) + 1
        if state_filter and state_filter != "all" and info["state"] != state_filter:
            continue
        items.append(info)

    return {"summary": summary, "invoices": items}


# ===========================================================================
# ITEM MAPPING
# ===========================================================================

@frappe.whitelist()
def map_invoice_item(doc_name, row_name, item_code):
    if not doc_name or not row_name or not item_code:
        frappe.throw(_("Document name, row name, and item code are required."))

    if not frappe.db.exists("Item", item_code):
        frappe.throw(_("Item {0} does not exist.").format(item_code))

    doc = frappe.get_doc("Extracted Invoice", doc_name)
    doc.check_permission("write")

    target_row = next((r for r in (doc.get("items") or []) if r.name == row_name), None)
    if not target_row:
        frappe.throw(_("Item row {0} not found on {1}.").format(row_name, doc_name))

    item_meta = frappe.db.get_value("Item", item_code, ["item_name", "stock_uom"], as_dict=True) or {}
    target_row.matched_item = item_code
    if hasattr(target_row, "match_status"):
        target_row.match_status = "Matched"
    if hasattr(target_row, "item_name") and item_meta.get("item_name"):
        target_row.item_name = item_meta["item_name"]
    if hasattr(target_row, "uom") and item_meta.get("stock_uom") and not target_row.get("uom"):
        target_row.uom = item_meta["stock_uom"]

    doc.save()  # triggers on_update → validation + review flag refresh
    return get_invoice_readiness(doc.name)


# ===========================================================================
# AUTO DRAFT PI + CREATE PURCHASE INVOICE
# ===========================================================================

@frappe.whitelist()
def _should_auto_create_draft_pi(inv_doc, inv_result):
    meta = frappe.get_meta("Extracted Invoice")
    if meta.has_field("purchase_invoice") and inv_doc.get("purchase_invoice"):
        return False
    if meta.has_field("supplier") and not inv_doc.get("supplier"):
        return False
    if not inv_result.get("supplier_matched"):
        return False
    if not inv_result.get("ready_for_processing"):
        return False
    if inv_result.get("requires_review"):
        return False
    if (inv_result.get("duplicate_status") or "Not Checked") != "Unique":
        return False
    if meta.has_field("validation_errors") and (inv_doc.get("validation_errors") or "").strip():
        return False

    matching = inv_result.get("matching") or {}
    if matching.get("all_matched") is False:
        return False

    for row in (inv_doc.get("items") or []):
        if not row.get("matched_item"):
            return False

    readiness = get_invoice_readiness(inv_doc.name)
    return not readiness.get("blockers")


@frappe.whitelist()
def create_purchase_invoice(doc_name, allow_duplicate_override=False):
    if not doc_name:
        frappe.throw(_("Extracted Invoice name is required."))

    from ai_invoice_processor.services.duplicate_checker import (
        refresh_duplicate_status as _refresh_dup,
        assert_not_duplicate as _assert_not_dup,
    )

    _refresh_dup(doc_name)
    _refresh_validation_status(doc_name)
    _refresh_review_flag(doc_name)
    _assert_not_dup(doc_name, override=sbool(allow_duplicate_override))

    allow_duplicate_override = sbool(allow_duplicate_override)
    readiness = get_invoice_readiness(doc_name)
    blocking_codes = {b["code"] for b in readiness["blockers"]}
    if allow_duplicate_override:
        blocking_codes.discard("duplicate_invoice")

    if blocking_codes:
        reasons = ", ".join(
            b["label"] for b in readiness["blockers"] if b["code"] in blocking_codes
        )
        frappe.throw(_("Cannot create Purchase Invoice: {0}").format(reasons))

    doc = frappe.get_doc("Extracted Invoice", doc_name)
    doc.check_permission("write")

    if doc.get("purchase_invoice"):
        return {
            "purchase_invoice": doc.purchase_invoice,
            "already_exists": True,
            "readiness": get_invoice_readiness(doc.name),
        }

    company = readiness.get("company")
    pi = frappe.new_doc("Purchase Invoice")
    pi.company = company
    pi.supplier = doc.supplier
    if doc.get("currency"):
        pi.currency = doc.currency
    if doc.get("supplier_invoice_no"):
        pi.bill_no = doc.supplier_invoice_no
    if doc.get("invoice_date"):
        pi.bill_date = doc.invoice_date
        pi.posting_date = doc.invoice_date
    if doc.get("due_date"):
        pi.due_date = doc.due_date

    for row in doc.get("items") or []:
        item_code = row.get("matched_item")
        qty = row.get("quantity") or 1
        rate = row.get("rate") or 0
        pi_item = {"item_code": item_code, "qty": qty, "rate": rate}
        if row.get("item_name") or row.get("description"):
            pi_item["description"] = row.get("item_name") or row.get("description")
        if row.get("uom"):
            pi_item["uom"] = row.uom
        pi.append("items", pi_item)

    for tax in doc.get("taxes") or []:
        desc = (tax.get("description") or "").strip()
        rate = tax.get("rate") or 0
        amount = tax.get("amount") or 0
        account_head = None

        desc_upper = desc.upper()
        for key in ("CGST", "SGST", "IGST"):
            if key in desc_upper:
                account_head = frappe.db.get_value(
                    "Account",
                    {"company": company, "account_type": "Tax", "name": ["like", f"%{key}%"], "is_group": 0},
                    "name",
                )
                if account_head:
                    break

        if account_head:
            pi.append("taxes", {
                "charge_type": "On Net Total",
                "account_head": account_head,
                "description": desc or account_head,
                "rate": rate,
                "tax_amount": amount,
            })

    pi.set_missing_values()
    pi.calculate_taxes_and_totals()
    pi.insert()  # Draft (docstatus = 0)

    if frappe.get_meta("Extracted Invoice").has_field("purchase_invoice"):
        doc.db_set("purchase_invoice", pi.name)

    return {
        "purchase_invoice": pi.name,
        "docstatus": pi.docstatus,
        "readiness": get_invoice_readiness(doc.name),
    }


def _apply_supplier_or_record_error(doc, supplier_name):
    supplier_name = (supplier_name or "").strip()

    resolved = None
    if supplier_name:
        resolved = frappe.db.get_value(
            "Supplier",
            {"supplier_name": supplier_name},
            "name"
        ) or (
            supplier_name if frappe.db.exists("Supplier", supplier_name) else None
        )

    if resolved:
        doc.supplier = resolved
        return True

    meta = frappe.get_meta("Extracted Invoice")
    if meta.has_field("review_required"):
        doc.review_required = 1
    return False


# ===========================================================================
# ENQUEUE / PROCESSING
# ===========================================================================

@frappe.whitelist()
def enqueue_pdf_processing(doc_name, file_url=None, override=0):
    if not doc_name:
        frappe.throw(_("Invoice Upload document name is required."))

    doc = frappe.get_doc("Invoice Upload", doc_name)
    doc.check_permission("write")
    meta = frappe.get_meta("Invoice Upload")

    attached_file = (
        doc.get("pdf_attachment")
        or doc.get("invoice_pdf")
        or doc.get("attached_file")
        or doc.get("pdf_file")
        or file_url
    )
    if not attached_file:
        frappe.throw(_("No PDF attachment found."))

    attachment_field = next(
        (
            field for field in
            ("pdf_attachment", "invoice_pdf", "attached_file", "pdf_file")
            if meta.has_field(field)
        ),
        None
    )
    if attachment_field and not doc.get(attachment_field):
        doc.set(attachment_field, attached_file)
        doc.save()

    doc.db_set({"processing_status": "Queued", "processing_error": ""})

    frappe.enqueue(
        "ai_invoice_processor.api.invoice.process_pdf_background",
        queue="long",
        timeout=1800,
        enqueue_after_commit=True,
        doc_name=doc_name,
        override=sbool(override)
    )

    return {"status": "queued", "upload_name": doc_name}


def _db_set_existing(doc_name, values):
    meta = frappe.get_meta("Invoice Upload")
    values = {k: v for k, v in values.items() if meta.has_field(k)}
    if values:
        frappe.db.set_value("Invoice Upload", doc_name, values)


def _declared_total(upload_name):
    if not frappe.get_meta("Invoice Upload").has_field("total_invoices"):
        return 0
    return frappe.utils.cint(frappe.db.get_value("Invoice Upload", upload_name, "total_invoices"))


def _blocker_text(readiness):
    labels = [b.get("label") for b in readiness.get("blockers", []) if b.get("label")]
    return ", ".join(labels) or "Needs review"


def _pack_counts(records, declared_total=0):
    existing = (
        frappe.get_all("Extracted Invoice", filters={"name": ["in", records]}, pluck="name")
        if records
        else []
    )
    with_pi = (
        frappe.db.count(
            "Extracted Invoice",
            {"name": ["in", existing], "purchase_invoice": ["is", "set"]},
        )
        if existing
        else 0
    )
    total = max(frappe.utils.cint(declared_total), len(existing))
    return {
        "records": existing,
        "total": total,
        "extracted": len(existing),
        "extracted_remaining": total - len(existing),
        "purchase_invoices": with_pi,
        "purchase_invoices_remaining": total - with_pi,
    }


def _pack_message(counts, new_pi=0, pending=None, first_run=False):
    pending = pending or []
    total = counts["total"]
    if total == 0:
        return "No extracted invoices were found for this PDF."

    lines = [
        f"Extracted Invoices: {counts['extracted']} of {total}.",
        f"Purchase Invoices: {counts['purchase_invoices']} of {total}.",
    ]
    if new_pi:
        lines.append(f"{new_pi} new Purchase Invoice(s) created in this run.")
    if pending:
        lines.append("Invoices needing attention:")
        lines.extend(f"- {item['invoice']}: {item['reason']}" for item in pending)
    elif not first_run and not new_pi:
        lines.append("This PDF was already processed. Nothing new was created.")
    return "\n".join(lines)


def process_pdf_background(doc_name, override=0):
    try:
        _db_set_existing(doc_name, {"processing_status": "Processing", "processing_error": ""})
        frappe.db.commit()

        result = process_pdf_upload(
            doc_name=doc_name,
            force_reprocess=sbool(override),
        )

        if result.get("status") == "duplicate_pack":
            source_name = result.get("existing_batch") or doc_name
            records = result.get("records") or []
            new_pi = 0
            pending = []

            for record_name in records:
                if not frappe.db.exists("Extracted Invoice", record_name):
                    continue
                if frappe.db.get_value("Extracted Invoice", record_name, "purchase_invoice"):
                    continue

                readiness = get_invoice_readiness(record_name)
                if not readiness.get("can_create_pi"):
                    pending.append({"invoice": record_name, "reason": _blocker_text(readiness)})
                    continue

                try:
                    pi_result = create_purchase_invoice(record_name, allow_duplicate_override=False) or {}
                    if pi_result.get("purchase_invoice"):
                        new_pi += 1
                        frappe.db.commit()
                    else:
                        pending.append({"invoice": record_name, "reason": "The Purchase Invoice was not created"})
                except Exception as exc:
                    frappe.db.rollback()
                    frappe.log_error(
                        frappe.get_traceback(),
                        f"Retry Purchase Invoice Failed - {record_name}",
                    )
                    pending.append({"invoice": record_name, "reason": frappe.utils.cstr(exc).split("\n")[0][:200]})

            counts = _pack_counts(records, _declared_total(source_name))
            complete = (
                counts["total"] > 0
                and not counts["extracted_remaining"]
                and not counts["purchase_invoices_remaining"]
            )
            if counts["total"] == 0:
                status = "Already Processed"
            elif complete:
                status = "Completed" if new_pi else "Already Processed"
            else:
                status = "Partial"

            message = _pack_message(counts, new_pi, pending, first_run=False)
            counted = {
                "total_invoices": counts["total"],
                "created_invoices": counts["extracted"],
                "created_purchase_invoices": counts["purchase_invoices"],
                "extracted_invoices_remaining": counts["extracted_remaining"],
                "purchase_invoices_remaining": counts["purchase_invoices_remaining"],
                "created_docs": json.dumps(counts["records"]),
            }

            if source_name == doc_name:
                shown = status
                _db_set_existing(
                    doc_name,
                    {**counted, "processing_status": shown, "processing_error": message if shown == "Partial" else ""},
                )
            else:
                _db_set_existing(
                    doc_name,
                    {**counted, "processing_status": status, "processing_error": message if status == "Partial" else ""},
                )
                _db_set_existing(
                    source_name,
                    {
                        **counted,
                        "processing_status": "Completed" if complete else "Partial",
                        "processing_error": "" if complete else message,
                    },
                )
            frappe.db.commit()

            return {
                "status": status,
                "message": message,
                "records": counts["records"],
                "total_invoices": counts["total"],
                "extracted_invoices": counts["extracted"],
                "extracted_remaining": counts["extracted_remaining"],
                "purchase_invoices": counts["purchase_invoices"],
                "purchase_invoices_remaining": counts["purchase_invoices_remaining"],
                "new_extracted_invoices": 0,
                "new_purchase_invoices": new_pi,
                "pending": pending,
                "existing_batch": source_name,
            }

        if result.get("status") != "processed":
            frappe.throw(_("PDF processing failed."))

        records = result.get("records") or []
        counts = _pack_counts(records, result.get("total_invoices"))

        pending = []
        for record_name in counts["records"]:
            if frappe.db.get_value("Extracted Invoice", record_name, "purchase_invoice"):
                continue
            readiness = get_invoice_readiness(record_name)
            pending.append({
                "invoice": record_name,
                "reason": _blocker_text(readiness) if readiness.get("blockers") else "Purchase Invoice not created",
            })

        is_partial = bool(pending) or counts["extracted_remaining"] > 0
        status = "Partial" if is_partial else "Completed"
        message = _pack_message(counts, counts["purchase_invoices"], pending, first_run=True)

        _db_set_existing(
            doc_name,
            {
                "processing_status": status,
                "processing_error": message if is_partial else "",
                "total_invoices": counts["total"],
                "created_invoices": counts["extracted"],
                "created_purchase_invoices": counts["purchase_invoices"],
                "extracted_invoices_remaining": counts["extracted_remaining"],
                "purchase_invoices_remaining": counts["purchase_invoices_remaining"],
                "created_docs": json.dumps(counts["records"]),
            },
        )
        frappe.db.commit()

        return {
            "status": status,
            "message": message,
            "records": counts["records"],
            "total_invoices": counts["total"],
            "extracted_invoices": counts["extracted"],
            "extracted_remaining": counts["extracted_remaining"],
            "purchase_invoices": counts["purchase_invoices"],
            "purchase_invoices_remaining": counts["purchase_invoices_remaining"],
            "new_extracted_invoices": counts["extracted"],
            "new_purchase_invoices": counts["purchase_invoices"],
            "pending": pending,
        }

    except Exception as exc:
        frappe.db.rollback()
        frappe.log_error(
            message=frappe.get_traceback(),
            title=f"AI Invoice Background Processing Failed: {doc_name}",
        )
        reason = (frappe.utils.cstr(exc).strip().split("\n") or [""])[0][:200] or "Unexpected error"
        short = f"The PDF could not be processed. Reason: {reason}. Details are in the Error Log."
        _db_set_existing(doc_name, {"processing_status": "Failed", "processing_error": short})
        frappe.db.commit()
        return {"status": "failed", "message": short, "error": short}


@frappe.whitelist()
def process_pdf_upload(doc_name, force_reprocess=False):
    if not doc_name:
        frappe.throw(_("Document name is required."))

    force_reprocess = sbool(force_reprocess)
    batch_doc = frappe.get_doc("Invoice Upload", doc_name)
    batch_doc.check_permission("write")

    pdf_content = _get_pdf_bytes_from_doc(batch_doc)
    pdf_hash = compute_pdf_hash(pdf_content)
    company = _resolve_company_for_doc(batch_doc)
    meta = frappe.get_meta("Extracted Invoice")

    if meta.has_field("upload_batch") and meta.has_field("pdf_hash"):
        existing = frappe.get_all(
            "Extracted Invoice",
            filters={"upload_batch": batch_doc.name, "pdf_hash": pdf_hash},
            pluck="name",
        )
        if existing and not force_reprocess:
            return {
                "status": "duplicate_pack",
                "records": existing,
                "message": _("This PDF was already processed."),
            }

    existing_batch = frappe.db.get_value(
        "Invoice Upload",
        {"pdf_hash": pdf_hash, "status": "Processed", "name": ["!=", batch_doc.name]},
        "name",
    )
    if existing_batch and not force_reprocess:
        batch_doc.db_set({"pdf_hash": pdf_hash, "status": "Already Processed"})
        existing = frappe.get_all(
            "Extracted Invoice",
            filters={"upload_batch": existing_batch},
            pluck="name",
        )
        return {
            "status": "duplicate_pack",
            "records": existing,
            "message": _("This PDF was already processed."),
        }

    batch_doc.db_set({"pdf_hash": pdf_hash, "status": "Processing"})

    try:
        result = process_invoice(pdf_content, doc_name=batch_doc.name, company=company)
        if not result.get("success"):
            frappe.throw(result.get("message") or _("Failed to process PDF."))

        invoices = result.get("invoices") or []
        if not invoices:
            frappe.throw(_("No invoices could be extracted."))

        created_docs = []
        for inv_result in invoices:
            inv_doc = frappe.new_doc("Extracted Invoice")
            if meta.has_field("company") and company:
                inv_doc.company = company
            if meta.has_field("upload_batch"):
                inv_doc.upload_batch = batch_doc.name
            if meta.has_field("batch_id"):
                inv_doc.batch_id = batch_doc.name
            if meta.has_field("pdf_hash"):
                inv_doc.pdf_hash = pdf_hash
            if meta.has_field("pdf_attachment"):
                inv_doc.pdf_attachment = batch_doc.pdf_attachment

            _populate_ai_invoice_doc(
                inv_doc, inv_result, pdf_hash=pdf_hash, batch_id=batch_doc.name
            )

            inv_doc.insert()
            created_docs.append(inv_doc.name)

            if _should_auto_create_draft_pi(inv_doc, inv_result):
                try:
                    create_purchase_invoice(inv_doc.name, allow_duplicate_override=False)
                except Exception:
                    frappe.log_error(
                        frappe.get_traceback(),
                        f"Auto Draft PI Failed - {inv_doc.name}",
                    )
                    if meta.has_field("review_required"):
                        inv_doc.db_set("review_required", 1)

        batch_doc.db_set({
            "pdf_hash": pdf_hash,
            "invoice_count": len(created_docs),
            "status": "Processed",
        })

        return {
            "status": "processed",
            "pdf_hash": pdf_hash,
            "batch_id": batch_doc.name,
            "invoice_count": len(created_docs),
            "records": created_docs,
        }

    except Exception:
        batch_doc.db_set("status", "Failed")
        raise