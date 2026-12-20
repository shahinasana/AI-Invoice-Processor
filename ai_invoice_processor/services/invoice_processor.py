import frappe

from ai_invoice_processor.services.invoice_extractor import (
    compute_pdf_hash,
    extract_invoice_data,
)
from ai_invoice_processor.services.master_matcher import (
    match_invoice_masters,
)
from ai_invoice_processor.services.invoice_validator import (
    validate_invoice_data,
)
from ai_invoice_processor.services.duplicate_checker import (
    check_duplicate_invoice,
)


def _normalize_duplicate_status(raw_status):
    status = (raw_status or "").strip().lower()
    if status == "unique":
        return "Unique"
    if status == "duplicate":
        return "Duplicate"
    return "Not Checked"


def process_single_invoice(
    invoice_data,
    index,
    exclude_name=None,
    company=None,
):
    """Match, validate and check one extracted invoice."""

    result = {
        "invoice_index": index,
        "invoice_data": invoice_data,
        "success": False,
        "supplier_matched": False,
        "supplier_error": None,
        "requires_review": True,
        "ready_for_processing": False,
        "duplicate_status": "Not Checked",
        "matching": {},
        "validation": {},
        "duplicate_check": {},
    }

    try:
        matching_result = match_invoice_masters(invoice_data) or {}
        result["matching"] = matching_result
    except Exception:
        frappe.log_error(
            frappe.get_traceback(),
            f"AI Invoice Matching Error - Invoice {index}",
        )
        result["message"] = "Unable to match invoice masters."
        return result

    try:
        validation_result = validate_invoice_data(invoice_data) or {}
        result["validation"] = validation_result
    except Exception:
        frappe.log_error(
            frappe.get_traceback(),
            f"AI Invoice Validation Error - Invoice {index}",
        )
        result["message"] = "Unable to validate invoice data."
        return result

    supplier_result = matching_result.get("supplier") or {}
    if isinstance(supplier_result, str):
        supplier_result = {"supplier": supplier_result, "status": "matched"}

    supplier = (
        supplier_result.get("supplier")
        or matching_result.get("supplier_name")
        or invoice_data.get("supplier")
        or invoice_data.get("supplier_name")
    )
    supplier_invoice_no = invoice_data.get("supplier_invoice_no")
    invoice_date = invoice_data.get("invoice_date") or invoice_data.get("posting_date")
    grand_total = (
        invoice_data.get("grand_total")
        if invoice_data.get("grand_total") is not None
        else invoice_data.get("total")
    )

    supplier_matched = (
        supplier_result.get("status") == "matched"
        or bool(supplier_result.get("supplier"))
        or bool(matching_result.get("supplier_matched"))
    )

    if supplier and supplier_invoice_no:
        try:
            duplicate_result = check_duplicate_invoice(
                supplier=supplier,
                supplier_invoice_no=supplier_invoice_no,
                invoice_date=invoice_date,
                grand_total=grand_total,
                exclude_name=exclude_name,
                company=company,
            ) or {}
        except Exception:
            frappe.log_error(
                frappe.get_traceback(),
                f"AI Invoice Duplicate Check Error - Invoice {index}",
            )
            result["message"] = "Unable to check duplicate invoice."
            return result
    else:
        duplicate_result = {
            "status": "Not Checked",
            "is_duplicate": False,
            "matches": [],
            "message": (
                "Duplicate check skipped because supplier or "
                "invoice number was not matched."
            ),
        }

    dup_status = _normalize_duplicate_status(duplicate_result.get("status"))
    duplicate_result["status"] = dup_status
    result["duplicate_status"] = dup_status
    result["duplicate_check"] = duplicate_result

    requires_review = (
        not supplier_matched
        or matching_result.get("requires_review", True)
        or not validation_result.get("valid", False)
        or dup_status != "Unique"
    )

    ready_for_processing = (
        matching_result.get("all_matched", False)
        and validation_result.get("valid", False)
        and dup_status == "Unique"
        and not requires_review
    )

    supplier_error = None
    if not supplier_matched:
        raw_supplier = (
            invoice_data.get("supplier_name")
            or invoice_data.get("supplier")
            or matching_result.get("supplier_name")
            or "Unknown"
        )
        if not isinstance(raw_supplier, str):
            raw_supplier = str(raw_supplier)
        raw_supplier = raw_supplier.strip() or "Unknown"
        supplier_error = f"Could not find Supplier: {raw_supplier}"

    result.update(
        {
            "success": True,
            "supplier_matched": supplier_matched,
            "supplier_error": supplier_error,
            "requires_review": requires_review,
            "ready_for_processing": ready_for_processing,
        }
    )

    return result


def process_invoice(pdf_content, doc_name=None, company=None):
    """Extract and process one or more supplier invoices from one PDF."""

    pdf_hash = compute_pdf_hash(pdf_content)

    try:
        invoices = extract_invoice_data(pdf_content)

        if not isinstance(invoices, list) or not invoices:
            return {
                "success": False,
                "stage": "extraction",
                "pdf_hash": pdf_hash,
                "message": "No valid invoices were extracted.",
            }

    except Exception:
        frappe.log_error(
            frappe.get_traceback(),
            "AI Invoice Extraction Error",
        )

        return {
            "success": False,
            "stage": "extraction",
            "pdf_hash": pdf_hash,
            "message": "Unable to extract invoice data.",
        }

    processed_invoices = []

    for index, invoice_data in enumerate(invoices, start=1):
        if not isinstance(invoice_data, dict):
            processed_invoices.append(
                {
                    "invoice_index": index,
                    "success": False,
                    "supplier_matched": False,
                    "supplier_error": None,
                    "requires_review": True,
                    "ready_for_processing": False,
                    "duplicate_status": "Not Checked",
                    "message": "Invalid invoice data.",
                }
            )
            continue

        # Only exclude the primary doc on invoice #1; sibling records have their own names.
        invoice_exclude_name = doc_name if index == 1 else None
        invoice_result = process_single_invoice(
            invoice_data,
            index,
            exclude_name=invoice_exclude_name,
            company=company,
        )
        processed_invoices.append(invoice_result)

    successful_count = sum(
        1 for invoice in processed_invoices if invoice.get("success")
    )
    review_count = sum(
        1 for invoice in processed_invoices if invoice.get("requires_review", True)
    )
    ready_count = sum(
        1 for invoice in processed_invoices if invoice.get("ready_for_processing")
    )

    return {
        "success": True,
        "pdf_hash": pdf_hash,
        "invoice_count": len(processed_invoices),
        "successful_count": successful_count,
        "review_count": review_count,
        "ready_count": ready_count,
        "invoices": processed_invoices,
    }