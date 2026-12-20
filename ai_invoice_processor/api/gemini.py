import frappe
from ai_invoice_processor.services.gemini_service import generate_content


@frappe.whitelist()
def test_gemini_connection():

    prompt = "Reply with exactly: Gemini connection successful."

    response = generate_content(prompt)

    return {
        "success": True,
        "message": response
    }
    