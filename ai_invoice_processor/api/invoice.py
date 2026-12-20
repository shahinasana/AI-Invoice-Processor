import json
import frappe
from frappe import _
from frappe.utils import flt, getdate, sbool
from frappe.utils.file_manager import get_file

from ai_invoice_processor.services.invoice_extractor import compute_pdf_hash
from ai_invoice_processor.services.invoice_processor import process_invoice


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
    meta = frappe.get_meta("AI Purchase Invoice")
    if not pdf_hash or not meta.has_field("pdf_hash"):
        return []

    filters = {"pdf_hash": pdf_hash}
    if exclude_name:
        filters["name"] = ["!=", exclude_name]

    return frappe.get_all(
        "AI Purchase Invoice",
        filters=filters,
        fields=["name", "supplier_invoice_no", "duplicate_status", "creation"],
        order_by="creation asc",
    )


def _populate_ai_invoice_doc(target_doc, invoice_result, pdf_hash=None, batch_id=None):
    meta = frappe.get_meta("AI Purchase Invoice")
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

    # Replace child items safely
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

    # Replace child taxes safely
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
def process_pdf_upload(doc_name, force_reprocess=False):
    if not doc_name:
        frappe.throw(_("Document name is required."))

    force_reprocess = frappe.utils.sbool(force_reprocess)

    if frappe.db.exists("AI Invoice Upload", doc_name):
        batch_doc = frappe.get_doc("AI Invoice Upload", doc_name)
        batch_doc.check_permission("write")

        pdf_content = _get_pdf_bytes_from_doc(batch_doc)
        pdf_hash = compute_pdf_hash(pdf_content)
        company = _resolve_company_for_doc(batch_doc)

        existing_batch = frappe.db.get_value(
            "AI Invoice Upload",
            {"pdf_hash": pdf_hash, "status": "Processed", "name": ["!=", batch_doc.name]},
            "name",
        )
        if existing_batch and not force_reprocess:
            batch_doc.db_set({"pdf_hash": pdf_hash, "status": "Duplicate"})
            existing_records = frappe.get_all(
                "AI Purchase Invoice",
                filters={"upload_batch": existing_batch},
                pluck="name",
            )
            return {
                "status": "duplicate_pack",
                "pdf_hash": pdf_hash,
                "existing_batch": existing_batch,
                "records": existing_records,
                "message": _(
                    "This PDF pack (SHA-256 {0}) was already processed in batch {1}."
                ).format(pdf_hash[:12], existing_batch),
            }

        batch_doc.db_set({"pdf_hash": pdf_hash, "status": "Processing"})
        batch_result = process_invoice(pdf_content, doc_name=batch_doc.name, company=company)
        if not batch_result.get("success"):
            batch_doc.db_set("status", "Failed")
            frappe.throw(batch_result.get("message") or _("Failed to process PDF invoices."))

        invoices = batch_result.get("invoices") or []
        if not invoices:
            batch_doc.db_set("status", "Failed")
            frappe.throw(_("No invoices could be extracted from {0}.").format(batch_doc.name))

        meta = frappe.get_meta("AI Purchase Invoice")
        batch_pdf = getattr(batch_doc, "pdf_attachment", None)
        created_docs = []

        for inv_result in invoices:
            inv_doc = frappe.new_doc("AI Purchase Invoice")
            if meta.has_field("company") and company:
                inv_doc.company = company
            if meta.has_field("upload_batch"):
                inv_doc.upload_batch = batch_doc.name
            if meta.has_field("batch_id"):
                inv_doc.batch_id = batch_doc.name
            if meta.has_field("pdf_hash"):
                inv_doc.pdf_hash = pdf_hash
            if meta.has_field("pdf_attachment") and batch_pdf:
                inv_doc.pdf_attachment = batch_pdf

            _populate_ai_invoice_doc(inv_doc, inv_result, pdf_hash=pdf_hash, batch_id=batch_doc.name)
            inv_doc.insert()
            created_docs.append(inv_doc.name)

            auto_pi_name = None
            if _should_auto_create_draft_pi(inv_doc, inv_result):
                try:
                    pi_res = create_purchase_invoice(inv_doc.name, allow_duplicate_override=False) or {}
                    auto_pi_name = pi_res.get("purchase_invoice") or frappe.db.get_value(
                        "AI Purchase Invoice", inv_doc.name, "purchase_invoice"
                    )
                except Exception as exc:
                    frappe.log_error(
                        frappe.get_traceback(),
                        f"Auto Draft PI Failed - {inv_doc.name}",
                    )
                    if meta.has_field("review_required"):
                        inv_doc.db_set("review_required", 1)
                    if meta.has_field("validation_errors"):
                        existing = (inv_doc.get("validation_errors") or "").strip()
                        msg = f"Auto Draft PI failed: {exc}"
                        if msg not in existing:
                            inv_doc.db_set(
                                "validation_errors",
                                f"{existing}\n{msg}".strip() if existing else msg,
                            )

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
            "results": [
                {
                    "record": rec,
                    "supplier_invoice_no": (invoices[i].get("invoice_data") or {}).get("supplier_invoice_no"),
                    "duplicate_status": invoices[i].get("duplicate_status"),
                    "requires_review": invoices[i].get("requires_review"),
                }
                for i, rec in enumerate(created_docs)
            ],
        }

    # Legacy fallback if called directly with an AI Purchase Invoice name
    primary_doc = frappe.get_doc("AI Purchase Invoice", doc_name)
    primary_doc.check_permission("write")

    pdf_content = _get_pdf_bytes_from_doc(primary_doc)
    pdf_hash = compute_pdf_hash(pdf_content)

    existing_matches = _find_existing_hash_matches(pdf_hash, exclude_name=primary_doc.name)
    if existing_matches and not force_reprocess:
        existing_names = ", ".join(m["name"] for m in existing_matches)
        return {
            "status": "duplicate_pack",
            "pdf_hash": pdf_hash,
            "existing_records": existing_matches,
            "message": _(
                "This PDF pack (SHA-256 {0}) was already uploaded in: {1}. Pass force_reprocess=1 to split again."
            ).format(pdf_hash[:12], existing_names),
        }

    company = _resolve_company_for_doc(primary_doc)
    batch_result = process_invoice(pdf_content, doc_name=primary_doc.name, company=company)
    if not batch_result.get("success"):
        frappe.throw(batch_result.get("message") or _("Failed to process PDF invoices."))

    invoices = batch_result.get("invoices") or []
    batch_id = getattr(primary_doc, "upload_batch", None) or primary_doc.name
    created_docs = []

    _populate_ai_invoice_doc(primary_doc, invoices[0], pdf_hash=pdf_hash, batch_id=batch_id)
    primary_doc.save()
    created_docs.append(primary_doc.name)

    primary_pdf = getattr(primary_doc, "pdf_attachment", None)
    meta = frappe.get_meta("AI Purchase Invoice")

    for inv_result in invoices[1:]:
        sibling = frappe.new_doc("AI Purchase Invoice")
        if meta.has_field("company") and company:
            sibling.company = company
        if meta.has_field("upload_batch") and getattr(primary_doc, "upload_batch", None):
            sibling.upload_batch = primary_doc.upload_batch
        if primary_pdf and meta.has_field("pdf_attachment"):
            sibling.pdf_attachment = primary_pdf
        _populate_ai_invoice_doc(sibling, inv_result, pdf_hash=pdf_hash, batch_id=batch_id)
        sibling.insert()
        created_docs.append(sibling.name)

    return {
        "status": "processed",
        "pdf_hash": pdf_hash,
        "batch_id": batch_id,
        "invoice_count": len(created_docs),
        "records": created_docs,
        "results": [
            {
                "record": rec,
                "supplier_invoice_no": (invoices[i].get("invoice_data") or {}).get("supplier_invoice_no"),
                "duplicate_status": invoices[i].get("duplicate_status"),
                "requires_review": invoices[i].get("requires_review"),
            }
            for i, rec in enumerate(created_docs)
        ],
    }


