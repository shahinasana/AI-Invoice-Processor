

frappe.ui.form.on("Invoice Upload", {
	refresh(frm) {
		if (frm.is_new() || !frm.doc.pdf_attachment) return;

		frm.add_custom_button(__("Process PDF"), async () => {
			try {
				const res = await frappe.xcall(
					"ai_invoice_processor.api.invoice.enqueue_pdf_processing",
					{
						doc_name: frm.doc.name,
						file_url: frm.doc.pdf_attachment,
						override: 0
					}
				);

				frappe.show_alert({
					message: __("PDF added to background queue."),
					indicator: "green"
				}, 5);

				watch_invoice_processing(frm.doc.name);

			} catch (e) {
				frappe.msgprint({
					title: __("Processing Failed"),
					message: e.message || __("Could not enqueue PDF."),
					indicator: "red"
				});
			}
		});
	}
});



function watch_invoice_processing(upload_name) {
	const check = async () => {
		try {
			const r = await frappe.db.get_value(
				"Invoice Upload",
				upload_name,
				"processing_status"
			);

			const status = r.message?.processing_status;

			if (status && !["Queued", "Processing"].includes(status)) {
				frappe.show_alert({
					message: __("Processing finished: {0}", [status]),
					indicator: status === "Completed" ? "green" : "orange"
				}, 10);

				cur_frm.reload_doc();
				return;
			}
		} catch (e) {
			console.error(e);
		}

		setTimeout(check, 3000);
	};

	setTimeout(check, 2000);
}
