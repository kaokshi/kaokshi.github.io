"""Actual Chromium clipboard and file chooser against a synthetic editor.

The fixture is intercepted locally; it is not Dzen and never contacts Dzen.
"""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import zen_dzen_draft_import as draft_cli
from scripts.zen_dzen_draft_import import BrowserEditor, import_article, parse_article
from tests.test_zen_dzen_draft_import import fixture


HTML = """<!doctype html><meta charset=utf-8>
<input id=title><div id=body contenteditable=true><p><br></p></div>
<button id=image-upload aria-label="Upload image">Image</button><input id=file type=file hidden accept=image/jpeg>
<script>
const body=document.querySelector('#body'), file=document.querySelector('#file');
body.addEventListener('paste', e=>{
 e.preventDefault();
 if(body.lastElementChild?.textContent.trim()===''&&!body.lastElementChild.querySelector('img'))body.lastElementChild.remove();
 const box=document.createElement('div');box.innerHTML=e.clipboardData.getData('text/html');
 body.append(...box.querySelectorAll('p'));
});
let n=0;
document.querySelector('#image-upload').onclick=()=>file.click();
file.onchange=async()=>{
 if(!file.files.length)return;
 if(body.lastElementChild?.textContent.trim()===''&&!body.lastElementChild.querySelector('img'))body.lastElementChild.remove();
 const index=n++; const bytes=await file.files[0].arrayBuffer();
 await fetch('/upload/'+index,{method:'POST',body:bytes});
 const img=new Image();img.src='/media/'+index+'.jpg';body.append(img);
 const p=document.createElement('p');p.append(document.createElement('br'));body.append(p);
 file.value='';
};
</script>"""


FIXTURE_ORIGIN = "https://dzen-fixture.invalid"
BROWSER_FLAGS = ["--host-resolver-rules=MAP * ~NOTFOUND", "--no-proxy-server",
                 "--disable-background-networking", "--disable-sync", "--disable-component-update",
                 "--no-pings", "--disable-extensions", "--disable-default-apps"]


def fixture_chromium(pw):
    return pw.chromium.launch(headless=True, executable_path=os.getenv("ZEN_FIXTURE_CHROMIUM"),
                              args=BROWSER_FLAGS)


class NativeBrowserTest(unittest.TestCase):
    def test_native_browser_path(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("optional Playwright browser fixture")
        blocks = parse_article(fixture())
        media = {}
        with sync_playwright() as pw:
            browser = fixture_chromium(pw)
            ctx = browser.new_context(permissions=["clipboard-read", "clipboard-write"], service_workers="block")
            page = ctx.new_page()
            def route(r):
                if not r.request.url.startswith(FIXTURE_ORIGIN + "/"):
                    return r.abort()
                path = r.request.url.removeprefix(FIXTURE_ORIGIN)
                if path == "/editor":
                    r.fulfill(status=200,content_type="text/html; charset=utf-8",body=HTML)
                elif path.startswith("/upload/"):
                    n=int(path.rsplit("/",1)[1])
                    media[n]=r.request.post_data_buffer
                    r.fulfill(status=200,body="OK")
                elif path.startswith("/media/"):
                    n=int(path.rsplit("/",1)[1].split(".")[0])
                    r.fulfill(status=200,content_type="image/jpeg",body=media[n])
                else:
                    r.abort()
            page.route("**/*",route)
            page.goto(FIXTURE_ORIGIN + "/editor")
            editor = BrowserEditor(page,"#title","#body","#image-upload","p",fixture=True)
            self.assertEqual(import_article(editor,blocks),7)
            from scripts.zen_dzen_draft_import import Picture
            self.assertEqual([media[i] for i in range(7)],[b.data for b in blocks if isinstance(b,Picture)])
            browser.close()


    def test_cli_reopen_in_browser_is_not_a_server_save_receipt(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("optional Playwright browser fixture")
        from src.editorial_dzen_transfer import single_article_html
        from tests.test_editorial_publish import artifacts, PREFIX

        origin = FIXTURE_ORIGIN
        temporary = """
const title=document.querySelector('#title');
if(localStorage.syntheticTitle)title.value=localStorage.syntheticTitle;
if(localStorage.syntheticBody)body.innerHTML=localStorage.syntheticBody;
function keepInBrowser() {
 localStorage.syntheticTitle=title.value;
 localStorage.syntheticBody=body.innerHTML;
}
title.addEventListener('input',keepInBrowser);
new MutationObserver(keepInBrowser).observe(body,{childList:true,subtree:true,characterData:true});
"""
        html = HTML.replace("</script>", temporary + "</script>")
        media, requests = {}, []

        with sync_playwright() as pw, tempfile.TemporaryDirectory() as filename:
            f = Path(filename) / "article.html"
            word = artifacts()[PREFIX + "delivery/article.docx"]
            f.write_bytes(single_article_html(word, 7, channel="legends"))
            browser = fixture_chromium(pw)
            ctx = browser.new_context(service_workers="block")

            def route(r):
                url = r.request.url
                requests.append((r.request.method, url))
                path = url.removeprefix(origin)
                if path == "/editor":
                    # Exact same empty editor at both loads; no save endpoint.
                    return r.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
                if path.startswith("/upload/"):
                    media[int(path.rsplit("/", 1)[1])] = r.request.post_data_buffer
                    return r.fulfill(status=200, body="fixture image only")
                if path.startswith("/media/"):
                    n = int(path.rsplit("/", 1)[1].split(".")[0])
                    return r.fulfill(status=200, content_type="image/jpeg", body=media[n])
                return r.abort()

            ctx.route("**/*", route)
            page = ctx.new_page()

            @contextmanager
            def fixture_playwright():
                # Keep the production entry, real BrowserEditor and real reload.
                # Patch only context launch and the initial navigation destination.
                goto = page.goto

                def initial_navigation(url, **kwargs):
                    self.assertEqual(url, "https://dzen.ru/studio")
                    return goto(origin + "/editor", **kwargs)

                with patch.object(page, "goto", initial_navigation):
                    yield SimpleNamespace(chromium=SimpleNamespace(
                        launch_persistent_context=lambda *_, **__: ctx))

            argv = ["draft-import", str(f), "--channel", "legends", "--title", "#title",
                    "--body", "#body", "--upload", "#image-upload"]
            out, err = io.StringIO(), io.StringIO()
            with patch.object(sys, "argv", argv), \
                 patch("builtins.input", side_effect=["", "IMPORT", "VERIFY", ""]), \
                 patch.object(draft_cli, "DZEN_HOSTS", ("dzen-fixture.invalid",)), \
                 patch("playwright.sync_api.sync_playwright", fixture_playwright), \
                 redirect_stdout(out), redirect_stderr(err):
                code = draft_cli.main()
            browser.close()

        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(requests.count(("GET", origin + "/editor")), 2)
        self.assertEqual(set(media), set(range(7)))
        self.assertTrue(all(u.startswith(origin + "/") for _, u in requests))
        self.assertEqual([u for m, u in requests if m != "GET"],
                         [origin + f"/upload/{i}" for i in range(7)])
        rows = [json.loads(line) for line in out.getvalue().splitlines() if line.startswith("{")]
        self.assertEqual([r["status"] for r in rows],
                         ["local_layout_verified", "draft_dom_verified", "draft_reopen_observed"])
        self.assertEqual([r["images"] for r in rows], [7, 7, 7])
        self.assertTrue(all(r["publication_authorized"] is False and r["live_dzen_verified"] is False for r in rows))
        self.assertTrue(all(r["persisted_verified"] is False for r in rows[1:]))
