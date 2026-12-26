"""Receipt acquisition and PDF preparation without persisting remote content."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from html.parser import HTMLParser
import ipaddress
import logging
import os
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.resolver import DefaultResolver

logger = logging.getLogger(__name__)

MAX_RECEIPT_BYTES = 10 * 1024 * 1024
MAX_URL_LENGTH = 2_048
MAX_REDIRECTS = 4
MAX_PDF_PAGES = 5
# Public receipt links are enabled in production.  The URL fetcher validates
# redirects and rejects private-network destinations before downloading data.
ENABLE_RECEIPT_URLS = True


class PublicResolver(DefaultResolver):
    """Validate the exact DNS answers handed to the socket connector.

    A check followed by another DNS lookup leaves a DNS-rebinding window.
    Reject mixed public/private answer sets rather than choosing one answer.
    """

    async def resolve(self, host, port=0, family=0):
        answers = await super().resolve(host, port, family)
        if not answers or any(not ipaddress.ip_address(answer["host"]).is_global for answer in answers):
            raise ReceiptError("Допустимы только публичные ссылки на чек.")
        return answers


class ReceiptError(ValueError):
    pass


@dataclass(frozen=True)
class ReceiptPayload:
    kind: str  # image, pdf or text
    content: bytes | str
    mime_type: str | None = None


def is_http_url(value: str) -> bool:
    parsed = urlsplit(value.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname)


async def fetch_receipt_url(value: str) -> ReceiptPayload:
    """Fetch a public receipt URL with conservative bounds and redirect checks."""
    url = value.strip()
    if len(url) > MAX_URL_LENGTH or not is_http_url(url):
        raise ReceiptError("Нужна корректная публичная ссылка http:// или https://.")
    timeout = aiohttp.ClientTimeout(total=20, connect=8, sock_read=12)
    headers = {"User-Agent": "FamilyBudgetReceiptReader/1.0", "Accept": "text/html,application/pdf,image/*"}
    async with aiohttp.ClientSession(
        timeout=timeout, headers=headers,
        connector=aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False),
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            await _require_public_host(url)
            async with client.get(url, allow_redirects=False) as response:
                if response.status in {301, 302, 303, 307, 308}:
                    target = response.headers.get("Location")
                    if not target:
                        raise ReceiptError("Ссылка перенаправляет без адреса чека.")
                    url = urljoin(url, target)
                    if not is_http_url(url):
                        raise ReceiptError("Ссылка перенаправляет на недопустимый адрес.")
                    continue
                if response.status >= 400:
                    raise ReceiptError(f"Сайт чека вернул ошибку {response.status}.")
                raw = await _read_limited(response)
                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
                path = urlsplit(url).path.lower()
                if content_type == "application/pdf" or path.endswith(".pdf"):
                    return ReceiptPayload("pdf", raw, "application/pdf")
                if content_type.startswith("image/"):
                    return ReceiptPayload("image", raw, content_type)
                if content_type in {"text/html", "application/xhtml+xml"} or not content_type:
                    text = html_to_text(raw.decode(response.charset or "utf-8", errors="replace"))
                    # Many receipt services (including modern SPA storefronts)
                    # return only a JavaScript shell to an HTTP client.
                    if len(text) < 80:
                        return await render_dynamic_receipt(url)
                    return ReceiptPayload("text", text)
                raise ReceiptError("Поддерживаются ссылки на изображение, PDF или веб-страницу чека.")
    raise ReceiptError("Слишком много перенаправлений по ссылке чека.")


async def render_dynamic_receipt(url: str) -> ReceiptPayload:
    """Render a public SPA receipt page and return its visual content to AI."""
    try:
        from playwright.async_api import async_playwright
    except ImportError as error:  # pragma: no cover - deployment dependency
        raise ReceiptError("Для динамических чеков не установлен браузерный модуль.") from error
    try:
        async with async_playwright() as playwright:
            # Fail closed when the runtime cannot provide Chromium's sandbox.
            # Do not expose the bot/database/API credentials to the child.
            browser = await playwright.chromium.launch(
                headless=True, chromium_sandbox=True,
                # Only intercepted, validated HTTP requests may leave the browser.
                # A missed interception fails at this closed proxy, not the LAN.
                proxy={"server": "http://127.0.0.1:9"},
                args=["--proxy-bypass-list=<-loopback>", "--disable-quic"],
                env={key: os.environ[key] for key in (
                    "PATH", "HOME", "TMPDIR", "LANG", "PLAYWRIGHT_BROWSERS_PATH",
                ) if key in os.environ},
            )
            context = await browser.new_context(
                viewport={"width": 1280, "height": 900}, device_scale_factor=1,
                service_workers="block", accept_downloads=False,
            )
            page = await context.new_page()

            client = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=12),
                connector=aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False),
            )
            fetched_bytes = 0
            fetched_requests = 0

            async def guard(route) -> None:
                nonlocal fetched_bytes, fetched_requests
                try:
                    fetched_requests += 1
                    if fetched_requests > 100:
                        raise ReceiptError("Слишком много ресурсов на странице чека.")
                    target = route.request.url
                    if route.request.method not in {"GET", "HEAD"}:
                        raise ReceiptError("Динамический чек требует неподдерживаемый запрос.")
                    # Follow redirects here: Playwright routing does not intercept
                    # every redirect hop. Revalidate AND pin DNS on every hop.
                    for _ in range(MAX_REDIRECTS + 1):
                        await _require_public_host(target)
                        async with client.get(target, allow_redirects=False) as response:
                            if response.status in {301, 302, 303, 307, 308}:
                                location = response.headers.get("Location")
                                if not location:
                                    raise ReceiptError("Перенаправление без адреса.")
                                target = urljoin(target, location)
                                continue
                            body = await _read_limited(response)
                            fetched_bytes += len(body)
                            if fetched_bytes > 3 * MAX_RECEIPT_BYTES:
                                raise ReceiptError("Страница чека слишком велика.")
                            # aiohttp decompresses bodies, so do not forward stale
                            # Content-Encoding/Length or hop-by-hop headers.
                            headers = {key: value for key, value in response.headers.items()
                                       if key.lower() not in {
                                           "content-encoding", "content-length", "transfer-encoding",
                                           "connection", "keep-alive", "proxy-authenticate",
                                           "proxy-authorization", "te", "trailer", "upgrade",
                                       }}
                            await route.fulfill(status=response.status, headers=headers, body=body)
                            return
                    raise ReceiptError("Слишком много перенаправлений.")
                except (ReceiptError, aiohttp.ClientError, TimeoutError):
                    await route.abort()

            await context.route("**/*", guard)
            await context.route_web_socket("**/*", lambda socket: socket.close())
            try:
                async with asyncio.timeout(30):
                    response = await page.goto(url, wait_until="networkidle", timeout=25_000)
                    if response is None or response.status >= 400:
                        raise ReceiptError("Сайт динамического чека вернул ошибку.")
                    height = await page.evaluate("document.documentElement.scrollHeight")
                    if height > 20_000:
                        raise ReceiptError("Страница чека слишком велика для распознавания.")
                    screenshot = await page.screenshot(type="jpeg", quality=80, full_page=True)
            finally:
                await client.close()
                await browser.close()
    except Exception as error:
        # Browser exceptions may contain receipt URLs; log only a fixed
        # deployment diagnosis and exception class, never the raw message.
        diagnosis = "request_or_render_failure"
        if "Executable doesn't exist" in str(error):
            diagnosis = "missing_browser_executable"
        elif "sandbox" in str(error).lower():
            diagnosis = "chromium_sandbox_unavailable"
        logger.warning("Dynamic receipt renderer failed: %s (%s)", diagnosis, type(error).__name__)
        raise ReceiptError("Не удалось открыть динамическую страницу чека.") from error
    if not screenshot or len(screenshot) > MAX_RECEIPT_BYTES:
        raise ReceiptError("Страница чека слишком велика для распознавания.")
    return ReceiptPayload("image", screenshot, "image/jpeg")


async def _require_public_host(url: str) -> None:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
        raise ReceiptError("Допустимы только публичные ссылки http:// или https:// без пароля.")
    hostname = parsed.hostname
    if not hostname:
        raise ReceiptError("У ссылки отсутствует домен.")
    try:
        addresses = await asyncio.get_running_loop().getaddrinfo(hostname, None, type=0)
    except OSError as error:
        raise ReceiptError("Не удалось найти сайт чека.") from error
    if not addresses:
        raise ReceiptError("Не удалось найти сайт чека.")
    for _, _, _, _, sockaddr in addresses:
        if not ipaddress.ip_address(sockaddr[0]).is_global:
            raise ReceiptError("Допустимы только публичные ссылки на чек.")


async def _read_limited(response: aiohttp.ClientResponse) -> bytes:
    declared = response.content_length
    if declared and declared > MAX_RECEIPT_BYTES:
        raise ReceiptError("Чек по ссылке больше 10 МБ.")
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.content.iter_chunked(64 * 1024):
        total += len(chunk)
        if total > MAX_RECEIPT_BYTES:
            raise ReceiptError("Чек по ссылке больше 10 МБ.")
        chunks.append(chunk)
    return b"".join(chunks)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._ignored = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"script", "style", "noscript", "svg"}:
            self._ignored += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "svg"} and self._ignored:
            self._ignored -= 1

    def handle_data(self, data: str) -> None:
        if not self._ignored:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    return " ".join(" ".join(parser.parts).split())[:40_000]


def render_pdf_pages(content: bytes) -> list[tuple[bytes, str]]:
    if len(content) > MAX_RECEIPT_BYTES:
        raise ReceiptError("PDF-чек больше 10 МБ.")
    try:
        import fitz
        document = fitz.open(stream=content, filetype="pdf")
    except Exception as error:
        raise ReceiptError("Не удалось открыть PDF-чек.") from error
    try:
        if not document.page_count:
            raise ReceiptError("PDF-чек не содержит страниц.")
        pages: list[tuple[bytes, str]] = []
        for index in range(min(document.page_count, MAX_PDF_PAGES)):
            # Receipt fonts are often only a few pixels high at 1x.  Render at
            # 2x so the vision model can read a price independently of the PDF
            # text layer (which is absent in scans and sometimes malformed).
            pixmap = document.load_page(index).get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
            pages.append((pixmap.tobytes("jpeg"), "image/jpeg"))
        return pages
    finally:
        document.close()


def extract_pdf_text(content: bytes) -> str:
    """Return a PDF's native text layer, if it has one, without OCR.

    Digital receipts often contain an exact text layer.  Giving that text to
    the model alongside the page image makes rows and totals much less prone
    to visual sampling differences; scans simply return an empty string.
    """
    if len(content) > MAX_RECEIPT_BYTES:
        raise ReceiptError("PDF-чек больше 10 МБ.")
    try:
        import fitz
        document = fitz.open(stream=content, filetype="pdf")
    except Exception as error:
        raise ReceiptError("Не удалось открыть PDF-чек.") from error
    try:
        return "\n".join(document.load_page(index).get_text("text") for index in range(min(document.page_count, MAX_PDF_PAGES)))[:40_000].strip()
    finally:
        document.close()
