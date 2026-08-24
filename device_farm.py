#!/usr/bin/env python3
"""
Device Farm — run automated Android UI tests across multiple connected
devices/emulators in parallel via adb, collect logs/screenshots, and
produce a pass/fail report (JSON + HTML).

Requires: adb in PATH, devices connected (USB/network) or emulators booted.

Modes:
  instrument   Run an instrumentation test APK against a target package
               (adb shell am instrument), parse INSTRUMENTATION_STATUS
               output for per-test pass/fail.
  monkey       Stress-test a package with the monkey UI exerciser and
               watch for crashes/ANRs.

Examples:
  # Install app + test APK, run instrumentation tests on every attached device
  ./device_farm.py instrument \\
      --apk app-debug.apk --test-apk app-debug-androidTest.apk \\
      --package com.example.app \\
      --runner com.example.app.test/androidx.test.runner.AndroidJUnitRunner

  # Monkey stress test, 5000 events, on every attached device
  ./device_farm.py monkey --package com.example.app --events 5000
"""
import argparse
import concurrent.futures
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


def run(cmd, timeout=None):
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout
    )


def list_devices():
    out = run(["adb", "devices", "-l"]).stdout.splitlines()
    devices = []
    for line in out[1:]:
        line = line.strip()
        if not line or "device" not in line.split():
            continue
        serial = line.split()[0]
        devices.append(serial)
    return devices


def adb(serial, *args, timeout=None):
    return run(["adb", "-s", serial, *args], timeout=timeout)


def device_model(serial):
    r = adb(serial, "shell", "getprop", "ro.product.model")
    return r.stdout.strip() or serial


def pull_logcat(serial, out_dir, lines=2000):
    r = adb(serial, "logcat", "-d", "-t", str(lines))
    (out_dir / "logcat.txt").write_text(r.stdout)


def screenshot_bin(serial, out_dir, name="screenshot.png"):
    proc = subprocess.run(
        ["adb", "-s", serial, "exec-out", "screencap", "-p"],
        capture_output=True,
    )
    if proc.returncode == 0 and proc.stdout:
        (out_dir / name).write_bytes(proc.stdout)


INSTR_STATUS_RE = re.compile(
    r"INSTRUMENTATION_STATUS: (\w+)=(.*)"
)
INSTR_CODE_RE = re.compile(r"INSTRUMENTATION_STATUS_CODE: (-?\d+)")
INSTR_RESULT_CODE_RE = re.compile(r"INSTRUMENTATION_CODE: (-?\d+)")


def parse_instrumentation_output(text):
    """Parse `am instrument -r` streamed output into a list of test results."""
    tests = []
    cur = {}
    for line in text.splitlines():
        m = INSTR_STATUS_RE.match(line)
        if m:
            key, val = m.group(1), m.group(2)
            cur[key] = val
            continue
        m = INSTR_CODE_RE.match(line)
        if m:
            code = int(m.group(1))
            # 0=start 1=in-progress -1=error -2=failure 0(final)=ok per docs;
            # practical mapping: 0=ok(pass) 1=start -1=error -2=failure
            status_map = {0: "pass", 1: "start", -1: "error", -2: "fail"}
            status = status_map.get(code, f"code_{code}")
            if status != "start":
                cur["result"] = status
                tests.append(cur)
                cur = {}
    overall_code = None
    m = INSTR_RESULT_CODE_RE.search(text)
    if m:
        overall_code = int(m.group(1))
    return tests, overall_code


def run_instrument(serial, args, out_dir):
    result = {"serial": serial, "model": device_model(serial), "mode": "instrument"}
    start = time.time()

    if args.apk:
        r = adb(serial, "install", "-r", args.apk, timeout=180)
        if r.returncode != 0:
            result.update(status="install_failed", error=r.stderr.strip())
            return result
    if args.test_apk:
        r = adb(serial, "install", "-r", args.test_apk, timeout=180)
        if r.returncode != 0:
            result.update(status="test_install_failed", error=r.stderr.strip())
            return result

    r = adb(serial, "shell", "am", "instrument", "-w", "-r", args.runner,
            timeout=args.timeout)
    raw_out = r.stdout
    (out_dir / "instrument_raw.txt").write_text(raw_out)

    tests, code = parse_instrumentation_output(raw_out)
    passed = sum(1 for t in tests if t.get("result") == "pass")
    failed = sum(1 for t in tests if t.get("result") in ("fail", "error"))

    pull_logcat(serial, out_dir)
    if failed:
        screenshot_bin(serial, out_dir)

    result.update(
        status="ok" if code == -1 and failed == 0 else ("fail" if failed else "unknown"),
        overall_code=code,
        total_tests=len(tests),
        passed=passed,
        failed=failed,
        duration_sec=round(time.time() - start, 1),
        failures=[
            {"class": t.get("class"), "test": t.get("test"),
             "stack": t.get("stack", "")[:2000]}
            for t in tests if t.get("result") in ("fail", "error")
        ],
    )
    return result


CRASH_RE = re.compile(r"(CRASH|ANR)", re.IGNORECASE)


