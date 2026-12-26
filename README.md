# AI Invoice Processor for ERPNext

An AI-powered ERPNext application that automates supplier invoice processing using Google Gemini AI.

## Features
- Extract invoice data from PDF documents.
- Match suppliers and items with ERPNext records.
- Validate invoice details, GST, and grand totals.
- Detect duplicate invoices.
- Identify missing information and mismatches.
- Flag invoices requiring manual review.
- Create Draft Purchase Invoices after successful validation.
- Support multiple invoices and user-controlled processing.

## Workflow
1. Upload supplier invoice PDF.
2. Extract invoice data using Gemini AI.
3. Match suppliers and items.
4. Validate invoice details and detect duplicates.
5. Review and correct issues.
6. Create a Draft Purchase Invoice.

## Tech Stack
- Frappe Framework
- ERPNext
- Python and JavaScript
- Google Gemini AI
- MariaDB

## Installation

```bash
cd ~/frappe-bench

bench get-app https://github.com/shahinasana/AI-Invoice-Processor.git

bench --site your-site-name install-app ai_invoice_processor

bench build --app ai_invoice_processor
bench restart
```

## Configuration

Set your Gemini API key:

```bash
bench --site your-site-name set-config gemini_api_key "YOUR_GEMINI_API_KEY"
bench restart
```

**Security:** Never commit your API key or `site_config.json` to GitHub.

## Demo

🎥 **AI Invoice Processor – Project Showcase**

[Watch on YouTube](ADD_YOUR_YOUTUBE_VIDEO_LINK)

## Project Status
Actively developed and tested.

## Author
**Shahina** | ERPNext Developer

GitHub: https://github.com/shahinasana

Follow **FrappeCraft** for ERPNext tutorials and project showcases.

## License
MIT (if the repository includes an MIT LICENSE file).
