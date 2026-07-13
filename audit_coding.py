#!/usr/bin/env python3
"""Audit akurasi coding: bandingkan resume (teks) vs kode ICD-10 di klaim"""

import json, os, re

import pathlib
SCRIPT_DIR = pathlib.Path(__file__).parent
OCR_DIR = str(SCRIPT_DIR / "ocr")

# ====================== KAMUS TEKS → ICD ======================
TEKS_TO_ICD = {
    # Diabetes
    "diabetes mellitus": "E11", "diabetes melitus": "E11", "dm tipe 2": "E11", "dm tipe ii": "E11",
    "dm": "E11", "diabetik": "E11", "kencing manis": "E11",
    "ulkus diabetik": "E11", "diabetic ulcer": "E11", "luka diabetik": "E11",
    "neuropati diabetik": "E11",
    # Hipertensi
    "hipertensi": "I10", "hypertension": "I10", "darah tinggi": "I10",
    "essential hypertension": "I10", "primary hypertension": "I10",
    "hipertensi jantung": "I11", "hypertensive heart": "I11",
    "hipertensi esensial": "I10",
    # Stroke / CVD
    "cerebral infarction": "I63", "stroke infark": "I63", "infark serebri": "I63",
    "infark cerebri": "I63", "infark otak": "I63", "cva infark": "I63",
    "stroke non hemoragik": "I63", "stroke non hemorrhagic": "I63", "snhi": "I63",
    "stroke hemoragik": "I61", "stroke hemoragic": "I61", "stroke perdarahan": "I61",
    "cva": "I63", "stroke": "I63", "post stroke": "I69",
    "tia": "G45", "transient ischaemic attack": "G45",
    # Jantung
    "chf": "I50", "congestive heart failure": "I50", "gagal jantung": "I50", "heart failure": "I50",
    "cad": "I25", "coronary artery disease": "I25", "penyakit jantung koroner": "I25", "pjk": "I25",
    "angina": "I20", "miokard infark": "I21", "myocardial infarction": "I21",
    "atrial fibrillation": "I48", "fibrilasi atrium": "I48",
    "penyakit jantung": "I51",
    # Dislipidemia
    "dislipidemia": "E78", "hiperlipidemia": "E78", "dyslipidemia": "E78",
    "hyperlipidemia": "E78", "kolesterol": "E78",
    # Asam urat
    "asam urat": "M10", "gout": "M10", "hiperurisemia": "M10", "gout artritis": "M10",
    # THT & Neurologi umum
    "vertigo": "H81", "vertigo perifer": "H81", "bppv": "H81",
    "asma": "J45", "bronkial asma": "J45",
    "epilepsi": "G40", "epilepsy": "G40",
    "cephalgia": "R51", "sakit kepala": "R51", "headache": "R51",
    "migrain": "G43", "migraine": "G43",
    "parkinson": "G20",
    "bell's palsy": "G51", "bells palsy": "G51", "wajah menceng": "G51",
    "neuritis": "G61", "neuropati": "G62", "neuropathy": "G62", "neuropati perifer": "G62",
    "susp crs": "G04", "crs": "G04",
    "carpal tunnel syndrome": "G56",
    "insomnia": "G47",
    "anxietas": "F41", "anxiety": "F41",
    "depresi": "F32", "depression": "F32",
    # Paru
    "ppok": "J44", "copd": "J44", "penyakit paru obstruktif kronik": "J44",
    "pneumonia": "J18", "bronkitis": "J40",
    "tb paru": "A15", "tuberkulosis": "A15", "tbc": "A15",
    # Pencernaan
    "gastritis": "K29", "maag": "K29",
    "gerd": "K21", "gastroesophageal reflux": "K21", "reflux": "K21",
    "dispepsia": "K30", "dyspepsia": "K30",
    "hepatitis": "B15",
    "sirosis hepatis": "K74",
    "ulkus peptikum": "K25", "ulkus duodenum": "K26",
    "appendicitis": "K35", "usus buntu": "K35",
    # Ginjal
    "ckd": "N18", "chronic kidney disease": "N18", "penyakit ginjal kronik": "N18",
    "pgk": "N18", "gagal ginjal": "N18", "renal failure": "N18",
    "uti": "N39", "infeksi saluran kemih": "N39", "isk": "N39",
    "nefrolitiasis": "N20", "batu ginjal": "N20", "renal stone": "N20",
    "hidronefrosis": "N13",
    # Muskuloskeletal
    "low back pain": "M54", "lbp": "M54", "nyeri punggung": "M54", "nyeri pinggang": "M54",
    "oak": "M17", "osteoarthritis": "M15", "osteoartritis": "M15",
    "rematoid artritis": "M06", "rheumatoid arthritis": "M05",
    "hernia nukleus pulposus": "M51", "hnp": "M51",
    "spondylosis": "M47", "spondilosis": "M47",
    "cervical syndrome": "M53", "cervical root syndrome": "M53",
    "cervical radiculopathy": "M54",
    # Mata
    "katarak": "H25", "cataract": "H25",
    "glaukoma": "H40", "glaucoma": "H40",
    "konjungtivitis": "H10", "conjunctivitis": "H10",
    # Kulit
    "dermatitis": "L30", "eksim": "L20", "eczema": "L20",
    "urticaria": "L50", "biduran": "L50",
    "scabies": "B86", "psoriasis": "L40",
    "herpes zoster": "B02", "herpes simplex": "B00",
    "selulitis": "L03", "cellulitis": "L03",
    "ulkus dekubitus": "L89",
    # Infeksi
    "demam dengue": "A90", "dengue": "A90", "dbd": "A91",
    "tipes": "A01", "typhoid": "A01", "demam tifoid": "A01",
    "diare": "A09", "diarrhea": "A09", "gastroenteritis": "A09",
    # Umum
    "anemia": "D50",
    "dehidrasi": "E86", "dehydration": "E86",
    "obesitas": "E66", "obesity": "E66",
    "hipoglikemia": "E16", "hypoglycemia": "E16",
    # Z codes
    "follow up": "Z09", "kontrol": "Z09", "post op": "Z09", "post operasi": "Z09",
    "pasca operasi": "Z09", "pasca op": "Z09",
    "rawat luka": "Z48", "perawatan luka": "Z48", "wound care": "Z48",
    "ganti balut": "Z48", "perubahan ganti balut": "Z48",
    "observasi": "Z03", "observation": "Z03",
    "mcu": "Z00", "medical checkup": "Z00", "pemeriksaan umum": "Z00",
    # Endokrin
    "hipotiroid": "E03", "hypothyroid": "E03",
    "hipertiroid": "E05", "hyperthyroid": "E05",
    # Urologi
    "bph": "N40", "benigna prostatic hyperplasia": "N40", "benign prostatic hyperplasia": "N40",
    # Lain
    "ambeien": "I84", "hemorrhoid": "I84",
    "kanker": "C80", "cancer": "C80",
    "ca mammae": "C50", "kanker payudara": "C50", "breast cancer": "C50",
    "ca serviks": "C53",
    "ca paru": "C34",
    "tumor": "D48", "neoplasma": "D48", "neoplasm": "D48",
    "fraktur": "T14", "fracture": "T14",
    "demam": "R50", "fever": "R50", "hiperpireksia": "R50",
    "sesak nafas": "R06", "dyspnea": "R06", "sesak": "R06",
    "nyeri dada": "R07", "chest pain": "R07",
    "palpitasi": "R00",
    "batuk": "R05", "cough": "R05",
    "pilek": "J00", "common cold": "J00",
    "flu": "J10", "influenza": "J10",
    "pharyngitis": "J02", "faringitis": "J02",
    "tonsilitis": "J03", "tonsillitis": "J03",
    "sinusitis": "J01",
    "rinitis alergi": "J30", "allergic rhinitis": "J30",
}


