#!/usr/bin/env python3
"""
OCR batch v2: extract text from RJ PDF Final/ per subfolder tanggal → save JSON in ocr/
Menggunakan fungsi yang sama dari ocr_batch.py, tapi membaca dari RJ PDF Final/RJ PDF/
"""

import json, os, sys, time, subprocess, re
from pathlib import Path

# ========== CONFIG ==========
PDF_BASE = Path(__file__).parent.parent / "RJ PDF Final" / "RJ PDF"
OCR_DIR = Path(__file__).parent / "ocr"
SLEEP_BETWEEN = 0.3  # seconds between PDFs
# ============================

OCR_DIR.mkdir(exist_ok=True)

# Collect all PDFs from subfolder dates
pdfs = sorted(PDF_BASE.rglob("*.pdf"))
TOTAL = len(pdfs)

# Already done
done_names = {d.stem for d in OCR_DIR.glob("*.json")}
need = [p for p in pdfs if p.stem not in done_names]

print(f"Total PDF di RJ PDF Final: {TOTAL}")
print(f"Sudah di-OCR          : {len(done_names)}")
print(f"Sisa perlu di-OCR     : {len(need)}")
print()

if not need:
    print("✅ Semua sudah di-OCR. Selesai.")
    sys.exit(0)

# ========== FUNCTIONS (sama dengan ocr_batch.py) ==========

def extract_pdftotext(pdf_path):
    try:
        result = subprocess.run(
            ["pdftotext", "-layout", str(pdf_path), "-"],
            capture_output=True, text=True, timeout=30
        )
        return result.stdout
    except Exception as e:
        return f"[pdftotext error: {e}]"

def extract_pdfminer(pdf_path):
    try:
        from pdfminer.high_level import extract_text
        return extract_text(str(pdf_path))
    except Exception as e:
        return f"[pdfminer error: {e}]"

def extract_tables(pdf_path):
    tables = []
    try:
        result = subprocess.run(
            ["pdftotext", "-layout", "-tsv", str(pdf_path), "-"],
            capture_output=True, text=True, timeout=30
        )
        lines = [l for l in result.stdout.split("\n") if l.strip()]
        if len(lines) > 2:
            tables.append({"method": "tsv", "rows": len(lines)})
    except:
        pass
    return tables

def get_sep_from_filename(filename):
    stem = filename.stem
    m = re.search(r'(0212R014\d+V\d+)', stem)
    return m.group(1) if m else stem

def process_one(pdf_path):
    sep = get_sep_from_filename(pdf_path)
    folder_name = pdf_path.parent.name
    print(f"  [{folder_name}] OCR: {sep} ... ", end="", flush=True)
    
    text = extract_pdftotext(pdf_path)
    if not text.strip():
        text = extract_pdfminer(pdf_path)
    
    pages_raw = text.split('\f') if '\f' in text else [text]
    pages = []
    for i, ptext in enumerate(pages_raw):
        lines = [l.rstrip() for l in ptext.split("\n") if l.strip()]
        if lines:
            pages.append({"page": i+1, "lines": lines})
    
    tables = extract_tables(pdf_path)
    
    result = {
        "sep": sep,
        "file": pdf_path.name,
        "folder": folder_name,
        "size_kb": round(pdf_path.stat().st_size / 1024, 1),
        "n_pages": len(pages),
        "n_lines": sum(len(p["lines"]) for p in pages),
        "pages": pages,
        "tables": tables
    }
    
    with open(OCR_DIR / f"{sep}.json", "w") as f:
        json.dump(result, f, indent=1, ensure_ascii=False)
    
    print(f"✓ {result['n_pages']} hal, {result['n_lines']} baris")
    return result

# ========== MAIN ==========
start = time.time()
processed = 0
errors = 0

for i, pdf in enumerate(need, 1):
    try:
        process_one(pdf)
        processed += 1
    except Exception as e:
        print(f"  ✗ ERROR: {pdf.name} — {e}")
        errors += 1
    
    # Progress every 10
    if processed % 10 == 0:
        elapsed = time.time() - start
        rate = processed / elapsed
        remain = (len(need) - processed) / rate if rate > 0 else 0
        print(f"  ── [{processed}/{len(need)}] {rate:.1f} PDF/s, estimasi sisa {remain:.0f}s")
    
    time.sleep(SLEEP_BETWEEN)

elapsed = time.time() - start
print(f"\n{'='*50}")
print(f"SELESAI!")
print(f"  Diproses : {processed}")
print(f"  Error    : {errors}")
print(f"  Waktu    : {elapsed:.1f}s ({elapsed/60:.1f}m)")
print(f"  Rata-rata: {processed/elapsed:.2f} PDF/s")
print(f"  Total    : {len(list(OCR_DIR.glob('*.json')))} file JSON di ocr/")
print(f"{'='*50}")
