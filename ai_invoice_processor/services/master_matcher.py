
import frappe
from rapidfuzz import fuzz, process
import re


def extract_specs(text):
    regex = re

    text = (text or "").lower()
    specs = {}

    ram = regex.search(r'(\d+)\s*gb\s*ram', text)

    if ram:
        specs["ram"] = ram.group(1) + "gb"

    storage = regex.search(
        r'(\d+)\s*tb\s*(ssd|hdd)|(\d+)\s*gb\s*(ssd|hdd)',
        text
    )

    if storage:
        if storage.group(1):
            specs["storage"] = (
                storage.group(1) + "tb " + storage.group(2)
            )
        else:
            specs["storage"] = (
                storage.group(3) + "gb " + storage.group(4)
            )

    return specs


def compare_specs(invoice_specs, item_specs):

    if not invoice_specs:
        return "insufficient_data"

    unknown = []

    for key, invoice_value in invoice_specs.items():

        item_value = item_specs.get(key)

        if item_value is None:
            unknown.append(key)

        elif invoice_value != item_value:
            return "mismatch"

    if unknown:
        return "insufficient_data"

    return "compatible"


def normalize(value):
    """Normalize text for case-insensitive exact matching."""
    if not value:
        return ""
    return " ".join(str(value).strip().casefold().split())


def find_supplier(supplier_name):
    """Find an existing Supplier without creating one."""

    if not supplier_name:
        return {
            "status": "missing",
            "message": "Supplier name is missing."
        }

    candidates = frappe.get_all(
        "Supplier",
        filters={"supplier_name": supplier_name.strip()},
        or_filters=[{"name": supplier_name.strip()}],
        fields=["name", "supplier_name"]
    )

    matches = [
        row for row in candidates
        if normalize(row.supplier_name) == normalize(supplier_name)
        or normalize(row.name) == normalize(supplier_name)
    ]

    if len(matches) == 1:
        return {
            "status": "matched",
            "supplier": matches[0].name,
            "supplier_name": matches[0].supplier_name
        }

    if len(matches) > 1:
        return {
            "status": "ambiguous",
            "matches": matches,
            "message": "Multiple suppliers match this name."
        }

    return {
        "status": "missing",
        "message": f"Supplier '{supplier_name}' does not exist."
    }