def normalize_text(t):
    """Lowercase, hapus extra spasi dan karakter khusus"""
    t = t.lower().strip()
    t = re.sub(r'[^a-z0-9\s/]', ' ', t)
    t = re.sub(r'\s+', ' ', t)
    return t.strip()


def find_nama(pages):
    for p in pages:
        for l in p['lines']:
            if 'Nama Peserta' in l:
                return l.split(':')[-1].strip()
            if 'Nama Pasien' in l:
                nama = l.split(':')[-1].strip()
                if '/' in nama:
                    nama = nama.split('/')[0].strip()
                return nama
    return "-"


def extract_resume_all(pages):
    """Ambil semua baris teks dari halaman Resume (RINGKASAN KELUAR)"""
    lines = []
    in_resume = False
    for p in pages:
        for l in p['lines']:
            if 'RINGKASAN KELUAR' in l:
                in_resume = True
            elif 'BUKTI PELAYANAN' in l or 'SURAT ELEGIBILITAS' in l:
                in_resume = False
            if in_resume and l.strip():
                lines.append(l.strip())
    return lines


def extract_resume_diagnosa_lines(pages):
    """Ambil baris Diagnosa Masuk / Diagnosa Utama / Diagnosa Tambahan dari Resume"""
    lines = []
    in_resume = False
    for p in pages:
        for l in p['lines']:
            if 'RINGKASAN KELUAR' in l:
                in_resume = True
            elif 'BUKTI PELAYANAN' in l:
                in_resume = False
            if in_resume:
                low = l.lower()
                if low.startswith(('1.', '2.', '3.')) and 'diagnosa' in low:
                    parts = l.split(':')
                    if len(parts) >= 2:
                        lines.append(parts[-1].strip())
    return lines


