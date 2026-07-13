#!/usr/bin/env python3
"""
AUDIT AKURASI CODING — JUNI 2026
Bandingkan teks diagnosa dari Resume (RINGKASAN KELUAR) dengan kode ICD-10 di Klaim (BUKTI PELAYANAN).

Cara kerja:
1. Ekstrak teks Diagnosa Masuk & Diagnosa Utama dari Resume
2. Ekstrak kode ICD-10 dari BUKTI PELAYANAN
3. Cocokkan teks vs kode via kamus + regex keyword
4. Report match/mismatch dengan detail
"""

import json, os, re, pathlib

SCRIPT_DIR = pathlib.Path(__file__).parent
OCR_DIR = SCRIPT_DIR / "ocr"
AUDIT_DIR = SCRIPT_DIR / "audit"
AUDIT_DIR.mkdir(exist_ok=True)

# ======================== KAMUS ========================
# Format: "phrase dalam teks" → "kode ICD 3 digit"
# Urutkan phrase terpanjang dulu biar match spesifik dulu
KAMUS = {
    # ===== SISTEM SARAF (G00-G99) =====
    "cva ich frontal": "I61",
    "cva ich": "I61",
    "ich": "I61",
    "stroke hemoragik": "I61",
    "stroke hemoragic": "I61",
    "stroke perdarahan": "I61",
    "cerebral infarction": "I63",
    "stroke infark": "I63",
    "infark serebri": "I63",
    "infark cerebri": "I63",
    "cva infark": "I63",
    "cva iskemik": "I63",
    "stroke iskemik": "I63",
    "stroke non hemoragik": "I63",
    "snhi": "I63",
    "cva": "I63",
    "stroke": "I63",
    "post stroke": "I69",
    "tia": "G45",
    "transient ischaemic attack": "G45",
    "transient ischemic attack": "G45",
    "vertigo": "H81",
    "vertigo perifer": "H81",
    "bppv": "H81",
    "epilepsi": "G40",
    "epilepsy": "G40",
    "parkinson": "G20",
    "parkinson disease": "G20",
    "bell's palsy": "G51",
    "bells palsy": "G51",
    "wajah menceng": "G51",
    "neuritis": "G61",
    "neuropati diabetik": "E11",
    "neuropati perifer": "G62",
    "neuropati": "G62",
    "neuropathy": "G62",
    "carpal tunnel syndrome": "G56",
    "cts": "G56",
    "susp crs": "G04",
    "crs": "G04",
    "cephalgia": "R51",
    "sakit kepala": "R51",
    "headache": "R51",
    "migrain": "G43",
    "migraine": "G43",
    "insomnia": "G47",
    "anxietas": "F41",
    "anxiety": "F41",
    "depresi": "F32",
    "depression": "F32",
    
    # ===== KARDIOVASKULER (I00-I99) =====
    "hipertensi jantung": "I11",
    "hypertensive heart": "I11",
    "hipertensi esensial": "I10",
    "hipertensi": "I10",
    "hypertension": "I10",
    "darah tinggi": "I10",
    "essential hypertension": "I10",
    "primary hypertension": "I10",
    "chf": "I50",
    "congestive heart failure": "I50",
    "gagal jantung": "I50",
    "heart failure": "I50",
    "cad": "I25",
    "coronary artery disease": "I25",
    "penyakit jantung koroner": "I25",
    "pjk": "I25",
    "pjk": "I25",
    "angina": "I20",
    "angina pectoris": "I20",
    "miokard infark": "I21",
    "myocardial infarction": "I21",
    "infark miokard": "I21",
    "atrial fibrillation": "I48",
    "fibrilasi atrium": "I48",
    "ambeien": "I84",
    "hemorrhoid": "I84",
    
    # ===== ENDOKRIN (E00-E90) =====
    "diabetes mellitus tipe 2": "E11",
    "diabetes mellitus tipe ii": "E11",
    "dm tipe 2": "E11",
    "diabetes melitus": "E11",
    "diabetes mellitus": "E11",
    "kencing manis": "E11",
    "ulkus diabetik": "E11",
    "diabetic ulcer": "E11",
    "luka diabetik": "E11",
    "dm": "E11",
    "diabetik": "E11",
    "g63.2": "G63",
    "hiperurisemia": "M10",
    "asam urat": "M10",
    "gout": "M10",
    "gout artritis": "M10",
    "dislipidemia": "E78",
    "hiperlipidemia": "E78",
    "dyslipidemia": "E78",
    "hyperlipidemia": "E78",
    "kolesterol": "E78",
    "hipotiroid": "E03",
    "hypothyroid": "E03",
    "hipertiroid": "E05",
    "hyperthyroid": "E05",
    "obesitas": "E66",
    "obesity": "E66",
    
    # ===== PARU (J00-J99) =====
    "ppok eksaserbasi": "J44",
    "ppok": "J44",
    "copd": "J44",
    "penyakit paru obstruktif kronik": "J44",
    "asma bronkial": "J45",
    "asma": "J45",
    "bronchial asthma": "J45",
    "pneumonia": "J18",
    "pneumonia cap": "J18",
    "pneumonia komunitas": "J18",
    "bronkitis akut": "J20",
    "bronchitis acute": "J20",
    "bronkitis": "J40",
    "tb paru": "A15",
    "tuberkulosis paru": "A15",
    "tbc paru": "A15",
    "tuberkulosis": "A15",
    "tbc": "A15",
    "flu": "J10",
    "influenza": "J10",
    "pilek": "J00",
    "common cold": "J00",
    "pharyngitis": "J02",
    "faringitis": "J02",
    "tonsilitis": "J03",
    "tonsillitis": "J03",
    "sinusitis": "J01",
    "rinitis alergi": "J30",
    "rhinitis vasomotor": "J30",
    "rhinitis": "J31",
    "allergic rhinitis": "J30",
    
    # ===== PENCERNAAN (K00-K93) =====
    "gastritis": "K29",
    "maag": "K29",
    "gerd": "K21",
    "gastroesophageal reflux": "K21",
    "reflux": "K21",
    "dispepsia": "K30",
    "dyspepsia": "K30",
    "hepatitis": "B15",
    "sirosis hepatis": "K74",
    "fatty liver": "K76",
    "ulkus peptikum": "K25",
    "ulkus duodenum": "K26",
    "appendicitis": "K35",
    "usus buntu": "K35",
    "diare": "A09",
    "diarrhea": "A09",
    "gastroenteritis": "A09",
    
    # ===== GINJAL (N00-N99) =====
    "ckd stage": "N18",
    "ckd": "N18",
    "chronic kidney disease": "N18",
    "penyakit ginjal kronik": "N18",
    "pgk": "N18",
    "gagal ginjal": "N18",
    "renal failure": "N18",
    "aki": "N17",
    "akut kidney injury": "N17",
    "acute kidney injury": "N17",
    "gagal ginjal akut": "N17",
    "uti": "N39",
    "infeksi saluran kemih": "N39",
    "isk": "N39",
    "nefrolitiasis": "N20",
    "batu ginjal": "N20",
    "renal stone": "N20",
    "hidronefrosis": "N13",
    "bph": "N40",
    "benigna prostatic hyperplasia": "N40",
    "benign prostatic hyperplasia": "N40",
    "prostat": "N40",
    
    # ===== MUSKULOSKELETAL (M00-M99) =====
    "low back pain": "M54",
    "lbp": "M54",
    "nyeri punggung": "M54",
    "nyeri pinggang": "M54",
    "oak genu": "M17",
    "oak": "M17",
    "osteoarthritis genu": "M17",
    "osteoartritis genu": "M17",
    "osteoarthritis": "M15",
    "osteoartritis": "M15",
    "rematoid artritis": "M06",
    "rheumatoid arthritis": "M05",
    "ra": "M06",
    "hernia nukleus pulposus": "M51",
    "hnp": "M51",
    "hnd": "M51",
    "spondylosis": "M47",
    "spondilosis": "M47",
    "cervical syndrome": "M53",
    "cervical root syndrome": "M53",
    "cervical radiculopathy": "M54",
    "fraktur": "T14",
    "fracture": "T14",
    "arthralgia": "M25",
    "nyeri sendi": "M25",
    
    # ===== MATA (H00-H59) =====
    "katarak": "H25",
    "cataract": "H25",
    "glaukoma": "H40",
    "glaucoma": "H40",
    "konjungtivitis": "H10",
    "conjunctivitis": "H10",
    
    # ===== KULIT (L00-L99) =====
    "dermatitis": "L30",
    "eksim": "L20",
    "eczema": "L20",
    "urticaria": "L50",
    "biduran": "L50",
    "scabies": "B86",
    "psoriasis": "L40",
    "herpes zoster": "B02",
    "herpes simplex": "B00",
    "selulitis": "L03",
    "cellulitis": "L03",
    "ulkus dekubitus": "L89",
    "dekubitus": "L89",
    
    # ===== INFEKSI (A00-B99) =====
    "demam dengue": "A90",
    "dengue": "A90",
    "dbd": "A91",
    "dengue hemorrhagic fever": "A91",
    "tipes": "A01",
    "typhoid": "A01",
    "demam tifoid": "A01",
    
    # ===== ONKOLOGI (C00-D48) =====
    "ca mammae": "C50",
    "kanker payudara": "C50",
    "breast cancer": "C50",
    "ca serviks": "C53",
    "ca paru": "C34",
    "ca colon": "C18",
    "kanker usus": "C18",
    "kanker": "C80",
    "cancer": "C80",
    "tumor": "D48",
    "neoplasma": "D48",
    "neoplasm": "D48",
    
    # ===== LAIN-LAIN =====
    "anemia": "D50",
    "dehidrasi": "E86",
    "dehydration": "E86",
    "hipoglikemia": "E16",
    "hypoglycemia": "E16",
    "demam": "R50",
    "fever": "R50",
    "hiperpireksia": "R50",
    "sesak nafas": "R06",
    "dyspnea": "R06",
    "sesak": "R06",
    "nyeri dada": "R07",
    "chest pain": "R07",
    "batuk": "R05",
    "cough": "R05",
    "anemia defisiensi besi": "D50",
    "hemoroid": "I84",
    "hipokalemia": "E87",
    "hiponatremia": "E87",
    "elektrolit": "E87",
    "mual": "R11",
    "muntah": "R11",
    "nausea": "R11",
    "vomiting": "R11",
    "ct evd": "G04",
    "vomiting": "R11",
    "sistiserkosis": "B69",
    
    # ===== Z CODES =====
    "kontrol luka": "Z48",
    "rawat luka": "Z48",
    "perawatan luka": "Z48",
    "wound care": "Z48",
    "ganti balut": "Z48",
    "perubahan ganti balut": "Z48",
    "observasi": "Z03",
    "observation": "Z03",
    "pemeriksaan umum": "Z00",
    "mcu": "Z00",
    "medical checkup": "Z00",
    "check up": "Z00",
    "kontrol": "Z09",
    "follow up": "Z09",
    "post op": "Z09",
    "post operasi": "Z09",
    "pasca operasi": "Z09",
}


