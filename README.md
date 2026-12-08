# Device Farm

**Run Android instrumentation suites and Monkey stress tests across every connected USB, Wi-Fi, or emulator device in parallel—from a single zero-dependency Python file.**

[![Python 3.7+](https://img.shields.io/badge/Python-3.7%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-0%20(stdlib%20only)-2ea44f)](#quick-start)
[![Platform Android ADB](https://img.shields.io/badge/Platform-Android%20(ADB)-3DDC84?logo=android&logoColor=white)](https://developer.android.com/tools/adb)
[![GitHub Stars](https://img.shields.io/github/stars/Osaka-Research/device-farm?style=social)](https://github.com/Osaka-Research/device-farm)

[Quick Start](#quick-start) · [Why This Exists](#why-this-exists) · [Features](#features) · [How It Works](#how-it-works) · [CLI Reference](#cli-reference)

```mermaid
flowchart LR
    CLI["device_farm.py<br/>(ThreadPoolExecutor)"] -->|adb devices -l| D1["USB Device<br/>(serial)"]
    CLI -->|parallel workers| D2["Wi-Fi ADB<br/>(ip:port)"]
    CLI -->|parallel workers| D3["Emulator<br/>(emulator-5554)"]

    D1 -->|am instrument / monkey| C1["logcat (2000 lines)<br/>+ screencap on fail"]
    D2 -->|am instrument / monkey| C2["logcat (2000 lines)<br/>+ screencap on fail"]
    D3 -->|am instrument / monkey| C3["logcat (2000 lines)<br/>+ screencap on fail"]

    C1 --> R["results/report.json<br/>results/report.html"]
    C2 --> R
    C3 --> R
```

---

## Why This Exists

Testing an Android build across multiple physical phones and emulators usually means either writing fragile bash loops over `adb -s` or uploading APKs to paid cloud device farms. `device_farm.py` gives you parallel execution, per-device logs, failure screenshots, and a consolidated JSON + HTML pass/fail report in ~300 lines of Python standard library.

| Capability | `device-farm` | Manual `adb` Shell Loop | Cloud Device Farms |
| :--- | :--- | :--- | :--- |
| **Setup & Dependencies** | Single `.py` file, stdlib only | Custom scripts per project | Account, billing, upload pipeline |
| **Parallel Execution** | `ThreadPoolExecutor` (`--parallel 8` default) | Sequential unless hand-rolled | Managed remote queues |
| **Failure Triage** | Auto-pulls `logcat` + PNG screenshot on fail/crash | Manual `adb logcat` & `screencap` | Web dashboard |
| **Network & Cost** | 100% local over USB or Wi-Fi ADB, free | Local, free | Per-minute / subscription cost |
| **CI Exit Codes** | Exits `0` only if all devices return `ok` | Easy to swallow device failures | Webhook / CLI polling |

---

## Features

- **Parallel Fleet Execution**: Runs across all attached USB devices, network ADB targets (`host:port`), and emulators concurrently using Python's `ThreadPoolExecutor` (default concurrency: `8`).
- **Two Built-In Test Modes**:
  - `instrument`: Optionally installs app and test APKs (`adb install -r`), runs `adb shell am instrument -w -r`, and parses `INSTRUMENTATION_STATUS` stream output for per-test pass/fail counts and stack traces.
  - `monkey`: Drives `adb shell monkey -v -v` with configurable event count, `--throttle`, and reproducible `--seed`, flagging `CRASH`, `ANR`, or `monkey aborted` events.
- **Automatic Failure Evidence**: Captures the last 2,000 lines of `logcat` (`adb logcat -d -t 2000`) for every device and captures a PNG screenshot (`adb exec-out screencap -p`) whenever an instrumentation failure or Monkey crash/ANR occurs.
- **Consolidated JSON & HTML Reports**: Writes machine-readable `report.json` alongside a self-contained, color-coded `report.html` showing device models (`ro.product.model`), serials, durations, and failure stack traces.
- **CI-Ready Exit Status**: Returns exit code `0` only when every targeted device completes with status `ok`, and exits `1` on any failure, crash, install error, or missing device.

---

## Quick Start

**Prerequisites:** Python 3.7+ and `adb` available in `PATH`, with at least one Android device or emulator visible in `adb devices`.

### 1. Clone and check connected devices

```bash
git clone https://github.com/Osaka-Research/device-farm.git
cd device-farm
adb devices
```

### 2. Run tests across your attached fleet

**Instrumentation tests** (installs APKs and runs `AndroidJUnitRunner`):

```bash
./device_farm.py instrument \
  --apk app-debug.apk \
  --test-apk app-debug-androidTest.apk \
  --package com.example.app \
  --runner com.example.app.test/androidx.test.runner.AndroidJUnitRunner
```

**Monkey UI stress test** (5,000 events per device, reproducible seed):

```bash
./device_farm.py monkey \
  --package com.example.app \
  --events 5000 \
  --throttle 50 \
  --seed 42
```

### 3. Inspect console output and generated reports

```text
Targeting 2 device(s): emulator-5554, 192.168.1.42:5555
[emulator-5554] ok
[192.168.1.42:5555] ok

Report written: results/report.json, results/report.html
```

Open `results/report.html` in any browser or parse `results/report.json` in your CI workflow.

---

## How It Works

1. **Device Discovery**: Queries `adb devices -l` for online `device` entries (or targets the explicit serials passed via `--devices`).
2. **Per-Device Isolation**: Creates an output subdirectory under `--output-dir` for each serial (sanitizing `:` and `/` to `_` for network ADB targets) and reads `ro.product.model`.
3. **Concurrent Execution**: Dispatches `run_instrument` or `run_monkey` across workers in `ThreadPoolExecutor(max_workers=args.parallel)`, enforcing `--timeout` per device (APK installs use a 180s timeout).
4. **Artifact Collection & Reporting**: Saves raw stdout/stderr, pulls the trailing 2,000 lines of `logcat`, captures `screenshot.png` on any failure/crash, and renders `report.json` and `report.html`.

### Output Directory Layout

```text
results/
├── report.json                 # Timestamped summary, counts, durations, failure stacks
├── report.html                 # Standalone HTML table report
└── <sanitized_serial>/         # e.g. emulator-5554 or 192.168.1.42_5555
    ├── instrument_raw.txt      # Raw `am instrument -w -r` output (instrument mode)
    ├── monkey_raw.txt          # Raw `monkey` stdout + stderr (monkey mode)
    ├── logcat.txt              # Last 2,000 lines from `adb logcat -d -t 2000`
    └── screenshot.png          # Captured only on test failure or crash/ANR
```

---

## CLI Reference

### Global Options

Place global flags before the subcommand (`instrument` or `monkey`):

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--output-dir` | `results` | Directory where per-device logs and reports are written |
| `--devices` | All attached | Space-separated list of specific ADB serials to target |
| `--parallel` | `8` | Maximum number of devices to test concurrently |
| `--timeout` | `600` | Per-device test execution timeout in seconds |

### `instrument` Subcommand

| Flag | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `--package` | Yes | — | Target application package name |
| `--runner` | Yes | — | Instrumentation runner (`test-package/RunnerClass`) |
| `--apk` | No | `None` | Path to app APK to install first (`adb install -r`) |
| `--test-apk` | No | `None` | Path to androidTest APK to install first (`adb install -r`) |

### `monkey` Subcommand

| Flag | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `--package` | Yes | — | Target application package name |
| `--events` | No | `5000` | Number of pseudo-random UI events to inject |
| `--throttle` | No | `50` | Delay in milliseconds between injected events |
| `--seed` | No | `None` | Optional RNG seed for reproducible event sequences |

### Report Status Values & Exit Codes

| Status | Meaning | Process Exit Code |
| :--- | :--- | :--- |
| `ok` | All instrumentation tests passed (`INSTRUMENTATION_CODE: -1`, `0` failures) or Monkey completed (`Events injected:`) with no crash/ANR | `0` (if all devices are `ok`) |
| `fail` | One or more instrumentation tests failed or errored | `1` |
| `crash` | Monkey output matched `CRASH`, `ANR`, or `monkey aborted` | `1` |
| `install_failed` / `test_install_failed` | `adb install -r` returned a non-zero exit code | `1` |
| `unknown` / `exception` | Unexpected output format, missing completion marker, or worker exception (e.g., timeout) | `1` |

---

## Contributing

Issues and pull requests are welcome. Keep changes compatible with the Python 3 standard library so `device_farm.py` remains runnable without a virtual environment or external packages.

If this tool saved you time testing across multiple Android devices, consider starring the repository so other developers can find it.
