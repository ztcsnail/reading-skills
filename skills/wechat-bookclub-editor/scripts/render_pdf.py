#!/usr/bin/env python3
"""Render the existing print-ready learning-map HTML with local Chromium."""
import os
from pathlib import Path
import sys


def render(source: Path, target: Path) -> None:
    os.environ.setdefault('PLAYWRIGHT_BROWSERS_PATH', '/Users/tiancongzhao/AI/runtime/browsers')
    from playwright.sync_api import sync_playwright
    if target.exists():
        raise FileExistsError(target)
    with sync_playwright() as runner:
        browser = runner.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.route('http://**/*', lambda route: route.abort())
            page.route('https://**/*', lambda route: route.abort())
            page.goto(source.resolve().as_uri(), wait_until='load')
            page.evaluate('document.fonts.ready')
            page.pdf(path=str(target), format='A4', print_background=True,
                     prefer_css_page_size=True, display_header_footer=True,
                     header_template='<span></span>',
                     footer_template='<div style="width:100%;text-align:right;font-size:8px;margin:0 15mm;color:#718078"><span class="pageNumber"></span></div>')
        finally:
            browser.close()


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit('usage: render_pdf.py input.html output.pdf')
    render(Path(sys.argv[1]), Path(sys.argv[2]))
