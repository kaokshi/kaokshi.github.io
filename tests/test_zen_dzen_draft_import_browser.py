"""Actual Chromium clipboard and file chooser against a synthetic editor.

The fixture is intercepted locally; it is not Dzen and never contacts Dzen.
"""
import unittest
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


class NativeBrowserTest(unittest.TestCase):
    def test_native_browser_path(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("optional Playwright browser fixture")
        blocks = parse_article(fixture())
        media = {}
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context(permissions=["clipboard-read","clipboard-write"])
            page = ctx.new_page()
            def route(r):
                path = r.request.url.split("https://dzen-fixture.invalid",1)[1]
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
            page.goto("https://dzen-fixture.invalid/editor")
            editor = BrowserEditor(page,"#title","#body","#image-upload","p",fixture=True)
            self.assertEqual(import_article(editor,blocks),7)
            from scripts.zen_dzen_draft_import import Picture
            self.assertEqual([media[i] for i in range(7)],[b.data for b in blocks if isinstance(b,Picture)])
            browser.close()