def normalize(t):
    """Lowercase, hapus noise, rapihin spasi"""
    t = t.lower().strip()
    t = re.sub(r'[^a-z0-9\s/]', ' ', t)
    t = re.sub(r'\s+', ' ', t)
    return t.strip()


def find_patient_name(pages):
    for p in pages:
        for l in p['lines']:
            m = re.search(r'Nama (?:Pasien|Peserta)\s*:\s*(.+)', l)
            if m:
                return m.group(1).strip()
    return "-"


def get_resume_diagnosa(pages):
    """
    Ambil teks dari baris '1. Diagnosa Masuk' dan '2. Diagnosa Utama' di Resume.
    Juga ambil baris lanjutan (yang tidak mulai dengan nomor/kolom lain).
    """
    results = []
    in_resume = False
    diagnosa_section = False
    
    for p in pages:
        for line in p['lines']:
            l = line.strip()
            
            # Masuk/keluar halaman resume
            if 'RINGKASAN KELUAR' in l or '(RESUME)' in l:
                in_resume = True
                continue
            if 'BUKTI PELAYANAN' in l or 'SURAT ELEGIBILITAS' in l:
                in_resume = False
                diagnosa_section = False
                continue
            
            if not in_resume:
                continue
            
            # Deteksi awal section diagnosa
            if re.match(r'^\d\.\s+Diagnosa', l):
                diagnosa_section = True
                parts = l.split(':', 1)
                if len(parts) >= 2:
                    val = parts[1].strip()
                    if val:
                        results.append(val)
                continue
            
            # Lanjutan dari diagnosa (baris yang menjorok/tidak punya field header)
            if diagnosa_section:
                # Skip baris yang mulai dengan angka + titik (section lain)
                if re.match(r'^\d+\.\s+', l):
                    # Bisa jadi section baru (misal "4. Jenis Tindakan")
                    # Cek apakah ini "Diagnosa Tambahan" atau section lain
                    if 'Diagnosa' in l.split('.')[1] if '.' in l else False:
                        continue  # sudah handle di atas
                    else:
                        diagnosa_section = False
                        continue
                
                # Skip baris field label
                if any(l.startswith(x) for x in ['Pekerjaan', 'Pangkat', 'Alamat', 'Nama', 'No RM']):
                    continue
                
                # Sisanya adalah isi diagnosa yang melanjutkan ke baris berikut
                if l and not l.startswith('- '):
                    results.append(l)
    
    return results


