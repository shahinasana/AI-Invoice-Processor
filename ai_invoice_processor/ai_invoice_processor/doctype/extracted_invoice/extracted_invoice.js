function run_process_invoice(frm) {
	if (frm.is_new()) return;

	const target_doc = frm.doc.upload_batch || frm.doc.name;
	const force_reprocess = frm.doc.processing_status === "Completed" ? 1 : 0;

	frappe.call({
		method: "ai_invoice_processor.api.invoice.process_pdf_upload",
		args: {
			doc_name: target_doc,
			force_reprocess: force_reprocess,
		},
		freeze: true,
		freeze_message: __("Processing invoice..."),
		callback(r) {
			const msg = (r && r.message) || {};
			if (msg.status === "already_processed") {
				frappe.show_alert({
					message: msg.message || __("Already processed."),
					indicator: "blue",
				});
			} else {
				frappe.show_alert({
					message: __("Invoice processing completed."),
					indicator: "green",
				});
			}
			frm.reload_doc();
		},
	});
}

frappe.ui.form.on("Extracted Invoice", {
	refresh(frm) {
		frm.trigger("render_review_workspace");
		frm.trigger("configure_actions");
		fetch_batch_siblings(frm);
		render_readiness_banner(frm);
	},

	processing_status(frm) {
		frm.trigger("render_review_workspace");
		frm.trigger("configure_actions");
	},

	validation_status(frm) {
		frm.trigger("render_review_workspace");
		frm.trigger("configure_actions");
	},

	duplicate_status(frm) {
		frm.trigger("render_review_workspace");
		frm.trigger("configure_actions");
	},

	supplier(frm) {
		frm.trigger("render_review_workspace");
		frm.trigger("configure_actions");
	},

	render_review_workspace(frm) {
		const wrapper = get_review_wrapper(frm);
		if (!wrapper) return;

		const parsed = safe_parse_json(frm.doc.extracted_data);
		const blockers = get_approval_blockers(frm);
		const warnings = collect_warnings(frm, parsed);
		const item_summary = summarize_items(frm);
		const tax_summary = summarize_taxes(frm);

		wrapper.html(`
			<div class="ai-inv-review" style="display:flex;flex-direction:column;gap:12px;margin:8px 0 14px;">
				${render_overview_card(frm, parsed)}
				${render_diagnostics_card(frm, blockers, warnings)}
				${render_summary_strip(item_summary, tax_summary)}
			</div>
		`);

		configure_child_grids(frm);
	},

	configure_actions(frm) {
		frm.clear_custom_buttons();

		if (frm.is_new()) return;

		const is_processing = frm.doc.processing_status === "Processing";
		const process_btn = frm.add_custom_button(
			frm.doc.processing_status === "Completed" ? __("Re-process Invoice") : __("Process Invoice"),
			() => run_process_invoice(frm)
		);
		if (is_processing) {
			process_btn.prop("disabled", true);
		}

		const blockers = get_approval_blockers(frm);
		const already_created = Boolean(frm.doc.purchase_invoice);
		const create_label = already_created
			? __("Purchase Invoice Created")
			: __("Create Purchase Invoice");

		const create_btn = frm.add_custom_button(
			create_label,
			() => confirm_and_create_purchase_invoice(frm),
			__("Actions")
		);

		if (already_created || blockers.length > 0 || is_processing) {
			create_btn.prop("disabled", true);
			create_btn.addClass("btn-default").removeClass("btn-primary");
		} else {
			create_btn.addClass("btn-primary");
		}

		if (already_created) {
			frm.add_custom_button(
				__("Open Purchase Invoice"),
				() => frappe.set_route("Form", "Purchase Invoice", frm.doc.purchase_invoice)
			);
		}
	},
});

frappe.ui.form.on("Extracted Invoice Item", {
	matched_item(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (row.matched_item && (!row.match_status || row.match_status === "Missing" || row.match_status === "Unmatched")) {
			frappe.model.set_value(cdt, cdn, "match_status", "Matched");
		}
		frm.trigger("render_review_workspace");
		frm.trigger("configure_actions");
	},

	match_status(frm) {
		frm.trigger("render_review_workspace");
		frm.trigger("configure_actions");
	},

	quantity(frm, cdt, cdn) {
		recompute_item_amounts(cdt, cdn);
	},

	rate(frm, cdt, cdn) {
		recompute_item_amounts(cdt, cdn);
	},

	discount_percentage(frm, cdt, cdn) {
		recompute_item_amounts(cdt, cdn);
	},
});

