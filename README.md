# AI Invoice Processor for ERPNext

An AI-powered supplier invoice processing solution for ERPNext using Google Gemini AI. Automatically extract invoice information from PDF documents, validate extracted data, match suppliers and items, detect duplicate invoices, and create Draft Purchase Invoices.

## Features

- 🤖 **AI-Powered Invoice Extraction** – Extract supplier invoice details from PDF documents using Google Gemini AI.
- 📄 **PDF Invoice Processing** – Upload supplier invoice PDFs for automated processing.
- 🏢 **Supplier Matching** – Match extracted supplier details with existing ERPNext Suppliers.
- 📦 **Item Matching** – Match extracted invoice items with existing ERPNext Items.
- 🔍 **Invoice Validation** – Validate invoice details before creating Purchase Invoices.
- 📅 **Missing Information Detection** – Identify missing supplier names, invoice dates, and other required information.
- 🔁 **Duplicate Invoice Detection** – Check duplicate supplier invoice numbers.
- 🧾 **GST Validation** – Validate GST amounts against item prices and applicable tax rates.
- 💰 **Grand Total Validation** – Identify discrepancies in invoice totals.
- ⚠️ **Review Before Processing** – Flag invoices that require manual review and correction.
- 📝 **Draft Purchase Invoice Creation** – Create ERPNext Purchase Invoices in Draft status after successful validation.
- 👤 **User-Controlled Processing** – Review and approve extracted information before creating accounting documents.

## Invoice Processing Workflow

1. Upload supplier invoice PDF.
2. AI extracts invoice information.
3. Match suppliers and items with ERPNext records.
4. Validate invoice details.
5. Check duplicate invoice numbers.
6. Identify missing information and mismatches.
7. Review and correct validation issues.
8. Create a Draft Purchase Invoice in ERPNext.

## Validation Scenarios

The application supports validation and review of different invoice scenarios:

1. Missing invoice date.
2. Missing supplier.
3. Duplicate supplier invoice number.
4. Grand total mismatch.
5. GST mismatch.
6. GST mismatch with the grand total available.
7. Item mismatch.

## Requirements

- Frappe Framework
- ERPNext
- Python
- Google Gemini API Key
- Internet connection for Gemini AI API access

## Installation

### Step 1: Navigate to your Frappe Bench

```bash
cd ~/frappe-bench
```

### Step 2: Get the application

```bash
bench get-app https://github.com/shahinasana/AI-Invoice-Processor.git
```

### Step 3: Install the application

Replace `your-site-name` with your ERPNext site name.

```bash
bench --site your-site-name install-app ai_invoice_processor
```

### Step 4: Run migrations

```bash
bench --site your-site-name migrate
```

### Step 5: Build application assets

```bash
bench build --app ai_invoice_processor
```

### Step 6: Restart Bench

```bash
bench restart
```

## Configuration

### Google Gemini API Configuration

1. Obtain a Google Gemini API key.
2. Configure the API key using the configuration method provided by the application.
3. Ensure the API key is stored securely.
4. Verify API connectivity before processing invoices.

**Note:** Never commit your Gemini API key or other credentials to GitHub.

## Usage

### 1. Upload Supplier Invoice

- Open the Invoice Upload workspace or DocType.
- Upload the supplier invoice PDF.
- Start invoice processing.

### 2. Review Extracted Invoice

- Open the Extracted Invoice records.
- Review extracted supplier and invoice details.
- Check matched ERPNext items.
- Review validation messages.

### 3. Correct Validation Issues

- Enter missing information.
- Correct supplier and item mismatches.
- Verify invoice dates and amounts.
- Review GST calculations.
- Resolve duplicate invoice issues where applicable.

### 4. Create Purchase Invoice

Once all required validations are passed:

- Open the Extracted Invoice.
- Click **Create Purchase Invoice**.
- The application creates a Draft Purchase Invoice in ERPNext.
- Review the generated Purchase Invoice before submitting it.

## Use Cases

- Automate supplier purchase invoice data entry.
- Reduce manual invoice processing.
- Process multiple supplier invoice PDFs.
- Improve invoice data accuracy.
- Identify duplicate supplier invoices.
- Reduce GST and total calculation errors.
- Simplify the purchase invoice creation workflow.

## Tech Stack

- Frappe Framework
- ERPNext
- Python
- JavaScript
- Google Gemini AI API
- MariaDB

## Demo

🎥 **AI Invoice Processor – Project Showcase**

[Watch the demo on YouTube](ADD_YOUR_YOUTUBE_VIDEO_LINK)

## Project Status

🚧 Actively developed and tested.

## License

MIT License (if the repository is distributed under the MIT License).

## Author

**Shahina**

ERPNext Developer | Frappe Application Developer

GitHub: https://github.com/shahinasana

Follow **FrappeCraft** for more ERPNext tutorials, Frappe development, and practical project showcases.
