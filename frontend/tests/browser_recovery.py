"""Pass a separate Vite output directory. All Chrome requests are intercepted."""

import argparse
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("dist", type=Path)
DIST = parser.parse_args().dist.resolve(strict=True)
user = {"display_name": "Dev", "roles": [], "permissions": []}
tag = "A" * 100


def turn(i, status, text, **fields):
    return {
        "conversation_id": "c",
        "turn_id": str(i),
        "question": f"Q{i}",
        "parts": [
            {"status": status, "part_no": 1, "text": text, "citations": [], "degraded": []} | fields
        ],
    }


turns = [
    turn(
        1,
        "clarify",
        "choose",
        choices=[tag],
        clarification={"id": "q", "options": [{"id": "o", "label": tag}]},
    ),
    turn(2, "direct_reply", "hello"),
]
citation = {
    "citation_id": "ref",
    "title": "title",
    "document_no": "123",
    "version": "3",
    "location": {"label": "row"},
}
seen = []


def dispatch(r):
    path = urlsplit(r.request.url).path
    if path == "/":
        return r.fulfill(path=DIST / "index.html")
    if path.startswith("/assets/"):
        return r.fulfill(path=DIST / "assets" / Path(path).name)
    path = path.removeprefix("/api/v1")
    if path == "/auth/me":
        return r.fulfill(json=user)
    if path == "/conversations":
        return r.fulfill(json={"items": [{"conversation_id": "c", "title": "Topic"}]})
    if path == "/conversations/c/turns":
        return r.fulfill(
            json={
                "items": turns,
                "active_clarification_ids": [turns[0]["parts"][0]["clarification"]["id"]]
                if len(turns) == 2
                else [],
            }
        )
    if path == "/turns":
        seen.append(r.request.post_data_json)
        if len(seen) == 1:
            turns[0]["parts"][0]["clarification"]["id"] = "updated"
            return r.fulfill(status=409, json={"message": "conflict"})
        turns.append(
            turn(
                3,
                "evidence_only",
                "quotation",
                citations=[citation],
                reason_code="generation_timeout",
                degraded=["generation_failed"],
            )
        )
        return r.fulfill(
            headers={"X-Request-ID": "r"},
            content_type="text/event-stream",
            body='event: start\ndata: {"turn_id":"3","conversation_id":"c","request_id":"r"}\n\n',
        )
    if path == "/turns/3":
        return r.fulfill(json=turns[-1])
    if path == "/citations/ref":
        return r.fulfill(json={"citation": citation, "original": "source!"})
    r.abort()


with sync_playwright() as pw:
    b = pw.chromium.launch(channel="chrome", headless=True)
    p = b.new_page()
    p.set_default_timeout(4000)
    errors = []
    p.on("pageerror", errors.append)
    p.route("**/*", dispatch)
    p.goto("https://test.invalid/")
    p.locator("nav button").first.click()
    p.set_viewport_size({"width": 375, "height": 700})
    btn = p.locator(".choices button")
    expect(btn).to_have_count(1)
    assert btn.evaluate("e=> e.getBoundingClientRect().right<=375")
    btn.click()
    expect(p.get_by_role("alert")).to_contain_text("重新选择")
    expect(p.locator("textarea")).to_have_value("")
    btn.click()
    expect(p.locator(".degraded")).to_have_count(1)
    assert seen == [
        {
            "conversation_id": "c",
            "question": tag,
            "selection": {"clarification_id": q, "option_id": "o"},
        }
        for q in ["q", "updated"]
    ]
    expect(btn).to_have_count(0)
    msg = p.locator(".degraded").inner_text()
    assert "超时" in msg and "生成异常" not in msg
    p.locator(".citationsToggle").click()
    p.locator(".citation").click()
    expect(p.get_by_text("source!")).to_be_visible()
    p.set_viewport_size({"width": 1080, "height": 800})
    p.reload()
    p.locator("nav button").first.click()
    expect(p.locator(".degraded")).to_have_text(msg)
    expect(btn).to_have_count(0)
    assert not errors, errors
    print("Mocked clarification, conflict, recovery and citation checks passed")
    b.close()