def extract_claim_codes(pages):
    """Ambil kode ICD dari halaman BUKTI PELAYANAN"""
    codes = []
    in_klaim = False
    for p in pages:
        for l in p['lines']:
            if 'BUKTI PELAYANAN' in l:
                in_klaim = True
            elif 'SURAT ELEGIBILITAS' in l or 'RINGKASAN KELUAR' in l:
                in_klaim = False
            if in_klaim:
                found = re.findall(r'\b([A-Z]\d{2}(?:\.\d+)?)\b', l)
                codes.extend(found)
    return codes


def match_teks_to_icd(teks_list):
    """Cocokkan teks dengan kamus, return set of ICD codes"""
    candidates = set()
    for t in teks_list:
        t_norm = normalize_text(t)
        for phrase, code in sorted(TEKS_TO_ICD.items(), key=lambda x: -len(x[0].split())):
            if code is None:
                continue
            if phrase in t_norm:
                candidates.add(code)
    return candidates


def categorize_mismatch(claim_non_z, resume_all_text, resume_diag_text):
    """Kategorikan jenis mismatch"""
    claim_str = ' '.join(claim_non_z)
    
    # Cek apakah claim punya kode spesifik I63, I61, I10, E11 dll
    # dan apakah resume menyebutkan kata terkait
    
    # Pattern: Claim kode penyakit X, resume cuma bilang "kontrol/post op"
    all_resume = ' '.join(resume_all_text).lower()
    
    # Cek apakah resume benar-benar cuma kontrol/follow-up
    kontrol_keywords = ['kontrol', 'post op', 'follow up', 'rawat luka', 'ganti balut', 'observasi']
    is_kontrol = any(kw in all_resume for kw in kontrol_keywords)
    
    if is_kontrol:
        return "KONTROL_ONLY: Pasien kontrol, tapi claim isi kode penyakit (bukan Z)"
    
    # Cek apakah kamus kita kurang lengkap
    return "DICTIONARY_MISS: Kamus tidak punya matching untuk teks ini"


# ====================== MAIN ======================

results = []
sep_list = sorted(os.listdir(OCR_DIR))
print(f"Memproses {len(sep_list)} file JSON...", flush=True)

for sep_file in sep_list:
    if not sep_file.endswith('.json'):
        continue
    sep = sep_file.replace('.json', '')
    fpath = os.path.join(OCR_DIR, sep_file)
    with open(fpath) as f:
        try:
            d = json.load(f)
        except:
            continue
    pages = d['pages']
    
    claim_codes = extract_claim_codes(pages)
    resume_diag = extract_resume_diagnosa_lines(pages)
    resume_all = extract_resume_all(pages)
    teks_candidates = match_teks_to_icd(resume_diag)
    nama = find_nama(pages)
    
    results.append({
        'sep': sep, 'nama': nama,
        'claim_codes': claim_codes,
        'resume_diag': resume_diag,
        'resume_all': resume_all,
        'teks_candidates': teks_candidates,
    })

print(f"  Selesai: {len(results)} SEP\n")

# ====== ANALISIS ======
Z_PREFIXES = ('Z09', 'Z03', 'Z48', 'Z00')

match_count = 0
mismatch_count = 0
cannot_assess = 0
mismatches = []
matched = []

for r in results:
    claim_codes = r['claim_codes']
    resume_diag = r['resume_diag']
    teks_cand = r['teks_candidates']
    
    # Pisahkan Z codes
    claim_non_z = [c for c in claim_codes if not c.startswith(Z_PREFIXES)]
    
    # Kandidat non-Z dari teks
    cand_non_z = [c for c in teks_cand if not c.startswith(Z_PREFIXES)]
    
    # Kasus 1: Klaim cuma Z codes → kontrol/follow-up → lolos
    if not claim_non_z:
        match_count += 1
        continue
    
    # Kasus 2: Resume kosong → tidak bisa dinilai
    if not resume_diag:
        cannot_assess += 1
        mismatches.append(r)
        continue
    
    # Kasus 3: Bandingkan prefix kode
    claim_prefixes = set(c.split('.')[0] if '.' in c else c[:3] for c in claim_non_z)
    cand_prefixes = set(c.split('.')[0] if '.' in c else c[:3] for c in cand_non_z)
    
    if claim_prefixes & cand_prefixes:
        match_count += 1
        matched.append(r)
    else:
        mismatches.append(r)
        mismatch_count += 1

