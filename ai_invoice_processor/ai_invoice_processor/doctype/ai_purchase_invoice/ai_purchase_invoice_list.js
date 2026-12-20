frappe.listview_settings["AI Purchase Invoice"] = {
	add_fields: ["supplier", "supplier_invoice_no", "duplicate_status", "purchase_invoice", "upload_batch"],

	get_indicator(doc) {
		if (doc.purchase_invoice) {
			return [__("PI Created"), "green", "purchase_invoice,is,set"];
		}
		if (doc.duplicate_status === "Duplicate") {
			return [__("Duplicate"), "orange", "duplicate_status,=,Duplicate"];
		}
		if (!doc.supplier) {
			return [__("No Supplier"), "red", "supplier,is,set"];
		}
		return [__("Needs Review"), "blue", "purchase_invoice,is,not set"];
	},

	onload(listview) {
		listview.page.add_action_item(__("Create Draft Purchase Invoices"), () => {
			const selected = listview.get_checked_items();
			if (!selected.length) {
				frappe.msgprint(__("Select at least one AI Purchase Invoice first."));
				return;
			}

			frappe.confirm(
				__("Create Draft Purchase Invoices (docstatus = 0) for {0} selected record(s)? Blocked rows will be skipped.", [selected.length]),
				async () => {
					const created = [];
					const skipped = [];

					for (const row of selected) {
						try {
							const r = await frappe.call({
								method: "ai_invoice_processor.api.invoice.create_purchase_invoice",
								args: { doc_name: row.name, allow_duplicate_override: 0 },
							});
							const pi = r.message && r.message.purchase_invoice;
							if (pi) created.push(`${row.name} → ${pi}`);
						} catch (err) {
							skipped.push(row.name);
						}
					}

					listview.refresh();
					frappe.msgprint({
						title: __("Batch Draft PI Summary"),
						indicator: created.length ? "green" : "orange",
						message: [
							created.length ? `<b>Created:</b><br>${created.join("<br>")}` : "",
							skipped.length ? `<b>Skipped (blocked):</b><br>${skipped.join(", ")}` : "",
						].filter(Boolean).join("<br><br>"),
					});
				}
			);
		});
	},
};
