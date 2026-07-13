#!/usr/bin/env python3
"""
AUDIT E-KLAIM vs OCR — RJ Juni 2026
Cocokkan data e-klaim (nama_pasien, diagname, proclist, tarif) 
dengan teks hasil OCR PDF untuk tiap SEP.

Output:
- Ringkasan per kategori
- Detail yang tidak cocok
- Detail tarif mismatch
"""

import json, os, re, sys
from pathlib import Path
from collections import defaultdict

# ========== CONFIG ==========
BASE = Path(__file__).parent.parent / "RJ PDF Final"
OCR_DIR = Path(__file__).parent / "ocr"
AUDIT_DIR = Path(__file__).parent / "audit"
AUDIT_DIR.mkdir(exist_ok=True)

# Load data e-klaim
with open(BASE / "rj_prosedur_juni_2026.json") as f:
    PROSEDUR = json.load(f)

by_sep = {r["no_sep"]: r for r in PROSEDUR}
TOTAL = len(PROSEDUR)

# ========== KATEGORI ==========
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

kategori_seps = {k: load_sep_list(v) for k, v in KATEGORI_FILES.items()}

def get_kategori(sep):
    for k, seps in kategori_seps.items():
        if sep in seps:
            return k
    return "UNKNOWN"

# ========== LOAD OCR ==========

def load_ocr(sep):
    path = OCR_DIR / f"{sep}.json"
    if not path.exists():
        return None, None
    with open(path) as f:
        data = json.load(f)
    # Gabung semua teks
    all_lines = []
    for page in data.get("pages", []):
        all_lines.extend(page.get("lines", []))
    full_text = "\n".join(all_lines)
    return full_text, data

# ========== CEK 1: NAMA PASIEN ==========

def check_nama(text, nama_eklaim):
    """Cek apakah nama pasien muncul di teks PDF"""
    if not nama_eklaim:
        return "NO_DATA"
    
    nama_lower = nama_eklaim.lower().strip()
    text_lower = text.lower()
    
    # Coba full match dulu
    if nama_lower in text_lower:
        return "COCOK"
    
    # Coba split first+last name
    parts = nama_lower.split()
    if len(parts) >= 2:
        # Cek 2 kata pertama dan 2 kata terakhir
        first_two = parts[:2]
        last_two = parts[-2:]
        if " ".join(first_two) in text_lower:
            return "COCOK"
        if len(parts) >= 3 and " ".join(last_two) in text_lower:
            return "COCOK"
    
    # Coba kata pertama + kata kedua (mungkin ada extra char)
    if len(parts) >= 2:
        if parts[0] in text_lower and parts[1] in text_lower:
            return "COCOK_PARTIAL"
    
    return "TIDAK_COCOK"

# ========== CEK 2: DIAGNAME (diagnosa) ==========

def check_diagname(text, diagname_eklaim):
    """Cek apakah diagnosa e-klaim muncul di teks PDF (resume)"""
    if not diagname_eklaim:
        return "NO_DATA", ""
    
    text_lower = text.lower()
    
    # Ambil kata kunci dari diagname (hapus kata umum)
    diagname_lower = diagname_eklaim.lower().strip()
    
    # Cek full match
    if diagname_lower in text_lower:
        return "COCOK", diagname_lower
    
    # Cek partial: potong kata2 penting
    stopwords = {"dan", "di", "ke", "dengan", "pada", "atau", "yang", "untuk", "dari", "ini", "itu", "sebagai", "setelah", "oleh"}
    words = [w for w in diagname_lower.split() if w not in stopwords and len(w) > 2]
    
    matched = []
    for w in words:
        if w in text_lower:
            matched.append(w)
    
    match_ratio = len(matched) / len(words) if words else 0
    if match_ratio >= 0.5:
        return f"COCOK_PARTIAL ({match_ratio:.0%})", f"match {len(matched)}/{len(words)} kata"
    elif match_ratio >= 0.25:
        return f"SEBAGIAN ({match_ratio:.0%})", f"match {len(matched)}/{len(words)} kata"
    else:
        return "TIDAK_COCOK", f"hanya match {len(matched)}/{len(words)} kata"

# ========== CEK 3: PROCLIST ==========

