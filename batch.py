#!/usr/bin/env python3
"""
batch.py — Production-grade batch processing for Smart Coding Assistant.

Reads list_SEP.txt (one SEP per line), processes each SEP:
  find kasus_id → extract Resume Medis → DeepSeek code → confirm y/n
  → submit ICD (if --apply).

Production hardening (24 Jun):
  - Try/except wraps every step; 1 SEP failure does not stop the batch.
  - Logs to logs/batch/YYYY-MM-DD-HHMMSS.log (full trace).
  - Failed SEPs marked in list_SEP.txt as "# FAILED: <SEP>  <reason>"
    so next run skips them automatically.
  - Re-uses existing "!FAILED: " or "# FAILED: " markers as skip.
  - Exit code = number of failed SEPs (0 = perfect run).

Date range bisa diatur via:
  --awal DD-MM-YYYY (default: 01-01-2024)
  --akhir DD-MM-YYYY (default: 24-06-2026)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sys
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent
SCREENSHOT_DIR = ROOT / 'logs' / 'batch'
SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
from config import SIMRS_BASE_URL as _CONFIG_BASE

# Dynamic BASE — bisa di-update runtime via _prompt_date_batch()
# Jangan import langsung, selalu pake BASE (yang bisa diubah)
_BASE_OVERRIDE: str | None = None

def get_base() -> str:
    return _BASE_OVERRIDE if _BASE_OVERRIDE else _CONFIG_BASE

# Phase B global lock — cuma 1 worker boleh grouping dalam satu waktu
# (mencegah 3 worker nge-trigger grouping INACBG/server-side barengan)
_PHASE_B_LOCK: asyncio.Lock | None = None

def _get_phase_b_lock() -> asyncio.Lock:
    global _PHASE_B_LOCK
    if _PHASE_B_LOCK is None:
        _PHASE_B_LOCK = asyncio.Lock()
    return _PHASE_B_LOCK

# Default date range for SEP lookup (bisa di-override via arg)
DATE_AWAL = '01-01-2024'
DATE_AKHIR = '24-06-2026'

# Runtime overrides (set via --awal/--akhir)
_DATE_AWAL_OVERRIDE: str | None = None
_DATE_AKHIR_OVERRIDE: str | None = None


def get_date_awal() -> str:
    return _DATE_AWAL_OVERRIDE if _DATE_AWAL_OVERRIDE else DATE_AWAL


def get_date_akhir() -> str:
    return _DATE_AKHIR_OVERRIDE if _DATE_AKHIR_OVERRIDE else DATE_AKHIR


import contextvars

_worker_tag: contextvars.ContextVar[str] = contextvars.ContextVar('worker_tag', default='')


def log(msg: str) -> None:
    """Print to stdout AND append to log file.
    Kalau dipanggil dari dalam worker task (lihat _worker()), otomatis
    di-prefix [W1]/[W2]/[W3] per baris — supaya log run paralel gak
    ketuker antar worker walau interleaved."""
    tag = _worker_tag.get()
    if tag:
        msg = '\n'.join(f'{tag} {line}' if line.strip() else line for line in msg.split('\n'))
    print(msg, flush=True)
    log_path = SCREENSHOT_DIR / f'{datetime.now().strftime("%Y-%m-%d")}.log'
    with open(log_path, 'a', encoding='utf-8') as f:
        f.write(f'[{datetime.now().isoformat()}] {msg}\n')


def prompt_yn(msg: str, default_yes: bool = False) -> bool:
    suffix = '[Y/n]' if default_yes else '[y/N]'
    try:
        s = input(f'{msg} {suffix} ').strip().lower()
    except EOFError:
        log('  (EOF — menggunakan default)')
        return default_yes
    except KeyboardInterrupt:
        log('  (Ctrl-C — batal semua)')
        raise
    if not s:
        return default_yes
    return s in ('y', 'yes', '1', 'true')


def parse_list_file(path: Path) -> list[str]:
    """Read SEP list. Skip blanks, # comments, and !FAILED lines."""
    if not path.exists():
        raise FileNotFoundError(f'File not found: {path}')
    seps = []
    for line in path.read_text(encoding='utf-8').splitlines():
        s = line.strip()
        if not s or s.startswith('#') or s.startswith('!'):
            continue
        seps.append(s)
    return seps


def mark_failed(path: Path, sep: str, reason: str) -> None:
    """Append failed SEP to list_SEP.txt as a comment so next run skips it."""
    if not path.exists():
        return
    text = path.read_text(encoding='utf-8')
    if f'!FAILED: {sep}' in text:
        return  # already marked
    # If SEP was in the active list, comment it out; append FAILED marker
    lines = text.splitlines()
    new_lines = []
    for line in lines:
        if line.strip() == sep:
            new_lines.append(f'!FAILED: {sep}  # {reason}')
        else:
            new_lines.append(line)
    # If SEP not in active list (already removed), append at end
    if f'!FAILED: {sep}' not in '\n'.join(new_lines):
        new_lines.append(f'!FAILED: {sep}  # {reason}')
    path.write_text('\n'.join(new_lines) + '\n', encoding='utf-8')


# ────────────────────────────────────────────────────────────────────
#  Histori RM checker — expand hidden blocks, extract visit dates
# ────────────────────────────────────────────────────────────────────

from datetime import datetime, timedelta


