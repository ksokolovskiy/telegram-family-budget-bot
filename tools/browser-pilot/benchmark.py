"""Synthetic-only comparison. Requires --network none; never load app secrets."""
import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0, "/pilot")
sys.path.insert(0, "/app")

import browser_smoke  # noqa: E402
from playwright.async_api import BrowserType, Page  # noqa: E402


def cpu_usage():
    return int(dict(line.split() for line in Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines())["usage_usec"])


async def main():
    assert set(os.listdir("/sys/class/net")) == {"lo"}, "pilot requires --network none"
    engine = os.environ.get("PILOT_ENGINE", "chromium")
    assert engine in {"chromium", "blood"}
    original_launch = BrowserType.launch
    original_screenshot = Page.screenshot
    captures = []

    async def screenshot(self, **kwargs):
        captures.append({"rows": await self.locator("tr").all_inner_texts(),
                         "direction": await self.evaluate("document.documentElement.dir")})
        return await original_screenshot(self, **kwargs)

    async def launch(self, **kwargs):
        if engine == "blood":
            kwargs["executable_path"] = "/usr/local/bin/blood-browser"
        return await original_launch(self, **kwargs)

    BrowserType.launch = launch
    Page.screenshot = screenshot
    output = Path(os.environ.get("BROWSER_RESULTS", "/tmp/results"))
    output.mkdir(parents=True, exist_ok=True)
    os.environ["BROWSER_RESULTS"] = str(output)
    os.environ["BROWSER_SCREENSHOT_NAME"] = f"{engine}.jpg"
    start = time.monotonic()
    cpu_start = cpu_usage()
    result = {"engine": engine}
    peak_cpu = 0.0
    peak_anon = 0
    monitoring = True

    async def sample():
        nonlocal peak_cpu, peak_anon
        previous_cpu, previous_time = cpu_usage(), time.monotonic()
        while monitoring:
            await asyncio.sleep(0.1)
            current_cpu, current_time = cpu_usage(), time.monotonic()
            peak_cpu = max(peak_cpu, (current_cpu - previous_cpu) / 10_000 / (current_time - previous_time))
            memory = dict(line.split() for line in Path("/sys/fs/cgroup/memory.stat").read_text().splitlines())
            peak_anon = max(peak_anon, int(memory["anon"]))
            previous_cpu, previous_time = current_cpu, current_time

    monitor = asyncio.create_task(sample())
    try:
        result["cases"] = await asyncio.wait_for(browser_smoke.main(), timeout=85)
        result["smoke_passed"] = True
    except Exception as error:
        result.update(smoke_passed=False, error=str(error), cause=str(error.__cause__))
    finally:
        monitoring = False
        await monitor
    result["elapsed_seconds"] = round(time.monotonic() - start, 3)
    result["cpu_seconds"] = round((cpu_usage() - cpu_start) / 1_000_000, 3)
    result["peak_cpu_percent_one_core"] = round(peak_cpu, 1)
    result["peak_anon_bytes_sampled"] = peak_anon
    result["cgroup_memory_peak_bytes"] = int(Path("/sys/fs/cgroup/memory.peak").read_text())
    result["dom_captures"] = captures
    expected_rows = [("חלב", "12.90"), ("לחם", "8.00"), ("הנחה", "-3.00"), ("לתשלום", "17.90")]
    rows = captures[0]["rows"] if captures else []
    result["dom_rows_correct"] = sum(
        any(name in row and amount in row for row in rows) for name, amount in expected_rows
    )
    screenshot = output / f"{engine}.jpg"
    if screenshot.exists():
        ocr = await asyncio.create_subprocess_exec(
            "tesseract", str(output / f"{engine}.jpg"), "stdout", "-l", "heb+eng", "--psm", "6",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await ocr.communicate()
        text = stdout.decode("utf-8", errors="replace")
        result["ocr"] = text
        expected = ["12.90", "8.00", "3.00", "17.90"]
        result["amounts_found"] = [value for value in expected if value in text]
        result["hebrew_words_found"] = [value for value in ["חלב", "לחם", "הנחה", "לתשלום"] if value in text]
        result["amount_recall"] = len(result["amounts_found"]) / len(expected)
        result["ocr_number_tokens"] = re.findall(r"-?\d+\.\d{2}", text)
        result["image_bytes"] = (output / f"{engine}.jpg").stat().st_size
    if engine == "blood":
        result["binary_bytes"] = Path("/usr/local/bin/blood-browser").stat().st_size
        result["version"] = subprocess.run(["blood-browser", "--version"], capture_output=True, text=True, timeout=5).stdout.strip()
    (output / f"{engine}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False))


asyncio.run(main())
