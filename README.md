# Lag Hunter Pro v3.0

[![Download Latest Release](https://img.shields.io/badge/Download-LagHunterPro.exe%20v3.0-00f0ff?style=for-the-badge&logo=windows)](https://github.com/syedfaizan52/lag-hunter-pro/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-22c55e?style=for-the-badge)](LICENSE)

A dark, glassmorphic Windows desktop diagnostic tool built with **Python**, **pywebview** (Edge WebView2), and **Chart.js** to catch PC lag spikes, micro-stutters, and culprit processes in real time—with zero code editing required.

## Quick Download (No Python Needed)

Grab the standalone executable from the **[Latest Release](https://github.com/syedfaizan52/lag-hunter-pro/releases/latest)**, download **`LagHunterPro.exe`**, and double-click to run on Windows 10/11.

> **Notes:**
> - **Windows SmartScreen:** Because the executable is unsigned, Windows Defender SmartScreen may show an *"Unknown publisher"* prompt on first launch—click **More info → Run anyway**.
> - **WebView2 Runtime:** Requires the **Microsoft Edge WebView2 Runtime** (preinstalled on Windows 11 and most updated Windows 10 PCs).

## Features

- **Glassmorphic HUD Dashboard:** Live KPI cards for CPU Load (with real-time clock speed in MHz), Memory %, Peak GPU %, Timer Jitter (ms), and Disk Queue Wait (ms), paired with a smooth Chart.js stream.
- **Persistent GPU Pipe:** Keeps a single hidden PowerShell session alive via stdin/stdout (`PersistentGPUWorker`) to poll Windows GPU Engine LUID counters without repeatedly spawning `powershell.exe`.
- **Grouped Culprit Processes + One-Click Actions:** Aggregates multi-process apps (such as `brave.exe` or `chrome.exe`) into a single row showing instance count, combined CPU %, and RAM MB, with **Low Prio**, **Folder**, and **Kill** buttons directly in the **Spikes & Culprits** tab.
- **Live Settings & GPU Label Mapper:** Customize CPU, RAM, GPU, Jitter, Disk Wait thresholds, and sampling interval with sliders, and rename detected GPU LUIDs directly in the GUI. Settings persist to `lag_hunter_config.json`.
- **Session History:** Automatically saves session snapshots to `sessions/` as JSON so you can compare past runs (samples, spike counts, peak CPU/GPU/jitter) inside the **Session History** tab.
- **One-Click Exports:** Generate a standalone Chart.js diagnostic report (`lag_report.html`) or export raw telemetry (including CPU MHz and per-GPU utilization) to CSV.

## Requirements (Running from Source)

- **Windows 10 / 11** with Microsoft Edge WebView2 runtime (preinstalled on Windows 11)
- **Python 3.11+**
- Python packages: `psutil`, `pywebview`

## Installation & Usage (from Source)

```bash
git clone [https://github.com/syedfaizan52/lag-hunter-pro.git](https://github.com/syedfaizan52/lag-hunter-pro.git)
cd lag-hunter-pro
py -3.11 -m pip install psutil pywebview
py -3.11 lag_hunter_v3.py
Wait a few seconds for the top bar to switch from Scanning hardware... to your detected CPU, RAM, and GPU adapter count.

Open Settings & GPU Labels to adjust alert thresholds or rename GPU LUIDs, then click Save All Settings.

Click Start Recording, use your PC normally until lag occurs, and check Spikes & Culprits to act on or inspect the top apps.

Click Stop Recording to save the session (and auto-open lag_report.html if enabled).

Build Your Own .exe
Bash
py -3.11 -m pip install pyinstaller
py -3.11 -m PyInstaller --noconsole --onefile --name "LagHunterPro" lag_hunter_v3.py
The executable will be created at dist\LagHunterPro.exe.

License
This project is licensed under the MIT License — see the LICENSE file for details.
