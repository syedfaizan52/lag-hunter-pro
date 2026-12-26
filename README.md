# 🎯 Lag Hunter Pro

**Dynamic PC Lag & Culprit Process Monitor (GUI Edition)** — A lightweight, dark-mode Windows desktop utility built in Python that monitors hidden performance bottlenecks in real time and pinpoints the exact processes causing stutters, frame drops, or UI freezes.

No code editing required. Customize alert thresholds, sampling rates, and GPU adapter names directly from the graphical interface.

---

## ✨ Features

- **Automatic Hardware Detection:** Dynamically scans and displays your CPU, RAM capacity & speed, storage drives (NVMe / SATA HDD), and all GPU adapters.
- **Multi-GPU Adapter Tracking:** Separately monitors every active Windows GPU Engine LUID (ideal for dual-GPU laptops like AMD Vega + Radeon RX or Intel + NVIDIA).
- **Live Telemetry Dashboard:** Real-time KPI cards (CPU, RAM, Peak GPU, Timer Jitter, Disk Wait) and a smooth scrolling canvas chart.
- **Culprit Process Logging:** Automatically flags CPU spikes, RAM pressure, GPU saturation, disk queue stalls, and scheduler/DPC timer jitter—recording the exact top `.exe` processes active during each lag event.
- **Customizable GUI Settings:** Adjust all alert thresholds and sampling intervals with sliders, rename GPU LUIDs to friendly names, and persist settings automatically to `lag_hunter_config.json`.
- **One-Click Reports & Exports:**
  - **HTML Report (`lag_report.html`):** Interactive dark-mode Chart.js report with system specs, automated root-cause diagnosis, and flagged spike table.
  - **CSV Export:** Save raw telemetry samples for spreadsheet analysis or comparing runs over time.

---

## 📋 Requirements

- **OS:** Windows 10 or Windows 11
- **Python:** Python 3.8+
- **Dependency:** `psutil`

```bash
pip install psutil
```

*(Note: If you have multiple Python versions installed, use `py -3.11 -m pip install psutil`.)*

---

## 🚀 Quick Start

1. Clone this repository:
   ```bash
   git clone https://github.com/syedfaizan52/lag-hunter-pro.git
   cd lag-hunter-pro
   ```

2. Install the dependency:
   ```bash
   pip install psutil
   ```

3. Run the application:
   ```bash
   python lag_hunter_pro.py
   ```
   *(Tip: Run as Administrator if Windows GPU engine counters return empty. If you have multiple Python versions, run `py -3.11 lag_hunter_pro.py`.)*

---

## 🖥️ How to Use

1. **LIVE MONITOR tab:** Click **▶ START RECORDING** and use your PC normally (browsing, video playback, gaming, etc.).
2. **SPIKES & CULPRITS tab:** Review every flagged event with its timestamp, trigger reason, metrics, and top culprit processes.
3. **SETTINGS & GPU LABELS tab:** Tune alert thresholds with sliders, raise or lower the sampling interval (e.g., `2.0s` for lower overhead), or give custom friendly names to detected GPU LUIDs. Click **💾 SAVE ALL SETTINGS** to apply immediately.
4. **Stop & Export:** Click **⏹ STOP RECORDING** to automatically generate and open `lag_report.html`, or click **💾 CSV** to export raw logs.

---

## 📁 Project Structure

```text
lag-hunter-pro/
├── lag_hunter_pro.py        # Main GUI application
├── lag_hunter_config.json   # Auto-generated user settings (ignored by git)
├── lag_report.html          # Generated interactive HTML report (ignored by git)
├── .gitignore
└── README.md
```

---

## 🛠️ Roadmap

- [ ] Per-GPU dedicated VRAM tracking
- [ ] System tray minimization mode
- [ ] Standalone `.exe` release build via PyInstaller

---

## 📄 License

This project is open source and available under the [MIT License](LICENSE).