function get_review_wrapper(frm) {
	if (!frm.fields_dict.review_instructions) return null;
	const $wrapper = frm.fields_dict.review_instructions.$wrapper;
	let $container = $wrapper.find(".ai-inv-workspace-container");
	if (!$container.length) {
		$container = $('<div class="ai-inv-workspace-container"></div>').appendTo($wrapper);
	}
	return $container;
}

function safe_parse_json(raw) {
	if (!raw) return {};
	if (typeof raw === "object") return raw;
	try {
		return JSON.parse(raw);
	} catch (e) {
		return {};
	}
}

function badge_html(label, color) {
	return `<span class="indicator-pill ${color}" style="font-weight:600;">${frappe.utils.escape_html(label || "Unknown")}</span>`;
}

function status_color(val, map) {
	return map[val] || "gray";
}

function render_overview_card(frm, parsed) {
	const proc_color = status_color(frm.doc.processing_status, {
		Completed: "green",
		Processing: "blue",
		Failed: "red",
		Pending: "orange",
	});
	const val_color = status_color(frm.doc.validation_status, {
		Valid: "green",
		Invalid: "red",
		"Not Validated": "orange",
	});
	const dup_color = status_color(frm.doc.duplicate_status, {
		Unique: "green",
		Duplicate: "red",
		"Not Checked": "orange",
	});

	const extracted_supplier =
		parsed.supplier_name || parsed.supplier || (parsed.vendor && parsed.vendor.name) || "";
	const grand_total = parsed.grand_total ?? parsed.total ?? "";

	return `
		<div class="frappe-card" style="padding:14px 16px;border:1px solid var(--border-color);border-radius:8px;">
			<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
				<div style="font-weight:700;font-size:14px;">${__("Invoice Review Overview")}</div>
				<div style="display:flex;gap:6px;flex-wrap:wrap;">
					${badge_html(`Processing: ${frm.doc.processing_status || "Pending"}`, proc_color)}
					${badge_html(`Validation: ${frm.doc.validation_status || "Not Validated"}`, val_color)}
					${badge_html(`Already Processed: ${frm.doc.duplicate_status || "Not Checked"}`, dup_color)}
				</div>
			</div>
			<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;font-size:12.5px;">
				<div><span class="text-muted">${__("Supplier")}:</span><br><strong>${frappe.utils.escape_html(frm.doc.supplier || "—")}</strong></div>
				<div><span class="text-muted">${__("Extracted Supplier")}:</span><br><strong>${frappe.utils.escape_html(extracted_supplier || "—")}</strong></div>
				<div><span class="text-muted">${__("Invoice No")}:</span><br><strong>${frappe.utils.escape_html(frm.doc.supplier_invoice_no || "—")}</strong></div>
				<div><span class="text-muted">${__("Invoice Date")}:</span><br><strong>${frappe.utils.escape_html(frm.doc.invoice_date || "—")}</strong></div>
				<div><span class="text-muted">${__("Due Date")}:</span><br><strong>${frappe.utils.escape_html(frm.doc.due_date || "—")}</strong></div>
				<div><span class="text-muted">${__("Currency / Total")}:</span><br><strong>${frappe.utils.escape_html(frm.doc.currency || "")} ${grand_total !== "" ? frappe.utils.escape_html(String(grand_total)) : "—"}</strong></div>
			</div>
		</div>
	`;
}

function collect_warnings(frm, parsed) {
	const warnings = [];
	if (frm.doc.validation_warnings) {
		warnings.push(frm.doc.validation_warnings);
	}

	const extracted_supplier = (
		parsed.supplier_name ||
		parsed.supplier ||
		(parsed.vendor && parsed.vendor.name) ||
		""
	)
		.trim()
		.toLowerCase();
	const selected_supplier = (frm.doc.supplier || "").trim().toLowerCase();

	if (extracted_supplier && selected_supplier && extracted_supplier !== selected_supplier) {
		warnings.push(
			__("Supplier mismatch: Form has '{0}' but extracted data shows '{1}'. Verify before creating a Draft Purchase Invoice.", [
				frm.doc.supplier,
				parsed.supplier_name || parsed.supplier || parsed.vendor.name,
			])
		);
	}

	if (frm.doc.duplicate_status === "Already Processed") {
		warnings.push(__("Already processed invoice detected. Resolve before creating a Purchase Invoice."));
	} else if (!frm.doc.duplicate_status || frm.doc.duplicate_status === "Not Checked") {
		warnings.push(__("Document check has not completed yet."));
	}

	if (frm.doc.review_required) {
		warnings.push(__("Manual review is required for one or more extracted fields or item matches."));
	}

	return warnings;
}

