"""Optional Playwright acceptance tests. All reports load from a temporary file."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
from playwright.sync_api import sync_playwright
import diffscope


def check(browser, root, width):
    events=[]
    ctx=browser.new_context(viewport={'width':width,'height':850},offline=True,accept_downloads=True,
                            reduced_motion='reduce',service_workers='block')
    try:
        page=ctx.new_page()
        page.set_default_timeout(3000)
        page.on('pageerror',lambda exc:events.append(str(exc)))
        page.on('console',lambda msg:events.append(msg.text) if msg.type=='error' else None)
        ctx.on('request',lambda req:events.append(req.url) if not req.url.startswith(('file:','blob:')) else None)
        page.on('websocket',lambda ws:events.append(ws.url))
        for i,raw in enumerate((diffscope.DEMO,b'',b'4\t2\t'+'தமிழ்'.encode('utf-8')+b'long'*80+b'</script><img onerror=alert(1)>.py\0')):
            data=diffscope.report(diffscope.parse(raw),'Synthetic demo')
            path=root/f'review-{width}-{i}.html'
            path.write_text(diffscope.html(data),encoding='utf-8')
            page.goto(path.as_uri())
            assert page.locator('.item').count()==len(data['files'])
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"),'page width'
            assert page.locator('img').count()==0
            if i==0:
                if os.environ.get('DIFFSCOPE_PREVIEW'):
                    page.screenshot(path=str(Path(os.environ['DIFFSCOPE_PREVIEW'])/f'preview-{width}.png'),full_page=True)
                assert page.get_by_role('region',name='Changed files').count()==1
                assert page.locator('.check').first.bounding_box()['width']>=36
                assert page.locator('.check').first.bounding_box()['height']>=36
                assert '6 shown' in page.get_by_role('status').inner_text()
                page.click('#untested')
                assert '2 shown' in page.get_by_role('status').inner_text()
                assert page.locator('.item').count()==2
                page.click('#remaining')
                page.locator('.check').first.press('Space')
                assert page.locator('.item').count()==1
                assert '1 / 6' in page.inner_text('#progress')
                page.click('#reset')
                page.fill('#query','service.md')
                assert page.locator('.item').count()==1
                assert 'billing.md' in page.inner_text('.file')
                assert '1 shown' in page.get_by_role('status').inner_text()
                page.click('#reset')
                page.select_option('#sort','removed')
                assert 'invoice.ts' in page.locator('.file').first.inner_text()
                with page.expect_download() as download:
                    page.click('#export')
                result=download.value.path().read_text(encoding='utf-8')
                assert '[x] src/billing/invoice.ts' in result and result.count('[ ]')==5
            elif i==1:
                assert page.is_disabled('#export')
            else:
                assert '<img' in page.inner_text('.file')
                with page.expect_download() as download:
                    page.click('#export')
                assert 'தமிழ்' in download.value.path().read_text(encoding='utf-8')
        assert not events,events
    finally:
        ctx.close()
    print(f'PASS {width}px · demo interaction, export, empty state, hostile long path, no network or page errors')


if __name__=='__main__':
    with TemporaryDirectory() as d,sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.getenv('CHROME_BIN'),headless=True,chromium_sandbox=True,
                                  args=['--disable-background-networking','--disable-component-update'])
        try:
            for width in (360,1280):
                check(browser,Path(d),width)
        finally:
            browser.close()
