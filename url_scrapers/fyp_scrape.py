import json
import os
from datetime import UTC, datetime
from pathlib import Path

from postgrest.exceptions import APIError
from playwright.sync_api import sync_playwright
from supabase import create_client

BASE_DIR = Path(__file__).resolve().parent
LEGACY_JSON_FILE = BASE_DIR / "output" / "fyp_video_srcs.json"
STORAGE_STATE_FILE = BASE_DIR / "tiktok_state.json"
SUPABASE_TABLE = "urls"
SOURCE_SITE = "tiktok"
INSERT_COLUMNS = (
    "reel_id",
    "url",
    "caption",
    "author_nickname",
    "reel_create_time",
    "stats",
    "comments",
    "source_site",
)


def env_bool(name, default):
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def load_env_file(env_path):
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        print(f"Could not read env file {env_path}: {exc}")
        return False

    loaded_any = False
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        if line.startswith("export "):
            line = line[len("export ") :].strip()

        if "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue

        if (
            value
            and value[0] in {"'", '"'}
            and len(value) >= 2
            and value[-1] == value[0]
        ):
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].strip()

        # Preserve process-level env vars when already set by caller/shell.
        if key not in os.environ:
            os.environ[key] = value
            loaded_any = True

    return loaded_any


def load_project_env():
    candidates = []
    for candidate in (BASE_DIR.parent / ".env", Path.cwd() / ".env"):
        if candidate not in candidates:
            candidates.append(candidate)

    for env_path in candidates:
        if env_path.is_file():
            loaded = load_env_file(env_path)
            if loaded:
                print(f"Loaded environment values from {env_path}")


load_project_env()

TARGET_COUNT = int(os.getenv("TARGET_COUNT", "1000"))
HEADLESS = env_bool("HEADLESS", True)
# 0 means unlimited scrolling steps in a single continuous session.
MAX_SCROLL_STEPS = int(os.getenv("MAX_SCROLL_STEPS", "0"))
SCROLL_WAIT_MS = int(os.getenv("SCROLL_WAIT_MS", "650"))
INITIAL_PAGE_WAIT_MS = int(os.getenv("INITIAL_PAGE_WAIT_MS", "1000"))
STAGNANT_ROUND_LIMIT = int(os.getenv("STAGNANT_ROUND_LIMIT", "2"))
STAGNATION_RECOVERY_STEPS = int(os.getenv("STAGNATION_RECOVERY_STEPS", "15"))
STAGNATION_RECOVERY_WAIT_MS = int(os.getenv("STAGNATION_RECOVERY_WAIT_MS", "120"))
# 0 means unlimited stagnation recovery attempts in the same session.
MAX_STAGNATION_RECOVERIES = int(os.getenv("MAX_STAGNATION_RECOVERIES", "0"))
# 0 disables comment fetch for maximum speed.
COMMENT_FETCH_COUNT = int(os.getenv("COMMENT_FETCH_COUNT", "0"))
COMMENT_FETCH_TIMEOUT_MS = int(os.getenv("COMMENT_FETCH_TIMEOUT_MS", "4500"))
COMMENT_FETCH_FALLBACK_ENDPOINTS = env_bool("COMMENT_FETCH_FALLBACK_ENDPOINTS", False)
UPSERT_BATCH_SIZE = int(os.getenv("UPSERT_BATCH_SIZE", "25"))
HYDRATION_PARSE_EVERY_STEPS = int(os.getenv("HYDRATION_PARSE_EVERY_STEPS", "4"))
DISMISS_OVERLAYS_EVERY_STEPS = int(os.getenv("DISMISS_OVERLAYS_EVERY_STEPS", "3"))
STATE_SAVE_EVERY_STEPS = int(os.getenv("STATE_SAVE_EVERY_STEPS", "5"))

LEGACY_JSON_FILE.unlink(missing_ok=True)


def to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def to_supabase_timestamp(timestamp):
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, tz=UTC).isoformat()


