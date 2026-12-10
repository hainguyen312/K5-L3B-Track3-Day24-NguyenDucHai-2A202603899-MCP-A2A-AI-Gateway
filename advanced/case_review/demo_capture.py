"""Drive the demo host in a real browser: review 3 cases, flag 1 from the UI, take screenshots.

Needs the demo host running (``python -m case_review.demo_host --root ..``) and
``pip install playwright`` (uses the locally installed Chrome, no browser download).
Run (from `advanced/`): ``python -m case_review.demo_capture``
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

CASES = ("L3A_MOCK_007", "L3A_MOCK_022", "L3A_MOCK_033")
FLAG_CASE, FLAG_REASON = "L3A_MOCK_033", "WRONG_RESPONSIBLE_PARTY"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8030/")
    parser.add_argument("--out", default=str(Path(__file__).with_name("demo")))
    parser.add_argument("--channel", default="chrome", help="chrome or msedge")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel)
        page = browser.new_page(viewport={"width": 1400, "height": 1000})
        page.goto(args.url)
        page.wait_for_selector(".case")

        for n, case_id in enumerate(CASES, 1):
            page.click(f'.case[data-case-id="{case_id}"]')
            frame = page.frame_locator("iframe")
            frame.locator("h1", has_text=case_id).wait_for()
            page.wait_for_timeout(300)  # let size-changed resize the iframe
            if case_id == FLAG_CASE:
                frame.locator("select").select_option(FLAG_REASON)
                frame.locator("button").click()
                frame.locator("#status", has_text="Đã đánh dấu").wait_for()
                frame.locator("button").click()  # second click: must not write a second line
                frame.locator("#status", has_text="từ trước").wait_for()
                page.wait_for_timeout(300)
            page.locator("iframe").screenshot(path=str(out / f"{n}_{case_id}.png"))
            print("captured", case_id)
        # Whole host window: case list, the app frame and the JSON-RPC log.
        page.evaluate("document.querySelector('main').scrollTo(0, 1e6)")
        page.screenshot(path=str(out / "0_host_overview.png"))

        # The model side may not call the app-only tool.
        status = page.evaluate("""async () => (await fetch('/api/call', {method: 'POST',
            headers: {'content-type': 'application/json'},
            body: JSON.stringify({name: 'flag_case', caller: 'model',
              arguments: {case_id: 'L3A_MOCK_001',
                          reason_code: 'NEEDS_SECOND_REVIEW'}})})).status""")
        print("model calling flag_case ->", status)
        flagged = page.evaluate("""async () => (await (await fetch('/api/call', {method: 'POST',
            headers: {'content-type': 'application/json'},
            body: JSON.stringify({name: 'list_flagged', caller: 'model', arguments: {}})}))
            .json()).structuredContent""")
        print("list_flagged ->", json.dumps(flagged, ensure_ascii=False))
        browser.close()


if __name__ == "__main__":
    main()
