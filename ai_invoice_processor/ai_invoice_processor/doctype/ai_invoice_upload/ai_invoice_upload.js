frappe.ui.form.on("AI Invoice Upload", {
	refresh(frm) {
		if (frm.is_new() || !frm.doc.pdf_attachment) return;

		frm.add_custom_button(__("Process PDF Pack"), () => {
			frappe.call({
				method: "ai_invoice_processor.api.invoice.process_pdf_upload",
				args: { doc_name: frm.doc.name },
				freeze: true,
				freeze_message: __("Extracting invoices from PDF pack..."),
				callback(r) {
					frm.reload_doc();
					const msg = r.message || {};
					if (msg.status === "duplicate_pack") {
						frappe.msgprint({
							title: __("Duplicate PDF Pack"),
							message: __("This PDF pack was already processed in batch {0}.", [msg.existing_batch]),
							indicator: "orange",
						});
						return;
					}
					const recs = msg.records || [];
					frappe.msgprint({
						title: __("Invoices Created"),
						message: __("Created {0} AI Purchase Invoice records: {1}", [recs.length, recs.join(", ")]),
						indicator: "green",
					});
				},
			});
		});
	},
});
