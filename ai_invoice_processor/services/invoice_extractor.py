import hashlib
import json
import re
import frappe

from ai_invoice_processor.services.gemini_service import (
    generate_content_from_pdf,
)


def compute_pdf_hash(pdf_content):
    """Return SHA-256 hex digest for PDF/pack deduplication."""
    if not pdf_content:
        return None
    if isinstance(pdf_content, str):
        pdf_content = pdf_content.encode("utf-8")
    return hashlib.sha256(pdf_content).hexdigest()


def _strip_code_fences(text):
    cleaned = (text or "").strip()
    match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, flags=re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE).strip()


def extract_invoice_data(pdf_content):
    prompt = """
You are an expert accounting assistant.

The attached PDF may contain ONE OR MORE separate supplier
purchase invoices.

Identify every separate invoice in the entire PDF.
Extract each invoice independently.

IMPORTANT:
- Do not merge information from different invoices.
- Do not combine items belonging to different invoices.
- Each invoice must have its own supplier, invoice number,
  dates, currency, items, taxes and totals.
- If the PDF contains 3 invoices, return exactly 3 invoice
  objects in the invoices array.
- Ignore unrelated pages that are not part of an invoice.
- Do not treat a purchase order, delivery note or statement
  as a separate invoice.

Return ONLY valid JSON. No Markdown or explanations.

Use this exact structure:

{
    "invoices": [
        {
            "source_pages": null,
            "supplier_name": null,
            "supplier_invoice_no": null,
            "invoice_date": null,
            "due_date": null,
            "currency": null,
            "items": [
                {
                    "item_name": null,
                    "description": null,
                    "quantity": null,
                    "uom": null,
                    "rate": null,
                    "amount": null,
                    "discount_percentage": null,
                    "discount_amount": null,
                    "taxable_amount": null
                }
            ],
            "taxes": [
                {
                    "description": null,
                    "rate": null,
                    "amount": null
                }
            ],
            "discount_amount": null,
            "discount_percentage": null,
            "subtotal": null,
            "grand_total": null
        }
    ]
}

Extraction instructions:

1. Extract only information visible in each invoice.
2. Never invent missing information. Use null.
3. Dates must use YYYY-MM-DD format.
4. Numeric values must be numbers, not strings.
5. Extract every item from every invoice.
6. Preserve original item descriptions.
7. Extract applicable taxes separately.
8. Do not confuse invoice number with purchase order number.
9. Identify currency using visible symbols, names or codes.
10. Return currency as a three-letter ISO code.
11. For ₹, Rs. or INR, return INR.
12. Do not automatically assume $ means USD.
13. Extract item-level discounts separately.
14. Extract invoice-level discounts separately.
15. Extract discount percentages and amounts when visible.
16. Extract taxable amounts when explicitly shown.
17. Never apply the same discount twice.
18. Do not calculate missing values.
19. Preserve original invoice amounts.
20. Each invoice must contain its own items and taxes.
21. Do not duplicate an invoice if it spans multiple pages.
22. Do not omit an invoice simply because some fields are missing.
23. Return an empty invoices array only if no supplier
    purchase invoice is identifiable in the PDF.
"""

    response = generate_content_from_pdf(
        pdf_content=pdf_content,
        prompt=prompt,
    )

    raw_text = response or ""
    try:
        cleaned = _strip_code_fences(raw_text)
        extracted_data = json.loads(cleaned)

        if not isinstance(extracted_data, dict):
            frappe.throw("Gemini returned an invalid response structure.")

        invoices = extracted_data.get("invoices")
        if not isinstance(invoices, list):
            frappe.throw("Gemini response does not contain a valid invoices list.")

        if not invoices:
            frappe.throw("No supplier invoices were identified in the PDF.")

        for index, invoice in enumerate(invoices, start=1):
            if not isinstance(invoice, dict):
                frappe.throw(f"Invoice {index} contains invalid data.")

            if not isinstance(invoice.get("items"), list):
                frappe.throw(f"Invoice {index} has missing or invalid items.")

            if invoice.get("taxes") is None:
                invoice["taxes"] = []
            elif not isinstance(invoice.get("taxes"), list):
                frappe.throw(f"Invoice {index} has invalid taxes.")

        return invoices

    except json.JSONDecodeError:
        frappe.log_error(
            title="Invoice JSON Parsing Error",
            message=raw_text,
        )
        frappe.throw("Unable to parse invoice data returned by Gemini.")