def parse_histori_date(date_str: str) -> datetime | None:
    """Parse '11 May 2026, 15:11' or '15 June 2026, 15:36'."""
    for fmt in ('%d %B %Y, %H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
        try:
            return datetime.strptime(date_str.strip(), fmt)
        except ValueError:
            continue
    return None


async def check_histori_rm(page) -> dict:
    """
    Expand hidden blocks, extract previous visit dates from Histori RM.
    Returns:
      {'status': 'ok', 'prev_dates': [...], 'case_date': ..., 'age_days': N}
      {'status': 'no_data', ...}
    """
    # 1. Expand hidden blocks
    await safe_evaluate(page, '''() => {
        document.querySelectorAll('.block-mode-hidden')
            .forEach(b => b.classList.remove('block-mode-hidden'));
    }''')
    await page.wait_for_timeout(500)

    # 2. Extract Histori Rekam Medis dates
    result = await safe_evaluate(page, '''() => {
        // Find Histori Rekam Medis block
        const blocks = document.querySelectorAll('.block');
        let historiBlock = null;
        blocks.forEach(b => {
            const h = b.querySelector('h3, h4');
            if (h && (h.textContent || '').includes('Histori Rekam')) {
                historiBlock = b;
            }
        });
        if (!historiBlock) return {status: 'no_histori_block'};
        
        const text = historiBlock.textContent || '';
        
        // Find all dates and visit info using strpos of critical markers
        const entries = [];
        const currentIdx = text.indexOf('(Kasus Saat Ini)');
        
        // Split by ICD code markers (each visit has an ICD code)
        // Pattern: ICD code followed by date somewhere
        const icdRegex = /Follow-up\\s*exam\\s*after\\s*other\\s*treatment/g;
        let match;
        const positions = [];
        while ((match = icdRegex.exec(text)) !== null) {
            positions.push(match.index);
        }
        
        // Extract date near each position
        const dateRegex = /\\d{1,2}\\s+[A-Z]\\w+\\s+\\d{4}/g;
        const allDates = [];
        while ((match = dateRegex.exec(text)) !== null) {
            // Try to get time too
            const after = text.slice(match.index + match[0].length, match.index + match[0].length + 15);
            const timeMatch = after.match(/,\\s*(\\d{2}:\\d{2})/);
            const fullDate = match[0] + (timeMatch ? ', ' + timeMatch[1] : '');
            allDates.push({ text: fullDate, pos: match.index });
        }
        
        // (Kasus Saat Ini) marker is at the FIRST entry (current case)
        // Dates AFTER the marker include: current case date + all previous visit dates
        // First date after marker = current case, rest = previous visits
        const afterMarker = [];
        allDates.forEach(d => {
            if (currentIdx >= 0 && d.pos > currentIdx) {
                afterMarker.push(d.text);
            }
        });
        
        // If no marker found, assume the last date is current case.
        // NOTE: allDates holds {text, pos} objects, while afterMarker holds
        // plain strings (d.text) — the fallback branches must also unwrap
        // .text, otherwise a raw object leaks through to Python and later
        // breaks on date_str.strip().
        const caseDate = afterMarker.length > 0 ? afterMarker[0] :
                         allDates.length > 0 ? allDates[allDates.length - 1].text : null;
        const prevDates = afterMarker.length > 1 ? afterMarker.slice(1) :
                          allDates.length > 1 ? allDates.slice(0, -1).map(d => d.text) : [];
        
        return {
            status: 'ok',
            text_preview: text.slice(0, 500),
            all_dates: allDates.map(d => d.text),
            after_marker: afterMarker,
            case_date_found: caseDate,
            prev_dates_found: prevDates,
            has_current_marker: currentIdx >= 0
        };
    }''')

    if not result or result.get('status') != 'ok':
        log(f'  [debug] Histori RM result: {result}')
        return {'status': 'no_data', 'raw': str(result)}

    all_dates = result.get('all_dates', [])
    after_marker = result.get('after_marker', [])
    
    log(f'  [debug] all_dates: {all_dates}')
    log(f'  [debug] after_marker: {after_marker}')

    if not all_dates:
        return {'status': 'no_dates'}

    # First date after (Kasus Saat Ini) marker = current case
    # Remaining dates = previous visits
    case_date_str = result.get('case_date_found')
    case_date = parse_histori_date(case_date_str) if case_date_str else None
    
    # Previous visits = dates AFTER the current case date
    # prev_dates_found gets the dates AFTER index 0 in afterMarker
    prev_list = result.get('prev_dates_found', [])
    # The most recent previous visit = first item in prev_list (closest to current)
    prev_visit = prev_list[0] if prev_list else None
    prev_date_obj = parse_histori_date(prev_visit) if prev_visit else None

    age_days = None
    if case_date and prev_date_obj:
        age_days = (case_date - prev_date_obj).days
        log(f'  [debug] case_date={case_date_str} prev_visit={prev_visit} age={age_days}d')
    elif case_date:
        age_days = 999  # No previous visit — assume > 3 months
        log(f'  [debug] case_date={case_date_str} no prev visit, age=999')
    else:
        log(f'  [debug] no date parsed')

    return {
        'status': 'ok',
        'prev_visit': prev_visit,
        'prev_date': prev_date_obj.isoformat() if prev_date_obj else None,
        'case_date': case_date.isoformat() if case_date else None,
        'age_days': age_days,
        'is_under_3_months': age_days is not None and age_days < 90,
        'all_dates': all_dates,
    }


MIN_AI_CONFIDENCE = 0.7  # secondary codes below this confidence are skipped, not auto-applied

# Kata kunci indikasi CHF/gagal jantung di resume (Bahasa Indonesia + Inggris,
# istilah umum yang biasa ditulis dokter/perawat di resume medis)
_CHF_KEYWORDS_RE = re.compile(
    r'\bCHF\b'
    r'|gagal\s+jantung'
    r'|congestive\s+heart\s+failure'
    r'|decompensated\s+heart'
    r'|(?:o|e)dema\s+paru'
    r'|cardiomegal\w*',
    re.IGNORECASE,
)


def get_icd_for_age(is_under_3_months: bool) -> list[str] | None:
    """
    < 3 bulan → primary tetap Z09.8 (follow-up exam), TIDAK berubah.
    > 3 bulan → primary TIDAK dipaksa satu kode tetap lagi — balik None,
    caller (process_one_sep) yang tentuin dari resume: CHF terdeteksi →
    Z03.9, kalau nggak → ikut hasil koding AI dari resume itu sendiri.
    """
    if is_under_3_months:
        return ['Z09.8']  # Follow-up exam after other treatment
    return None  # > 3 bulan: caller wajib baca resume dulu, lihat detect_chf_in_resume()


def detect_chf_in_resume(resume_text: str, ai_primary: str = '', ai_secondary: list[str] | None = None) -> bool:
    """
    Deteksi indikasi CHF/gagal jantung, dari DUA sumber (biar gak kelewat):
      1. Keyword langsung di teks resume ("CHF", "gagal jantung", dll.)
      2. Kode yang disarankan AI dari resume termasuk keluarga I50.x
         (ICD-10 heart failure) — AI baca resume lebih luas dari sekadar
         keyword literal, jadi ini penangkap tambahan.
    """
    if resume_text and _CHF_KEYWORDS_RE.search(resume_text):
        return True
    all_codes = ([ai_primary] if ai_primary else []) + list(ai_secondary or [])
    for c in all_codes:
        if c and c.strip().upper().startswith('I50'):
            return True
    return False


async def check_existing_codes(page) -> dict:
    """Check if SEP already has ICD codes and verification status."""
    result = await safe_evaluate(page, '''() => {
        // Check if "Lihat Verifikasi Koder" exists instead of "Verifikasi Grouping"
        const buttons = document.querySelectorAll('button');
        let isViewOnly = false;
        let hasVerifBtn = false;
        buttons.forEach(b => {
            const t = (b.textContent || '').trim();
            if (t.includes('Lihat Verifikasi Koder')) isViewOnly = true;
            if (t.includes('Verifikasi Grouping') || t === 'Verifikasi Koder') hasVerifBtn = true;
        });
        
        // Extract existing ICD codes from the table
        // Look for table with Diagnosa/Nama Berkas column
        const tables = document.querySelectorAll('table.table-bordered.table-striped.table-vcenter');
        let codeTable = null;
        tables.forEach(tbl => {
            const header = tbl.querySelector('tr:first-child');
            if (header && (header.textContent || '').includes('Nama Berkas')) {
                codeTable = tbl;
            }
        });
        if (!codeTable) return { viewOnly: isViewOnly, codes: [], hasVerifBtn: hasVerifBtn };
        
        const rows = codeTable.querySelectorAll('tr');
        const codes = [];
        rows.forEach(tr => {
            const tds = tr.querySelectorAll('td');
            tds.forEach(td => {
                const txt = (td.textContent || '').trim();
                const match = txt.match(/^([A-Z]\\d{2,}\\.?\\d{0,2})\\s*-/);
                if (match) codes.push({ code: match[1], full: txt.split('Lihat')[0].trim() });
            });
        });
        return { viewOnly: isViewOnly, codes: codes, hasVerifBtn: hasVerifBtn };
    }''')
    return result or {'viewOnly': False, 'codes': [], 'hasVerifBtn': False}


async def safe_goto(page, url: str, **kwargs) -> bool:
    """page.goto() with try/except. Returns True on success."""
    timeout = kwargs.pop('timeout', 45000)
    try:
        await page.goto(url, timeout=timeout, **kwargs)
        return True
    except Exception as e:
        log(f'  ! goto failed: {url[:80]} — {e}')
        return False


async def safe_click(page, selector: str, timeout: int = 3000) -> bool:
    try:
        await page.click(selector, timeout=timeout)
        return True
    except Exception:
        return False


async def safe_evaluate(page, js: str, arg=None) -> any:
    try:
        if arg is not None:
            return await page.evaluate(js, arg)
        return await page.evaluate(js)
    except Exception as e:
        log(f'  ! evaluate failed: {e}')
        return None


async def extract_resume_text(page, kasus_id: str) -> str:
    """Open Berkas Klaim, expand modal Verifikasi Koder, extract H5+value pairs."""
    if not await safe_goto(page, f'{get_base()}/casemix/single/{kasus_id}'):
        return ''
    await page.wait_for_timeout(1000)
    # Close overlay modals (modal-verifikasi-koder-hasil etc.)
    await safe_evaluate(page, '''() => {
        document.querySelectorAll('.modal.show').forEach(m => {
            if (m.id !== 'modal-verifikasi-koder' && window.jQuery) {
                try { window.jQuery(m).modal('hide'); } catch (e) {}
            }
        });
        document.querySelectorAll('.modal-backdrop').forEach(b => b.remove());
        document.body.classList.remove('modal-open');
        document.body.style.overflow = '';
        document.body.style.paddingRight = '';
    }''')
    await page.wait_for_timeout(300)
    # Try multiple selectors to open the modal
    for sel in [
        'button.btn-warning[data-target="#modal-verifikasi-koder"]',
        'button:has-text("Verifikasi Grouping INACBG")',
        'button:has-text("Lihat Verifikasi Koder")',
        'button:has-text("Verifikasi")',
    ]:
        if await safe_click(page, sel, timeout=3000):
            await page.wait_for_timeout(1500)
            is_visible = await safe_evaluate(
                page,
                '() => !!document.querySelector("#modal-verifikasi-koder")?.classList.contains("show")'
            )
            if is_visible:
                break
    else:
        # jQuery force-show as last resort
        await safe_evaluate(page, '''() => {
            const m = document.querySelector('#modal-verifikasi-koder');
            if (m && window.jQuery) {
                window.jQuery(m).modal('show');
                m.querySelectorAll('.block-mode-hidden').forEach(b => b.classList.remove('block-mode-hidden'));
            }
        }''')
        await page.wait_for_timeout(500)
    # Extract
    text = await safe_evaluate(page, '''() => {
        const m = document.querySelector('#modal-verifikasi-koder');
        if (!m) return '';
        const clone = m.cloneNode(true);
        const stripSelectors = [
            '.diagnosis-search', '.tindakan-search', '.select2-container',
            '.diagnosis-row', '.diagnosis-kode', '.diagnosis-utama',
            '.tindakan-row', 'input[name="diagnosis[]"]', 'input[name="utama[]"]',
            '.swal2-container', '.modal-header', '.modal-footer',
            '.icd-tab', '.nav-tabs',
        ];
        stripSelectors.forEach(sel => clone.querySelectorAll(sel).forEach(el => el.remove()));
        const lines = [];
        const seen = new Set();
        const push = (line) => {
            const s = (line || '').trim().replace(/\\s+/g, ' ');
            if (s && s.length > 1 && !seen.has(s)) { seen.add(s); lines.push(s); }
        };
        clone.querySelectorAll('h5').forEach(h => {
            const label = (h.textContent || '').trim();
            let value = '';
            const next = h.nextElementSibling;
            if (next) value = (next.textContent || '').trim();
            else {
                const row = h.closest('.row');
                if (row) {
                    const v = row.querySelector('.col-10, .col-8, .col-9, .col-md-10');
                    if (v) value = (v.textContent || '').trim();
                }
            }
            if (label) push(`[${label.slice(0, 60)}] ${value.slice(0, 800)}`);
        });
        clone.querySelectorAll('h3, h4').forEach(h => {
            const t = (h.textContent || '').trim();
            if (t && t.length < 80) push(`--- ${t} ---`);
        });
        return lines.join('\\n');
    }''')
    return text or ''


async def find_kasus_id(page, sep: str) -> str | None:
    """Find kasus_id for a SEP via /casemix filter."""
    if not await safe_goto(page, f'{get_base()}/casemix', wait_until='domcontentloaded'):
        return None
    await safe_click(page, '#btnFilter', timeout=2000)
    await page.wait_for_timeout(400)
    await safe_evaluate(page, '''(args) => {
        const setVal = (n, v) => {
            const el = document.querySelector(`input[name="${n}"]`);
            if (el) {
                el.value = v;
                el.dispatchEvent(new Event('change', {bubbles: true}));
                el.dispatchEvent(new Event('blur', {bubbles: true}));
            }
        };
        setVal('tanggal_awal', args.awal);
        setVal('tanggal_akhir', args.akhir);
        setVal('no_sep', args.sep);
    }''', {'awal': get_date_awal(), 'akhir': get_date_akhir(), 'sep': sep})
    if not await safe_click(page, '#searchBtn', timeout=5000):
        return None
    await page.wait_for_timeout(4000)
    href = await safe_evaluate(page, '''() => {
        const link = document.querySelector('table.dataTable tbody tr a[href*="/casemix/single/"]');
        return link ? link.getAttribute('href') : null;
    }''')
    if not href:
        return None
    return href.split('/')[-1]


async def fill_and_submit(page, codes: list[str]) -> dict:
    """Re-open modal, fill codes, bypass click handler, submit. Always returns."""
    try:
        # Re-open modal (may have closed between extract and submit)
        await asyncio.sleep(random.uniform(HUMAN_CLICK_MIN, HUMAN_CLICK_MAX))  # manusia cari tombol
        for sel in [
            'button.btn-warning[data-target="#modal-verifikasi-koder"]',
            'button:has-text("Lihat Verifikasi Koder")',
            'button:has-text("Verifikasi")',
        ]:
            if await safe_click(page, sel, timeout=3000):
                await page.wait_for_timeout(random.uniform(1000, 2500))
                is_visible = await safe_evaluate(
                    page,
                    '() => !!document.querySelector("#modal-verifikasi-koder")?.classList.contains("show")'
                )
                if is_visible:
                    break
        await asyncio.sleep(random.uniform(0.5, 1.5))  # manusia lihat layar
        # Remove existing rows for clean slot
        await safe_evaluate(page, '''() => {
            document.querySelectorAll('.diagnosis-row').forEach(r => r.remove());
        }''')
        await page.wait_for_timeout(random.uniform(800, 1500))  # manusia nunggu DOM update
        # Fill each code via Select2
        await asyncio.sleep(random.uniform(0.5, 1.5))  # manusia baca dulu
        for code in codes:
            n = await page.locator('.diagnosis-search').count()
            if n == 0:
                return {'ok': False, 'reason': f'no slot for {code}'}
            sel_loc = page.locator('.diagnosis-search').first
            parent = sel_loc.locator('xpath=..')
            select2_span = parent.locator('.select2-selection').first
            await select2_span.click(timeout=5000)
            await page.wait_for_timeout(500)
            await page.fill('input.select2-search__field', code, timeout=3000)

            # Select2 nembak request AJAX buat cari kode — kalau kita baca
            # opsi pertama terlalu cepat (sebelum hasil beneran kebalas),
            # yang kebaca itu placeholder loading Select2 sendiri (mis.
            # "Pencarian..." / "Mencari..."), bukan hasil beneran. Solusinya:
            # retry sampai teksnya BUKAN placeholder, bukan nebak 1 fixed delay.
            _LOADING_HINTS = ('pencarian', 'mencari', 'searching', 'loading', 'no results', 'tidak ditemukan')
            option_text = ''
            option_loc = None
            last_err = None
            for attempt in range(6):  # ~6 x 500ms = 3 detik total, cukup buat AJAX select2
                try:
                    option_loc = page.locator('.select2-results__option:not(.loading-results)').first
                    option_text = (await option_loc.text_content(timeout=2000) or '').strip()
                except Exception as e:
                    last_err = e
                    option_text = ''
                if option_text and not any(h in option_text.lower() for h in _LOADING_HINTS):
                    break  # hasil beneran udah ada
                await page.wait_for_timeout(500)
            else:
                return {'ok': False, 'reason': f'select failed for {code}: '
                        f'hasil pencarian gak muncul/masih loading setelah 3s '
                        f'(terakhir: {option_text!r}, err: {last_err})'}

            try:
                await option_loc.click(timeout=5000)
            except Exception as e:
                return {'ok': False, 'reason': f'select failed for {code}: {e}'}
            # Verify the option we actually clicked really is the code we asked for —
            # Select2's fuzzy search can surface a different code first.
            normalized_option = option_text.upper().replace(' ', '')
            normalized_code = code.strip().upper().replace(' ', '')
            if not normalized_option.startswith(normalized_code):
                return {
                    'ok': False,
                    'reason': (
                        f'mismatch for {code}: search picked "{option_text}" '
                        f'(kode tidak cocok, dibatalkan agar tidak salah submit)'
                    ),
                }
            log(f'    ✓ filled {code} → "{option_text}"')
            await page.wait_for_timeout(1500)
        # Bypass handler + capture network
        captured = []
        page.on('request', lambda r: captured.append({
            'kind': 'req', 'method': r.method, 'url': r.url, 'rt': r.resource_type,
        }))
        page.on('response', lambda r: captured.append({
            'kind': 'resp', 'method': r.request.method, 'url': r.url,
            'status': r.status, 'rt': r.request.resource_type,
        }))
        replaced = await safe_evaluate(page, '''() => {
            if (typeof doVerifikasiKoder !== 'function') {
                return {ok: false, reason: 'doVerifikasiKoder not in scope'};
            }
            const btn = document.querySelector('#submit-verifikasi-koder');
            if (!btn) return {ok: false, reason: 'button not found'};
            const newBtn = btn.cloneNode(true);
            btn.parentNode.replaceChild(newBtn, btn);
            const data = $("#modal-verifikasi-koder #form-verifikasi-koder").serialize();
            newBtn.addEventListener('click', () => {
                try { doVerifikasiKoder(data); } catch (e) { window.__submitError = String(e); }
            });
            return {ok: true};
        }''')
        if not replaced or not replaced.get('ok'):
            return {'ok': False, 'reason': (replaced or {}).get('reason', 'handler replace failed')}
        try:
            await page.click('#submit-verifikasi-koder', timeout=5000)
        except Exception as e:
            return {'ok': False, 'reason': f'click err: {e}'}
        await page.wait_for_timeout(8000)
        # Click SweetAlert2 confirm if visible
        try:
            sb = page.locator('.swal2-confirm').first
            if await sb.is_visible(timeout=500):
                await sb.click(timeout=2000)
                await page.wait_for_timeout(5000)
        except Exception:
            pass
        # Tally: only response events have 'status'
        save_events = [c for c in captured if '/kasus/' in c.get('url', '') and '/save' in c.get('url', '')]
        save_responses = [c for c in save_events if c.get('kind') == 'resp']
        last_status = save_responses[-1]['status'] if save_responses else None
        return {
            'ok': True,
            'save_events': len(save_events),
            'save_responses': len(save_responses),
            'last_save_status': last_status,
        }
    except Exception as e:
        return {'ok': False, 'reason': f'exception: {e}'}


# ────────────────────────────────────────────────────────────────────
#  Phase B — Verifikasi Grouping INACBG → Simpan Grouper → FINAL → Kirim
#  Runs right after Phase A (fill_and_submit) succeeds, when apply=True.
# ────────────────────────────────────────────────────────────────────

PHASE_B_MIN_DELAY = 1.5   # seconds, lower bound of inter-click delay
PHASE_B_MAX_DELAY = 4.0   # seconds, upper bound of inter-click delay
LOADER_MAX_WAIT_MS = 60000  # batas atas nunggu spinner ".loader" hilang

# Natural human delay ranges
HUMAN_CLICK_MIN = 1.0     # seconds — manusia mikir bentar pas mau klik
HUMAN_CLICK_MAX = 3.0     # seconds
HUMAN_BETWEEN_SEP_MIN = 8.0
HUMAN_BETWEEN_SEP_MAX = 20.0  # jeda antar SEP seperti baca catatan
HUMAN_BREAK_EVERY = 5         # istirahat setiap N SEP
HUMAN_BREAK_MIN = 30.0
HUMAN_BREAK_MAX = 50.0


async def _phase_b_delay(lo: float = PHASE_B_MIN_DELAY, hi: float = PHASE_B_MAX_DELAY) -> None:
    await asyncio.sleep(random.uniform(lo, hi))


async def _wait_loader_gone(page, *, timeout: int = LOADER_MAX_WAIT_MS,
                             settle_ms: int = 1000) -> None:
    """
    Tunggu spinner loading (<span class="... fa-spin ... loader">) beneran
    hilang dari DOM, bukan nebak berapa detik. Ini yang dipakai server buat
    nandain "lagi proses" — dipakai setelah aksi yang men-trigger kerjaan
    server-side (grouping INACBG/iDRG, batal verifikasi, dll).

    Kalau loader gak pernah muncul sama sekali (misal request-nya kelewat
    cepat, spinner udah lewat sebelum kita sempat cek), kita gak nunggu apa²
    — cukup delay settle kecil biar DOM sempat update.
    """
    try:
        loader = page.locator('.loader.fa-spin, span.fa-spin.loader, .fa-cog.fa-spin').first
        # Kasih sedikit waktu buat spinner sempat muncul dulu (kalau memang mau muncul)
        try:
            await loader.wait_for(state='visible', timeout=1500)
            log('    · loader muncul, menunggu sampai hilang...')
            await loader.wait_for(state='hidden', timeout=timeout)
            log('    · loader hilang')
        except Exception:
            # Loader gak sempat kedetek visible dalam 1.5s → anggap proses
            # sudah/akan selesai cepat, gak perlu nunggu lama.
            pass
    except Exception:
        pass
    await page.wait_for_timeout(settle_ms)


def _make_click_and_wait(page, sep: str, steps_done: list[str], screenshot_prefix: str):
    """Factory: returns a _click_and_wait(locator, step_name) closure that
    logs, records step completion, and screenshots on failure — shared by
    run_phase_b and run_verifikasi_ulang so both log/fail the same way."""
    async def _click_and_wait(locator, step_name: str, *, timeout: int = 8000) -> bool:
        try:
            await locator.click(timeout=timeout)
            log(f'    ✓ {step_name}')
            steps_done.append(step_name)
            return True
        except Exception as e:
            log(f'    ✗ {step_name} gagal: {e}')
            try:
                await page.screenshot(
                    path=str(SCREENSHOT_DIR / f'{screenshot_prefix}-{sep}-{step_name[:20]}.png')
                )
            except Exception:
                pass
            return False
    return _click_and_wait


async def _run_grouping_inacbg_to_kirim(page, sep: str, steps_done: list[str],
                                         click_and_wait) -> dict:
    """
    Shared tail sequence used by both Phase B (after fresh ICD coding) and
    Verifikasi Ulang (after re-doing IDRG grouping):
      1. Verifikasi Grouping INACBG  → buka popup
      2. Simpan Grouper INACBG       → buka swal konfirmasi
      3. swal2-confirm ("Simpan")    → mulai proses grouping (server-side)
      4. tunggu grouping diproses
      5. FINAL
      6. Update Status Kirim
    """
    await asyncio.sleep(random.uniform(HUMAN_CLICK_MIN, HUMAN_CLICK_MAX))  # manusia scan halaman dulu
    # 1. Verifikasi Grouping INACBG
    btn_grouping = page.locator('button.btn-verifikasi-grouping-inacbg').first
    if not await click_and_wait(btn_grouping, 'Verifikasi Grouping INACBG'):
        # Satu retry wajar — seperti manusia coba klik lagi
        await asyncio.sleep(random.uniform(2.0, 4.0))
        log('  ↻ retry Verifikasi Grouping INACBG...')
        if not await click_and_wait(btn_grouping, 'Verifikasi Grouping INACBG (retry)'):
            return {'ok': False, 'reason': 'Verifikasi Grouping INACBG tidak diklik (2×)', 'steps_done': steps_done}
    await _phase_b_delay()

    # 2. Popup → Simpan Grouper INACBG
    btn_simpan_grouper = page.locator('#submit-verifikasi-koder-grouper-inacbg').first
    try:
        await btn_simpan_grouper.wait_for(state='visible', timeout=15000)
    except Exception as e:
        log(f'    ✗ popup Simpan Grouper INACBG tidak muncul: {e}')
        return {'ok': False, 'reason': 'popup Simpan Grouper INACBG tidak muncul', 'steps_done': steps_done}
    if not await click_and_wait(btn_simpan_grouper, 'Simpan Grouper INACBG'):
        return {'ok': False, 'reason': 'Simpan Grouper INACBG tidak diklik', 'steps_done': steps_done}
    await _phase_b_delay()

    # 3. swal2 confirm ("Simpan")
    swal_confirm = page.locator('.swal2-confirm.btn-success').first
    try:
        await swal_confirm.wait_for(state='visible', timeout=15000)
    except Exception as e:
        log(f'    ✗ swal2 confirm (Simpan) tidak muncul: {e}')
        return {'ok': False, 'reason': 'swal confirm Simpan tidak muncul', 'steps_done': steps_done}
    if not await click_and_wait(swal_confirm, 'swal2 confirm (Simpan)'):
        return {'ok': False, 'reason': 'swal confirm Simpan tidak diklik', 'steps_done': steps_done}

    # 4. Tunggu grouping diproses server-side — nunggu spinner ".loader"
    #    beneran hilang, bukan nebak durasi tetap.
    await _wait_loader_gone(page)
    await _phase_b_delay()

    # 5. FINAL — link, bukan button; cari via href yang mengandung 'update-status-final'
    btn_final = page.locator('a.btn-success[href*="update-status-final"]').first
    if await btn_final.count() == 0:
        # Fallback by visible text, in case markup slightly differs
        btn_final = page.locator('a:has-text("FINAL")').first
    try:
        await btn_final.wait_for(state='visible', timeout=15000)
    except Exception as e:
        log(f'    ✗ tombol FINAL tidak muncul: {e}')
        return {'ok': False, 'reason': 'tombol FINAL tidak muncul', 'steps_done': steps_done}
    if not await click_and_wait(btn_final, 'FINAL'):
        return {'ok': False, 'reason': 'FINAL tidak diklik', 'steps_done': steps_done}
    await _phase_b_delay()

    # 6. Update Status Kirim
    btn_kirim = page.locator('button.update-vclaim-terkirim').first
    try:
        await btn_kirim.wait_for(state='visible', timeout=15000)
    except Exception as e:
        log(f'    ✗ tombol Update Status Kirim tidak muncul: {e}')
        return {'ok': False, 'reason': 'tombol Update Status Kirim tidak muncul', 'steps_done': steps_done}
    if not await click_and_wait(btn_kirim, 'Update Status Kirim'):
        return {'ok': False, 'reason': 'Update Status Kirim tidak diklik', 'steps_done': steps_done}

    return {'ok': True, 'steps_done': steps_done}


async def run_phase_b(page, sep: str) -> dict:
    """
    Klik lanjutan setelah kode ICD (Phase A) berhasil disubmit:
      Verifikasi Grouping INACBG → Simpan Grouper → Simpan (swal) →
      tunggu ~15-20s → FINAL → Update Status Kirim.

    ⚠ AMAN UNTUK PARALEL: seluruh Phase B dilindungi asyncio.Lock global,
    jadi cuma 1 worker yang ngejalanin grouping INACBG/FINAL/Kirim dalam
    satu waktu. Worker lain nunggu giliran.

    Setiap step gagal dicatat tapi TIDAK menghentikan step berikutnya secara
    paksa — kalau satu step gagal, lanjutannya kemungkinan besar juga gagal
    (tombol berikutnya belum tentu muncul), jadi begitu satu step gagal kita
    stop dan laporkan step mana yang gagal.
    """
    steps_done: list[str] = []
    click_and_wait = _make_click_and_wait(page, sep, steps_done, 'phase-b-fail')

    lock = _get_phase_b_lock()
    async with lock:
        log('  🔒 Phase B lock acquired (1 worker at a time for grouping)')
        result = await _run_grouping_inacbg_to_kirim(
            page, sep, steps_done, click_and_wait
        )
        log('  🔓 Phase B lock released')
    if not result.get('ok'):
        result['reason'] = f'phase-b: {result["reason"]}'
    return result


# ────────────────────────────────────────────────────────────────────
#  Verifikasi Ulang (Opsi 2) — batalkan FINAL + re-verifikasi dari awal
#  Dipakai untuk SEP yang sudah pernah di-FINAL-kan tapi perlu dikoreksi.
# ────────────────────────────────────────────────────────────────────

async def run_verifikasi_ulang(page, sep: str, kasus_id: str) -> dict:
    """
    Urutan lengkap "Verifikasi Ulang":
      1. BATAL FINAL
      2. tunggu 2s
      3. Lihat Verifikasi Koder → buka popup
      4. Batalkan Verifikasi Koder → buka swal konfirmasi
      5. swal2-confirm.btn-danger ("Batalkan")
      6. tunggu 5-10s
      7. Verifikasi Grouping iDRG → buka popup
      8. Simpan (#submit-verifikasi-koder) → buka swal konfirmasi
      9. swal2-confirm.btn-success ("Simpan")
      10. tunggu 10-15s
      11-16. (sama seperti Phase B) Verifikasi Grouping INACBG → Simpan
             Grouper → Simpan (swal) → tunggu 5-15s → FINAL → Update Status
             Kirim
    Sama seperti Phase B: kalau satu step gagal, stop dan laporkan step mana
    yang gagal — jangan paksa lanjut karena tombol berikutnya kemungkinan
    besar belum tentu muncul.
    """
    steps_done: list[str] = []
    click_and_wait = _make_click_and_wait(page, sep, steps_done, 'verif-ulang-fail')

    # 1. BATAL FINAL (link, bukan button) — ini navigasi/reload beneran
    #    (bukan cuma AJAX+popup), jadi kita nunggu network selesai + tombol
    #    berikutnya benar² muncul, bukan nebak "tunggu 2 detik" doang.
    #    Di run paralel (3 worker), server bisa lebih lambat dari 2 detik,
    #    itu penyebab utama "Lihat Verifikasi Koder tidak diklik".
    btn_batal_final = page.locator(f'a.btn-danger[href*="batal-status-final"]').first
    if await btn_batal_final.count() == 0:
        btn_batal_final = page.locator('a:has-text("BATAL FINAL")').first
    try:
        await btn_batal_final.wait_for(state='visible', timeout=15000)
    except Exception as e:
        log(f'    ✗ tombol BATAL FINAL tidak muncul: {e}')
        return {'ok': False, 'reason': 'tombol BATAL FINAL tidak muncul', 'steps_done': steps_done}
    if not await click_and_wait(btn_batal_final, 'BATAL FINAL'):
        return {'ok': False, 'reason': 'BATAL FINAL tidak diklik', 'steps_done': steps_done}
    try:
        await page.wait_for_load_state('networkidle', timeout=15000)
    except Exception:
        pass  # kalau gak ada aktivitas network kedetek, gapapa — lanjut aja
    await page.wait_for_timeout(500)

    # 2. Lihat Verifikasi Koder → popup — tunggu tombolnya beneran ada
    #    di halaman (bukan langsung klik begitu page reload)
    btn_lihat = page.locator('button.btn-hasil-verifikasi-koder').first
    try:
        await btn_lihat.wait_for(state='visible', timeout=15000)
    except Exception as e:
        log(f'    ✗ tombol Lihat Verifikasi Koder tidak muncul setelah BATAL FINAL: {e}')
        return {'ok': False, 'reason': 'tombol Lihat Verifikasi Koder tidak muncul', 'steps_done': steps_done}
    if not await click_and_wait(btn_lihat, 'Lihat Verifikasi Koder'):
        return {'ok': False, 'reason': 'Lihat Verifikasi Koder tidak diklik', 'steps_done': steps_done}

    # 3. Batalkan Verifikasi Koder
    btn_cancel = page.locator('#btn_cancel_verifikasi').first
    try:
        await btn_cancel.wait_for(state='visible', timeout=15000)
    except Exception as e:
        log(f'    ✗ popup Batalkan Verifikasi Koder tidak muncul: {e}')
        return {'ok': False, 'reason': 'popup Batalkan Verifikasi Koder tidak muncul', 'steps_done': steps_done}
    if not await click_and_wait(btn_cancel, 'Batalkan Verifikasi Koder'):
        return {'ok': False, 'reason': 'Batalkan Verifikasi Koder tidak diklik', 'steps_done': steps_done}

    # 4. swal2 confirm ("Batalkan") — beda dari swal "Simpan": pakai btn-danger
    swal_batalkan = page.locator('.swal2-confirm.btn-danger').first
    try:
        await swal_batalkan.wait_for(state='visible', timeout=15000)
    except Exception as e:
        log(f'    ✗ swal2 confirm (Batalkan) tidak muncul: {e}')
        return {'ok': False, 'reason': 'swal confirm Batalkan tidak muncul', 'steps_done': steps_done}
    if not await click_and_wait(swal_batalkan, 'swal2 confirm (Batalkan)'):
        return {'ok': False, 'reason': 'swal confirm Batalkan tidak diklik', 'steps_done': steps_done}

    # 5. Tunggu server proses pembatalan verifikasi — nunggu loader hilang
    await _wait_loader_gone(page)

    # 6. Verifikasi Grouping iDRG → popup (#modal-verifikasi-koder)
    btn_idrg = page.locator(
        'button[data-toggle="modal"][data-target="#modal-verifikasi-koder"]'
    ).first
    if await btn_idrg.count() == 0:
        btn_idrg = page.locator('button:has-text("Verifikasi Grouping iDRG")').first
    if not await click_and_wait(btn_idrg, 'Verifikasi Grouping iDRG'):
        return {'ok': False, 'reason': 'Verifikasi Grouping iDRG tidak diklik', 'steps_done': steps_done}

    # 7. Simpan (di modal iDRG)
    btn_simpan_idrg = page.locator('#submit-verifikasi-koder').first
    try:
        await btn_simpan_idrg.wait_for(state='visible', timeout=15000)
    except Exception as e:
        log(f'    ✗ popup Simpan (iDRG) tidak muncul: {e}')
        return {'ok': False, 'reason': 'popup Simpan iDRG tidak muncul', 'steps_done': steps_done}
    if not await click_and_wait(btn_simpan_idrg, 'Simpan (iDRG)'):
        return {'ok': False, 'reason': 'Simpan iDRG tidak diklik', 'steps_done': steps_done}

    # 8. swal2 confirm ("Simpan") — btn-success
    swal_simpan = page.locator('.swal2-confirm.btn-success').first
    try:
        await swal_simpan.wait_for(state='visible', timeout=15000)
    except Exception as e:
        log(f'    ✗ swal2 confirm (Simpan iDRG) tidak muncul: {e}')
        return {'ok': False, 'reason': 'swal confirm Simpan iDRG tidak muncul', 'steps_done': steps_done}
    if not await click_and_wait(swal_simpan, 'swal2 confirm (Simpan iDRG)'):
        return {'ok': False, 'reason': 'swal confirm Simpan iDRG tidak diklik', 'steps_done': steps_done}

    # 9. Tunggu grouping iDRG diproses — nunggu loader hilang
    await _wait_loader_gone(page)

    # 10-15. Sama seperti Phase B: Verifikasi Grouping INACBG → ... → Kirim
    log('  --- lanjut ke Grouping INACBG → FINAL → Kirim (sama seperti Phase B) ---')
    lock = _get_phase_b_lock()
    async with lock:
        log('  🔒 Phase B lock acquired (1 worker at a time for grouping)')
        tail_result = await _run_grouping_inacbg_to_kirim(
            page, sep, steps_done, click_and_wait
        )
        log('  🔓 Phase B lock released')
    if not tail_result.get('ok'):
        return {'ok': False, 'reason': f'verifikasi-ulang: {tail_result["reason"]}',
                'steps_done': tail_result['steps_done']}

    # 11. Tunggu final settle
    await asyncio.sleep(random.uniform(2.0, 5.0))
    return {'ok': True, 'steps_done': tail_result['steps_done']}


async def process_one_sep_reverify(page, sep: str, apply: bool) -> dict:
    """
    Opsi 2 — Verifikasi Ulang untuk satu SEP:
      1. Cari SEP (filter + detail), tanpa sentuh koding ICD.
      2. Jalankan run_verifikasi_ulang().
    """
    log(f'\n{"="*60}\n  [VERIFIKASI ULANG] {sep}\n{"="*60}')
    try:
        kasus_id = await find_kasus_id(page, sep)
        if not kasus_id:
            log('  ✗ SEP tidak ditemukan di Casemix')
            return {'sep': sep, 'ok': False, 'reason': 'not found in casemix'}
        log(f'  kasus_id: {kasus_id}')

        if not await safe_goto(page, f'{get_base()}/casemix/single/{kasus_id}'):
            log('  ✗ gagal buka detail page')
            return {'sep': sep, 'ok': False, 'reason': 'detail page failed'}
        await page.wait_for_timeout(1000)
        await safe_evaluate(page, '''() => {
            document.querySelectorAll('.block-mode-hidden')
                .forEach(b => b.classList.remove('block-mode-hidden'));
        }''')
        await page.wait_for_timeout(500)

        if not AUTO_YES and not apply and not prompt_yn(
                '  Jalankan Verifikasi Ulang (BATAL FINAL + re-verifikasi)?', default_yes=False):
            log('  → dibatalkan')
            return {'sep': sep, 'ok': False, 'reason': 'cancelled'}

        result = await run_verifikasi_ulang(page, sep, kasus_id)
        if not result.get('ok'):
            log(f'  ⚠ Verifikasi Ulang berhenti: {result.get("reason")} '
                f'(step selesai: {result.get("steps_done")})')
            return {'sep': sep, 'ok': False, 'reason': result.get('reason')}
        log('  ✓ Verifikasi Ulang selesai — semua step OK')
        return {'sep': sep, 'ok': True, 'reason': 'reverified+finalized'}
    except Exception as e:
        log(f'  ✗ UNCAUGHT: {e}')
        log(traceback.format_exc())
        return {'sep': sep, 'ok': False, 'reason': f'uncaught: {e}'}


# ────────────────────────────────────────────────────────────────────
#  Per-SEP processing
# ────────────────────────────────────────────────────────────────────

async def process_one_sep(page, sep: str, apply: bool) -> dict:
    """Process one SEP using Histori RM rule-based ICD coding.

    New flow (24 Jun):
      1. Find kasus_id
      2. Go to detail page, expand hidden blocks
      3. Check existing codes & verification status
      4. If already verified → skip
      5. If codes exist but not verified → can verify later (manual)
      6. Cek Histori RM → tentukan usia kunjungan, lalu tentukan primary:
         - < 3 bulan               → Z09.8
         - > 3 bulan, CHF di resume → Z03.9
         - > 3 bulan, non-CHF       → ikut hasil koding AI dari resume
      7. Fill & submit
    """
    log(f'\n{"="*60}\n  {sep}\n{"="*60}')
    try:
        # 1. Find kasus_id & navigate to detail page
        kasus_id = await find_kasus_id(page, sep)
        if not kasus_id:
            log('  ✗ SEP tidak ditemukan di Casemix')
            return {'sep': sep, 'ok': False, 'reason': 'not found in casemix'}
        log(f'  kasus_id: {kasus_id}')

        if not await safe_goto(page, f'{get_base()}/casemix/single/{kasus_id}'):
            log('  ✗ gagal buka detail page')
            return {'sep': sep, 'ok': False, 'reason': 'detail page failed'}
        await page.wait_for_timeout(1000)

        # 2. Expand hidden blocks + extract Resume Medis (for DeepSeek)
        await safe_evaluate(page, '''() => {
            document.querySelectorAll('.block-mode-hidden')
                .forEach(b => b.classList.remove('block-mode-hidden'));
        }''')
        await page.wait_for_timeout(500)

        resume_text = await extract_resume_text(page, kasus_id)
        if resume_text:
            log(f'  resume: {len(resume_text)} chars')
        else:
            log('  resume: (empty)')

        # 3. Check existing codes & verification status
        existing = await check_existing_codes(page)
        view_only = existing.get('viewOnly', False)
        existing_codes = existing.get('codes', [])
        log(f'  viewOnly (sudah diverifikasi): {view_only}')
        log(f'  existing codes: {[c["code"] for c in existing_codes]}')

        if view_only:
            log('  ✓ SEP sudah diverifikasi — skip')
            return {'sep': sep, 'ok': True, 'codes': [c['code'] for c in existing_codes],
                    'reason': 'already-verified'}

        # 4. Check Histori RM to determine correct ICD codes
        log('\n  --- Histori RM check ---')
        histori = await check_histori_rm(page)
        if histori.get('status') != 'ok':
            log(f'  ✗ Histori RM tidak bisa dibaca: {histori.get("status")}')
            return {'sep': sep, 'ok': False, 'reason': 'histori-rm-failed'}

        log(f'  prev visit: {histori.get("prev_visit", "-")}')
        log(f'  case date : {histori.get("case_date", "-")}')
        log(f'  age       : {histori.get("age_days", "?")} days')
        log(f'  < 3 bulan : {histori.get("is_under_3_months", "?")}')

        is_under = histori.get('is_under_3_months', False)

        # 5. DeepSeek baca resume — sekarang WAJIB duluan, karena primary
        #    diagnosis untuk kasus > 3 bulan ditentukan dari ISI resume,
        #    bukan kode tetap yang dipaksakan.
        log('\n  --- DeepSeek baca resume ---')
        ai_primary = ''
        ai_secondary: list[str] = []
        ai_confidence = 0.0
        ai_ok = False
        if resume_text and len(resume_text) > 50:
            try:
                from ai_agent import CodingAgent
                agent = CodingAgent()
                result = agent.analyze_resume_medis(resume_text)
                ai_primary_raw = result.get('icd_primary') or ''
                ai_secondary_raw = result.get('icd_secondary') or []
                # Defensive: DeepSeek is expected to return icd_secondary as a
                # JSON array, but if it ever slips and returns a plain string
                # (e.g. "I10" instead of ["I10"]), list("I10") would silently
                # explode into ['I', '1', '0']. Guard against that explicitly
                # instead of trusting the shape.
                if isinstance(ai_secondary_raw, str):
                    log(f'  ⚠ AI icd_secondary bukan list, tapi string: {ai_secondary_raw!r} — dilewati')
                    ai_secondary_raw = []
                elif not isinstance(ai_secondary_raw, list):
                    log(f'  ⚠ AI icd_secondary tipe tidak dikenal ({type(ai_secondary_raw).__name__}) — dilewati')
                    ai_secondary_raw = []
                ai_primary = ai_primary_raw.strip() if isinstance(ai_primary_raw, str) else ''
                ai_secondary = [c.strip() for c in ai_secondary_raw if isinstance(c, str) and c.strip()]
                ai_confidence = float(result.get('confidence') or 0.0)
                ai_ok = True
                log(f'  AI suggestion: primary={ai_primary} secondary={ai_secondary}')
                log(f'  AI confidence: {ai_confidence}')
                log(f'  AI reasoning: {str(result.get("reasoning", ""))[:150]}')
            except Exception as e:
                log(f'  ✗ DeepSeek failed: {e}')
        else:
            log('  (no resume text, skip AI)')

        # 6. Tentukan PRIMARY diagnosis:
        #      < 3 bulan            → Z09.8 (tetap, gak berubah)
        #      > 3 bulan + CHF      → Z03.9
        #      > 3 bulan + non-CHF  → ikut hasil koding AI dari resume
        #    Gak ada lagi logika "wajib I50.9" — itu yang bikin primary
        #    kepasang gagal jantung padahal pasiennya diabetes/gastritis/dll.
        if is_under:
            primary_codes = ['Z09.8']
            log(f'  → Primary (< 3 bulan): {primary_codes}')
        else:
            chf = detect_chf_in_resume(resume_text, ai_primary, ai_secondary)
            if chf:
                primary_codes = ['Z03.9']
                log(f'  → Primary (> 3 bulan, CHF terdeteksi di resume): {primary_codes}')
            elif ai_primary:
                primary_codes = [ai_primary]
                log(f'  → Primary (> 3 bulan, non-CHF, ikut koding AI): {primary_codes}')
            else:
                log('  ✗ > 3 bulan, bukan CHF, dan AI gak berhasil kasih primary '
                    '(resume kosong/terlalu pendek/DeepSeek gagal) — butuh review manual')
                return {'sep': sep, 'ok': False,
                        'reason': 'primary diagnosis tidak bisa ditentukan dari resume'}

        # 7. Secondary = sisa kode dari AI yang belum kepakai jadi primary
        secondary_codes = []
        if ai_ok:
            if ai_confidence < MIN_AI_CONFIDENCE:
                log(f'  ⚠ AI confidence {ai_confidence} < {MIN_AI_CONFIDENCE} — secondary AI dilewati, perlu review manual')
            else:
                primary_set = set(primary_codes)
                secondary_codes = [c for c in [ai_primary] + ai_secondary
                                   if c and c not in primary_set]
                # Deduplicate while preserving order
                seen = set()
                secondary_codes = [c for c in secondary_codes
                                   if not (c in seen or seen.add(c))]
                log(f'  → Secondary: {secondary_codes}')

        # 8. Combine: primary + secondary
        codes = primary_codes + secondary_codes
        log(f'  → Final codes: {codes}')

        existing_code_list = [c['code'] for c in existing_codes]
        if existing_codes:
            log(f'  * Existing codes: {existing_code_list}')
            existing_primary = existing_code_list[0] if existing_code_list else ''
            expected_primary = primary_codes[0] if primary_codes else ''
            primary_match = existing_primary == expected_primary
            if primary_match:
                log('  ✓ Primary sudah sesuai — akan update secondary')
            else:
                log(f'  ✗ Primary TIDAK SESUAI! existing={existing_code_list} expected={primary_codes}')
                log('  → akan overwrite dengan kode yang benar')
        else:
            log('  * Tidak ada existing codes — akan apply baru')

        # 7. Apply or skip — show clear summary
        histori_age = histori.get('age_days', '?')
        histori_note = '(< 3 bulan)' if histori.get('is_under_3_months') else '(> 3 bulan)'
        log(f'\n  ──────────────────────────────────────')
        log(f'  SEP: {sep}')
        log(f'  Age: {histori_age} hari {histori_note}')
        log(f'  Existing: {existing_code_list if existing_codes else "(kosong)"}')
        log(f'  New:     {codes}')
        log(f'  ──────────────────────────────────────')

        if not apply:
            log('  --no-apply: skip submit')
            return {'sep': sep, 'ok': True, 'codes': codes, 'reason': 'dry-run'}

        if not AUTO_YES and not apply and not prompt_yn('  Apply?', default_yes=False):
            log('  → dibatalkan')
            return {'sep': sep, 'ok': False, 'reason': 'cancelled'}

        # 6. Submit
        submit_result = await fill_and_submit(page, codes)
        if not submit_result.get('ok'):
            log(f'  ✗ submit failed: {submit_result.get("reason")}')
            return {'sep': sep, 'ok': False, 'codes': codes,
                    'reason': f'submit: {submit_result.get("reason")}'}
        log(f'  ✓ submit OK (status={submit_result.get("last_save_status")})')

        # 7. Phase B — Verifikasi Grouping INACBG → FINAL → Update Status Kirim
        log('\n  --- Phase B: Grouping INACBG → FINAL → Kirim ---')
        phase_b_result = await run_phase_b(page, sep)
        if not phase_b_result.get('ok'):
            log(f'  ⚠ Phase B berhenti: {phase_b_result.get("reason")} '
                f'(step selesai: {phase_b_result.get("steps_done")})')
            return {'sep': sep, 'ok': False, 'codes': codes,
                    'save_status': submit_result.get('last_save_status'),
                    'phase_b_ok': False,
                    'reason': f'submitted; {phase_b_result.get("reason")}'}
        log('  ✓ Phase B selesai — semua step OK')
        return {'sep': sep, 'ok': True, 'codes': codes,
                'save_status': submit_result.get('last_save_status'),
                'phase_b_ok': True,
                'reason': 'submitted+finalized'}
    except Exception as e:
        # Catch-all: never let one SEP kill the batch
        log(f'  ✗ UNCAUGHT: {e}')
        log(traceback.format_exc())
        return {'sep': sep, 'ok': False, 'reason': f'uncaught: {e}'}


# ────────────────────────────────────────────────────────────────────
#  Main batch runner
# ────────────────────────────────────────────────────────────────────

def _prompt_date_batch() -> None:
    """Prompt user for server & date range."""
    global _DATE_AWAL_OVERRIDE, _DATE_AKHIR_OVERRIDE, _BASE_OVERRIDE
    print()
    print("Pilih target server SIMRS:")
    print("  1. Local LAN  → http://10.10.10.10")
    print("  2. Online     → https://simrs-host.example.com")
    pilih = input("Pilih (1/2, default 1): ").strip()
    if pilih == "2":
        new_url = "https://simrs-host.example.com"
        # update .env
        env_path = ROOT.parent / ".env"
        if env_path.exists():
            env_text = env_path.read_text()
            env_text = env_text.replace(
                "SIMRS_BASE_URL=http://10.10.10.10",
                f"SIMRS_BASE_URL={new_url}"
            )
            env_path.write_text(env_text)
        # reload global BASE
        import importlib
        import config
        importlib.reload(config)
        globals()['_BASE_OVERRIDE'] = config.SIMRS_BASE_URL
        print(f"  → URL diubah ke {config.SIMRS_BASE_URL}")
    else:
        globals()['_BASE_OVERRIDE'] = 'http://10.10.10.10'
        print(f"  → URL: http://10.10.10.10")

    if not _DATE_AWAL_OVERRIDE:
        s = input('Tanggal awal (DD-MM-YYYY) [01-01-2024]: ').strip()
        _DATE_AWAL_OVERRIDE = s if s else '01-01-2024'
    if not _DATE_AKHIR_OVERRIDE:
        s = input(f'Tanggal akhir (DD-MM-YYYY) [{DATE_AKHIR}]: ').strip()
        _DATE_AKHIR_OVERRIDE = s if s else DATE_AKHIR


# ────────────────────────────────────────────────────────────────────
#  Multi-worker paralel — N browser terisolasi memproses SEP dari satu
#  antrian bersama. Diadaptasi dari pola 3-worker di SIMRSv2/browser.py.
#
#  ROOT CAUSE yang dihindari (sama seperti versi referensi): SIMRS
#  menyimpan state filter per-SESSION di server. Kalau beberapa worker
#  berbagi satu context/cookie jar, filter/tab bisa saling "ketiban"
#  (SEP mismatch). Solusi: tiap worker punya user_data_dir SENDIRI
#  (launch_persistent_context) → cookies & session server benar-benar
#  terpisah per worker.
# ────────────────────────────────────────────────────────────────────

import tempfile
import shutil

async def _worker(
    worker_id: int,
    pw,
    queue: asyncio.Queue,
    results: list[dict],
    process_fn,
    apply: bool,
    headless: bool,
    total: int,
    done_counter: list[int],
    list_file: Path | None,
) -> None:
    """
    Satu worker = satu browser Firefox dengan profil TERISOLASI penuh.
    - user_data_dir unik → cookies & session server terpisah dari worker lain
    - Login fresh di profil sendiri
    - Ambil SEP dari queue bersama sampai kosong
    - Folder profil dihapus otomatis setelah worker selesai

    Set _worker_tag di awal task ini → SEMUA pemanggilan log() di dalam task
    ini (termasuk yang dalam-dalam di process_fn / run_verifikasi_ulang /
    run_phase_b) otomatis ke-prefix [W1]/[W2]/[W3], jadi log paralel gak
    ketuker walau baris-barisnya interleaved antar worker.
    """
    _worker_tag.set(f'[W{worker_id}]')
    prof_dir = tempfile.mkdtemp(prefix=f'ekode_w{worker_id}_')
    stagger_idx = done_counter[0]  # estimasi posisi awal di queue
    context = None
    try:
        try:
            context = await pw.firefox.launch_persistent_context(
                user_data_dir=prof_dir,
                headless=headless,
                viewport={'width': 1366, 'height': 900},
            )
        except Exception as e:
            log(f'✗ gagal launch browser: {e}')
            return
        page = context.pages[0] if context.pages else await context.new_page()

        if not await safe_goto(page, f'{get_base()}/login'):
            log('✗ gagal navigate ke login page — worker berhenti')
            return
        await page.fill('input[name="email"]', 'Rega')
        await page.fill('input[name="password"]', 'Malang06')
        try:
            async with page.expect_navigation(wait_until='domcontentloaded', timeout=30000):
                await page.click('button[type="submit"]')
        except Exception as e:
            log(f'✗ login gagal: {e} — worker berhenti')
            return
        log(f'✓ login → {page.url}')

        while True:
            try:
                sep = queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            sep = sep.strip()
            if not sep:
                queue.task_done()
                continue

            done_counter[0] += 1
            idx = done_counter[0]
            log(f'[{idx:>3}/{total}] {sep} ...')

            # Human-like delay before starting a new SEP
            sep_num = done_counter[0]
            # Take a break every N SEPs (staggered across workers)
            if sep_num % HUMAN_BREAK_EVERY == 0 and sep_num > 0:
                break_dur = random.uniform(HUMAN_BREAK_MIN, HUMAN_BREAK_MAX)
                log(f'  ☕ jeda istirahat {break_dur:.0f}s (setiap {HUMAN_BREAK_EVERY} SEP)...')
                await asyncio.sleep(break_dur)
            else:
                await asyncio.sleep(random.uniform(HUMAN_BETWEEN_SEP_MIN, HUMAN_BETWEEN_SEP_MAX))

            try:
                result = await process_fn(page, sep, apply)
            except Exception as e:
                result = {'sep': sep, 'ok': False, 'reason': f'worker uncaught: {e}'}
                log(f'✗ UNCAUGHT pada {sep}: {e}')

            results.append(result)
            icon = '✓' if result.get('ok') else '✗'
            log(f'[{idx:>3}/{total}] {sep}  {icon}  {result.get("reason", "")}')
            _mark_failed_if_needed(list_file, sep, result)
            queue.task_done()

        log('🏁 selesai — antrian kosong')
    finally:
        if context is not None:
            try:
                await context.close()
            except Exception:
                pass
        try:
            shutil.rmtree(prof_dir, ignore_errors=True)
        except Exception:
            pass


async def run_batch_parallel(
    sep_list: list[str], apply: bool, headless: bool, list_file: Path | None,
    process_fn, mode: str, workers: int,
) -> list[dict]:
    """
    Jalankan N worker Firefox paralel (profil terisolasi masing-masing),
    ambil SEP dari satu antrian bersama. Cocok untuk batch besar di server
    yang cukup kuat — TAPI perhatikan: apply=True berarti tiap worker bisa
    submit klaim BPJS secara bersamaan, jadi pastikan server SIMRS kuat
    menahan beban paralel sebelum pakai workers>1 di data real.
    """
    from playwright.async_api import async_playwright

    sep_clean = [s.strip() for s in sep_list if s.strip()]
    total = len(sep_clean)
    n_workers = max(1, min(workers, total))

    log(f'=== {"Verifikasi Ulang" if mode == "reverify" else "Apply Batch"} PARALEL '
        f'({n_workers} worker × {total} SEP, apply={apply}, headless={headless}) ===')
    log(f'  Date range: {get_date_awal()} → {get_date_akhir()}')
    log('  🔒 Profil terisolasi: tiap worker punya session SIMRS sendiri')

    queue: asyncio.Queue = asyncio.Queue()
    for sep in sep_clean:
        await queue.put(sep)

    results: list[dict] = []
    done_counter: list[int] = [0]

    async with async_playwright() as pw:
        tasks = []
        try:
            for wid in range(1, n_workers + 1):
                tasks.append(asyncio.create_task(_worker(
                    wid, pw, queue, results, process_fn, apply, headless,
                    total, done_counter, list_file,
                )))
                if wid < n_workers:
                    # Jeda antar launch worker — hindari login serempak (rate-limit)
                    await asyncio.sleep(3)
            await asyncio.gather(*tasks)
        except KeyboardInterrupt:
            log('\n  === BATCH DIHENTIKAN oleh user ===')
            for t in tasks:
                t.cancel()

    # Urutkan hasil sesuai urutan input asli (biar summary konsisten)
    order = {sep: i for i, sep in enumerate(sep_clean)}
    results.sort(key=lambda r: order.get(r.get('sep', ''), 9999))
    return results


def _print_summary(results: list[dict]) -> int:
    log(f'\n{"="*60}\n  SUMMARY\n{"="*60}')
    ok_count = sum(1 for r in results if r.get('ok'))
    fail_count = len(results) - ok_count
    log(f'  total: {len(results)}  ok: {ok_count}  failed: {fail_count}')
    for r in results:
        status = '✓' if r.get('ok') else '✗'
        sep = r.get('sep', '?')
        codes = r.get('codes') or r.get('reason', '?')
        log(f'  {status} {sep}: {codes}')
    return fail_count


def _mark_failed_if_needed(list_file: Path | None, sep: str, result: dict) -> None:
    reason = result.get('reason', '')
    should_mark = not result.get('ok') and reason not in ('cancelled', 'dry-run')
    if should_mark and list_file and list_file.exists():
        try:
            mark_failed(list_file, sep, reason)
            log(f'  · marked !FAILED in {list_file.name} (reason: {reason})')
        except Exception as e:
            log(f'  · failed to mark !FAILED: {e}')


async def run_batch(sep_list: list[str], apply: bool, headless: bool, list_file: Path | None = None,
                     mode: str = 'coding', workers: int = 3):
    """
    mode='coding'   → Opsi 1: koding ICD dari Histori RM + DeepSeek (process_one_sep)
    mode='reverify' → Opsi 2: Verifikasi Ulang — BATAL FINAL lalu re-verifikasi
                      dari awal (process_one_sep_reverify)
    workers>1       → jalankan paralel dengan N browser terisolasi (lihat
                      run_batch_parallel). workers=1 (default) = sequential,
                      satu browser/login untuk semua SEP — sama seperti sebelumnya.
    """
    _prompt_date_batch()
    process_fn = process_one_sep_reverify if mode == 'reverify' else process_one_sep

    if workers and workers > 1:
        results = await run_batch_parallel(
            sep_list, apply=apply, headless=headless, list_file=list_file,
            process_fn=process_fn, mode=mode, workers=workers,
        )
        return _print_summary(results)

    from playwright.async_api import async_playwright
    log(f'=== {"Verifikasi Ulang" if mode == "reverify" else "Apply Batch"} '
        f'({len(sep_list)} SEPs, apply={apply}, headless={headless}) ===')
    log(f'  Date range: {get_date_awal()} → {get_date_akhir()}')
    log(f'  SEPs: {sep_list}')
    async with async_playwright() as p:
        try:
            browser = await p.firefox.launch(headless=headless)
        except Exception as e:
            log(f'✗ gagal launch Firefox: {e}')
            log('  pastikan playwright terinstall: playwright install firefox')
            return 2
        ctx = await browser.new_context(viewport={'width': 1366, 'height': 900})
        page = await ctx.new_page()
        try:
            # Login once
            if not await safe_goto(page, f'{get_base()}/login'):
                log('✗ gagal navigate ke login page')
                return 2
            await page.fill('input[name="email"]', 'Rega')
            await page.fill('input[name="password"]', 'Malang06')
            try:
                async with page.expect_navigation(wait_until='domcontentloaded', timeout=30000):
                    await page.click('button[type="submit"]')
            except Exception as e:
                log(f'✗ login gagal: {e}')
                return 2
            log(f'  ✓ login → {page.url}')

            results = []
            try:
                for i, sep in enumerate(sep_list, 1):
                    log(f'\n[{i}/{len(sep_list)}] processing {sep}')
                    result = await process_fn(page, sep, apply)
                    results.append(result)
                    _mark_failed_if_needed(list_file, sep, result)
            except KeyboardInterrupt:
                log('\n  === BATCH DIHENTIKAN oleh user ===')
        finally:
            try:
                await ctx.close()
            except Exception:
                pass
            try:
                await browser.close()
            except Exception:
                pass

    return _print_summary(results)


AUTO_YES = False  # --yes flag overrides this

if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('file', nargs='?', default='list_SEP.txt',
                    help='File daftar SEP (default: list_SEP.txt).')
    ap.add_argument('--apply', action='store_true',
                    help='Apply ICD ke SIMRS (default: DRY RUN).')
    ap.add_argument('--mode', choices=['coding', 'reverify'], default='coding',
                    help='coding (Opsi 1, default): koding ICD baru. '
                         'reverify (Opsi 2): BATAL FINAL lalu verifikasi ulang dari awal.')
    ap.add_argument('--workers', type=int, default=3,
                    help='Jumlah browser paralel (profil terisolasi masing-masing). '
                         'Default 3. Set --workers 1 untuk sequential (satu browser).')
    ap.add_argument('--yes', action='store_true',
                    help='Auto-yes semua konfirmasi (skip prompt).')
    ap.add_argument('--show', action='store_true', help='Firefox window visible.')
    ap.add_argument('--awal', default=None,
                    help='Tanggal awal filter (DD-MM-YYYY). Default: prompt interaktif.')
    ap.add_argument('--akhir', default=None,
                    help='Tanggal akhir filter (DD-MM-YYYY). Default: prompt interaktif.')
    args = ap.parse_args()
    # Set date overrides only if explicitly provided (None = prompt interaktif)
    if args.awal:
        globals()['_DATE_AWAL_OVERRIDE'] = args.awal
    if args.akhir:
        globals()['_DATE_AKHIR_OVERRIDE'] = args.akhir
    list_file = Path(args.file)
    try:
        seps = parse_list_file(list_file)
    except FileNotFoundError as e:
        log(f'Error: {e}')
        log(f'\nBuat file {args.file} dengan satu SEP per baris:')
        log('  0212R0140626V000946')
        log('  0212R0140626V001250')
        log('  #0212R0140626V000512  ← baris dimulai # di-skip')
        sys.exit(2)
    if not seps:
        log(f'File {args.file} kosong (semua SEP sudah ditandai !FAILED atau di-comment)')
        sys.exit(0)
    globals()['AUTO_YES'] = args.yes
    rc = asyncio.run(run_batch(seps, apply=args.apply, headless=not args.show,
                                list_file=list_file, mode=args.mode, workers=args.workers))
    sys.exit(rc)
