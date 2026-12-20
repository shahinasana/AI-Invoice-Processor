import re
import frappe
from frappe import _
from frappe.utils import flt, getdate


def normalize_invoice_no(inv_no):
	if not inv_no:
		return ""
	cleaned = re.sub(r"[\s\-_/]+", "", str(inv_no).strip().upper())
	return cleaned


def check_duplicate_invoice(
	supplier=None,
	supplier_invoice_no=None,
	invoice_date=None,
	grand_total=None,
	exclude_name=None,
	company=None,
):
	"""Check for duplicate supplier invoices across Purchase Invoice and AI Purchase Invoice.

	Returns:
		dict: {
			"status": "Unique" | "Duplicate" | "Not Checked",
			"is_duplicate": bool,
			"matches": list[dict],
			"message": str,
		}
	"""
	norm_no = normalize_invoice_no(supplier_invoice_no)
	if not supplier and not norm_no:
		return {
			"status": "Not Checked",
			"is_duplicate": False,
			"matches": [],
			"message": _("Insufficient supplier and invoice number to run duplicate check."),
		}

	matches = []

	# 1. Check ERPNext Purchase Invoices (exclude cancelled docstatus=2)
	pi_filters = {"docstatus": ["!=", 2]}
	if supplier:
		pi_filters["supplier"] = supplier
	if company:
		pi_filters["company"] = company

	pi_rows = frappe.get_all(
		"Purchase Invoice",
		filters=pi_filters,
		fields=["name", "supplier", "bill_no", "posting_date", "grand_total", "docstatus"],
	)
	for row in pi_rows:
		row_norm = normalize_invoice_no(row.bill_no)
		same_bill = bool(norm_no and row_norm and row_norm == norm_no)
		same_amount_date = (
			bool(supplier)
			and bool(invoice_date)
			and row.posting_date
			and str(getdate(row.posting_date)) == str(getdate(invoice_date))
			and grand_total is not None
			and abs(flt(row.grand_total) - flt(grand_total)) <= 1.0
		)
		if same_bill or (same_bill and same_amount_date):
			matches.append(
				{
					"doctype": "Purchase Invoice",
					"name": row.name,
					"bill_no": row.bill_no,
					"posting_date": str(row.posting_date) if row.posting_date else None,
					"grand_total": flt(row.grand_total),
					"reason": "matching_bill_no",
				}
			)

	# 2. Check other AI Purchase Invoices (exclude current record and failed/cancelled-like states if needed)
	aipi_filters = {"processing_status": ["!=", "Failed"]}
	if exclude_name:
		aipi_filters["name"] = ["!=", exclude_name]
	if supplier:
		aipi_filters["supplier"] = supplier

	aipi_rows = frappe.get_all(
		"AI Purchase Invoice",
		filters=aipi_filters,
		fields=[
			"name",
			"supplier",
			"supplier_invoice_no",
			"invoice_date",
			"purchase_invoice",
			"extracted_data",
		],
	)
	for row in aipi_rows:
		row_norm = normalize_invoice_no(row.supplier_invoice_no)
		if norm_no and row_norm and row_norm == norm_no:
			matches.append(
				{
					"doctype": "AI Purchase Invoice",
					"name": row.name,
					"bill_no": row.supplier_invoice_no,
					"posting_date": str(row.invoice_date) if row.invoice_date else None,
					"purchase_invoice": row.purchase_invoice,
					"reason": "matching_ai_purchase_invoice",
				}
			)

	if matches:
		refs = ", ".join(f"{m['doctype']} {m['name']}" for m in matches[:5])
		return {
			"status": "Duplicate",
			"is_duplicate": True,
			"matches": matches,
			"message": _("Possible duplicate invoice found: {0}.").format(refs),
		}

	return {
		"status": "Unique",
		"is_duplicate": False,
		"matches": [],
		"message": _("No duplicate invoice found."),
	}