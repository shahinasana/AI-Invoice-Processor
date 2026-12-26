import re

import frappe
from frappe import _
from frappe.utils import flt, get_datetime, sbool


def normalize_invoice_no(inv_no):
	if not inv_no:
		return ""
	return re.sub(r"[\s\-_/]+", "", str(inv_no).strip().upper())


def _get_extracted_invoice(doc_name, fields):
	"""Fetch fields from an Extracted Invoice, silently skipping fields that
	don't exist on the doctype (e.g. `company` on older installs)."""
	meta = frappe.get_meta("Extracted Invoice")
	valid = [f for f in fields if meta.has_field(f)]
	if not valid:
		return None
	return frappe.db.get_value("Extracted Invoice", doc_name, valid, as_dict=True)


def _persist_duplicate_status(doc_name, status):
	"""Write duplicate_status if it changed and return the status that is
	actually persisted (never claim a status whose write failed)."""
	current = frappe.db.get_value("Extracted Invoice", doc_name, "duplicate_status")
	if current == status:
		return status
	try:
		frappe.db.set_value(
			"Extracted Invoice", doc_name, "duplicate_status", status, update_modified=False
		)
		return status
	except Exception:
		frappe.log_error(frappe.get_traceback(), f"Could not save duplicate status for {doc_name}")
		return current


def check_duplicate_invoice(
	supplier=None,
	supplier_invoice_no=None,
	invoice_date=None,  # kept so existing callers keep working
	grand_total=None,   # kept so existing callers keep working
	exclude_name=None,
	company=None,
):
	"""One supplier invoice number = one Purchase Invoice.

	- Supplier known:   same supplier + same invoice number is a duplicate.
	- Supplier unknown: the invoice number alone is checked across all suppliers.
	A record is only compared with Purchase Invoices and with Extracted Invoices created EARLIER,
	so the first invoice is the original and every later copy is the duplicate.
	"""
	norm_no = normalize_invoice_no(supplier_invoice_no)
	if not norm_no:
		return {
			"status": "Not Checked",
			"is_duplicate": False,
			"matches": [],
			"by_number_only": False,
			"message": _("Enter the invoice number to run the duplicate check."),
		}

	by_number_only = not supplier
	own_pi, this_creation = None, None
	if exclude_name:
		found = frappe.db.get_value(
			"Extracted Invoice", exclude_name, ["purchase_invoice", "creation"]
		)
		if found:
			own_pi, this_creation = found
			this_creation = get_datetime(this_creation) if this_creation else None

	matches = []

	# 1. ERPNext Purchase Invoices (not cancelled), except the one made from this record
	pi_filters = {"docstatus": ["!=", 2], "bill_no": ["is", "set"]}
	if supplier:
		pi_filters["supplier"] = supplier
	if company:
		pi_filters["company"] = company

	for row in frappe.get_all(
		"Purchase Invoice",
		filters=pi_filters,
		fields=["name", "supplier", "bill_no", "posting_date", "grand_total"],
	):
		if own_pi and row.name == own_pi:
			continue
		if normalize_invoice_no(row.bill_no) != norm_no:
			continue
		matches.append(
			{
				"doctype": "Purchase Invoice",
				"name": row.name,
				"supplier": row.supplier,
				"bill_no": row.bill_no,
				"posting_date": str(row.posting_date) if row.posting_date else None,
				"grand_total": flt(row.grand_total),
				"reason": "matching_bill_no",
			}
		)

	# 2. Extracted Invoices created EARLIER (never itself, never later copies,
	#    and never one that already produced a valid Purchase Invoice — that PI
	#    is covered by query 1 above and would otherwise be matched twice)
	ei_filters = {
		"processing_status": ["!=", "Failed"],
		"purchase_invoice": ["is", "not set"],
	}
	if supplier:
		ei_filters["supplier"] = supplier
	if exclude_name:
		ei_filters["name"] = ["!=", exclude_name]
	if this_creation:
		# <= because creation has second resolution; the exact tie is resolved below
		ei_filters["creation"] = ["<=", this_creation]

	for row in frappe.get_all(
		"Extracted Invoice",
		filters=ei_filters,
		fields=[
			"name",
			"supplier",
			"supplier_invoice_no",
			"invoice_date",
			"purchase_invoice",
			"creation",
		],
	):
		if normalize_invoice_no(row.supplier_invoice_no) != norm_no:
			continue
		# Same-second tie-breaker: treat the lexicographically smaller name as
		# the earlier record so two concurrent creates can't both look Unique.
		if this_creation and get_datetime(row.creation) == this_creation and row.name > exclude_name:
			continue
		matches.append(
			{
				"doctype": "Extracted Invoice",
				"name": row.name,
				"supplier": row.supplier,
				"bill_no": row.supplier_invoice_no,
				"posting_date": str(row.invoice_date) if row.invoice_date else None,
				"purchase_invoice": row.purchase_invoice,
				"reason": "matching_extracted_invoice",
			}
		)

	if matches:
		refs = ", ".join(f"{m['doctype']} {m['name']}" for m in matches[:5])
		note = (
			" " + _("The supplier is not selected yet, so only the invoice number was compared.")
			if by_number_only
			else ""
		)
		return {
			"status": "Duplicate",
			"is_duplicate": True,
			"matches": matches,
			"by_number_only": by_number_only,
			"message": _("This invoice number is already used by {0}.").format(refs) + note,
		}

	return {
		"status": "Unique",
		"is_duplicate": False,
		"matches": [],
		"by_number_only": by_number_only,
		"message": _("No duplicate invoice found."),
	}