def canonical_video_url(item):
    share_info = item.get("shareInfo") or {}
    share_url = share_info.get("shareUrl")
    if isinstance(share_url, str) and share_url.startswith("https://"):
        return share_url.split("?", 1)[0]

    video_id = str(item.get("id") or "").strip()
    author = item.get("author") or {}
    username = str(author.get("uniqueId") or "").strip()

    if not video_id or not username:
        return ""
    return f"https://www.tiktok.com/@{username}/video/{video_id}"


def extract_record(item):
    if not isinstance(item, dict):
        return None

    reel_id = to_int(item.get("id"))
    if reel_id is None:
        return None

    url = canonical_video_url(item)
    if not url or url.startswith("blob:"):
        return None

    author = item.get("author") or {}
    create_time = to_int(item.get("createTime"))
    stats = item.get("stats") if isinstance(item.get("stats"), dict) else None
    return {
        "reel_id": reel_id,
        "url": url,
        "caption": str(item.get("desc") or ""),
        "author_nickname": str(author.get("uniqueId") or ""),
        "reel_create_time": to_supabase_timestamp(create_time),
        "stats": stats,
        "comments": None,
        "source_site": SOURCE_SITE,
    }


def find_item_structs(node, out):
    if isinstance(node, dict):
        if "id" in node and "author" in node and "stats" in node:
            out.append(node)
        for value in node.values():
            find_item_structs(value, out)
        return

    if isinstance(node, list):
        for value in node:
            find_item_structs(value, out)


def dismiss_overlays(page):
    labels = [
        "Not now",
        "Skip",
        "Start watching",
        "Maybe later",
        "Close",
        "Done",
        "Next",
        "Cancel",
        "No thanks",
    ]
    for label in labels:
        try:
            page.get_by_role("button", name=label).first.click(timeout=200)
        except Exception:
            pass

    try:
        page.keyboard.press("Escape")
    except Exception:
        pass


def force_feed_advance(page, steps, wait_ms):
    safe_steps = max(1, steps)
    safe_wait_ms = max(0, wait_ms)
    print(f"Feed is stagnant. Forcing deep scroll: {safe_steps} ArrowDown steps.")

    for _ in range(safe_steps):
        try:
            page.keyboard.press("ArrowDown")
        except Exception:
            pass
        if safe_wait_ms:
            page.wait_for_timeout(safe_wait_ms)


def persist_storage_state(context, label):
    try:
        context.storage_state(path=str(STORAGE_STATE_FILE), indexed_db=True)
        print(f"Saved browser session state ({label}).")
    except Exception as exc:
        print(f"Could not save browser session state ({label}): {exc}")


def init_supabase_client():
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_key = (
        os.getenv("SUPABASE_SERVICE_ROLE_KEY")
        or os.getenv("SUPABASE_KEY")
        or os.getenv("SUPABASE_ANON_KEY")
    )

    if not supabase_url or not supabase_key:
        raise RuntimeError(
            "Missing Supabase credentials. Set SUPABASE_URL and one of "
            "SUPABASE_SERVICE_ROLE_KEY, SUPABASE_KEY, or SUPABASE_ANON_KEY."
        )

    return create_client(supabase_url, supabase_key)


def is_integrity_duplicate_error(exc):
    code = str(getattr(exc, "code", "") or "").lower()
    message = str(getattr(exc, "message", "") or "").lower()
    details = str(getattr(exc, "details", "") or "").lower()
    hint = str(getattr(exc, "hint", "") or "").lower()
    combined = f"{exc} {message} {details} {hint}".lower()

    if code == "23505":
        return True

    # PostgreSQL SQLSTATE class 23*** = integrity constraint violation.
    if code.startswith("23"):
        return True

    markers = (
        "duplicate key",
        "unique constraint",
        "already exists",
        "integrity error",
        "integrityerror",
        "violates unique",
        "urls_pkey",
        "urls_reel_id_key",
    )
    return any(marker in combined for marker in markers)


