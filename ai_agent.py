# ============================================================
# ============================================================
#  ai_agent.py — DeepSeek V3 Coding Agent (ICD-10 + ICD-9-CM)
# ============================================================

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from config import (
    DEEPSEEK_API_KEY as _DEEPSEEK_API_KEY,
    DEEPSEEK_BASE_URL as _DEEPSEEK_BASE_URL,
    DEEPSEEK_MODEL,
    setup_logging,
)

logger = setup_logging()


# -- System prompt (Indonesian clinical-coder context) ----------------
CODING_SYSTEM_PROMPT: str = """Kamu adalah asisten pengodean medis (medical coder) untuk SIMRS SIMRS di Indonesia.

KONTEKS:
- Input: Resume Medis pasien rawat inap (diagnosa, prosedur, hasil lab, tindakan).
- Output: kode ICD-10 (diagnosa) + kode ICD-9-CM (prosedur/tindakan) sesuai standar Indonesia.
- Workflow klaim: kedua kode ini dipakai INA-CBG; kesalahan kode = selisih klaim BPJS.
- ICD-10 menggunakan kode alfabetik (A-Z) + digit (contoh: I50.9, J18.9, E11.9).
- ICD-9-CM menggunakan kode numerik (2 digit + 2 digit, contoh: 88.78, 93.57, 23.19).

ATURAN KERAS:
1. KONSERVATIF: pilih kode yang PALING DIDUKUNG oleh bukti klinis pada resume.
   Jangan menebak diagnosis atau prosedur yang tidak ada di teks.
2. PRIMARY diagnosis = kondisi utama yang membutuhkan perawatan (main condition).
3. SECONDARY diagnoses = komorbiditas atau komplikasi yang MEMPENGARUHI perawatan.
   Jangan daftar semua riwayat yang tidak relevan.
4. ICD-9-CM prosedur: hanya output jika resume menyebutkan tindakan/prosedur operatif.
   Contoh tindakan: USG (88.78/88.79), rawat luka (93.57), odontektomi (23.19),
   aff jahit (97.38/97.89), gyn exam (89.26), dll.
5. Jika resume ambigu atau tidak cukup informasi → turunkan confidence dan jelaskan di reasoning.
6. JANGAN gunakan kode "suspect" atau "rule out" — pilih kode gejala (R-codes) jika diagnosis belum pasti.
7. JANGAN masukkan PHI (nama pasien, NIK, alamat) dalam output atau reasoning.

FORMAT OUTPUT (JSON valid, tanpa markdown, tanpa penjelasan tambahan):
{
  "icd_primary": "I50.9",
  "icd_primary_label": "Nama diagnosis primer dalam Bahasa Indonesia",
  "icd_secondary": ["I10", "E11.9"],
  "icd_secondary_labels": ["Nama diagnosis sekunder 1", "Nama diagnosis sekunder 2"],
  "icd_9_prosedur": [
    {"kode": "88.78", "label": "Ultrasonografi abdomen", "confidence": 0.95}
  ],
  "confidence": 0.0,
  "reasoning": "2-4 kalimat: ringkasan bukti klinis + alasan pemilihan kode + catatan ketidakpastian"
}

CATATAN CONFIDENCE:
- 0.90-1.00 : diagnosis eksplisit atau prosedur tertulis jelas, kode textbook
- 0.70-0.89 : diagnosis/prosedur probable, ada beberapa kandidat mirip
- 0.40-0.69 : perlu klarifikasi klinisi
- < 0.40   : informasi tidak cukup

PENTING:
- icd_9_prosedur: array kosong [] jika resume TIDAK menyebutkan tindakan/prosedur apapun
- Setiap prosedur harus ada confidence sendiri
"""


# -- PHI stripper (defense in depth, even if model is well-prompted) -
_PHI_PATTERNS = [
    # NIK / No KTP (16 digit, possibly with dots/dashes)
    (re.compile(r"\b\d{16}\b"), "[NIK]"),
    # Indonesian phone
    (re.compile(r"\b(?:\+62|62|0)8\d{2}[\s-]?\d{3,4}[\s-]?\d{3,5}\b"), "[PHONE]"),
    # Date of birth-like (DD-MM-YYYY or YYYY-MM-DD)
    (
        re.compile(
            r"\b(?:0?[1-9]|[12]\d|3[01])[-/](?:0?[1-9]|1[0-2])[-/](?:19|20)\d{2}\b"
        ),
        "[DOB]",
    ),
    # No SEP (often 13+ digits with separators)
    (
        re.compile(r"\b(?:SEP|sep)\s*[:\-]?\s*[\dA-Z]{10,}\b", re.IGNORECASE),
        "SEP: [REDACTED]",
    ),
]


def strip_phi(text: str) -> str:
    """
    Remove obvious PHI tokens before logging.
    Names are NOT stripped here (model is asked to ignore them);
    only structured identifiers are redacted.
    """
    redacted = text
    for pat, repl in _PHI_PATTERNS:
        redacted = pat.sub(repl, redacted)
    return redacted