# ====== REPORT ======
total_assessable = match_count + mismatch_count
accuracy = (match_count / total_assessable * 100) if total_assessable > 0 else 0

print("=" * 70)
print("  AUDIT AKURASI CODING — JUNI 2026")
print("  Resume (teks diagnosis) vs Klaim (kode ICD-10)")
print("=" * 70)
print(f"  Total SEP:               {len(results)}")
print(f"  ✅ Coding sesuai:        {match_count}")
print(f"  ❌ Mismatch/Pot. Salah:  {mismatch_count}")
print(f"  ⚠️  Resume kosong:       {cannot_assess}")
print(f"  ─────────────────────────────────────────")
print(f"  🎯 Akurasi:              {accuracy:.1f}%")
print("=" * 70)

# Kategorisasi mismatch
if mismatches:
    kategori = {}
    for r in mismatches:
        claim_non_z = [c for c in r['claim_codes'] if not c.startswith(Z_PREFIXES)]
        cat = categorize_mismatch(claim_non_z, r['resume_all'], r['resume_diag'])
        if cat not in kategori:
            kategori[cat] = []
        kategori[cat].append(r)
    
    print(f"\n📊 KATEGORI MISMATCH ({len(mismatches)} total):")
    for cat, items in sorted(kategori.items(), key=lambda x: -len(x[1])):
        print(f"  [{len(items)}] {cat}")
    
    # Detail per kategori (10 contoh per kategori)
    print(f"\n📋 DETAIL MISMATCH:")
    for cat, items in sorted(kategori.items(), key=lambda x: -len(x[1])):
        print(f"\n{'─'*60}")
        print(f"  {cat} ({len(items)} kasus)")
        print(f"{'─'*60}")
        for r in items[:10]:
            claim_non_z = [c for c in r['claim_codes'] if not c.startswith(Z_PREFIXES)]
            print(f"  {r['sep']}  {r['nama']}")
            print(f"    Claim: {claim_non_z}")
            print(f"    Resume: {r['resume_diag']}")
            print(f"    Kamus:  {sorted(r['teks_candidates'])}")
        if len(items) > 10:
            print(f"    ... dan {len(items)-10} lainnya")

# ====== EXPORT FILE ======
os.makedirs("audit", exist_ok=True)

with open("audit/coding_mismatch.txt", "w") as f:
    f.write("AUDIT AKURASI CODING — JUNI 2026\n")
    f.write("Resume (teks) vs Klaim (kode ICD-10)\n\n")
    f.write(f"Total: {len(results)} | Match: {match_count} | Mismatch: {mismatch_count} | Cannot: {cannot_assess}\n")
    f.write(f"Akurasi: {accuracy:.1f}%\n\n")
    f.write("=" * 80 + "\n\n")
    
    for cat, items in sorted(kategori.items(), key=lambda x: -len(x[1])):
        f.write(f"\n### {cat} ({len(items)} kasus) ###\n\n")
        for r in items:
            claim_non_z = [c for c in r['claim_codes'] if not c.startswith(Z_PREFIXES)]
            f.write(f"SEP: {r['sep']}  Nama: {r['nama']}\n")
            f.write(f"  Claim codes (non-Z): {claim_non_z}\n")
            f.write(f"  Claim codes (all):   {r['claim_codes']}\n")
            f.write(f"  Resume diag:         {r['resume_diag']}\n")
            f.write(f"  Suggested ICD:       {sorted(r['teks_candidates'])}\n")
            f.write(f"  Resume (all):        {r['resume_all']}\n\n")

print(f"\n📝 Detail: audit/coding_mismatch.txt")

# ====== QUICK SUMMARY UNTUK CHAT ======
print(f"\n{'='*70}")
print("  RINGKASAN UNTUK CHAT:")
print(f"{'='*70}")
print(f"  Match: {match_count}, Mismatch: {mismatch_count}, Resume Kosong: {cannot_assess}")
print(f"  Accuracy: {accuracy:.1f}%")
print()
if mismatches:
    print(f"  Kategori mismatch:")
    for cat, items in sorted(kategori.items(), key=lambda x: -len(x[1])):
        pct = len(items)/mismatch_count*100 if mismatch_count else 0
        print(f"    [{pct:5.1f}%] {cat}")
    print()
    print(f"  Contoh 1 (KONTROL_ONLY): pasien kontrol tapi claim isi kode penyakit")
    print(f"  Contoh 2 (DICTIONARY_MISS): resume sebut penyakit langka, kamus gak punya")