def normalize_comment(comment):
    if not isinstance(comment, dict):
        return None

    text = str(comment.get("text") or comment.get("comment_text") or "").strip()
    if not text:
        return None

    user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
    username = (
        user.get("unique_id")
        or user.get("uniqueId")
        or user.get("nickname")
        or comment.get("user_name")
        or ""
    )

    return {
        "comment_id": str(comment.get("cid") or comment.get("id") or ""),
        "text": text,
        "username": str(username),
        "digg_count": to_int(comment.get("digg_count") or comment.get("diggCount"))
        or 0,
        "reply_comment_total": to_int(
            comment.get("reply_comment_total")
            or comment.get("replyCommentTotal")
            or comment.get("reply_count")
        )
        or 0,
        "create_time": to_int(comment.get("create_time") or comment.get("createTime")),
    }


def collect_comment_lists(node, out_lists):
    if isinstance(node, dict):
        for key, value in node.items():
            key_lower = str(key).lower()
            if key_lower in {
                "comments",
                "comment_list",
                "commentlist",
                "item_comments",
                "itemcomments",
            } and isinstance(value, list):
                out_lists.append(value)
            else:
                collect_comment_lists(value, out_lists)
        return

    if isinstance(node, list):
        for value in node:
            collect_comment_lists(value, out_lists)


def extract_top_comments(payload, max_count):
    comment_lists = []
    collect_comment_lists(payload, comment_lists)

    normalized = []
    seen_comment_ids = set()

    for comment_list in comment_lists:
        for raw_comment in comment_list:
            normalized_comment = normalize_comment(raw_comment)
            if normalized_comment is None:
                continue

            comment_id = normalized_comment["comment_id"]
            if comment_id and comment_id in seen_comment_ids:
                continue

            if comment_id:
                seen_comment_ids.add(comment_id)
            normalized.append(normalized_comment)

            if len(normalized) >= max_count:
                return normalized

    return normalized


def fetch_top_comments(context, reel_id, max_count):
    if max_count <= 0:
        return []

    endpoints = [
        f"https://www.tiktok.com/api/comment/list/?aid=1988&aweme_id={reel_id}&count={max_count}&cursor=0",
    ]

    if COMMENT_FETCH_FALLBACK_ENDPOINTS:
        endpoints.extend(
            [
                f"https://www.tiktok.com/api/comment/list/?aweme_id={reel_id}&count={max_count}&cursor=0",
                f"https://www.tiktok.com/api/comment/list/?item_id={reel_id}&count={max_count}&cursor=0",
            ]
        )

    for endpoint in endpoints:
        try:
            response = context.request.get(endpoint, timeout=COMMENT_FETCH_TIMEOUT_MS)
            if not response.ok:
                continue

            payload = response.json()
            comments = extract_top_comments(payload, max_count)
            if comments:
                return comments
        except Exception:
            continue

    return []


def upsert_records_batch(records):
    if not records:
        return 0, 0

    try:
        result = (
            supabase.table(SUPABASE_TABLE)
            .upsert(records, on_conflict="reel_id", ignore_duplicates=True)
            .execute()
        )
        inserted = result.data or []
        inserted_count = len(inserted)
        duplicate_count = max(0, len(records) - inserted_count)
        return inserted_count, duplicate_count
    except APIError as exc:
        print(f"Batch upsert API error ({len(records)} records): {exc}")
    except Exception as exc:
        print(f"Batch upsert unexpected error ({len(records)} records): {exc}")

    # Fallback to per-record upsert to avoid dropping records on transient failures.
    inserted_count = 0
    duplicate_count = 0
    for record in records:
        try:
            result = (
                supabase.table(SUPABASE_TABLE)
                .upsert(record, on_conflict="reel_id", ignore_duplicates=True)
                .execute()
            )
            if result.data:
                inserted_count += 1
            else:
                duplicate_count += 1
        except APIError as exc:
            if is_integrity_duplicate_error(exc):
                duplicate_count += 1
                continue
            print(f"Supabase upsert failed for reel {record.get('reel_id')}: {exc}")
        except Exception as exc:
            print(
                f"Unexpected Supabase upsert error for reel {record.get('reel_id')}: {exc}"
            )

    return inserted_count, duplicate_count


