AI Invoice Processor for ERPNext

An AI-powered supplier invoice processing solution for ERPNext using Google Gemini AI. Automatically extract invoice information from PDF documents, validate extracted data, match suppliers and items, detect duplicate invoices, and create Draft Purchase Invoices.

Features

🤖 AI-Powered Invoice Extraction – Extract supplier invoice details from PDF documents using Google Gemini AI.

📄 PDF Invoice Processing – Upload supplier invoice PDFs for automated processing.

🏢 Supplier Matching – Match extracted supplier details with existing ERPNext Suppliers.

📦 Item Matching – Match extracted invoice items with existing ERPNext Items.

🔍 Invoice Validation – Validate invoice details before creating Purchase Invoices.

📅 Missing Information Detection – Identify missing supplier names, invoice dates, and other required information.

🔁 Duplicate Invoice Detection – Check duplicate supplier invoice numbers.

🧾 GST Validation – Validate GST amounts against item prices and applicable tax rates.

💰 Grand Total Validation – Identify discrepancies in invoice totals.

⚠️ Review Before Processing – Flag invoices that require manual review and correction.

📝 Draft Purchase Invoice Creation – Create ERPNext Purchase Invoices in Draft status after successful validation.

👤 User-Controlled Processing – Review and approve extracted information before creating accounting documents.

Invoice Processing Workflow

Upload supplier invoice PDF.

AI extracts invoice information.

Match suppliers and items with ERPNext records.

Validate invoice details.

Check duplicate invoice numbers.

Identify missing information and mismatches.

Review and correct validation issues.

Create a Draft Purchase Invoice in ERPNext.

Validation Scenarios

The application supports validation and review of different invoice scenarios:

Missing invoice date.

Missing supplier.

Duplicate supplier invoice number.

Grand total mismatch.

GST mismatch.

GST mismatch with the grand total available.

Item mismatch.

Requirements

Frappe Framework

ERPNext

Python

Google Gemini API Key

Internet connection for Gemini AI API access

Installation

Step 1: Navigate to your Frappe Bench

cd ~/frappe-bench

Step 2: Get the application

bench get-app https://github.com/shahinasana/AI-Invoice-Processor.git

Step 3: Install the application

Replace your-site-name with your ERPNext site name.

bench --site your-site-name install-app ai_invoice_processor

Step 4: Run migrations

bench --site your-site-name migrate

Step 5: Build application assets

bench build --app ai_invoice_processor

Step 6: Restart Bench

bench restart