def refresh_duplicate_status(doc_name):
	"""Re-run the duplicate check for one Extracted Invoice, save the status and return it."""
	row = _get_extracted_invoice(
		doc_name,
		[
			"supplier",
			"supplier_invoice_no",
			"invoice_date",
			"purchase_invoice",
			"duplicate_status",
			"company",
		],
	)
	if not row:
		return None

	if row.get("purchase_invoice"):
		pi_docstatus = frappe.db.get_value(
			"Purchase Invoice", row.purchase_invoice, "docstatus"
		)
		if pi_docstatus != 2:
			# Already drafted and the PI is still live: its status was settled at creation.
			return row.duplicate_status
		# Linked PI was cancelled — fall through and re-validate so a stale
		# "Duplicate" status doesn't stick forever.

	result = check_duplicate_invoice(
		supplier=row.get("supplier"),
		supplier_invoice_no=row.get("supplier_invoice_no"),
		invoice_date=row.get("invoice_date"),
		exclude_name=doc_name,
		company=row.get("company"),  # forward company so both code paths agree
	)
	return _persist_duplicate_status(doc_name, result["status"])


def assert_not_duplicate(doc_name, override=False):
	"""Hard stop: raise an error if a Purchase Invoice would be a second one for the same invoice number."""
	if sbool(override):
		return

	row = _get_extracted_invoice(
		doc_name,
		["supplier", "supplier_invoice_no", "invoice_date", "purchase_invoice", "company"],
	)
	if not row:
		return

	if row.get("purchase_invoice"):
		pi_docstatus = frappe.db.get_value(
			"Purchase Invoice", row.purchase_invoice, "docstatus"
		)
		if pi_docstatus != 2:
			return  # already drafted against a live PI — nothing to assert
		# Linked PI was cancelled — fall through so re-drafting can proceed
		# only if no other copy exists.

	result = check_duplicate_invoice(
		supplier=row.get("supplier"),
		supplier_invoice_no=row.get("supplier_invoice_no"),
		invoice_date=row.get("invoice_date"),
		exclude_name=doc_name,
		company=row.get("company"),
	)

	if result["is_duplicate"]:
		# Persist BEFORE throwing, otherwise the UI keeps showing the old
		# "Unique" status even though the check just proved otherwise.
		_persist_duplicate_status(doc_name, "Duplicate")
		first = result["matches"][0]
		frappe.throw(
			_(
				"Invoice number {0} is already used by {1} {2}. "
				"Only one Purchase Invoice is allowed per supplier invoice number."
			).format(row.supplier_invoice_no, first["doctype"], first["name"]),
			title=_("Duplicate invoice"),
		)

	# Check passed: keep the stored status in sync too.
	_persist_duplicate_status(doc_name, "Unique")