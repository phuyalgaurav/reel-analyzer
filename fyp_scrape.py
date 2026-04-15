from pathlib import Path
import json, csv
import random
from datetime import datetime, UTC
from playwright.sync_api import sync_playwright

TARGET_COUNT = 5
OUTPUT_FILE = Path("output/fyp_video_srcs.json")
OUTPUT_CSV_FILE = Path("output/fyp_video_data.csv")
OUTPUT_FILE.parent.mkdir(exist_ok=True)


def is_real_feed_video(src: str) -> bool:
    # Filter out blob URLs and other invalid sources
    if src.startswith("blob:") or not src.startswith("https://"):
        return False
    bad_parts = [
        "webapp-desktop",
        "website-login",
        "login_static",
        "ttwstatic.com",
        "playback1.mp4",
    ]
    return not any(part in src for part in bad_parts)


def dismiss_overlays(page):
    candidates = [
        page.get_by_role("button", name="Not now"),
        page.get_by_role("button", name="Skip"),
        page.get_by_role("button", name="Start watching"),
        page.get_by_role("button", name="Maybe later"),
        page.get_by_role("button", name="Close"),
        page.get_by_role("button", name="Done"),
        page.get_by_role("button", name="Next"),
        page.get_by_role("button", name="Cancel"),
        page.get_by_role("button", name="No thanks"),
    ]

    clicked_any = False

    for locator in candidates:
        try:
            btn = locator.first
            if btn.is_visible(timeout=800):
                btn.click(timeout=2000)
                page.wait_for_timeout(1500)
                clicked_any = True
        except Exception:
            pass

    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
    except Exception:
        pass

    return clicked_any


def convert_timestamp_to_human(timestamp):
    return datetime.utcfromtimestamp(int(timestamp)).strftime("%Y-%m-%d %H:%M:%S")


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, slow_mo=200, timeout=0)
    context = browser.new_context(
        storage_state="tiktok_state.json",  # Reusing saved state
        viewport={"width": 1440, "height": 900},
    )
    page = context.new_page()
    page.set_default_timeout(0)

    # Listen for network requests to capture video URLs
    video_urls = set()

    def capture_video_requests(route, request):
        if "video" in request.url:  # Checking if the request is video related
            print("Video URL request:", request.url)
            video_urls.add(request.url)
        route.continue_()

    page.on("route", capture_video_requests)

    page.goto("https://www.tiktok.com/foryou", wait_until="domcontentloaded", timeout=0)

    page.wait_for_timeout(7000)  # wait for FYP to fully load
    dismiss_overlays(page)

    seen = set()
    rounds = 0
    max_rounds = 80
    stagnant_rounds = 0
    video_data = []

    while len(seen) < TARGET_COUNT and rounds < max_rounds and stagnant_rounds < 8:
        rounds += 1

        dismiss_overlays(page)

        current_srcs = page.evaluate(
            """
            () => Array.from(document.querySelectorAll("video"))
                .map(v => v.currentSrc || v.src || null)
                .filter(Boolean)
        """
        )

        filtered = [src for src in current_srcs if is_real_feed_video(src)]

        before = len(seen)
        for src in filtered:
            seen.add(src)

        added = len(seen) - before
        stagnant_rounds = stagnant_rounds + 1 if added == 0 else 0

        print(
            f"Round {rounds}: visible={len(current_srcs)}, "
            f"kept={len(filtered)}, added={added}, total={len(seen)}"
        )

        if len(seen) >= TARGET_COUNT:
            break

        page.wait_for_timeout(random.randint(1800, 4200))
        dismiss_overlays(page)
        page.keyboard.press("ArrowDown")
        page.wait_for_timeout(random.randint(3500, 6500))

    # Collect video details
    for video_url in seen:
        try:
            page.goto(video_url, wait_until="domcontentloaded", timeout=0)
            page.wait_for_timeout(3000)  # wait for full page load

            data = page.evaluate(
                """
                () => {
                    const hydrationData = JSON.parse(
                        document.querySelector('#__UNIVERSAL_DATA_FOR_REHYDRATION__').textContent
                    );
                    if (!hydrationData) return null;
                    const item = hydrationData["__DEFAULT_SCOPE__"]["webapp.video-detail"]["itemInfo"]["itemStruct"];
                    return {
                        "video_id": item.id,
                        "url": window.location.href,
                        "caption": item.contents[0].desc,
                        "author_username": item.author.uniqueId,
                        "author_nickname": item.author.nickname,
                        "create_time": item.createTime,
                        "create_time_human": new Date(item.createTime * 1000).toLocaleString(),
                        "stats": item.stats,
                    };
                }
            """
            )

            if data:
                video_data.append(data)
            else:
                print(f"Failed to extract data for {video_url}")
        except Exception as e:
            print(f"Error extracting data for {video_url}: {e}")

    # Save JSON data
    result = {
        "scraped_at_utc": datetime.now(UTC).isoformat(),
        "target_count": TARGET_COUNT,
        "actual_count": len(seen),
        "video_srcs": sorted(seen),
    }

    OUTPUT_FILE.write_text(
        json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    # Write CSV data
    with open(OUTPUT_CSV_FILE, "w", newline="", encoding="utf-8") as csvfile:
        fieldnames = [
            "video_id",
            "url",
            "caption",
            "author_username",
            "author_nickname",
            "create_time",
            "create_time_human",
            "stats",
        ]
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)

        writer.writeheader()
        for video in video_data:
            writer.writerow(video)

    print(f"\nSaved to {OUTPUT_FILE}")
    print(f"Collected {len(seen)} unique filtered video srcs")
    print(f"Saved video details to {OUTPUT_CSV_FILE}")
    print(f"Captured {len(video_urls)} network video requests")

    input("Press Enter to close...")
