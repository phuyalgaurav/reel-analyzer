from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False, slow_mo=150, timeout=0)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(0)

    page.goto("https://www.tiktok.com/foryou", wait_until="domcontentloaded", timeout=0)

    input(
        "If needed, do the manual verification and make sure your interests are already selected. Then press Enter... "
    )

    context.storage_state(path="tiktok_state.json", indexed_db=True)
    print("Saved session to tiktok_state.json")

    input("Press Enter to close...")
