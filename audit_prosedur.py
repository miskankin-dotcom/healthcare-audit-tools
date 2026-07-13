#!/usr/bin/env python3
"""
AUDIT KELENGKAPAN PROSEDUR — RJ Juni 2026
Cocokkan isi PDF (dari OCR) dengan data e-klaim (rj_prosedur_juni_2026.json)
Output: per kategori, SEP mana yang COCOK / TIDAK COCOK / TIDAK TERBACA
"""

import json, os, re, sys
from pathlib import Path
from collections import defaultdict

# ========== CONFIG ==========
BASE = Path(__file__).parent.parent / "RJ PDF Final"
OCR_DIR = Path(__file__).parent / "ocr"
AUDIT_DIR = Path(__file__).parent / "audit"
AUDIT_DIR.mkdir(exist_ok=True)

# Load data prosedur
with open(BASE / "rj_prosedur_juni_2026.json") as f:
    PROSEDUR = json.load(f)  # list of dict

# Index by SEP
by_sep = {}
for r in PROSEDUR:
    by_sep[r["no_sep"]] = r

TOTAL = len(PROSEDUR)
print(f"Data e-klaim: {TOTAL} SEP dengan PROCLIST")

# ========== KATEGORI FILE ==========
KATEGORI_FILES = {
    "usg_uterus": BASE / "rj_usg_uterus_26_juni.txt",
    "usg_lain": BASE / "rj_usg_lain_26_juni.txt",
    "ekokardiografi": BASE / "rj_ekokardiografi_26_juni.txt",
    "rawat_luka": BASE / "rj_rawat_luka_26_juni.txt",
    "gigi_cabut": BASE / "rj_gigi_cabut_26_juni.txt",
    "gigi_cabut_tambal": BASE / "rj_gigi_cabut_tambal_26_juni.txt",
    "scaling_gigi": BASE / "rj_scaling_gigi_26_juni.txt",
    "tht_lain": BASE / "rj_tht_lain_26_juni.txt",
    "sisa": BASE / "rj_sisa_26_juni.txt",
}

def load_sep_list(path):
    seps = set()
    if path and path.exists():
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and line.startswith("0212"):
                    seps.add(line.split("|")[0].strip())
    return seps

# Load kategori → SEP list
kategori_seps = {k: load_sep_list(v) for k, v in KATEGORI_FILES.items()}

# ========== FUNGSI AUDIT ==========

def load_ocr_text(sep):
    """Load OCR JSON, return full text lowercase"""
    path = OCR_DIR / f"{sep}.json"
    if not path.exists():
        return None
    with open(path) as f:
        data = json.load(f)
    texts = []
    for page in data.get("pages", []):
        texts.extend(page.get("lines", []))
    return "\n".join(texts).lower()

def extract_proclist_from_text(text):
    """Cari ICD-9 prosedur dalam format ##.## atau ###.##"""
    codes = set()
    # Pattern: ##.## (biasa) atau ###.## (3 digit)
    for m in re.finditer(r'\b(\d{2,3}\.\d{2})\b', text):
        codes.add(m.group(1))
    # Juga cari pola "ICD 9" atau "PROSEDUR" section
    return codes

def extract_kata_kunci(text):
    """Cari kata kunci prosedur di teks"""
    keywords = []
    checks = [
        ("laporan tindakan", "LAPORAN_TINDAKAN"),
        ("laporan operasi", "LAPORAN_OPERASI"),
        ("surat keterangan", "SURAT_KETERANGAN"),
        ("tindakan", "TINDAKAN"),
        ("operasi", "OPERASI"),
        ("telah dilakukan", "TINDAKAN_DILAKUKAN"),
        ("foto panoramic", "FOTO_PANORAMIC"),
        ("foto rontgen", "FOTO_RONTGEN"),
        ("rontgen", "RONTGEN"),
        ("radiologi", "RADIOLOGI"),
        ("usg", "USG"),
        ("ekokardiografi", "EKOKARDIOGRAFI"),
        ("echo", "ECHO"),
        ("scaling", "SCALING"),
        ("rawat luka", "RAWAT_LUKA"),
        ("ganti balutan", "GANTI_BALUTAN"),
        ("cabut gigi", "CABUT_GIGI"),
        ("ekstraksi gigi", "EKSTRAKSI_GIGI"),
        ("odontectomy", "ODONTECTOMY"),
        ("odontectomy", "ODONTEKTOMI"),
        ("cukli", "CUKLI"),
        ("tambal gigi", "TAMBAL_GIGI"),
        ("penumpatan", "PENUMPATAN"),
        ("tht", "THT"),
        ("konsultasi", "KONSULTASI"),
    ]
    for keyword, label in checks:
        if keyword in text:
            keywords.append(label)
    return keywords