def find_item(item_name=None, supplier_name=None, supplier_part_no=None):
    """Find an Item using supplier code, exact matching and fuzzy matching."""

    if not item_name and not supplier_part_no:
        return {
            "status": "missing",
            "message": "Item name or supplier item code is required."
        }

    warnings = []

    invoice_specs = extract_specs(item_name)

    def verify_item(item_code, match_type, item_name_value, similarity=None):
        """Verify extracted specifications against an ERPNext Item."""

        item_specs = extract_specs(item_name_value)
        spec_result = compare_specs(invoice_specs, item_specs)

        result = {
            "item_code": item_code,
            "item_name": item_name_value,
            "match_type": match_type,
            "specification_status": spec_result,
            "warnings": []
        }

        if similarity is not None:
            result["similarity"] = round(similarity, 2)

        if spec_result == "mismatch":
            result.update({
                "status": "requires_review",
                "message": "Item specifications conflict with invoice."
            })
            return result

        if invoice_specs and spec_result == "insufficient_data":
            result.update({
                "status": "requires_review",
                "message": "ERPNext Item specifications are incomplete.",
                "warnings": [
                    "Invoice specifications could not be fully verified."
                ]
            })
            return result

        if not invoice_specs:
            result["specification_status"] = "not_provided"

        if match_type in ("exact", "supplier_part_no"):
            result["status"] = "matched"
        else:
            result["status"] = "possible_match"

        if result["status"] == "possible_match":
            result["message"] = "Similar Item found. Confirmation required."

        return result


    # 1. Supplier-specific Item code
    if supplier_part_no:
        if supplier_name:
            supplier_matches = frappe.get_all(
                "Item Supplier",
                filters={"supplier": supplier_name},
                fields=["parent", "supplier_part_no"]
            )

            matching_parents = list({
                row.parent
                for row in supplier_matches
                if normalize(row.supplier_part_no)
                == normalize(supplier_part_no)
            })

            if len(matching_parents) == 1:
                item = frappe.get_doc("Item", matching_parents[0])

                result = verify_item(
                    item.item_code,
                    "supplier_part_no",
                    item.item_name
                )

                if result["status"] == "matched":
                    result["warnings"] = []

                return result

            if len(matching_parents) > 1:
                return {
                    "status": "ambiguous",
                    "message": "Supplier item code matches multiple Items.",
                    "candidates": matching_parents
                }

            warnings.append(
                "Supplier part number did not match any Item for this supplier."
            )
        else:
            warnings.append(
                "Supplier could not be identified to verify supplier part number."
            )

    if not item_name:
        return {
            "status": "missing",
            "message": "No matching supplier item code or item name found.",
            "warnings": warnings
        }

    search_name = normalize(item_name)

    candidates = frappe.get_all(
        "Item",
        fields=["name", "item_code", "item_name"]
    )

    # 2. Exact matching
    exact_matches = [
        row for row in candidates
        if search_name in {
            normalize(row.item_code),
            normalize(row.name),
            normalize(row.item_name)
        }
    ]

    if len(exact_matches) == 1:
        result = verify_item(
            exact_matches[0].item_code,
            "exact",
            exact_matches[0].item_name
        )

        if warnings:
            result["warnings"].extend(warnings)

            if result["status"] == "matched":
                result["status"] = "requires_review"
                result["message"] = (
                    "Supplier part number could not be verified."
                )

        return result

    if len(exact_matches) > 1:
        return {
            "status": "ambiguous",
            "candidates": exact_matches,
            "warnings": warnings
        }

    # 3. Fuzzy matching
    choices = {
        row.name: row.item_name
        for row in candidates
        if row.item_name
    }

    fuzzy_matches = process.extract(
        item_name,
        choices,
        scorer=fuzz.token_set_ratio,
        limit=5,
        score_cutoff=60
    )

    compatible_candidates = []

    for name, score, code in fuzzy_matches:
        candidate = next(
            (row for row in candidates if row.name == code),
            None
        )

        if not candidate:
            continue

        item_specs = extract_specs(candidate.item_name)

        spec_result = compare_specs(
            invoice_specs,
            item_specs
        )

        if spec_result == "mismatch":
            continue

        compatible_candidates.append({
            "item_code": candidate.item_code,
            "item_name": candidate.item_name,
            "similarity": round(score, 2),
            "specification_status": spec_result
        })

    if compatible_candidates:
        return {
            "status": "possible_match",
            "message": "Similar Items found. Confirmation required.",
            "warnings": warnings,
            "candidates": compatible_candidates
        }

    return {
        "status": "missing",
        "message": "No compatible Item found.",
        "warnings": warnings
    }


def match_invoice_masters(invoice_data):
    """Match invoice Supplier and Items with ERPNext masters."""

    if not isinstance(invoice_data, dict):
        frappe.throw("Invalid invoice data.")

    supplier_result = find_supplier(
        invoice_data.get("supplier_name")
    )

    items = invoice_data.get("items")

    if not isinstance(items, list) or not items:
        frappe.throw("Invoice contains no valid items.")

    item_results = []

    for item in items:
        if not isinstance(item, dict):
            frappe.throw("Invalid invoice item data.")

        item_name = item.get("item_name")

        item_result = find_item(
            item_name=item_name,
            supplier_name=supplier_result.get("supplier"),
            supplier_part_no=item.get("supplier_part_no")
        )

        item_results.append({
            "invoice_item_name": item_name,
            "match": item_result
        })

    all_matched = (
        supplier_result["status"] == "matched"
        and all(
            result["match"]["status"] == "matched"
            for result in item_results
        )
    )

    requires_review = (
        supplier_result["status"] != "matched"
        or any(
            result["match"]["status"] != "matched"
            or result["match"].get("warnings")
            for result in item_results
        )
    )

    return {
        "success": True,
        "all_matched": all_matched,
        "requires_review": requires_review,
        "ready_for_processing": all_matched and not requires_review,
        "supplier": supplier_result,
        "items": item_results
    }
