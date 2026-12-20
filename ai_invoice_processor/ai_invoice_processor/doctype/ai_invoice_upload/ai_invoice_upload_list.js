(function () {
	const DOCTYPE = "AI Invoice Upload";
	const PDF_FIELD = "pdf_attachment";
	const METHOD = "ai_invoice_processor.api.invoice.process_pdf_upload";
	// 0 = a person reviews every invoice before any Draft Purchase Invoice exists.
	// Set to 1 only if you really want drafts created automatically.
	const AUTO_CREATE_DRAFT_PI = 0;

	const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
	const link = (dt, name) => frappe.utils.get_form_link(dt, name, true);

	function call_process(doc_name, file_url, override) {
		return frappe.xcall(METHOD, {
			doc_name: doc_name,
			upload_name: doc_name,
			file_url: file_url,
			auto_create_draft_pi: AUTO_CREATE_DRAFT_PI,
			allow_duplicate_override: override ? 1 : 0,
		});
	}

	function ask_override(res) {
		const records = (res.records || []).map((n) => link("AI Purchase Invoice", n)).join(", ");
		return new Promise((resolve) => {
			frappe.confirm(
				`${esc(res.message || __("This PDF was already processed."))}<br><br>
				${__("Existing AI Purchase Invoices")}: ${records || "-"}<br><br>
				<b>${__("Process it again anyway?")}</b>`,
				() => resolve(true),
				() => resolve(false)
			);
		});
	}

	async function process_file(file_doc) {
		const file_url = file_doc.file_url;
		const result = { file: file_doc.file_name || file_url };
		const busy = __("Processing {0} with AI. This can take a minute...", [result.file]);

		try {
			// 1. Create the AI Invoice Upload record
			const doc = await frappe.db.insert({ doctype: DOCTYPE, [PDF_FIELD]: file_url });
			result.upload = doc.name;

			// 2. Attach the uploaded File to that record
			await frappe
				.xcall("frappe.client.set_value", {
					doctype: "File",
					name: file_doc.name,
					fieldname: {
						attached_to_doctype: DOCTYPE,
						attached_to_name: doc.name,
						attached_to_field: PDF_FIELD,
					},
				})
				.catch(() => {});

			// 3. Process it right away
			frappe.dom.freeze(busy);
			let res = await call_process(doc.name, file_url, false);

			if (res && res.status === "duplicate_pack") {
				frappe.dom.unfreeze();
				if (!(await ask_override(res))) {
					await frappe.xcall("frappe.client.delete", { doctype: DOCTYPE, name: doc.name }).catch(() => {});
					result.skipped = __("Already processed in {0}", [res.existing_batch]);
					return result;
				}
				frappe.dom.freeze(busy);
				res = await call_process(doc.name, file_url, true);
			}

			result.created = (res && res.created_docs) || [];
			result.raw = res;
		} catch (e) {
			result.error = (e && e.message) || (typeof e === "string" ? e : __("Processing failed. Check the Error Log."));
		} finally {
			frappe.dom.unfreeze();
		}
		return result;
	}

	function show_summary(results) {
		const rows = results.map((r) => {
			if (r.error) return `<li class="text-danger"><b>${esc(r.file)}</b>: ${esc(r.error)}</li>`;
			if (r.skipped) return `<li><b>${esc(r.file)}</b>: ${esc(r.skipped)}</li>`;
			if (!r.created.length) {
				return `<li class="text-warning"><b>${esc(r.file)}</b>: ${__("no AI Purchase Invoice was created")}<pre>${esc(JSON.stringify(r.raw, null, 2))}</pre></li>`;
			}
			return `<li><b>${esc(r.file)}</b>: ${r.created.map((n) => link("AI Purchase Invoice", n)).join(", ")}</li>`;
		});
		frappe.msgprint({ title: __("Upload results"), message: `<ul>${rows.join("")}</ul>` });
	}

	function open_upload_dialog(listview) {
		const uploaded = [];
		let uploader;

		const start = async () => {
			if (!uploaded.length) return;
			const results = [];
			for (const f of uploaded.splice(0)) results.push(await process_file(f));
			show_summary(results);
			listview.refresh();
		};
		const start_later = frappe.utils.debounce(start, 1500);

		uploader = new frappe.ui.FileUploader({
			dialog_title: __("Upload Invoice PDF"),
			allow_multiple: true,
			disable_file_browser: true,
			restrictions: { allowed_file_types: [".pdf"] },
			on_success(file_doc) {
				uploaded.push(file_doc);
				if (!uploader || !uploader.dialog) start_later();
			},
		});

		// Start processing once the upload dialog has closed, so the loading screen is visible
		if (uploader.dialog) uploader.dialog.$wrapper.on("hidden.bs.modal", start);
	}

	function setup_button(listview) {
		if (!frappe.model.can_create(DOCTYPE)) return;
		listview.make_new_doc = () => open_upload_dialog(listview);
		listview.page.set_primary_action(__("Upload PDF"), () => open_upload_dialog(listview), "upload");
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