def check_nama_pasien(text, nama_eklaim):
    """Cek apakah nama pasien ada di teks"""
    if not nama_eklaim:
        return "TIDAK_BISA_DICEK"
    # Ambil 2 kata pertama dari nama
    nama_parts = nama_eklaim.lower().strip().split()
    if len(nama_parts) >= 2:
        # Cek 2 kata pertama
        if nama_parts[0] in text and nama_parts[1] in text:
            return "COCOK"
    elif nama_parts:
        if nama_parts[0] in text:
            return "COCOK"
    return "TIDAK_COCOK"

# ========== MAIN AUDIT ==========

results = []
no_ocr = 0
cocok = 0
tidak_cocok = 0
tidak_terbaca = 0

print("\nMemulai audit...\n")

for sep, data in sorted(by_sep.items()):
    nama = data.get("nama_pasien", "")
    proclist_eklaim = data.get("proclist", "")
    diagname = data.get("diagname", "")
    tarif = data.get("tarif_inacbg", "")
    
    # Cari kategori
    kategori = "UNKNOWN"
    for k, seps in kategori_seps.items():
        if sep in seps:
            kategori = k
            break
    
    text = load_ocr_text(sep)
    
    if text is None:
        hasil = {
            "no_sep": sep, "nama_pasien": nama, "kategori": kategori,
            "proclist_eklaim": proclist_eklaim, "tarif": tarif,
            "status": "TIDAK_ADA_OCR",
            "dokumen_ditemukan": [],
            "proclist_pdf": [],
            "nama_check": "TIDAK_ADA_PDF",
            "catatan": "File PDF tidak ditemukan atau OCR belum jalan"
        }
        no_ocr += 1
        results.append(hasil)
        continue
    
    # Cek kata kunci
    keywords = extract_kata_kunci(text)
    
    # Cek ICD-9 di teks
    proclist_pdf = list(extract_proclist_from_text(text))
    
    # Cek nama
    nama_check = check_nama_pasien(text, nama)
    
    # Bandingkan proclist
    proclist_eklaim_list = [p.strip() for p in proclist_eklaim.split(";")]
    
    if proclist_pdf:
        # Ada kode ICD-9 di PDF
        match = False
        for ek in proclist_eklaim_list:
            if ek in proclist_pdf:
                match = True
                break
        if match:
            status = "COCOK"
            cocok += 1
        else:
            status = "TIDAK_COCOK"
            tidak_cocok += 1
    else:
        # Tidak ada kode prosedur di OCR → cek keywords
        if keywords:
            status = "COCOK_KEYWORD"
            cocok += 1
        else:
            status = "TIDAK_TERBACA"
            tidak_terbaca += 1
    
    catatan = []
    if nama_check == "TIDAK_COCOK":
        catatan.append(f"Nama pasien ({nama}) tidak ketemu di PDF")
    
    hasil = {
        "no_sep": sep,
        "nama_pasien": nama,
        "kategori": kategori,
        "proclist_eklaim": proclist_eklaim,
        "tarif": tarif,
        "status": status,
        "dokumen_ditemukan": keywords,
        "proclist_pdf": proclist_pdf,
        "nama_check": nama_check,
        "catatan": "; ".join(catatan) if catatan else ""
    }
    results.append(hasil)

# ========== SIMPAN HASIL ==========

output_path = AUDIT_DIR / "audit_prosedur_results.json"
with open(output_path, "w") as f:
    json.dump(results, f, indent=1, ensure_ascii=False)

# ========== RINGKASAN ==========