function get_approval_blockers(frm) {
	const blockers = [];

	if (frm.doc.purchase_invoice) {
		blockers.push(__("Draft Purchase Invoice {0} is already linked.", [frm.doc.purchase_invoice]));
	}
	if (frm.doc.processing_status !== "Completed") {
		blockers.push(__("Processing status must be Completed."));
	}
	if (frm.doc.validation_status !== "Valid") {
		blockers.push(__("Validation status must be Valid."));
	}
	if (!frm.doc.supplier) {
		blockers.push(__("Supplier must be selected."));
	}
	if (frm.doc.duplicate_status === "Already Processed") {
		blockers.push(__("Already Processed invoice cannot proceed without resolution."));
	}
	if (!frm.doc.duplicate_status || frm.doc.duplicate_status === "Not Checked") {
		blockers.push(__("Document check must finish before approval."));
	}

	const items = frm.doc.items || [];
	if (!items.length) {
		blockers.push(__("At least one invoice item is required."));
	} else {
		const unmatched = items.filter((r) => !r.matched_item);
		if (unmatched.length) {
			blockers.push(__("{0} item row(s) still need an ERPNext Matched Item.", [unmatched.length]));
		}
	}

	return blockers;
}

function render_diagnostics_card(frm, blockers, warnings) {
	const errors = frm.doc.validation_errors ? [frm.doc.validation_errors] : [];
	const render_list = (title, rows, cls) => {
		if (!rows.length) return "";
		const lis = rows.map((r) => `<li>${frappe.utils.escape_html(String(r))}</li>`).join("");
		return `<div class="${cls}" style="padding:10px 12px;border-radius:6px;margin-top:8px;">
			<strong>${title}</strong>
			<ul style="margin:4px 0 0 18px;">${lis}</ul>
		</div>`;
	};

	const err_html = render_list(__("Validation Errors"), errors, "alert alert-danger");
	const warn_html = render_list(__("Warnings & Review Notes"), warnings, "alert alert-warning");
	const block_html = render_list(__("Approval Checklist (Disabled Until Resolved)"), blockers, "alert alert-info");

	if (!err_html && !warn_html && !block_html) {
		return `<div class="alert alert-success" style="margin:0;">${__("All checks passed. Ready to create a Draft Purchase Invoice.")}</div>`;
	}

	return `${err_html}${warn_html}${block_html}`;
}

function summarize_items(frm) {
	const rows = frm.doc.items || [];
	let matched = 0;
	let subtotal = 0;

	rows.forEach((r) => {
		if (r.matched_item) matched += 1;
		subtotal += flt(r.amount);
	});

	return { count: rows.length, matched, subtotal };
}

function summarize_taxes(frm) {
	const rows = frm.doc.taxes || [];
	const total_tax = rows.reduce((acc, r) => acc + flt(r.amount), 0);
	return { count: rows.length, total_tax };
}

function render_summary_strip(items, taxes) {
	return `
		<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px;">
			<div class="frappe-card" style="padding:10px 14px;border:1px solid var(--border-color);border-radius:8px;">
				<div class="text-muted" style="font-size:12px;">${__("Items Matched")}</div>
				<div style="font-size:16px;font-weight:700;">${items.matched} / ${items.count}</div>
			</div>
			<div class="frappe-card" style="padding:10px 14px;border:1px solid var(--border-color);border-radius:8px;">
				<div class="text-muted" style="font-size:12px;">${__("Items Subtotal")}</div>
				<div style="font-size:16px;font-weight:700;">${frappe.format(items.subtotal, { fieldtype: "Currency" })}</div>
			</div>
			<div class="frappe-card" style="padding:10px 14px;border:1px solid var(--border-color);border-radius:8px;">
				<div class="text-muted" style="font-size:12px;">${__("Taxes Total")}</div>
				<div style="font-size:16px;font-weight:700;">${frappe.format(taxes.total_tax, { fieldtype: "Currency" })} (${taxes.count})</div>
			</div>
		</div>
	`;
}