def build_insert_payload(record):
    # Never send identity column id; database generates it.
    return {column: record.get(column) for column in INSERT_COLUMNS}


supabase = init_supabase_client()
session_seen_ids = set()
pending_items_by_reel_id = {}
new_rows_saved = [0]
duplicate_rows_seen = [0]

with sync_playwright() as p:
    browser = p.chromium.launch(headless=HEADLESS)
    context_kwargs = {"viewport": {"width": 1280, "height": 720}}
    if STORAGE_STATE_FILE.exists():
        context_kwargs["storage_state"] = str(STORAGE_STATE_FILE)
    else:
        print(
            f"No existing state file at {STORAGE_STATE_FILE}; starting with a fresh session."
        )

    context = browser.new_context(**context_kwargs)

    # Abort heavy assets to speed up extraction while keeping API/script responses.
    context.route(
        "**/*",
        lambda route: (
            route.abort()
            if route.request.resource_type in {"image", "font", "media", "stylesheet"}
            else route.continue_()
        ),
    )

    # Keep one page/session for the whole scrape to reduce feed repetition.
    page = context.new_page()
    page.set_default_timeout(10000)

    stagnant_rounds = 0
    stagnation_recoveries = 0
    step_index = 0

    def prepare_record(item):
        record = extract_record(item)
        if record is None:
            return None

        reel_id = record["reel_id"]
        if reel_id in session_seen_ids:
            return None

        if COMMENT_FETCH_COUNT > 0:
            comments = fetch_top_comments(context, reel_id, COMMENT_FETCH_COUNT)
            record["comments"] = comments if comments else None

        return build_insert_payload(record)

    def queue_payload_items(payload):
        found_items = []
        find_item_structs(payload, found_items)

        for item in found_items:
            reel_id = to_int(item.get("id"))
            if (
                reel_id is None
                or reel_id in session_seen_ids
                or reel_id in pending_items_by_reel_id
            ):
                continue
            pending_items_by_reel_id[reel_id] = item

    def process_pending_items():
        if not pending_items_by_reel_id:
            return 0

        queued_items = list(pending_items_by_reel_id.values())
        pending_items_by_reel_id.clear()

        records = []
        prepared_reel_ids = []
        for item in queued_items:
            prepared = prepare_record(item)
            if prepared is None:
                continue
            records.append(prepared)
            prepared_reel_ids.append(prepared["reel_id"])

        if not records:
            return 0

        safe_batch_size = max(1, UPSERT_BATCH_SIZE)
        inserted_count = 0
        duplicate_count = 0
        for start in range(0, len(records), safe_batch_size):
            chunk = records[start : start + safe_batch_size]
            chunk_inserted, chunk_duplicates = upsert_records_batch(chunk)
            inserted_count += chunk_inserted
            duplicate_count += chunk_duplicates

        for reel_id in prepared_reel_ids:
            session_seen_ids.add(reel_id)

        new_rows_saved[0] += inserted_count
        duplicate_rows_seen[0] += duplicate_count
        print(
            f"Batch upsert: attempted={len(records)} inserted={inserted_count} duplicates={duplicate_count} "
            f"(total_inserted={new_rows_saved[0]})"
        )

        return len(records)

    def handle_response(response):
        url = response.url
        if "item_list" not in url and "recommend" not in url:
            return
        try:
            payload = response.json()
        except Exception:
            return
        queue_payload_items(payload)

    page.on("response", handle_response)

    try:
        page.goto("https://www.tiktok.com/foryou", wait_until="domcontentloaded")
        page.wait_for_timeout(INITIAL_PAGE_WAIT_MS)
        dismiss_overlays(page)
        persist_storage_state(context, "initial")

        while True:
            step_index += 1
            previous_seen_count = len(session_seen_ids)
            previous_inserted_count = new_rows_saved[0]
            previous_duplicates_count = duplicate_rows_seen[0]

            if (
                step_index == 1
                or step_index % max(1, DISMISS_OVERLAYS_EVERY_STEPS) == 0
                or stagnant_rounds > 0
            ):
                dismiss_overlays(page)

            should_parse_hydration = (
                step_index == 1
                or not pending_items_by_reel_id
                or step_index % max(1, HYDRATION_PARSE_EVERY_STEPS) == 0
            )

            if should_parse_hydration:
                try:
                    hydration_raw = page.evaluate(
                        """
                        () => document.querySelector('#__UNIVERSAL_DATA_FOR_REHYDRATION__')?.textContent || null
                        """
                    )
                    if hydration_raw:
                        hydration_payload = json.loads(hydration_raw)
                        queue_payload_items(hydration_payload)
                except Exception:
                    pass

            process_pending_items()

            round_new_seen = len(session_seen_ids) - previous_seen_count
            round_new_inserted = new_rows_saved[0] - previous_inserted_count
            round_new_duplicates = duplicate_rows_seen[0] - previous_duplicates_count

            if round_new_seen == 0:
                stagnant_rounds += 1
            else:
                stagnant_rounds = 0

            current_inserted = new_rows_saved[0]
            current_seen = len(session_seen_ids)

            if (
                step_index == 1
                or round_new_seen > 0
                or step_index % max(1, STATE_SAVE_EVERY_STEPS) == 0
            ):
                persist_storage_state(context, f"round-1-step-{step_index}")
            print(
                f"Round 1 Step {step_index}: inserted={current_inserted}/{TARGET_COUNT}, "
                f"seen={current_seen}, +seen={round_new_seen}, +inserted={round_new_inserted}, "
                f"+duplicates={round_new_duplicates}, stagnant={stagnant_rounds}/{STAGNANT_ROUND_LIMIT}"
            )

            if current_inserted >= TARGET_COUNT:
                break

            if MAX_SCROLL_STEPS > 0 and step_index >= MAX_SCROLL_STEPS:
                print(f"Stopping after reaching MAX_SCROLL_STEPS={MAX_SCROLL_STEPS}.")
                break

            if stagnant_rounds >= STAGNANT_ROUND_LIMIT:
                stagnation_recoveries += 1
                force_feed_advance(
                    page,
                    STAGNATION_RECOVERY_STEPS,
                    STAGNATION_RECOVERY_WAIT_MS,
                )
                dismiss_overlays(page)
                persist_storage_state(
                    context, f"stagnation-recovery-{stagnation_recoveries}"
                )
                stagnant_rounds = 0

                if (
                    MAX_STAGNATION_RECOVERIES > 0
                    and stagnation_recoveries >= MAX_STAGNATION_RECOVERIES
                ):
                    print(
                        "Stopping after repeated stagnation recoveries without meaningful progress."
                    )
                    break

                print("Recovery scroll completed. Continuing in the same session.")
                continue

            # Advance one reel at a time using keyboard navigation.
            page.keyboard.press("ArrowDown")
            if stagnant_rounds >= 2:
                page.keyboard.press("ArrowDown")
            page.wait_for_timeout(SCROLL_WAIT_MS)

    except KeyboardInterrupt:
        print("Interrupted by user; captured rows were already saved immediately.")
    finally:
        persist_storage_state(context, "final")
        print(
            f"Stored {new_rows_saved[0]} new rows in Supabase table {SUPABASE_TABLE} (duplicates skipped: {duplicate_rows_seen[0]})"
        )
        context.close()
        browser.close()