def check_proclist(text, proclist_eklaim):
    """Cek apakah kode ICD-9 prosedur muncul di teks"""
    if not proclist_eklaim:
        return "NO_DATA", []
    
    codes = proclist_eklaim.split(";")
    codes = [c.strip() for c in codes if c.strip()]
    
    found = []
    for code in codes:
        # Cari kode persis (dengan word boundary)
        # Pattern: ##.## pastikan bukan tanggal (digit 01-31 di awal)
        pattern = re.escape(code)
        # Tapi pastikan bukan tanggal yang kebaca
        if re.search(r'\b' + pattern + r'\b', text):
            found.append(code)
    
    if len(found) == len(codes):
        return "COCOK", found
    elif found:
        return f"SEBAGIAN ({len(found)}/{len(codes)})", found
    else:
        return "TIDAK_COCOK", found

# ========== CEK 4: TARIF ==========

def check_tarif(text, tarif_eklaim):
    """Cek apakah nominal tarif muncul di teks"""
    if not tarif_eklaim:
        return "NO_DATA", ""
    
    try:
        tarif_num = int(tarif_eklaim)
    except:
        return "NO_DATA", ""
    
    text_lower = text.lower()
    
    # Cari nominal dengan format rupiah
    # Pattern: Rp xxx.xxx atau xxx.xxx atau xxxxx
    # Coba cari angka 6 digit
    tarif_str = f"{tarif_num:,}".replace(",", ".")
    
    # Coba beberapa format
    if f"{tarif_num}" in text.replace(".", "").replace(",", ""):
        return "COCOK", f"Rp {tarif_str}"
    
    return "TIDAK_TERDETEKSI", f"Rp {tarif_str}"

# ========== CEK 5: ICD-10 DIAGNOSA ==========

def extract_kasus_koding(text):
    """
    Ambil kode ICD-10 dari teks (format: XXX.XX atau XXXXX atau XXXX)
    Biasanya di tabel Diagnosa/BUKTI PELAYANAN
    """
    codes = set()
    # Pola ICD-10: huruf + angka + titik + angka  (A00.0, Z23.9)
    for m in re.finditer(r'\b([A-TV-Za-tv-z]\d{2}(?:\.\d)?)\b', text):
        codes.add(m.group(1).upper())
    return sorted(codes)

def find_kasus_resume(text):
    """
    Cari section Diagnosa di Resume PDF
    """
    sections = {
        "diagnosa_masuk": None,
        "diagnosa_utama": None,
        "diagnosa_tambahan": None,
        "jenis_tindakan": None,
    }
    
    lines = text.split("\n")
    current_section = None
    for line in lines:
        ll = line.strip().lower()
        if "diagnosa masuk" in ll:
            current_section = "diagnosa_masuk"
            continue
        elif "diagnosa utama" in ll:
            current_section = "diagnosa_utama"
            continue
        elif any(x in ll for x in ["diagnosa tambahan", "diagnosa lain"]):
            current_section = "diagnosa_tambahan"
            continue
        elif "jenis tindakan" in ll:
            current_section = "jenis_tindakan"
            continue
        elif current_section and ll and not ll.startswith(" "):
            # Mungkin section baru
            pass
        
        if current_section and ll.strip():
            if sections[current_section] is None:
                sections[current_section] = []
            sections[current_section].append(line.strip())
    
    return sections

# ========== MAIN ==========

print(f"Memulai audit e-Klaim vs OCR — {TOTAL} SEP...\n")

results = []
stats = {
    "nama": {"COCOK": 0, "COCOK_PARTIAL": 0, "TIDAK_COCOK": 0, "NO_OCR": 0},
    "diagname": {"COCOK": 0, "COCOK_PARTIAL": 0, "SEBAGIAN": 0, "TIDAK_COCOK": 0, "NO_OCR": 0},
    "proclist": {"COCOK": 0, "SEBAGIAN": 0, "TIDAK_COCOK": 0, "NO_OCR": 0},
    "tarif": {"COCOK": 0, "TIDAK_TERDETEKSI": 0, "NO_OCR": 0},
}