function configure_child_grids(frm) {
	const item_grid = frm.fields_dict.items && frm.fields_dict.items.grid;
	if (item_grid) {
		item_grid.update_docfield_property("matched_item", "in_list_view", 1);
		item_grid.update_docfield_property("match_status", "in_list_view", 1);
		item_grid.update_docfield_property("match_similarity", "in_list_view", 1);
		item_grid.update_docfield_property("quantity", "in_list_view", 1);
		item_grid.update_docfield_property("rate", "in_list_view", 1);
		item_grid.update_docfield_property("amount", "in_list_view", 1);
		item_grid.refresh();
	}
}

function recompute_item_amounts(cdt, cdn) {
	const row = locals[cdt][cdn];
	const qty = flt(row.quantity);
	const rate = flt(row.rate);
	const disc_pct = flt(row.discount_percentage);
	const gross = qty * rate;
	const disc_amt = (gross * disc_pct) / 100;
	const taxable = gross - disc_amt;

	frappe.model.set_value(cdt, cdn, "discount_amount", disc_amt);
	frappe.model.set_value(cdt, cdn, "taxable_amount", taxable);
	frappe.model.set_value(cdt, cdn, "amount", taxable);
}


function confirm_and_create_purchase_invoice(frm) {
	const blockers = get_approval_blockers(frm);
	if (blockers.length) {
		frappe.msgprint({
			title: __("Approval Blocked"),
			indicator: "red",
			message: blockers.join("<br>"),
		});
		return;
	}

	frappe.confirm(
		__("Create a <b>Draft</b> ERPNext Purchase Invoice for supplier <b>{0}</b>? It will not be submitted automatically.", [
			frappe.utils.escape_html(frm.doc.supplier),
		]),
		() => {
			frappe.call({
                method: "ai_invoice_processor.api.invoice.create_purchase_invoice",
                args: {
                    doc_name: frm.doc.name,
                    allow_duplicate_override: frm.doc.duplicate_status === "Already Processed" ? 1 : 0,
                },
                freeze: true,
                freeze_message: __("Creating Draft Purchase Invoice..."),
                callback(r) {
                    frm.reload_doc();
                },
            });
		}
	);
}

function fetch_batch_siblings(frm) {
	if (frm.is_new() || !frm.doc.name) {
		frm._batch_siblings = [];
		frm.trigger("render_review_workspace");
		return;
	}

	frappe.call({
		method: "ai_invoice_processor.api.invoice.get_batch_siblings",
		args: { doc_name: frm.doc.name },
		callback(r) {
			frm._batch_siblings = r.message || [];
			frm.trigger("render_review_workspace");
		},
	});
}


function render_readiness_banner(frm) {
	if (frm.is_new()) return;

	frappe.call({
		method: "ai_invoice_processor.api.invoice.get_invoice_readiness",
		args: { doc_name: frm.doc.name },
		callback(r) {
			const data = r.message || {};
			if (!data.state) return;

			if (data.purchase_invoice) {
				frm.dashboard.set_headline_alert(
					__("Draft Purchase Invoice created: {0}", [
						`<a href="/app/purchase-invoice/${encodeURIComponent(data.purchase_invoice)}"><b>${frappe.utils.escape_html(data.purchase_invoice)}</b></a>`,
					]),
					"green"
				);
				return;
			}

			const batch_link = "";

			if (data.state === "ready" && data.review_required) {
				frm.dashboard.set_headline_alert(
					__("Invoice extracted successfully. Please review the extracted details before creating a Purchase Invoice.") + batch_link,
					"blue"
				);
				return;
			}

			if (data.state === "ready") {
				frm.dashboard.set_headline_alert(
					__("Ready for Draft Purchase Invoice") + batch_link,
					"blue"
				);
				return;
			}

			const blockers = (data.blockers || [])
				.map((b) => `<li>${frappe.utils.escape_html(b.label)}</li>`)
				.join("");

			frm.dashboard.set_headline_alert(
				`<div><b>${__("Blocked from creating Purchase Invoice")}</b>${batch_link}<ul style="margin:6px 0 0 18px;">${blockers}</ul></div>`,
				"orange"
			);
		},
	});
}