@frappe.whitelist()
def get_batch_siblings(doc_name):
    if not doc_name:
        return {"batch_id": None, "siblings": []}

    meta = frappe.get_meta("AI Purchase Invoice")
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

    if frappe.db.exists("AI Invoice Upload", doc_name):
        batch_id = doc_name
        filters = {"upload_batch": batch_id} if has_upload_batch else {"name": "__none__"}
        rows = frappe.get_all("AI Purchase Invoice", filters=filters, fields=fields, order_by="creation asc")
        return {"batch_id": batch_id, "siblings": rows}

    doc = frappe.get_doc("AI Purchase Invoice", doc_name)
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

    rows = frappe.get_all("AI Purchase Invoice", filters=filters, fields=fields, order_by="creation asc")
    return {"batch_id": batch_id, "siblings": rows}

@frappe.whitelist()
def get_invoice_readiness(doc_name):
    if not doc_name:
        frappe.throw(_("AI Purchase Invoice name is required."))

    doc = frappe.get_doc("AI Purchase Invoice", doc_name)
    doc.check_permission("read")
    meta = frappe.get_meta("AI Purchase Invoice")

    blockers = []
    warnings = []

    existing_pi = doc.get("purchase_invoice") if meta.has_field("purchase_invoice") else None
    duplicate_status = doc.get("duplicate_status") if meta.has_field("duplicate_status") else None
    upload_batch = doc.get("upload_batch") if meta.has_field("upload_batch") else None

    company = None
    if meta.has_field("company") and doc.get("company"):
        company = doc.get("company")
    elif upload_batch and frappe.db.exists("AI Invoice Upload", upload_batch):
        company = frappe.db.get_value("AI Invoice Upload", upload_batch, "company")
    if not company:
        company = frappe.defaults.get_global_default("company")

    if not company:
        blockers.append({"code": "missing_company", "label": _("Company is missing")})

    if not doc.get("supplier"):
        blockers.append({"code": "missing_supplier", "label": _("Supplier is not matched")})

    if duplicate_status == "Duplicate" and not existing_pi:
        blockers.append({"code": "duplicate_invoice", "label": _("Marked as Duplicate (override required)")})

    unmatched_items = []
    for row in doc.get("items") or []:
        matched = row.get("matched_item") or row.get("item_code")
        if not matched:
            unmatched_items.append({
                "row_name": row.name,
                "idx": row.idx,
                "description": row.get("item_name") or row.get("description") or _("Row {0}").format(row.idx),
                "qty": row.get("quantity"),
                "rate": row.get("rate"),
            })

    if unmatched_items:
        blockers.append({
            "code": "unmatched_items",
            "label": _("{0} item row(s) missing Matched ERPNext Item").format(len(unmatched_items)),
            "rows": unmatched_items,
        })

    for row in doc.get("taxes") or []:
        desc = (row.get("description") or "").strip()
        if not desc:
            warnings.append({"code": "tax_desc", "label": _("Tax row {0} has no description").format(row.idx)})

    if existing_pi:
        state = "pi_created"
        label = _("PI Created")
    elif blockers:
        state = "blocked"
        label = _("Blocked")
    else:
        state = "ready"
        label = _("Ready for Draft PI")

    return {
        "name": doc.name,
        "company": company,
        "upload_batch": upload_batch,
        "supplier": doc.get("supplier"),
        "supplier_invoice_no": doc.get("supplier_invoice_no"),
        "duplicate_status": duplicate_status,
        "purchase_invoice": existing_pi,
        "state": state,
        "label": label,
        "can_create_pi": (not existing_pi) and (len(blockers) == 0),
        "blockers": blockers,
        "warnings": warnings,
        "unmatched_items": unmatched_items,
    }


