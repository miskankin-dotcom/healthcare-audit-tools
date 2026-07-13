# ============================================================
#  browser.py — Playwright sync_api wrapper for SIMRS (Laravel SIMRS)
#  Foundation: login + goto + context extraction + screenshot.
#  NEVER auto-submits /casemix forms without --apply (call site enforces).
# ============================================================

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from config import (
    BOT_HEADLESS,
    BOT_LOG_DIR,
    SIMRS_BASE_URL,
    SIMRS_EMAIL,
    SIMRS_LOGIN_PATH,
    SIMRS_PASSWORD,
    setup_logging,
)

logger = setup_logging()


class SIMRSBrowserError(RuntimeError):
    """Raised when SIMRS interaction cannot proceed."""


class SIMRSBrowser:
    """
    Thin Playwright wrapper around a single Chromium page.

    Lifecycle:
        br = SIMRSBrowser(headless=True)
        br.login()
        br.goto("/casemix")
        ctx = br.get_page_context()
        br.screenshot_page("casemix.png")
        br.close()
    """

    _VALUE_MAX_LEN = 80

    def __init__(self, headless: bool | None = None) -> None:
        self.headless: bool = BOT_HEADLESS if headless is None else headless
        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None
        self._logged_in: bool = False

    # -- lifecycle -----------------------------------------------------
    def _ensure_started(self) -> None:
        if self._page is not None:
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:
            raise SIMRSBrowserError(
                "Playwright belum terinstall. Jalankan: "
                "pip install playwright && playwright install firefox"
            ) from e
        logger.info("Starting Playwright (headless=%s)", self.headless)
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.firefox.launch(headless=self.headless)
        self._context = self._browser.new_context(
            viewport={"width": 1366, "height": 900},
            locale="id-ID",
        )
        self._page = self._context.new_page()
        self._page.set_default_timeout(20_000)

    def close(self) -> None:
        try:
            if self._context:
                self._context.close()
        except Exception:
            pass
        try:
            if self._browser:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._playwright:
                self._playwright.stop()
        except Exception:
            pass
        self._page = None
        self._context = None
        self._browser = None
        self._playwright = None
        self._logged_in = False
        logger.info("SIMRSBrowser closed")

    def __enter__(self) -> "SIMRSBrowser":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # -- login ---------------------------------------------------------
    def login(self, headless: bool | None = None) -> bool:
        """
        Navigate to SIMRS_LOGIN_PATH, fill email + password, submit,
        wait for redirect away from /login.
        """
        if headless is not None:
            self.headless = headless
        if not SIMRS_EMAIL:
            raise SIMRSBrowserError(
                "Set SIMRS_EMAIL in .env first"
            )
        if not SIMRS_PASSWORD:
            raise SIMRSBrowserError(
                "Set SIMRS_PASSWORD in .env first"
            )

        self._ensure_started()
        login_url = f"{SIMRS_BASE_URL}{SIMRS_LOGIN_PATH}"
        logger.info("Navigating to login: %s", login_url)
        self._page.goto(login_url, wait_until="domcontentloaded")

        # Try several common SIMRS login field names (Laravel default + variants)
        email_filled = self._try_fill(
            ["email", "username", "login", "user_email"], SIMRS_EMAIL
        )
        if not email_filled:
            raise SIMRSBrowserError(
                "Email field tidak ditemukan. Login selector belum di-map."
            )
        pass_filled = self._try_fill(
            ["password", "user_password", "passwd"], SIMRS_PASSWORD
        )
        if not pass_filled:
            raise SIMRSBrowserError(
                "Password field tidak ditemukan. Login selector belum di-map."
            )

        # Submit (try button[type=submit] first, then any visible button with Login text)
        submitted = self._try_submit()
        if not submitted:
            raise SIMRSBrowserError("Tombol submit login tidak ditemukan.")

        # Wait for redirect away from /login
        try:
            self._page.wait_for_url(
                lambda url: "/login" not in url.lower(),
                timeout=15_000,
            )
        except Exception as e:
            current = self._page.url
            raise SIMRSBrowserError(
                f"Login gagal — masih di {current} setelah 15s: {e}"
            ) from e

        self._logged_in = True
        logger.info("Login success — current URL: %s", self._page.url)
        return True

    def _try_fill(self, field_names: list[str], value: str) -> bool:
        for name in field_names:
            selectors = [
                f'input[name="{name}"]',
                f'input[id="{name}"]',
                f'input[type="{name}"]',
            ]
            for sel in selectors:
                try:
                    el = self._page.locator(sel).first
                    if el.count() and el.is_visible():
                        el.fill(value)
                        logger.debug("Filled %s via %s", name, sel)
                        return True
                except Exception:
                    continue
        return False

    def _try_submit(self) -> bool:
        try:
            btn = self._page.locator('button[type="submit"]').first
            if btn.count() and btn.is_visible():
                btn.click()
                return True
        except Exception:
            pass
        try:
            btn = self._page.get_by_role("button", name=lambda n: bool(n) and "log" in n.lower())
            if btn.count():
                btn.first.click()
                return True
        except Exception:
            pass
        return False

    # -- navigation ----------------------------------------------------
    def goto(self, path: str) -> str:
        """
        Navigate to absolute or relative (under SIMRS_BASE_URL) path.
        Returns final URL after redirects.
        """
        self._ensure_started()
        if path.startswith(("http://", "https://")):
            url = path
        else:
            if not path.startswith("/"):
                path = "/" + path
            url = f"{SIMRS_BASE_URL}{path}"
        logger.info("Navigating to %s", url)
        self._page.goto(url, wait_until="domcontentloaded")
        return self._page.url

    # -- introspection -------------------------------------------------
    def get_page_context(self) -> dict[str, Any]:
        """
        Extract a lightweight snapshot of the current page:
        - url, title
        - form_fields: input/select/textarea with name + truncated value
        - tables: row counts + first cell of first 3 rows
        """
        self._ensure_started()
        ctx: dict[str, Any] = {
            "url": self._page.url,
            "title": self._page.title(),
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "form_fields": [],
            "tables": [],
        }
        max_len = self._VALUE_MAX_LEN

        # Form fields
        field_data = self._page.evaluate(
            """
            (() => {
              const out = [];
              const els = document.querySelectorAll('input, select, textarea');
              els.forEach(el => {
                const name = el.getAttribute('name') || el.getAttribute('id') || '';
                if (!name) return;
                const tag = el.tagName.toLowerCase();
                let value = '';
                if (tag === 'input') {
                  const t = (el.getAttribute('type') || 'text').toLowerCase();
                  if (t === 'checkbox' || t === 'radio') {
                    value = el.checked ? String(el.value || 'on') : '';
                  } else {
                    value = el.value || '';
                  }
                } else {
                  value = el.value || el.textContent || '';
                }
                out.push({
                  tag,
                  type: tag === 'input' ? (el.getAttribute('type') || 'text') : tag,
                  name,
                  id: el.id || '',
                  value: String(value),
                  visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length),
                });
              });
              return out;
            })()
            """
        )
        for f in field_data or []:
            v = (f.get("value") or "")[:max_len]
            if len(f.get("value") or "") > max_len:
                v += "..."
            ctx["form_fields"].append({
                "tag": f.get("tag"),
                "type": f.get("type"),
                "name": f.get("name"),
                "id": f.get("id"),
                "value": v,
                "visible": f.get("visible"),
            })

        # Tables
        table_data = self._page.evaluate(
            """
            (() => {
              const tables = [];
              document.querySelectorAll('table').forEach((tbl, i) => {
                const rows = Array.from(tbl.querySelectorAll('tr')).slice(0, 5);
                const sample = rows.map(r => {
                  const cells = Array.from(r.querySelectorAll('th,td')).slice(0, 6);
                  return cells.map(c => (c.textContent || '').trim().slice(0, 80));
                });
                tables.push({
                  index: i,
                  id: tbl.id || '',
                  class: tbl.className || '',
                  row_count: tbl.querySelectorAll('tr').length,
                  sample_rows: sample,
                });
              });
              return tables;
            })()
            """
        )
        for t in table_data or []:
            ctx["tables"].append(t)

        logger.debug(
            "get_page_context: url=%s fields=%d tables=%d",
            ctx["url"], len(ctx["form_fields"]), len(ctx["tables"]),
        )
        return ctx

    # -- screenshot ----------------------------------------------------
    def screenshot_page(self, filename: str) -> Path:
        """
        Save full-page screenshot to BOT_LOG_DIR.
        Returns the absolute path of the saved file.
        """
        self._ensure_started()
        target = Path(BOT_LOG_DIR) / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        self._page.screenshot(path=str(target), full_page=True)
        logger.info("Screenshot saved: %s", target)
        return target


# -- quick manual smoke ------------------------------------------------
if __name__ == "__main__":  # pragma: no cover
    import sys
    print(json.dumps({"note": "run via main.py test-login"}, indent=2))
    sys.exit(0)
