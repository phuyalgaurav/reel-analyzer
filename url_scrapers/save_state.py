from playwright.sync_api import sync_playwright
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
STORAGE_STATE_FILE = BASE_DIR / "tiktok_state.json"

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False, slow_mo=150, timeout=0)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(0)

    page.goto("https://www.tiktok.com/foryou", wait_until="domcontentloaded", timeout=0)

    input(
        "If needed, do the manual verification and make sure your interests are already selected. Then press Enter... "
    )

    context.storage_state(path=str(STORAGE_STATE_FILE), indexed_db=True)
    print(f"Saved session to {STORAGE_STATE_FILE}")

    input("Press Enter to close...")