@frappe.whitelist()
def get_batch_review_queue(upload_batch=None, state_filter=None):
	meta = frappe.get_meta("AI Purchase Invoice")
	filters = {}
	if upload_batch and meta.has_field("upload_batch"):
		filters["upload_batch"] = upload_batch

	names = frappe.get_all(
		"AI Purchase Invoice",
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

@frappe.whitelist()
def map_invoice_item(doc_name, row_name, item_code):
	if not doc_name or not row_name or not item_code:
		frappe.throw(_("Document name, row name, and item code are required."))

	if not frappe.db.exists("Item", item_code):
		frappe.throw(_("Item {0} does not exist.").format(item_code))

	doc = frappe.get_doc("AI Purchase Invoice", doc_name)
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

	doc.save()
	return get_invoice_readiness(doc.name)


@frappe.whitelist()
def _should_auto_create_draft_pi(inv_doc, inv_result):
    meta = frappe.get_meta("AI Purchase Invoice")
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
        frappe.throw(_("AI Purchase Invoice name is required."))

    allow_duplicate_override = frappe.utils.sbool(allow_duplicate_override)
    readiness = get_invoice_readiness(doc_name)
    blocking_codes = {b["code"] for b in readiness["blockers"]}
    if allow_duplicate_override:
        blocking_codes.discard("duplicate_invoice")

    if blocking_codes:
        reasons = ", ".join(b["label"] for b in readiness["blockers"] if b["code"] in blocking_codes)
        frappe.throw(_("Cannot create Purchase Invoice: {0}").format(reasons))

    doc = frappe.get_doc("AI Purchase Invoice", doc_name)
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
        pi_item = {
            "item_code": item_code,
            "qty": qty,
            "rate": rate,
        }
        if row.get("item_name") or row.get("description"):
            pi_item["description"] = row.get("item_name") or row.get("description")
        if row.get("uom"):
            pi_item["uom"] = row.uom
        pi.append("items", pi_item)

    # Resolve Input GST accounts by company where possible (no TDS fallback)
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

    if frappe.get_meta("AI Purchase Invoice").has_field("purchase_invoice"):
        doc.db_set("purchase_invoice", pi.name)

    return {
        "purchase_invoice": pi.name,
        "docstatus": pi.docstatus,
        "readiness": get_invoice_readiness(doc.name),
    }


def _apply_supplier_or_record_error(doc, supplier_name):
	meta = frappe.get_meta("AI Purchase Invoice")
	supplier_name = (supplier_name or "").strip()

	resolved = None
	if supplier_name:
		resolved = frappe.db.get_value("Supplier", {"supplier_name": supplier_name}, "name") or (
			supplier_name if frappe.db.exists("Supplier", supplier_name) else None
		)

	if resolved:
		doc.supplier = resolved
		return True

	err_msg = _("Could not find Supplier: {0}").format(supplier_name or _("Unknown"))
	existing_errors = (doc.get("validation_errors") or "").strip()
	if err_msg not in existing_errors:
		doc.validation_errors = f"{existing_errors}\n{err_msg}".strip() if existing_errors else err_msg

	if meta.has_field("review_required"):
		doc.review_required = 1

	if meta.has_field("validation_status"):
		valid_opts = (meta.get_field("validation_status").options or "").splitlines()
		for candidate in ("Invalid", "Error", "Failed"):
			if candidate in valid_opts:
				doc.validation_status = candidate
				break

	if meta.has_field("processing_status"):
		proc_opts = (meta.get_field("processing_status").options or "").splitlines()
		if "Failed" in proc_opts:
			doc.processing_status = "Failed"

	return False
@frappe.whitelist()
def enqueue_process_pdf_upload(
    doc_name, file_url, pdf_hash=None, auto_create_draft_pi=1, allow_duplicate_override=0
):
    frappe.has_permission("AI Invoice Upload", "write", doc_name, throw=True)
    frappe.enqueue(
        "ai_invoice_processor.api.invoice.run_process_pdf_upload_job",
        queue="long",
        timeout=1800,
        job_id=f"process_pdf_{doc_name}",
        deduplicate=True,  # ignores a second click while this one is still queued or running
        enqueue_after_commit=True,
        doc_name=doc_name,
        file_url=file_url,
        pdf_hash=pdf_hash,
        auto_create_draft_pi=int(auto_create_draft_pi),
        allow_duplicate_override=int(allow_duplicate_override),
    )
    return {"queued": True, "doc_name": doc_name}


def run_process_pdf_upload_job(
    doc_name, file_url, pdf_hash, auto_create_draft_pi, allow_duplicate_override
):
    user = frappe.session.user
    try:
        res = process_pdf_upload(
            doc_name=doc_name,
            upload_name=doc_name,
            file_url=file_url,
            pdf_hash=pdf_hash,
            auto_create_draft_pi=auto_create_draft_pi,
            allow_duplicate_override=allow_duplicate_override,
        )
        frappe.publish_realtime(
            "ai_invoice_processed", {"doc_name": doc_name, "result": res}, user=user
        )
    except Exception as e:
        frappe.log_error(title=f"AI Invoice processing failed: {doc_name}")
        frappe.publish_realtime(
            "ai_invoice_processed", {"doc_name": doc_name, "error": str(e)}, user=user
        )


@frappe.whitelist()
def enqueue_process_pdf_upload(
    doc_name, file_url, pdf_hash=None, auto_create_draft_pi=1, allow_duplicate_override=0
):
    frappe.has_permission("AI Invoice Upload", "write", doc_name, throw=True)
    frappe.enqueue(
        "ai_invoice_processor.api.invoice.run_process_pdf_upload_job",
        queue="long",
        timeout=1800,
        job_id=f"process_pdf_{doc_name}",
        deduplicate=True,
        enqueue_after_commit=True,
        doc_name=doc_name,
        file_url=file_url,
        pdf_hash=pdf_hash,
        auto_create_draft_pi=int(auto_create_draft_pi),
        allow_duplicate_override=int(allow_duplicate_override),
    )
    return {"queued": True, "doc_name": doc_name}


def run_process_pdf_upload_job(
    doc_name, file_url, pdf_hash, auto_create_draft_pi, allow_duplicate_override
):
    user = frappe.session.user
    try:
        res = process_pdf_upload(
            doc_name=doc_name,
            upload_name=doc_name,
            file_url=file_url,
            pdf_hash=pdf_hash,
            auto_create_draft_pi=auto_create_draft_pi,
            allow_duplicate_override=allow_duplicate_override,
        )
        frappe.publish_realtime(
            "ai_invoice_processed", {"doc_name": doc_name, "result": res}, user=user
        )
    except Exception as e:
        frappe.log_error(title=f"AI Invoice processing failed: {doc_name}")
        frappe.publish_realtime(
            "ai_invoice_processed", {"doc_name": doc_name, "error": str(e)}, user=user
        )