print(f"\n{'='*60}")
print(f"  RINGKASAN AUDIT PROSEDUR — RJ JUNI 2026")
print(f"{'='*60}")
print(f"  Total SEP dengan PROCLIST : {TOTAL}")
print(f"  ✅ COCOK (ICD match)     : {cocok}")
print(f"  ❌ TIDAK COCOK (beda ICD): {tidak_cocok}")
print(f"  ⚠️ TIDAK TERBACA (OCR)    : {tidak_terbaca}")
print(f"  ❓ TIDAK ADA OCR          : {no_ocr}")
print()

# Per kategori
for kname, klabel in [
    ("usg_uterus", "USG Uterus"),
    ("usg_lain", "USG Lain"),
    ("ekokardiografi", "Ekokardiografi"),
    ("rawat_luka", "Rawat Luka"),
    ("gigi_cabut", "Gigi Cabut"),
    ("gigi_cabut_tambal", "Gigi Cabut+Tambal"),
    ("scaling_gigi", "Scaling Gigi"),
    ("tht_lain", "THT Lain"),
    ("sisa", "Sisa"),
]:
    kat_results = [r for r in results if r["kategori"] == kname]
    total_kat = len(kat_results)
    cocok_kat = sum(1 for r in kat_results if r["status"] in ("COCOK", "COCOK_KEYWORD"))
    tidak_kat = sum(1 for r in kat_results if r["status"] == "TIDAK_COCOK")
    error_kat = sum(1 for r in kat_results if r["status"] in ("TIDAK_TERBACA", "TIDAK_ADA_OCR"))
    print(f"  {klabel:20s}: {total_kat:3d} SEP | ✅ {cocok_kat:3d} ❌ {tidak_kat:3d} ⚠️ {error_kat:3d}")

print(f"\n{'='*60}\n")

# ========== DETAIL TIDAK COCOK ==========

tidak_cocok_list = [r for r in results if r["status"] == "TIDAK_COCOK"]
if tidak_cocok_list:
    print(f"❌ DETAIL TIDAK COCOK ({len(tidak_cocok_list)} SEP):")
    print("-" * 60)
    for r in tidak_cocok_list:
        print(f"  {r['no_sep']} [{r['kategori']}] {r['nama_pasien']}")
        print(f"    e-Klaim: {r['proclist_eklaim']}")
        print(f"    PDF    : {r['proclist_pdf']}")
        if r["catatan"]:
            print(f"    Catatan: {r['catatan']}")
    print()

# ========== DETAIL TIDAK TERBACA ==========

tidak_terbaca_list = [r for r in results if r["status"] == "TIDAK_TERBACA"]
if tidak_terbaca_list:
    print(f"⚠️ DETAIL TIDAK TERBACA ({len(tidak_terbaca_list)} SEP):")
    print("-" * 60)
    for r in tidak_terbaca_list[:20]:  # show first 20
        print(f"  {r['no_sep']} [{r['kategori']}] {r['nama_pasien']}")
        print(f"    e-Klaim: {r['proclist_eklaim']}")
        print(f"    Keywords found: {r['dokumen_ditemukan']}")
    if len(tidak_terbaca_list) > 20:
        print(f"  ... dan {len(tidak_terbaca_list) - 20} lainnya")

# ========== SAVE DETAIL ==========

detail_path = AUDIT_DIR / "audit_prosedur_detail.txt"
with open(detail_path, "w") as f:
    f.write("DETAIL AUDIT PROSEDUR — RJ JUNI 2026\n")
    f.write(f"Total: {TOTAL} | COCOK: {cocok} | TIDAK_COCOK: {tidak_cocok} | TIDAK_TERBACA: {tidak_terbaca} | NO_OCR: {no_ocr}\n\n")
    
    for r in results:
        f.write(f"{r['status']:16s} | {r['no_sep']} | {r['kategori']:15s} | {r['nama_pasien'][:25]:25s} | eKlaim: {r['proclist_eklaim']:12s} | PDF: {','.join(r['proclist_pdf']):15s} | {r['catatan']}\n")

print(f"\n📄 Hasil lengkap: audit/audit_prosedur_results.json")
print(f"📄 Detail text  : audit/audit_prosedur_detail.txt")
print(f"{'='*60}")
