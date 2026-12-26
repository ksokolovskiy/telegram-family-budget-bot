import socket

import pytest

from app.receipts import PublicResolver, ReceiptError, _require_public_host


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/file", "http://user:pass@example.com/",
    "http://127.0.0.1/", "http://169.254.169.254/", "http://[::1]/",
])
async def test_non_public_browser_destinations_are_rejected(url):
    with pytest.raises(ReceiptError):
        await _require_public_host(url)


async def test_socket_resolver_rejects_mixed_public_private_answers(monkeypatch):
    from aiohttp.resolver import DefaultResolver

    async def answers(*args, **kwargs):
        return [{"host": "93.184.216.34"}, {"host": "10.0.0.1"}]

    monkeypatch.setattr(DefaultResolver, "resolve", answers)
    resolver = PublicResolver()
    try:
        with pytest.raises(ReceiptError):
            await resolver.resolve("receipt.example", 443, socket.AF_INET)
    finally:
        await resolver.close()