def get_claim_codes(pages):
    """Ambilk ode ICD dari BUKTI PELAYANAN"""
    codes = []
    in_section = False
    for p in pages:
        for l in p['lines']:
            if 'BUKTI PELAYANAN' in l:
                in_section = True
            elif 'SURAT ELEGIBILITAS' in l or 'RINGKASAN KELUAR' in l:
                in_section = False
            if in_section:
                found = re.findall(r'\b([A-Z]\d{2}(?:\.\d+)?)\b', l)
                codes.extend(found)
    return codes


def match_teks_kamus(teks_list):
    """Cocokkan daftar teks dgn kamus → return set kode ICD 3-digit"""
    matched = set()
    all_text = ' '.join(teks_list)
    t_norm = normalize(all_text)
    
    # Coba phrase terpanjang dulu
    for phrase in sorted(KAMUS, key=lambda x: -len(x.split())):
        code = KAMUS[phrase]
        if code and phrase in t_norm:
            matched.add(code)
    
    # Juga cek per baris
    for t in teks_list:
        tn = normalize(t)
        for phrase in sorted(KAMUS, key=lambda x: -len(x.split())):
            code = KAMUS[phrase]
            if code and phrase in tn:
                matched.add(code)
    
    return matched


def is_z_code(code):
    """Cek apakah suatu kode adalah Z-code"""
    return code.startswith(('Z09', 'Z03', 'Z48', 'Z00'))