for sep, data in sorted(by_sep.items()):
    nama_eklaim = data.get("nama_pasien", "")
    diagname_eklaim = data.get("diagname", "")
    proclist_eklaim = data.get("proclist", "")
    tarif_eklaim = data.get("tarif_inacbg", "")
    inacbg = data.get("inacbg", "")
    total_tarif = data.get("total_tarif", "")
    
    kategori = get_kategori(sep)
    text, ocr_data = load_ocr(sep)
    
    if text is None:
        results.append({
            "no_sep": sep, "kategori": kategori, "nama_pasien": nama_eklaim,
            "nama_check": {"status": "NO_OCR", "detail": ""},
            "diagname_check": {"status": "NO_OCR", "detail": ""},
            "proclist_check": {"status": "NO_OCR", "detail": "", "found_codes": []},
            "tarif_check": {"status": "NO_OCR", "detail": ""},
            "kasus_koding": {"icd10_codes": [], "sections": {}},
        })
        for k in stats:
            stats[k]["NO_OCR"] += 1
        continue
    
    # NAMA
    nama_status = check_nama(text, nama_eklaim)
    stats["nama"][nama_status] += 1
    
    # DIAGNAME
    diagname_status, diagname_detail = check_diagname(text, diagname_eklaim)
    status_key = diagname_status.split(" ")[0]  # COCOK, COCOK_PARTIAL, SEBAGIAN, TIDAK_COCOK
    if status_key in stats["diagname"]:
        stats["diagname"][status_key] += 1
    else:
        stats["diagname"]["TIDAK_COCOK"] += 1
    
    # PROCLIST
    proclist_status, proclist_found = check_proclist(text, proclist_eklaim)
    status_key = proclist_status.split(" ")[0]
    if status_key in stats["proclist"]:
        stats["proclist"][status_key] += 1
    else:
        stats["proclist"]["TIDAK_COCOK"] += 1
    
    # TARIF
    tarif_status, tarif_detail = check_tarif(text, tarif_eklaim)
    if tarif_status in stats["tarif"]:
        stats["tarif"][tarif_status] += 1
    else:
        stats["tarif"]["TIDAK_TERDETEKSI"] += 1
    
    # ICD-10 codes
    icd10_codes = extract_kasus_koding(text)
    sections = find_kasus_resume(text)
    
    results.append({
        "no_sep": sep,
        "kategori": kategori,
        "nama_pasien": nama_eklaim,
        "nama_check": {"status": nama_status, "detail": ""},
        "diagname_check": {"status": diagname_status, "detail": diagname_detail},
        "proclist_check": {"status": proclist_status, "detail": "", "eklaim": proclist_eklaim, "found_codes": proclist_found},
        "tarif_check": {"status": tarif_status, "detail": tarif_detail, "eklaim": tarif_eklaim},
        "kasus_koding": {"icd10_codes": icd10_codes[:20], "sections": {k: (v[:3] if v else []) for k, v in sections.items()}},
    })

# ========== SIMPAN ==========
with open(AUDIT_DIR / "audit_eklaim_vs_ocr.json", "w") as f:
    json.dump(results, f, indent=1, ensure_ascii=False)

# ========== RINGKASAN ==========

print(f"{'='*65}")
print(f"  AUDIT E-KLAIM vs OCR — RJ JUNI 2026")
print(f"{'='*65}")
print(f"  Total SEP               : {TOTAL}")
print(f"  Total data yang dicek   : {TOTAL}")
print(f"  Ada OCR                 : {sum(1 for r in results if r['nama_check']['status'] != 'NO_OCR')}")
print(f"  Tidak ada OCR           : {sum(1 for r in results if r['nama_check']['status'] == 'NO_OCR')}")
print()

# NAMA
print(f"  📛 NAMA PASIEN")
print(f"     COCOK           : {stats['nama']['COCOK']:3d} ({stats['nama']['COCOK']/TOTAL*100:.1f}%)")
print(f"     COCOK_PARTIAL   : {stats['nama']['COCOK_PARTIAL']:3d} ({stats['nama']['COCOK_PARTIAL']/TOTAL*100:.1f}%)")
print(f"     TIDAK COCOK     : {stats['nama']['TIDAK_COCOK']:3d}")
print()

