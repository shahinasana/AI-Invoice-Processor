
(function () {
	const DOCTYPE = "Invoice Upload";
	const PDF_FIELD = "pdf_attachment";

	function process_file(file_doc) {
		const file_url = file_doc.file_url;

		return (async () => {
			const result = {
				file: file_doc.file_name || file_url,
			};

			try {
				// Create Invoice Upload record
				const doc = await frappe.db.insert({
					doctype: DOCTYPE,
					[PDF_FIELD]: file_url,
				});

				result.upload = doc.name;

				// Attach uploaded PDF
				await frappe.xcall("frappe.client.set_value", {
					doctype: "File",
					name: file_doc.name,
					fieldname: {
						attached_to_doctype: DOCTYPE,
						attached_to_name: doc.name,
						attached_to_field: PDF_FIELD,
					},
				});

				// Enqueue background processing
				const res = await frappe.xcall(
					"ai_invoice_processor.api.invoice.enqueue_pdf_processing",
					{
						doc_name: doc.name,
						file_url: file_url,
						override: 0,
					}
				);

				result.status = res.status || "queued";

			} catch (e) {
				result.error =
					e?.message ||
					(typeof e === "string"
						? e
						: __("Failed to enqueue PDF processing."));
			}

			return result;
		})();
	}

	function show_summary(results) {
		const queued = results.filter(r => !r.error).length;
		const failed = results.filter(r => r.error).length;

		if (queued) {
			frappe.show_alert({
				message: `
					<p>${__("PDF added to background queue.")}</p>
					${failed ? `<p class="text-danger">${__("Some PDFs failed to upload.")}</p>` : ""}
				`,
				indicator: "green",
			}, 5);
		} else {
			frappe.show_alert({
				message: `<p>${__("No PDFs were added to the processing queue.")}</p>`,
				indicator: "red",
			}, 5);
		}

		results
			.filter(r => !r.error && r.upload)
			.forEach(r => watch_invoice_processing(r.upload));
	}


	function watch_invoice_processing(upload_name) {
		const started = Date.now();
		const MAX_WAIT_MS = 20 * 60 * 1000;
	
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
						message: __("PDF processing finished"),
					}, 10);
	
					if (typeof cur_list !== "undefined" &&
						cur_list?.doctype === "Invoice Upload") {
						cur_list.refresh();
					}
	
					return;
				}
			} catch (e) {
				console.error("Invoice processing status check failed:", e);
			}
	
			if (Date.now() - started < MAX_WAIT_MS) {
				setTimeout(check, 3000);
			}
		};
	
		setTimeout(check, 2000);
	}
	

	function open_upload_dialog(listview) {
		const uploaded = [];

		const uploader = new frappe.ui.FileUploader({
			dialog_title: __("Upload Invoice PDF"),
			allow_multiple: true,
			disable_file_browser: true,
			restrictions: {
				allowed_file_types: [".pdf"],
			},
			on_success(file_doc) {
				uploaded.push(file_doc);
			},
		});

		// Process files after upload dialog closes
		if (uploader.dialog) {
			uploader.dialog.$wrapper.on("hidden.bs.modal", async () => {
				if (!uploaded.length) return;

				const results = [];

				for (const file of uploaded) {
					results.push(await process_file(file));
				}

				show_summary(results);
				listview.refresh();
			});
		}
	}

	function setup_button(listview) {
		if (!frappe.model.can_create(DOCTYPE)) return;

		listview.make_new_doc = () => open_upload_dialog(listview);

		listview.page.set_primary_action(
			__("Upload PDF"),
			() => open_upload_dialog(listview),
			"upload"
		);
	}

	frappe.listview_settings[DOCTYPE] = {
		onload(listview) {
			setup_button(listview);
		},
		refresh(listview) {
			setup_button(listview);
		},
	};
})();