def get_3digit(code):
    return code.split('.')[0] if '.' in code else code[:3]


# ===================== MAIN =====================
sep_files = sorted(os.listdir(OCR_DIR))
print(f"Memproses {len(sep_files)} file...", flush=True)

results = []
for fname in sep_files:
    if not fname.endswith('.json'):
        continue
    sep = fname.replace('.json', '')
    with open(OCR_DIR / fname) as f:
        d = json.load(f)
    
    pages = d['pages']
    nama = find_patient_name(pages)
    resume_texts = get_resume_diagnosa(pages)
    claim_all = get_claim_codes(pages)
    kamus_match = match_teks_kamus(resume_texts)
    
    results.append({
        'sep': sep,
        'nama': nama,
        'resume_texts': resume_texts,
        'claim_all': claim_all,
        'kamus_match': kamus_match,
    })

print(f"Selesai: {len(results)} SEP\n")

# ===================== ANALISIS =====================
match_count = 0
mismatch_count = 0
cannot_assess = 0
mismatches = []
detail_no_text = []
detail_kamus_miss = []

for r in results:
    claim_all = r['claim_all']
    resume_texts = r['resume_texts']
    kamus_matched = r['kamus_match']
    
    # Filter Z codes dari klaim
    claim_non_z = [c for c in claim_all if not is_z_code(c)]
    
    # Filter Z codes dari hasil kamus
    kamus_non_z = {c for c in kamus_matched if not is_z_code(c)}
    
    # Kasus 1: Klaim cuma Z codes → kontrol/lolos
    if not claim_non_z:
        match_count += 1
        continue
    
    # Kasus 2: Resume kosong → ga bisa dinilai
    if not resume_texts:
        cannot_assess += 1
        detail_no_text.append(r)
        continue
    
    # Kasus 3: Bandingkan 3-digit prefix
    claim_prefixes = set(get_3digit(c) for c in claim_non_z)
    kamus_prefixes = set(get_3digit(c) for c in kamus_non_z)
    
    if claim_prefixes & kamus_prefixes:
        match_count += 1
    else:
        mismatch_count += 1
        mismatches.append(r)
        if not kamus_non_z:
            detail_kamus_miss.append(r)

