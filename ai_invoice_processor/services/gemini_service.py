import frappe
import requests
import base64
import time
import json


GEMINI_API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
)


def generate_content(prompt, model="gemini-2.5-flash"):

    api_key = frappe.conf.get("gemini_api_key")

    if not api_key:
        frappe.throw("Gemini API key is not configured.")

    url = f"{GEMINI_API_URL}{model}:generateContent"

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }

    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt}
                ]
            }
        ]
    }

    try:
        response = requests.post(
            url,
            headers=headers,
            json=payload,
            timeout=60
        )

        response.raise_for_status()

        result = response.json()

        return result["candidates"][0]["content"]["parts"][0]["text"]

    
    except requests.HTTPError as e:
        error_details = (
            f"HTTP Status: {e.response.status_code}\n"
            f"Google Response: {e.response.text}"
        )

        frappe.log_error(
            title="Gemini API Error",
            message=error_details
        )

        frappe.throw(
            f"Gemini API returned HTTP {e.response.status_code}. "
            "Check Error Log for details."
        )

    except requests.RequestException:
        frappe.log_error(
            title="Gemini Connection Error",
            message=frappe.get_traceback()
        )
        frappe.throw("Unable to communicate with Gemini API.")

    except (KeyError, IndexError, TypeError):
        frappe.throw("Gemini returned an unexpected response.")


def generate_content_from_pdf(pdf_content, prompt, model="gemini-2.5-flash"):

    api_key = frappe.conf.get("gemini_api_key")

    if not api_key:
        frappe.throw("Gemini API key is not configured.")

    url = f"{GEMINI_API_URL}{model}:generateContent"

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }

    encoded_pdf = base64.b64encode(pdf_content).decode("utf-8")

    payload = {
        "contents": [
            {
                "parts": [
                    {
                        "inline_data": {
                            "mime_type": "application/pdf",
                            "data": encoded_pdf
                        }
                    },
                    {"text": prompt}
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0,
            "maxOutputTokens": 8192,
            "responseMimeType": "application/json"
        }
    }

    max_attempts = 3

    for attempt in range(max_attempts):
        try:
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=120
            )

            if response.status_code in (429, 500, 502, 503, 504):
                if attempt < max_attempts - 1:
                    time.sleep(2 ** attempt)
                    continue

            response.raise_for_status()

            result = response.json()

            candidates = result.get("candidates") or []

            if not candidates:
                frappe.log_error(
                    title="Gemini Empty Response",
                    message=str({
                        "promptFeedback": result.get("promptFeedback"),
                        "responseId": result.get("responseId")
                    })
                )
                frappe.throw(
                    "Gemini did not return an invoice extraction response."
                )

            candidate = candidates[0]

            finish_reason = candidate.get("finishReason")

            if finish_reason != "STOP":
                frappe.log_error(
                    title="Gemini Incomplete Response",
                    message=f"Finish Reason: {finish_reason}"
                )

                if finish_reason == "MAX_TOKENS":
                    frappe.throw(
                        "Gemini reached its output token limit. "
                        "Try extracting a smaller invoice PDF."
                    )

                frappe.throw(
                    f"Gemini response was not completed. "
                    f"Finish reason: {finish_reason}"
                )

            parts = (
                candidate.get("content", {}).get("parts", [])
            )

            response_text = "".join(
                part.get("text", "")
                for part in parts
                if isinstance(part.get("text"), str)
            ).strip()

            if not response_text:
                frappe.throw(
                    "Gemini returned an empty invoice response."
                )

            # Temporary diagnostics
            frappe.log_error(
                title="Gemini Response Diagnostics",
                message=json.dumps({
                    "response_id": result.get("responseId"),
                    "finish_reason": finish_reason,
                    "usage_metadata": result.get("usageMetadata"),
                    "response_length": len(response_text),
                    "response_start": response_text[:200],
                    "response_end": response_text[-200:]
                }, indent=2, default=str)
            )

            return response_text

        except requests.HTTPError as e:
            frappe.log_error(
                title="Gemini PDF API Error",
                message=(
                    f"HTTP Status: {e.response.status_code}\n"
                    f"Google Response: {e.response.text}"
                )
            )

            frappe.throw(
                f"Gemini API returned HTTP {e.response.status_code}. "
                "Check Error Log for details."
            )

        except requests.RequestException:
            frappe.log_error(
                title="Gemini PDF Connection Error",
                message=frappe.get_traceback()
            )
            frappe.throw("Unable to communicate with Gemini API.")

    frappe.throw(
        "Gemini API is temporarily unavailable. Please try again later."
    )