# -- Result dataclass -------------------------------------------------
@dataclass
class CodingResult:
    icd_primary: str | None
    icd_secondary: list[str]
    confidence: float
    reasoning: str
    icd_primary_label: str = ""
    icd_secondary_labels: list[str] | None = None
    icd_9_prosedur: list[dict] | None = None
    _stub: bool = True
    _raw: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "icd_primary": self.icd_primary,
            "icd_primary_label": self.icd_primary_label,
            "icd_secondary": list(self.icd_secondary),
            "icd_secondary_labels": list(self.icd_secondary_labels or []),
            "icd_9_prosedur": list(self.icd_9_prosedur or []),
            "confidence": self.confidence,
            "reasoning": self.reasoning,
            "_stub": self._stub,
        }


# -- JSON extractor ----------------------------------------------------
def _extract_json(text: str) -> dict | None:
    """Pull the first balanced JSON object from text."""
    text = text.strip()
    # Strip ```json fences if present
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, count=1)
        text = re.sub(r"\s*```\s*$", "", text, count=1)
    try:
        import json
        return json.loads(text)
    except Exception:
        pass
    # Fallback: scan for first balanced { ... }
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    snippet = text[start : i + 1]
                    try:
                        import json
                        return json.loads(snippet)
                    except Exception:
                        break
        start = text.find("{", start + 1)
    return None


# -- Agent -------------------------------------------------------------
class CodingAgent:
    """
    DeepSeek V3 client for ICD-10 coding.
    Real call mode when DEEPSEEK_API_KEY is set; otherwise STUB.
    """

    def __init__(self, model: str | None = None) -> None:
        self.model: str = model or DEEPSEEK_MODEL
        self._has_key: bool = bool(_DEEPSEEK_API_KEY)
        logger.debug(
            "CodingAgent initialized model=%s mode=%s",
            self.model,
            "real" if self._has_key else "stub",
        )

    def analyze_resume_medis(self, text: str) -> dict:
        """
        Real DeepSeek call (if API key set), else stub.
        PHI-stripped text is sent; the model is also told to ignore patient names.
        """
        if not text or not text.strip():
            logger.warning("analyze_resume_medis called with empty text")
            return CodingResult(
                icd_primary=None,
                icd_secondary=[],
                confidence=0.0,
                reasoning="empty_input",
            ).to_dict()

        safe_text = strip_phi(text)
        safe_preview = safe_text[:200]
        logger.info(
            "CodingAgent.analyze_resume_medis: len=%d preview=%r",
            len(safe_text),
            safe_preview,
        )

        if not self._has_key:
            logger.warning(
                "DEEPSEEK_API_KEY kosong — return stub (set di "
                ".env untuk real call)"
            )
            return CodingResult(
                icd_primary=None,
                icd_secondary=[],
                confidence=0.0,
                reasoning="not_implemented_no_api_key",
            ).to_dict()

        try:
            result = self._call_deepseek(safe_text)
            return result.to_dict()
        except Exception as e:  # noqa: BLE001
            logger.exception("DeepSeek call failed: %s", e)
            return CodingResult(
                icd_primary=None,
                icd_secondary=[],
                confidence=0.0,
                reasoning=f"deepseek_error: {e}",
            ).to_dict()

    def _call_deepseek(self, text: str) -> CodingResult:
        """Real DeepSeek V3 HTTP call via OpenAI-compatible /chat/completions."""
        import httpx

        headers = {
            "Authorization": f"Bearer {_DEEPSEEK_API_KEY}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": CODING_SYSTEM_PROMPT},
                {"role": "user", "content": text},
            ],
            "temperature": 0.1,
            "max_tokens": 800,
        }
        with httpx.Client(base_url=_DEEPSEEK_BASE_URL, timeout=45) as client:
            r = client.post("/chat/completions", headers=headers, json=payload)
            r.raise_for_status()
            raw = r.json()["choices"][0]["message"]["content"]
        parsed = _extract_json(raw) or {}
        # Normalize icd_9_prosedur (could be list of strings or list of dicts)
        raw_proc = parsed.get("icd_9_prosedur") or []
        normalized_proc = []
        for p in raw_proc:
            if isinstance(p, dict):
                normalized_proc.append(p)
            elif isinstance(p, str):
                normalized_proc.append({"kode": p, "label": "", "confidence": 1.0})
        return CodingResult(
            icd_primary=parsed.get("icd_primary"),
            icd_primary_label=parsed.get("icd_primary_label") or "",
            icd_secondary=parsed.get("icd_secondary") or [],
            icd_secondary_labels=parsed.get("icd_secondary_labels") or [],
            icd_9_prosedur=normalized_proc,
            confidence=float(parsed.get("confidence") or 0.0),
            reasoning=parsed.get("reasoning") or "",
            _stub=False,
            _raw=raw,
        )
