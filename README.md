# Healthcare Audit Tools

Automated tools for BPJS healthcare claim processing and audit.

## Features

### 1. OCR Pipeline
- `ocr_pdf_final.py` — Batch OCR of 1,000+ PDF files → JSON
- Subfolder-aware output, 100% coverage

### 2. Audit Cross-Check
- `audit_prosedur.py` — Validate ICD-9 procedure codes in PDFs vs e-Klaim database
- `audit_eklaim_vs_ocr.py` — Cross-check nama_pasien, diagname, proclist, tarif accuracy
- `audit_coding.py` / `audit_coding_v2.py` — ICD-10 diagnosis coding validation

### 3. SIMRS Coding Automation
- `batch.py` — Multi-worker bot with human-like delays, Phase B mutual exclusion
- `browser.py` — Headless browser orchestration for SIMRS web interface
- `config.py` — Central configuration (loads from `.env`)

## Quick Start

```bash
# Setup
cp .env.example .env
# Edit .env with your credentials

# Run OCR
python3 ocr_pdf_final.py --input ./pdfs --output ./ocr

# Run audit
python3 audit_prosedur.py --ocr ./ocr --eklaim ./data/eklaim.json

# Run SIMRS automation
python3 batch.py --list ./data/sep_list.txt --workers 3
```

## Requirements
- Python 3.10+
- Tesseract OCR (for `ocr_pdf_final.py`)
- Playwright (for `batch.py`)
- See `requirements.txt`

## Architecture

```
audit/
├── ocr_pdf_final.py         ← OCR engine
├── audit_prosedur.py        ← ICD-9 procedure validation
├── audit_eklaim_vs_ocr.py   ← Multi-field cross validation
├── audit_coding.py          ← ICD-10 coding check
├── audit_coding_v2.py       ← ICD-10 coding check v2
├── batch.py                 ← Multi-worker automation
├── batch2.py                ← Multi-worker automation (v2)
├── browser.py               ← Browser controller
├── config.py                ← Configuration
├── ai_agent.py              ← AI-assisted coding
├── .env.example             ← Credential template
└── README.md                ← This file
```

## Notes
- All patient data remains on local machine
- No PHI/PII is ever uploaded
- Scripts only — bring your own data