# DIAGNAME
print(f"  📋 DIAGNAME (Diagnosa e-Klaim)")
total_diagname = sum(stats['diagname'].values()) - stats['diagname'].get('NO_OCR', 0)
print(f"     COCOK           : {stats['diagname']['COCOK']:3d} ({stats['diagname']['COCOK']/total_diagname*100:.1f}% dari yg ada OCR)")
print(f"     COCOK_PARTIAL   : {stats['diagname']['COCOK_PARTIAL']:3d}")
print(f"     SEBAGIAN        : {stats['diagname']['SEBAGIAN']:3d}")
print(f"     TIDAK COCOK     : {stats['diagname']['TIDAK_COCOK']:3d}")
print()

# PROCLIST
print(f"  🔧 PROCLIST (ICD-9)")
total_proclist = sum(stats['proclist'].values()) - stats['proclist'].get('NO_OCR', 0)
print(f"     COCOK           : {stats['proclist']['COCOK']:3d} ({stats['proclist']['COCOK']/total_proclist*100:.1f}%)")
print(f"     SEBAGIAN        : {stats['proclist']['SEBAGIAN']:3d}")
print(f"     TIDAK COCOK     : {stats['proclist']['TIDAK_COCOK']:3d}")
print()

# TARIF
print(f"  💰 TARIF INA-CBG")
total_tarif = sum(stats['tarif'].values()) - stats['tarif'].get('NO_OCR', 0)
print(f"     COCOK           : {stats['tarif']['COCOK']:3d}")
print(f"     TIDAK TERDETEKSI: {stats['tarif']['TIDAK_TERDETEKSI']:3d}")
print()

# ========== DETAIL TIDAK COCOK ==========

problematic = [r for r in results if 
    r['nama_check']['status'] in ('TIDAK_COCOK',) or
    r['diagname_check']['status'].startswith('TIDAK') or
    r['proclist_check']['status'].startswith('TIDAK')]

if problematic:
    print(f"{'='*65}")
    print(f"  ❌ DETAIL YANG BERMASALAH ({len(problematic)} SEP)")
    print(f"{'='*65}")
    
    # Filter by issue type
    print("\n--- NAMA PASIEN TIDAK COCOK ---")
    nama_issues = [r for r in results if r['nama_check']['status'] == 'TIDAK_COCOK']
    for r in nama_issues[:10]:
        print(f"  {r['no_sep']} | {r['kategori']:15s} | eKlaim: {r['nama_pasien']}")
    
    print("\n--- DIAGNAME TIDAK COCOK ---")
    diag_issues = [r for r in results if r['diagname_check']['status'].startswith('TIDAK')]
    for r in diag_issues[:10]:
        print(f"  {r['no_sep']} | {r['kategori']:15s} | eKlaim: {r['nama_pasien'][:25]:25s} | Diagname eKlaim: {by_sep[r['no_sep']]['diagname']}")
    
    print("\n--- PROCLIST TIDAK COCOK ---")
    proc_issues = [r for r in results if r['proclist_check']['status'].startswith('TIDAK')]
    for r in proc_issues[:15]:
        print(f"  {r['no_sep']} | {r['kategori']:15s} | {r['nama_pasien'][:25]:25s}")
        print(f"        eKlaim: {r['proclist_check']['eklaim']}")
        print(f"        PDF    : {r['proclist_check']['found_codes']}")

# ========== SAVE DETAIL TXT ==========
with open(AUDIT_DIR / "audit_eklaim_vs_ocr_detail.txt", "w") as f:
    f.write("AUDIT E-KLAIM vs OCR — RJ JUNI 2026\n")
    f.write(f"Total: {TOTAL}\n\n")
    
    for r in results:
        nama_s = r['nama_check']['status']
        diag_s = r['diagname_check']['status']
        proc_s = r['proclist_check']['status']
        tarif_s = r['tarif_check']['status']
        f.write(f"{nama_s:16s} | {diag_s:20s} | {proc_s:20s} | {tarif_s:20s} | {r['no_sep']} | {r['kategori']:15s} | {r['nama_pasien'][:25]:25s}\n")

print(f"\n📄 Hasil lengkap: audit/audit_eklaim_vs_ocr.json")
print(f"📄 Detail text  : audit/audit_eklaim_vs_ocr_detail.txt")
print(f"{'='*65}")
