"""Offline synthetic test of the same URL entry point used by the Telegram bot.

Run in a container with --network none. The only host-policy exception is this
process's loopback fixture on its ephemeral port; never ship it as app config.
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

from aiohttp import web

from app import receipts

HTML = """<!doctype html><meta charset="utf-8"><html dir="rtl" lang="he">
<style>body{font:26px 'DejaVu Sans';width:600px;background:white;color:black}
td{padding:10px}td:last-child{direction:ltr}h1{font-size:32px}</style>
<body><main id="receipt"></main><script>
setTimeout(async ()=>{await fetch('/data');document.querySelector('#receipt').innerHTML=`
<h1>קבלה סינתטית</h1><table><tr><td>חלב</td><td>12.90</td></tr>
<tr><td>לחם</td><td>8.00</td></tr><tr><td>הנחה</td><td>-3.00</td></tr>
<tr><td>לתשלום TOTAL</td><td>17.90</td></tr></table>`},150);
</script>"""


async def main():
    assert not os.environ.get("BOT_TOKEN") and not os.environ.get("OPENAI_API_KEY")
    assert os.getuid() != 0, "browser smoke must run as a non-root user"
    app = web.Application()

    async def fixture(request):
        if request.path == "/data":
            return web.json_response({"synthetic": True, "total": "17.90"})
        if request.path == "/private-redirect":
            raise web.HTTPFound("http://169.254.169.254/latest/meta-data/")
        if request.path == "/error":
            raise web.HTTPInternalServerError()
        if request.path == "/slow":
            await asyncio.sleep(35)
        if request.path == "/tall":
            return web.Response(text=HTML + '<div style="height:30000px"></div>', content_type="text/html")
        return web.Response(text=HTML, content_type="text/html")

    app.router.add_get("/{path:.*}", fixture)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    origin = "http://127.0.0.1:" + str(site._server.sockets[0].getsockname()[1])
    original_guard = receipts._require_public_host

    async def fixture_guard(url):
        if url.startswith(origin + "/"):
            return
        await original_guard(url)

    receipts._require_public_host = fixture_guard
    results = []
    try:
        start = time.monotonic()
        payload = await receipts.fetch_receipt_url(origin + "/receipt")
        assert payload.kind == "image" and payload.content.startswith(b"\xff\xd8")
        import fitz
        image = fitz.Pixmap(payload.content)
        assert image.width == 1280 and 100 <= image.height <= 20_000
        results.append({"case": "url-js-rtl-jpeg", "seconds": round(time.monotonic() - start, 3), "bytes": len(payload.content), "width": image.width, "height": image.height})
        output = os.environ.get("BROWSER_RESULTS")
        if output:
            Path(output).mkdir(parents=True, exist_ok=True)
            Path(output, os.environ.get("BROWSER_SCREENSHOT_NAME", "chromium.jpg")).write_bytes(payload.content)
        for name in ("private-redirect", "error", "tall"):
            try:
                await receipts.fetch_receipt_url(origin + "/" + name)
            except receipts.ReceiptError:
                results.append({"case": name, "rejected": True})
            else:
                raise AssertionError(name + " was not rejected")
        try:
            await receipts.render_dynamic_receipt(origin + "/slow")
        except receipts.ReceiptError:
            results.append({"case": "timeout", "rejected": True})
        else:
            raise AssertionError("slow page was not rejected")
        print(json.dumps({"uid": os.getuid(), "results": results}))
        return results
    finally:
        receipts._require_public_host = original_guard
        await runner.cleanup()


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    asyncio.run(main())
