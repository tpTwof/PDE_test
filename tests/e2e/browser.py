"""Headless React checks against the real ASGI app, with no listening port."""

import io
import os
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from docx import Document
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from backend import config
from backend.config.paths import knowledge_dir
from backend.infra.database import documents as repository
from backend.main import app


def check(client, browser):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def route(handler):
        req = handler.request
        url = urlsplit(req.url)
        if url.hostname != "testserver":
            handler.abort()
            return
        response = client.request(
            req.method,
            url.path,
            content=req.post_data_buffer,
            headers=req.all_headers(),
        )
        handler.fulfill(
            status=response.status_code,
            headers=dict(response.headers),
            body=response.content,
        )

    page.route("**/*", route)
    page.goto("http://testserver/")

    def btn(name):
        return page.get_by_role("button", name=name, exact=True)

    def snap(name):
        page.screenshot(
            path="tests/outputs/screenshots/" + name + ".png", full_page=True
        )
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )

    expect(btn("登录")).to_be_visible()
    snap("login")
    page.set_viewport_size({"width": 390, "height": 844})
    snap("mobile")
    btn("注册账号").click()
    page.get_by_placeholder("以字母开头", exact=False).fill("qa_staff")
    page.locator("input[name=password]").fill("Example-456")
    page.locator("input[name=confirm]").fill("Example-456")
    btn("注册并登录").click()
    expect(btn("退出登录")).to_be_visible()
    expect(btn("文档维护")).to_have_count(0)
    snap("chat-mobile")
    btn("切换会话列表").click()
    expect(btn("新对话")).to_be_visible()
    btn("新对话").click()
    page.set_viewport_size({"width": 1440, "height": 900})
    page.reload()
    expect(btn("换一组")).to_be_visible()
    snap("chat")
    field = page.get_by_role("textbox", name="输入问题")
    field.fill("考勤作业手册里的申请要多久？")
    field.press("Enter")
    btn("两江工厂版").click()
    expect(page.get_by_text("薪酬专员", exact=False)).to_be_visible()
    btn("未标工厂的版本").click()
    expect(page.get_by_text("绩效专员", exact=False)).to_be_visible()
    btn("新对话").click()
    page.get_by_text("两江版考勤手册和报销工作指引", exact=False).click()
    expect(page.locator(".source")).to_have_count(2)
    snap("answer")
    page.reload()
    expect(page.locator(".source")).to_have_count(2)
    search = page.get_by_label("搜索对话")
    search.fill("申请要多久")
    btn("重命名").click()
    page.get_by_label("对话名称").fill("考勤时限")
    btn("保存").click()
    btn("考勤时限").click()
    expect(page.locator("article")).to_have_count(3)
    btn("两江工厂版").click()
    expect(page.locator("article").last).to_contain_text("薪酬专员")
    search.fill("考勤时限")
    btn("删除对话").click()
    btn("确认删除").click()
    expect(btn("换一组")).to_be_visible()
    page.locator(".threads button").first.click()
    expect(page.locator(".source")).to_have_count(2)
    page.locator(".source").last.click()
    expect(page.get_by_role("cell", name="审计专员")).to_be_visible()
    page.keyboard.press("Escape")
    btn("退出登录").click()
    btn("管理员").click()
    page.locator("input[name=password]").fill("Yuxing2026!")
    btn("登录").click()
    page.get_by_text("我替公司垫了钱", exact=False).click()
    btn("查看检索排名").click()
    expect(page.get_by_role("columnheader", name="融合")).to_be_visible()
    btn("关闭").click()
    btn("文档维护").click()
    expect(page.locator("tbody tr")).to_have_count(45)
    page.get_by_label("搜索文档").fill("CWB-2026-0033")
    expect(page.locator("tbody tr")).to_have_count(1)
    btn("策略").click()
    expect(page.get_by_role("checkbox", name="普通员工")).to_be_checked()
    btn("取消").click()
    btn("上传文档").click()
    expect(page.locator('input[type="file"]')).to_be_visible()
    btn("取消").click()
    btn("撤回").click()
    btn("取消").click()
    snap("admin")
    assert repository.DATA != config.ROOT / "data"
    original = next(knowledge_dir("finance", "财务部").glob("*报销*工作指引*docx"))
    doc = Document(original)
    next(p for p in doc.paragraphs if p.text.startswith("版本")).text = "版本：V1.1"
    buf = io.BytesIO()
    doc.save(buf)
    btn("上传文档").click()
    page.locator("select[name=department]").select_option("finance")
    page.locator("input[name=document_no]").fill("CWB-2026-0033")
    page.locator("input[name=version]").fill("V1.1")
    page.locator('input[type="file"]').set_input_files(
        {
            "name": original.name,
            "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "buffer": buf.getvalue(),
        }
    )
    btn("确认上传文档").click()
    expect(page.locator(".task")).to_contain_text("已完成")
    row = page.locator("tbody tr").filter(has_text="V1.1")
    expect(row).to_contain_text("无人可读")
    row.get_by_text("策略").click()
    page.get_by_role("checkbox", name="普通员工").check()
    btn("保存策略").click()
    expect(row).to_contain_text("普通员工")
    btn("重建财务部索引").click()
    btn("确认重建索引").click()
    expect(row).to_contain_text("已发布", timeout=30000)
    row.get_by_text("撤回").click()
    btn("确认撤回文档").click()
    expect(row).to_contain_text("已撤回")
    assert not errors, errors
    print("Desktop and mobile React flows passed")


if __name__ == "__main__":
    Path("tests/outputs/screenshots").mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.object(config, "DATA", Path(tmp)),
        patch.object(repository, "DATA", Path(tmp)),
        patch.dict(
            os.environ, KB_CLOUD="0", KB_INVITE_CODE="", KB_PASSWORD_ADMIN="Yuxing2026!"
        ),
        sync_playwright() as pw,
        TestClient(app) as client,
    ):
        browser = pw.chromium.launch(channel="chrome", headless=True)
        try:
            check(client, browser)
        finally:
            browser.close()