def run_monkey(serial, args, out_dir):
    result = {"serial": serial, "model": device_model(serial), "mode": "monkey"}
    start = time.time()
    cmd = ["shell", "monkey", "-p", args.package, "-v", "-v",
           "--throttle", str(args.throttle)]
    if args.seed is not None:
        cmd += ["-s", str(args.seed)]
    cmd += [str(args.events)]

    r = adb(serial, *cmd, timeout=args.timeout)
    raw_out = r.stdout + r.stderr
    (out_dir / "monkey_raw.txt").write_text(raw_out)

    crashed = bool(CRASH_RE.search(raw_out)) or "monkey aborted" in raw_out.lower()
    events_ok = "Events injected:" in raw_out

    pull_logcat(serial, out_dir)
    if crashed:
        screenshot_bin(serial, out_dir)

    result.update(
        status="crash" if crashed else ("ok" if events_ok else "unknown"),
        events_requested=args.events,
        duration_sec=round(time.time() - start, 1),
    )
    return result


def render_html(report, out_path):
    rows = []
    for r in report["results"]:
        status = r.get("status", "unknown")
        color = {"ok": "#1a7f37", "fail": "#b62324", "crash": "#b62324",
                 "install_failed": "#b62324", "test_install_failed": "#b62324"}.get(
            status, "#8a6d00")
        detail = ""
        if r.get("mode") == "instrument":
            detail = f"{r.get('passed', 0)} passed / {r.get('failed', 0)} failed / {r.get('total_tests', 0)} total"
            if r.get("failures"):
                items = "".join(
                    f"<li><code>{f['class']}#{f['test']}</code><pre>{f['stack']}</pre></li>"
                    for f in r["failures"]
                )
                detail += f"<ul>{items}</ul>"
        elif r.get("mode") == "monkey":
            detail = f"{r.get('events_requested', 0)} events requested"
        rows.append(f"""
        <tr>
          <td>{r.get('model', r['serial'])}<br><small>{r['serial']}</small></td>
          <td style="color:{color};font-weight:bold">{status.upper()}</td>
          <td>{detail}</td>
          <td>{r.get('duration_sec', '?')}s</td>
        </tr>""")

    html = f"""<!doctype html><html><head><meta charset="utf-8">
<title>Device Farm Report</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem;background:#fafafa;color:#1a1a1a}}
table{{border-collapse:collapse;width:100%}}
th,td{{border:1px solid #ddd;padding:8px;text-align:left;vertical-align:top}}
th{{background:#eee}}
pre{{white-space:pre-wrap;font-size:0.8em;background:#f5f5f5;padding:4px}}
</style></head><body>
<h1>Device Farm Report</h1>
<p>Generated {report['timestamp']} — mode: {report['mode']} — {len(report['results'])} device(s)</p>
<table>
<tr><th>Device</th><th>Status</th><th>Detail</th><th>Duration</th></tr>
{''.join(rows)}
</table>
</body></html>"""
    out_path.write_text(html)


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--output-dir", default="results",
                    help="Directory for per-device logs/report (default: results)")
    p.add_argument("--devices", nargs="*",
                    help="Specific serials to target (default: all attached)")
    p.add_argument("--parallel", type=int, default=8,
                    help="Max devices to run concurrently (default: 8)")
    p.add_argument("--timeout", type=int, default=600,
                    help="Per-device timeout in seconds (default: 600)")

    sub = p.add_subparsers(dest="mode", required=True)

    ins = sub.add_parser("instrument", help="Run instrumentation tests")
    ins.add_argument("--apk", help="App APK to install first (optional)")
    ins.add_argument("--test-apk", help="Test APK to install first (optional)")
    ins.add_argument("--package", required=True, help="App package under test")
    ins.add_argument("--runner", required=True,
                      help="test-package/RunnerClass, e.g. com.example.test/androidx.test.runner.AndroidJUnitRunner")

    mon = sub.add_parser("monkey", help="Run monkey stress test")
    mon.add_argument("--package", required=True)
    mon.add_argument("--events", type=int, default=5000)
    mon.add_argument("--throttle", type=int, default=50, help="ms delay between events")
    mon.add_argument("--seed", type=int, default=None)

    args = p.parse_args()

    devices = args.devices or list_devices()
    if not devices:
        print("No devices/emulators attached (check `adb devices`).", file=sys.stderr)
        sys.exit(1)

    out_root = Path(args.output_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    runner_fn = run_instrument if args.mode == "instrument" else run_monkey

    print(f"Targeting {len(devices)} device(s): {', '.join(devices)}")
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.parallel) as pool:
        futures = {}
        for serial in devices:
            dev_dir = out_root / serial.replace(":", "_").replace("/", "_")
            dev_dir.mkdir(parents=True, exist_ok=True)
            futures[pool.submit(runner_fn, serial, args, dev_dir)] = serial
        for fut in concurrent.futures.as_completed(futures):
            serial = futures[fut]
            try:
                res = fut.result()
            except Exception as e:
                res = {"serial": serial, "status": "exception", "error": str(e)}
            print(f"[{serial}] {res.get('status', '?')}")
            results.append(res)

    report = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "mode": args.mode,
        "results": results,
    }
    (out_root / "report.json").write_text(json.dumps(report, indent=2))
    render_html(report, out_root / "report.html")

    print(f"\nReport written: {out_root / 'report.json'}, {out_root / 'report.html'}")

    failures = [r for r in results if r.get("status") not in ("ok",)]
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