total_assessable = match_count + mismatch_count
accuracy = match_count / total_assessable * 100 if total_assessable else 0

# ===== REPORT =====
print("=" * 70)
print("  AUDIT AKURASI CODING RAWAT JALAN — JUNI 2026")
print("  Resume (teks diagnosis) vs Klaim (kode ICD-10 di BUKTI PELAYANAN)")
print("=" * 70)
print(f"  Total SEP dengan PDF:    {len(results)}")
print(f"  ✅ Coding SESUAI:        {match_count}")
print(f"  ❌ Mismatch:             {mismatch_count}")
print(f"  ⚠️  Resume kosong:       {cannot_assess}  (OCR tidak menangkap teks)")
print(f"  ───────────────────────────────────────────────")
print(f"  🎯 Akurasi:              {accuracy:.1f}%")
print("=" * 70)

print(f"\n📊 JENIS MISMATCH ({mismatch_count} total):")
print(f"  [KAMUS_MISS]        {len(detail_kamus_miss)} — Kamus tidak punya kata kunci untuk teks diagnosis")
print(f"  [RESUME_KOSONG]     {cannot_assess} — Resume tidak terbaca OCR")

# Detail mismatch
if detail_kamus_miss:
    print(f"\n📋 {len(detail_kamus_miss)} DETAIL KAMUS_MISS (10 pertama):")
    for r in detail_kamus_miss[:10]:
        claim_non_z = [c for c in r['claim_all'] if not is_z_code(c)]
        print(f"\n  {r['sep']} — {r['nama']}")
        print(f"    Resume:     {r['resume_texts']}")
        print(f"    Claim:      {claim_non_z}")
        # Cari kode yang terdeteksi dari kamus
        # Coba cari manual apa kata kunci yang bikin match
        print(f"    Kamus punya: {sorted(r['kamus_match'])}")

# Tambahan analisis: berapa yg sebenarnya match tp kamus kurang?
print(f"\n🔍 CEK: Apakah coding di klaim BENAR (berdasarkan human judgment)?")
print(f"  Mismatch BELUM TENTU coding salah — bisa jadi kamus kurang")
print(f"  Untuk verifikasi manual, cek file: audit/coding_mismatch_detail.txt")

# ===== EXPORT DETAIL FILE =====
with open(AUDIT_DIR / "coding_mismatch_detail.txt", "w") as f:
    f.write("DETAIL MISMATCH CODING — JUNI 2026\n")
    f.write(f"Total: {len(results)} | Match: {match_count} | Mismatch: {mismatch_count} | NoText: {cannot_assess}\n")
    f.write(f"Akurasi: {accuracy:.1f}%\n\n")
    
    f.write("\n=== KAMUS_MISS: Resume punya teks tapi kamus tidak match ===\n\n")
    for r in mismatches:
        if r in detail_kamus_miss:
            claim_non_z = [c for c in r['claim_all'] if not is_z_code(c)]
            f.write(f"SEP: {r['sep']}  Nama: {r['nama']}\n")
            f.write(f"  Claim codes (non-Z): {claim_non_z}\n")
            f.write(f"  Claim codes (all):   {r['claim_all']}\n")
            f.write(f"  Resume texts:        {r['resume_texts']}\n")
            f.write(f"  Kamus match:         {sorted(r['kamus_match'])}\n\n")
    
    f.write("\n=== RESUME_KOSONG: OCR tidak menangkap teks resume ===\n\n")
    for r in detail_no_text:
        claim_non_z = [c for c in r['claim_all'] if not is_z_code(c)]
        f.write(f"SEP: {r['sep']}  Nama: {r['nama']}\n")
        f.write(f"  Claim codes (non-Z): {claim_non_z}\n")
        f.write(f"  Claim codes (all):   {r['claim_all']}\n")
        f.write(f"  Resume texts:        KOSONG\n\n")

print(f"\n📄 Detail: audit/coding_mismatch_detail.txt")
