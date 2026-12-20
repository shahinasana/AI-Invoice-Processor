
import frappe
from frappe.utils import getdate, flt
import re
from decimal import Decimal, ROUND_HALF_UP



def round_money(value):
    return Decimal(str(value)).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP
    )

def validate_invoice_data(invoice_data):
    """Validate extracted purchase invoice data."""

    errors = []
    warnings = []

    if not isinstance(invoice_data, dict):
        return {
            "valid": False,
            "errors": ["Invalid invoice data."],
            "warnings": []
        }

    # 1. Supplier invoice number
    invoice_no = invoice_data.get("supplier_invoice_no")

    if not invoice_no:
        errors.append("Supplier invoice number is missing.")

    # 2. Invoice date
    invoice_date = invoice_data.get("invoice_date")

    try:
        if not invoice_date:
            errors.append("Invoice date is missing.")
        else:
            invoice_date = getdate(invoice_date)

    except (ValueError, TypeError, frappe.ValidationError):
        errors.append("Invalid invoice date.")

    # 3. Due date
    due_date = invoice_data.get("due_date")

    if due_date:
        try:
            due_date = getdate(due_date)

            if invoice_date and due_date < invoice_date:
                errors.append("Due date cannot be before invoice date.")

        except (ValueError, TypeError):
            errors.append("Invalid due date.")

    # 4. Supplier
    if not invoice_data.get("supplier_name"):
        errors.append("Supplier name is missing.")

    # 5. Currency
    if not invoice_data.get("currency"):
        errors.append("Invoice currency is missing.")

    # 6. Items
    items = invoice_data.get("items")

    if not isinstance(items, list) or not items:
        errors.append("Invoice must contain at least one item.")
        items = []

    original_subtotal = 0
    item_discount_total = 0

    for index, item in enumerate(items, start=1):

        if not isinstance(item, dict):
            errors.append(f"Item {index}: Invalid item data.")
            continue

        item_name = item.get("item_name")
        quantity = item.get("quantity")
        rate = item.get("rate")
        amount = item.get("amount")

        if not item_name:
            errors.append(f"Item {index}: Item name is missing.")

        if quantity is None or flt(quantity) <= 0:
            errors.append(
                f"Item {index}: Quantity must be greater than zero."
            )
            continue

        if rate is None or flt(rate) < 0:
            errors.append(
                f"Item {index}: Rate is missing or negative."
            )
            continue

        expected_amount = flt(quantity) * flt(rate)

        if amount is None:
            warnings.append(
                f"Item {index}: Amount is missing."
            )
            amount = expected_amount

        elif abs(flt(amount) - expected_amount) > 0.01:
            errors.append(
                f"Item {index}: Amount does not match quantity multiplied by rate."
            )

        original_amount = flt(amount)

        item_discount = item.get("discount_amount")
        discount_percentage = item.get("discount_percentage")

        if discount_percentage is not None:
            discount_percentage = flt(discount_percentage)

            
            if discount_percentage < 0 or discount_percentage > 100:
                errors.append(
                    f"Item {index}: Invalid discount percentage."
                )
                discount_percentage = None

        if item_discount is not None:
            item_discount = flt(item_discount)

            if discount_percentage is not None:
                expected_discount = (
                    original_amount * discount_percentage / 100
                )

                if abs(item_discount - expected_discount) > 0.01:
                    errors.append(
                        f"Item {index}: Discount amount does not match discount percentage."
                    )

        elif discount_percentage is not None:
            item_discount = (
                original_amount * discount_percentage / 100
            )

        else:
            item_discount = 0

        

        if item_discount < 0 or item_discount > original_amount:
            errors.append(
                f"Item {index}: Invalid discount amount."
            )
            item_discount = 0

        original_subtotal += original_amount
        item_discount_total += item_discount


    # 7. Subtotal and discounts

    discount_base = original_subtotal - item_discount_total

    invoice_discount = invoice_data.get("discount_amount")
    invoice_discount_percentage = invoice_data.get("discount_percentage")

    if invoice_discount is not None:
        invoice_discount = flt(invoice_discount)

    if invoice_discount_percentage is not None:
        invoice_discount_percentage = flt(invoice_discount_percentage)

        if not 0 <= invoice_discount_percentage <= 100:
            errors.append("Invalid invoice-level discount.")
            invoice_discount = 0

        else:
            expected_discount = (
                discount_base * invoice_discount_percentage / 100
            )

            if invoice_discount is not None:
                if abs(invoice_discount - expected_discount) > 0.01:
                    errors.append(
                        "Invoice discount amount does not match discount percentage."
                    )
            else:
                invoice_discount = expected_discount

    elif invoice_discount is None:
        invoice_discount = 0

    if invoice_discount < 0 or invoice_discount > discount_base:
        errors.append("Invalid invoice-level discount.")
        invoice_discount = 0

    calculated_subtotal = (
        original_subtotal - item_discount_total - invoice_discount
    )

    subtotal = invoice_data.get("subtotal")

    if subtotal is None:
        errors.append("Invoice subtotal is missing.")

    elif abs(flt(subtotal) - calculated_subtotal) > 0.01:
        errors.append(
            "Invoice subtotal does not match item amounts after discounts."
        )

    # 8. Taxes
    taxes = invoice_data.get("taxes", [])

    if not isinstance(taxes, list):
        errors.append("Invalid tax details.")
        taxes = []

    calculated_tax = 0

    for index, tax in enumerate(taxes, start=1):

        if not isinstance(tax, dict):
            errors.append(f"Tax {index}: Invalid tax data.")
            continue

        tax_amount = tax.get("amount")
        tax_rate = tax.get("rate")
        description = tax.get("description")

        if description and tax_rate is not None:
            match = re.search(
                r"(\d+(?:\.\d+)?)\s*%",
                description
            )

            if match:
                description_rate = flt(match.group(1))

                if abs(description_rate - flt(tax_rate)) > 0.001:
                    errors.append(
                        f"Tax {index}: Tax description rate does not "
                        "match extracted tax rate."
                    )

        if tax_amount is None or flt(tax_amount) < 0:
            errors.append(
                f"Tax {index}: Tax amount is missing or negative."
            )
            continue

        if tax_rate is None or flt(tax_rate) < 0:
            warnings.append(
                f"Tax {index}: Tax rate is missing or invalid."
            )
        else:
            taxable_amount = tax.get("taxable_amount")

            if taxable_amount is None:
                taxable_amount = calculated_subtotal

            expected_tax = (
                flt(taxable_amount) * flt(tax_rate) / 100
            )

            if abs(flt(tax_amount) - expected_tax) > 0.01:
                errors.append(
                    f"Tax {index}: Tax amount does not match "
                    "taxable amount and tax rate."
                )

        calculated_tax += flt(tax_amount)



    # 9. Grand total
    grand_total = invoice_data.get("grand_total")

    if grand_total is None:
        errors.append("Grand total is missing.")

    elif flt(grand_total) < 0:
        errors.append("Grand total cannot be negative.")

    elif subtotal is not None:
        expected_total = flt(subtotal) + calculated_tax

        difference = abs(flt(grand_total) - expected_total)

        tolerance = 1.00

        if difference > tolerance:
            errors.append(
                "Grand total does not match subtotal plus taxes."
            )

        elif difference > 0.001:
            warnings.append(
                f"Minor rounding difference detected: "
                f"{round(difference, 2)}."
            )
    
    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "calculated_subtotal": round(calculated_subtotal, 2),
        "calculated_tax": round(calculated_tax, 2),
        "grand_total": (
            flt(grand_total)
            if grand_total is not None else None
        )
    }

