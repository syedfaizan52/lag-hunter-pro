"""
LAG HUNTER PRO // Dynamic Hardware & Culprit Monitor (GUI Edition)
Zero code editing required. Customize thresholds, GPU labels, sampling rate,
and export reports directly from the graphical interface.
"""

import os
import sys
import json
import time
import csv
import datetime
import platform
import statistics
import subprocess
import threading
import webbrowser
from collections import Counter, deque

import tkinter as tk
from tkinter import ttk, messagebox, filedialog

try:
    import psutil
except ImportError:
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror(
        "Missing Dependency",
        "psutil is required.\n\nRun in PowerShell:\npy -3.11 -m pip install psutil"
    )
    sys.exit(1)

CONFIG_FILE = "lag_hunter_config.json"

DEFAULT_CONFIG = {
    "cpu_threshold": 50.0,
    "ram_threshold": 85.0,
    "gpu_threshold": 30.0,
    "jitter_threshold": 15.0,
    "disk_threshold": 250.0,
    "sample_interval": 1.0,
    "gpu_labels": {},
    "auto_open_report": True,
}


def load_config():
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            cfg = DEFAULT_CONFIG.copy()
            cfg.update(data)
            return cfg
        except Exception:
            pass
    return DEFAULT_CONFIG.copy()


def save_config(cfg):
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass


def run_ps(command, timeout=8):
    try:
        startupinfo = None
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        return subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", command],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            startupinfo=startupinfo,
        ).strip()
    except Exception:
        return ""


def get_system_specs():
    specs = {
        "os": f"{platform.system()} {platform.release()}",
        "cpu": run_ps("(Get-CimInstance Win32_Processor | Select-Object -First 1 -ExpandProperty Name)") or platform.processor(),
        "ram_gb": round(psutil.virtual_memory().total / (1024 ** 3), 1),
        "ram_speed": run_ps("(Get-CimInstance Win32_PhysicalMemory | Select-Object -First 1 -ExpandProperty Speed)") or "N/A",
        "disks": [],
        "gpus": [],
    }

    disk_out = run_ps(
        "Get-CimInstance Win32_DiskDrive | Sort-Object Index | ForEach-Object { \"$($_.Index)|$($_.Model)|$($_.MediaType)\" }"
    )
    for line in disk_out.splitlines():
        parts = line.split("|")
        if len(parts) >= 2:
            idx, model = parts[0].strip(), parts[1].strip()
            media = parts[2].strip() if len(parts) > 2 else ""
            specs["disks"].append(f"Disk {idx}: {model} ({media})")

    gpu_out = run_ps(
        "Get-CimInstance Win32_VideoController | ForEach-Object { \"$($_.Name)\" }"
    )
    for line in gpu_out.splitlines():
        if line.strip():
            specs["gpus"].append(line.strip())

    return specs


def detect_gpu_luids(gpu_names, saved_labels):
    ps_script = r"""
$samples = (Get-Counter '\GPU Engine(*)\Utilization Percentage' -ErrorAction SilentlyContinue).CounterSamples
$luids = $samples | ForEach-Object {
    if ($_.InstanceName -match '(luid_0x[0-9a-fA-F]+_0x[0-9a-fA-F]+)') { $matches[1] }
} | Sort-Object -Unique
$luids -join ','
"""
    out = run_ps(ps_script, timeout=8)
    luids = [x.strip() for x in out.split(",") if x.strip()]

    luid_map = {}
    for i, luid in enumerate(luids):
        short_id = luid.split("_")[-1]
        if luid in saved_labels and saved_labels[luid].strip():
            label = saved_labels[luid].strip()
        elif i < len(gpu_names):
            label = f"{gpu_names[i]} ({short_id})"
        else:
            label = f"GPU Adapter {i} ({short_id})"
        luid_map[luid] = label
    return luid_map


def get_per_disk_stats(prev_disks, elapsed):
    cur_disks = psutil.disk_io_counters(perdisk=True)
    stats = {}
    for name, cur in cur_disks.items():
        if name in prev_disks:
            prev = prev_disks[name]
            mb_s = ((cur.read_bytes - prev.read_bytes) + (cur.write_bytes - prev.write_bytes)) / (1024 * 1024) / max(elapsed, 0.001)
            busy_ms = (cur.read_time - prev.read_time) + (cur.write_time - prev.write_time)
            stats[name] = {"mb_s": round(mb_s, 1), "busy_ms": round(busy_ms, 1)}
    return cur_disks, stats


def get_top_processes(limit=5):
    procs = []
    num_cpus = psutil.cpu_count() or 1
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
        try:
            info = p.info
            name = info["name"] or "unknown"
            if name.lower() in ("system idle process", "idle"):
                continue
            raw_cpu = info["cpu_percent"] or 0.0
            norm_cpu = round(raw_cpu / num_cpus, 1)
            ram_mb = round((info["memory_info"].rss / (1024 * 1024)), 1) if info.get("memory_info") else 0.0
            procs.append({"name": name, "cpu": norm_cpu, "ram_mb": ram_mb})
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    procs.sort(key=lambda x: (x["cpu"], x["ram_mb"]), reverse=True)
    return procs[:limit]


def diagnose(samples, events, gpu_labels, cfg):
    findings = []
    if not samples:
        return ["No telemetry recorded yet."]

    max_cpu = max(s["cpu_pct"] for s in samples)
    high_cpu = sum(1 for s in samples if s["cpu_pct"] >= cfg["cpu_threshold"])
    max_ram = max(s["ram_pct"] for s in samples)
    max_jitter = max(s["jitter_ms"] for s in samples)
    avg_jitter = statistics.mean(s["jitter_ms"] for s in samples)
    max_disk = max(s["max_disk_busy_ms"] for s in samples)

    if high_cpu > 0:
        findings.append(
            f"CPU SPIKE DETECTED: Peak {max_cpu:.1f}% (>= {cfg['cpu_threshold']}% for {high_cpu} sample(s))."
        )
    if max_ram >= cfg["ram_threshold"]:
        findings.append(
            f"HIGH MEMORY PRESSURE: RAM reached {max_ram:.1f}% (>= {cfg['ram_threshold']}%)."
        )
    if max_jitter > cfg["jitter_threshold"] or avg_jitter > max(10.0, cfg["jitter_threshold"] * 0.6):
        findings.append(
            f"SCHEDULER / DPC STALL: Timer jitter peaked at {max_jitter:.1f} ms (avg {avg_jitter:.1f} ms)."
        )
    if max_disk > cfg["disk_threshold"]:
        findings.append(
            f"DISK QUEUE STALL: A drive reached {max_disk:.0f} ms response wait time (>= {cfg['disk_threshold']} ms)."
        )

    for label in gpu_labels:
        peak_gpu = max(s["gpus"].get(label, 0.0) for s in samples)
        if peak_gpu >= cfg["gpu_threshold"]:
            findings.append(f"GPU SPIKE ({label}): Peak utilization reached {peak_gpu:.1f}%.")

    if not findings:
        findings.append("No bottleneck crossed your configured alert thresholds during this session.")

    if events:
        culprits = Counter()
        for e in events:
            for p in e["top_procs"][:3]:
                culprits[p["name"]] += 1
        top_list = ", ".join(f"{name} ({cnt}x)" for name, cnt in culprits.most_common(5))
        findings.append(f"TOP CULPRIT PROCESSES DURING SPIKES: {top_list}")

    return findings


def generate_html_report(specs, samples, events, findings, gpu_labels, out_path="lag_report.html"):
    labels = [s["time"] for s in samples]
    cpu = [s["cpu_pct"] for s in samples]
    ram = [s["ram_pct"] for s in samples]
    jitter = [s["jitter_ms"] for s in samples]
    disk_busy = [s["max_disk_busy_ms"] for s in samples]

    gpu_colors = ["#22c55e", "#a855f7", "#f59e0b", "#ec4899", "#38bdf8"]
    gpu_datasets = []
    for idx, label in enumerate(gpu_labels):
        gpu_datasets.append({
            "label": label,
            "data": [s["gpus"].get(label, 0.0) for s in samples],
            "borderColor": gpu_colors[idx % len(gpu_colors)],
            "tension": 0.25,
            "pointRadius": 0,
        })

    findings_html = "".join(f"<div class='finding'>{f}</div>" for f in findings)
    disks_html = "<br>".join(specs["disks"]) if specs["disks"] else "N/A"
    gpus_html = "<br>".join(gpu_labels) if gpu_labels else "N/A"

    row_list = []
    for e in events:
        top_text = ", ".join(f"{p['name']} ({p['cpu']}%)" for p in e["top_procs"][:3])
        row_list.append(
            f"<tr><td>{e['time']}</td><td>{e['reason']}</td>"
            f"<td>{e['cpu_pct']}%</td><td>{e['ram_pct']}%</td>"
            f"<td>{e['jitter_ms']} ms</td><td>{top_text}</td></tr>"
        )
    events_rows = "".join(row_list) or "<tr><td colspan='6'>No lag spikes exceeded threshold during capture.</td></tr>"

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>LAG HUNTER PRO // Diagnostic Report</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<style>
  body {{ margin: 0; font-family: 'Segoe UI', system-ui, sans-serif; background: #070b14; color: #e2e8f0; padding: 24px; }}
  .header {{ border: 1px solid rgba(0, 240, 255, 0.35); background: rgba(15,23,42,0.92); border-radius: 12px; padding: 20px 24px; margin-bottom: 18px; }}
  h1 {{ margin: 0 0 6px; color: #00f0ff; font-size: 21px; }}
  .sub {{ color: #94a3b8; font-size: 13px; }}
  .specs {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin-top: 12px; font-size: 12px; color: #cbd5e1; }}
  .spec-box {{ background: rgba(2,6,23,0.6); border: 1px solid rgba(148,163,184,0.18); border-radius: 8px; padding: 10px 12px; }}
  .spec-box strong {{ color: #38bdf8; display: block; margin-bottom: 4px; }}
  .card {{ background: rgba(15, 23, 42, 0.78); border: 1px solid rgba(148, 163, 184, 0.2); border-radius: 12px; padding: 18px; margin-bottom: 18px; }}
  h2 {{ margin: 0 0 12px; font-size: 14px; color: #38bdf8; text-transform: uppercase; letter-spacing: 0.8px; }}
  .finding {{ padding: 12px 14px; margin-bottom: 8px; border-radius: 8px; background: rgba(0, 240, 255, 0.07); border-left: 3px solid #00f0ff; font-size: 14px; line-height: 1.5; }}
  .grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 18px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid rgba(148,163,184,0.15); }}
  th {{ color: #00f0ff; }}
  @media (max-width: 900px) {{ .grid {{ grid-template-columns: 1fr; }} }}
</style>
</head>
<body>
  <div class="header">
    <h1>LAG HUNTER PRO // SYSTEM DIAGNOSTIC REPORT</h1>
    <div class="sub">Generated: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | Samples: {len(samples)} | Flagged Events: {len(events)}</div>
    <div class="specs">
      <div class="spec-box"><strong>CPU</strong>{specs['cpu']}</div>
      <div class="spec-box"><strong>RAM</strong>{specs['ram_gb']} GB ({specs['ram_speed']} MHz)</div>
      <div class="spec-box"><strong>GPUs</strong>{gpus_html}</div>
      <div class="spec-box"><strong>Disks</strong>{disks_html}</div>
    </div>
  </div>
  <div class="card"><h2>Root Cause Diagnosis</h2>{findings_html}</div>
  <div class="grid">
    <div class="card"><h2>CPU % & RAM %</h2><canvas id="sysChart"></canvas></div>
    <div class="card"><h2>All GPU Adapters (%)</h2><canvas id="gpuChart"></canvas></div>
    <div class="card"><h2>Scheduler / DPC Jitter (ms)</h2><canvas id="jitterChart"></canvas></div>
    <div class="card"><h2>Peak Disk Queue Wait (ms)</h2><canvas id="diskChart"></canvas></div>
  </div>
  <div class="card">
    <h2>Flagged Lag & Culprit Process Events</h2>
    <table>
      <thead><tr><th>Time</th><th>Trigger</th><th>CPU</th><th>RAM</th><th>Jitter</th><th>Top Culprit Processes</th></tr></thead>
      <tbody>{events_rows}</tbody>
    </table>
  </div>
<script>
const labels = {json.dumps(labels)};
const baseOpts = {{
  responsive: true,
  plugins: {{ legend: {{ labels: {{ color: '#cbd5e1' }} }} }},
  scales: {{
    x: {{ ticks: {{ color: '#64748b', maxTicksLimit: 8 }}, grid: {{ color: 'rgba(148,163,184,0.08)' }} }},
    y: {{ ticks: {{ color: '#94a3b8' }}, grid: {{ color: 'rgba(148,163,184,0.08)' }} }}
  }}
}};
new Chart(document.getElementById('sysChart'), {{
  type: 'line',
  data: {{
    labels,
    datasets: [
      {{ label: 'CPU %', data: {json.dumps(cpu)}, borderColor: '#00f0ff', tension: 0.25, pointRadius: 0 }},
      {{ label: 'RAM %', data: {json.dumps(ram)}, borderColor: '#818cf8', tension: 0.25, pointRadius: 0 }}
    ]
  }},
  options: baseOpts
}});
new Chart(document.getElementById('gpuChart'), {{
  type: 'line',
  data: {{ labels, datasets: {json.dumps(gpu_datasets)} }},
  options: baseOpts
}});
new Chart(document.getElementById('jitterChart'), {{
  type: 'line',
  data: {{ labels, datasets: [{{ label: 'Jitter (ms)', data: {json.dumps(jitter)}, borderColor: '#f43f5e', tension: 0.25, pointRadius: 0 }}] }},
  options: baseOpts
}});
new Chart(document.getElementById('diskChart'), {{
  type: 'line',
  data: {{ labels, datasets: [{{ label: 'Max Disk Wait (ms)', data: {json.dumps(disk_busy)}, borderColor: '#f59e0b', tension: 0.25, pointRadius: 0 }}] }},
  options: baseOpts
}});
</script>
</body>
</html>"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    return os.path.abspath(out_path)


class LagHunterGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("LAG HUNTER PRO // Dynamic PC Lag & Culprit Monitor")
        self.root.geometry("1120x740")
        self.root.minsize(960, 640)
        self.root.configure(bg="#070b14")

        self.cfg = load_config()
        self.specs = {"os": "", "cpu": "Detecting...", "ram_gb": 0, "ram_speed": "", "disks": [], "gpus": []}
        self.luid_map = {}
        self.gpu_labels = []
        self.gpu_lock = threading.Lock()
        self.latest_gpus = {}

        self.recording = False
        self.stop_threads = threading.Event()
        self.samples = []
        self.events = []

        self.hist_len = 60
        self.hist_cpu = deque([0.0] * self.hist_len, maxlen=self.hist_len)
        self.hist_ram = deque([0.0] * self.hist_len, maxlen=self.hist_len)
        self.hist_jit = deque([0.0] * self.hist_len, maxlen=self.hist_len)
        self.hist_gpu = deque([0.0] * self.hist_len, maxlen=self.hist_len)

        self._setup_style()
        self._build_ui()
        threading.Thread(target=self._init_hardware, daemon=True).start()

    def _setup_style(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TNotebook", background="#070b14", borderwidth=0)
        style.configure("TNotebook.Tab", background="#0f172a", foreground="#94a3b8", padding=(14, 8), font=("Segoe UI", 9, "bold"))
        style.map("TNotebook.Tab", background=[("selected", "#1e293b")], foreground=[("selected", "#00f0ff")])
        style.configure("Treeview", background="#0f172a", foreground="#e2e8f0", fieldbackground="#0f172a", rowheight=26, font=("Segoe UI", 9))
        style.configure("Treeview.Heading", background="#1e293b", foreground="#00f0ff", font=("Segoe UI", 9, "bold"))
        style.map("Treeview", background=[("selected", "#0284c7")])

    def _build_ui(self):
        # Top Header
        header = tk.Frame(self.root, bg="#0f172a", highlightbackground="#00f0ff", highlightthickness=1)
        header.pack(fill="x", padx=14, pady=(12, 8))

        left = tk.Frame(header, bg="#0f172a")
        left.pack(side="left", padx=14, pady=10)
        tk.Label(left, text="LAG HUNTER PRO", font=("Segoe UI", 16, "bold"), fg="#00f0ff", bg="#0f172a").pack(anchor="w")
        self.lbl_specs = tk.Label(left, text="Scanning hardware...", font=("Segoe UI", 9), fg="#94a3b8", bg="#0f172a")
        self.lbl_specs.pack(anchor="w")

        right = tk.Frame(header, bg="#0f172a")
        right.pack(side="right", padx=14, pady=10)

        self.btn_toggle = tk.Button(
            right, text="▶ START RECORDING", font=("Segoe UI", 9, "bold"),
            bg="#0891b2", fg="white", activebackground="#06b6d4", relief="flat",
            padx=14, pady=7, command=self.toggle_recording, cursor="hand2"
        )
        self.btn_toggle.pack(side="left", padx=4)

        self.btn_report = tk.Button(
            right, text="📊 HTML REPORT", font=("Segoe UI", 9, "bold"),
            bg="#1e293b", fg="#00f0ff", activebackground="#334155", relief="flat",
            padx=12, pady=7, command=self.export_html, cursor="hand2"
        )
        self.btn_report.pack(side="left", padx=4)

        self.btn_csv = tk.Button(
            right, text="💾 CSV", font=("Segoe UI", 9, "bold"),
            bg="#1e293b", fg="#cbd5e1", activebackground="#334155", relief="flat",
            padx=12, pady=7, command=self.export_csv, cursor="hand2"
        )
        self.btn_csv.pack(side="left", padx=4)

        # Tabs
        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill="both", expand=True, padx=14, pady=(0, 10))

        self.tab_dash = tk.Frame(self.nb, bg="#070b14")
        self.tab_events = tk.Frame(self.nb, bg="#070b14")
        self.tab_settings = tk.Frame(self.nb, bg="#070b14")

        self.nb.add(self.tab_dash, text="  LIVE MONITOR  ")
        self.nb.add(self.tab_events, text="  SPIKES & CULPRITS  ")
        self.nb.add(self.tab_settings, text="  SETTINGS & GPU LABELS  ")

        self._build_dashboard_tab()
        self._build_events_tab()
        self._build_settings_tab()

        # Status bar
        self.lbl_status = tk.Label(
            self.root, text="Ready. Click START RECORDING to monitor.", anchor="w",
            bg="#0f172a", fg="#94a3b8", font=("Segoe UI", 9), padx=12, pady=5
        )
        self.lbl_status.pack(fill="x", side="bottom")

    def _build_dashboard_tab(self):
        cards = tk.Frame(self.tab_dash, bg="#070b14")
        cards.pack(fill="x", pady=10)

        self.kpi_cpu = self._make_kpi(cards, "CPU", "0.0%", "#00f0ff")
        self.kpi_ram = self._make_kpi(cards, "RAM", "0.0%", "#818cf8")
        self.kpi_gpu = self._make_kpi(cards, "PEAK GPU", "0.0%", "#22c55e")
        self.kpi_jit = self._make_kpi(cards, "JITTER", "0.0 ms", "#f43f5e")
        self.kpi_dsk = self._make_kpi(cards, "DISK WAIT", "0 ms", "#f59e0b")

        # Live Canvas Charts
        chart_frame = tk.Frame(self.tab_dash, bg="#0f172a", highlightbackground="#1e293b", highlightthickness=1)
        chart_frame.pack(fill="both", expand=True, pady=(4, 8))
        tk.Label(
            chart_frame, text="LIVE TELEMETRY  (Cyan: CPU%  |  Green: Peak GPU%  |  Purple: RAM%  |  Red: Jitter ms)",
            bg="#0f172a", fg="#94a3b8", font=("Segoe UI", 9, "bold")
        ).pack(anchor="w", padx=12, pady=(8, 2))
        self.canvas = tk.Canvas(chart_frame, bg="#070b14", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, padx=10, pady=(2, 10))
        self.canvas.bind("<Configure>", lambda e: self._draw_charts())

        # Per-GPU breakdown bar
        self.gpu_bar = tk.Label(
            self.tab_dash, text="Detected GPUs will appear here...", anchor="w",
            bg="#0f172a", fg="#cbd5e1", font=("Consolas", 9), padx=12, pady=8
        )
        self.gpu_bar.pack(fill="x", pady=(0, 4))

    def _make_kpi(self, parent, title, value, color):
        f = tk.Frame(parent, bg="#0f172a", highlightbackground="#1e293b", highlightthickness=1)
        f.pack(side="left", fill="x", expand=True, padx=4)
        tk.Label(f, text=title, bg="#0f172a", fg="#94a3b8", font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=12, pady=(8, 0))
        lbl = tk.Label(f, text=value, bg="#0f172a", fg=color, font=("Segoe UI", 20, "bold"))
        lbl.pack(anchor="w", padx=12, pady=(0, 8))
        return lbl

    def _build_events_tab(self):
        top = tk.Frame(self.tab_events, bg="#070b14")
        top.pack(fill="x", pady=8)
        self.lbl_event_count = tk.Label(top, text="Flagged Lag Events: 0", bg="#070b14", fg="#00f0ff", font=("Segoe UI", 10, "bold"))
        self.lbl_event_count.pack(side="left")
        tk.Button(
            top, text="CLEAR EVENTS", bg="#1e293b", fg="#f87171", relief="flat",
            font=("Segoe UI", 8, "bold"), padx=10, pady=4, command=self.clear_events
        ).pack(side="right")

        cols = ("time", "trigger", "cpu", "ram", "jitter", "disk", "culprits")
        self.tree = ttk.Treeview(self.tab_events, columns=cols, show="headings")
        headers = {
            "time": ("Time", 80),
            "trigger": ("Trigger", 180),
            "cpu": ("CPU %", 70),
            "ram": ("RAM %", 70),
            "jitter": ("Jitter", 80),
            "disk": ("Disk Wait", 85),
            "culprits": ("Top Culprit Processes", 420),
        }
        for k, (txt, w) in headers.items():
            self.tree.heading(k, text=txt)
            self.tree.column(k, width=w, anchor="w")

        vsb = ttk.Scrollbar(self.tab_events, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

    def _build_settings_tab(self):
        container = tk.Frame(self.tab_settings, bg="#070b14")
        container.pack(fill="both", expand=True, padx=10, pady=10)

        # Alert Thresholds
        left = tk.LabelFrame(container, text=" Alert Thresholds & Timing ", bg="#0f172a", fg="#00f0ff", font=("Segoe UI", 9, "bold"))
        left.pack(side="left", fill="both", expand=True, padx=(0, 8), pady=4)

        self.var_cpu = tk.DoubleVar(value=self.cfg["cpu_threshold"])
        self.var_ram = tk.DoubleVar(value=self.cfg["ram_threshold"])
        self.var_gpu = tk.DoubleVar(value=self.cfg["gpu_threshold"])
        self.var_jit = tk.DoubleVar(value=self.cfg["jitter_threshold"])
        self.var_dsk = tk.DoubleVar(value=self.cfg["disk_threshold"])
        self.var_int = tk.DoubleVar(value=self.cfg["sample_interval"])
        self.var_auto_open = tk.BooleanVar(value=self.cfg["auto_open_report"])

        self._make_slider(left, "CPU Spike Alert (%)", self.var_cpu, 20, 99, 1)
        self._make_slider(left, "RAM Pressure Alert (%)", self.var_ram, 40, 99, 1)
        self._make_slider(left, "GPU Spike Alert (%)", self.var_gpu, 15, 99, 1)
        self._make_slider(left, "Timer Jitter / Stall Alert (ms)", self.var_jit, 5, 150, 1)
        self._make_slider(left, "Disk Queue Wait Alert (ms)", self.var_dsk, 50, 1000, 10)
        self._make_slider(left, "Sampling Interval (seconds)", self.var_int, 0.5, 5.0, 0.5)

        tk.Checkbutton(
            left, text="Auto-open HTML report when stopping recording",
            variable=self.var_auto_open, bg="#0f172a", fg="#cbd5e1",
            selectcolor="#1e293b", activebackground="#0f172a", font=("Segoe UI", 9)
        ).pack(anchor="w", padx=12, pady=8)

        # Custom GPU Label Mapper
        right = tk.LabelFrame(container, text=" Custom GPU Adapter Names (Saved Automatically) ", bg="#0f172a", fg="#00f0ff", font=("Segoe UI", 9, "bold"))
        right.pack(side="right", fill="both", expand=True, padx=(8, 0), pady=4)
        self.gpu_entries = {}
        self.gpu_entries_frame = tk.Frame(right, bg="#0f172a")
        self.gpu_entries_frame.pack(fill="both", expand=True, padx=10, pady=10)
        tk.Label(self.gpu_entries_frame, text="Detecting GPU LUIDs...", bg="#0f172a", fg="#94a3b8").pack(anchor="w")

        tk.Button(
            right, text="💾 SAVE ALL SETTINGS", font=("Segoe UI", 9, "bold"),
            bg="#0891b2", fg="white", relief="flat", padx=14, pady=8,
            command=self.save_settings_from_ui, cursor="hand2"
        ).pack(pady=10)

    def _make_slider(self, parent, label, var, frm, to, res):
        row = tk.Frame(parent, bg="#0f172a")
        row.pack(fill="x", padx=12, pady=4)
        tk.Label(row, text=label, bg="#0f172a", fg="#cbd5e1", font=("Segoe UI", 9), width=26, anchor="w").pack(side="left")
        scale = tk.Scale(
            row, variable=var, from_=frm, to=to, resolution=res, orient="horizontal",
            bg="#0f172a", fg="#00f0ff", troughcolor="#1e293b", highlightthickness=0, length=180
        )
        scale.pack(side="left", fill="x", expand=True)

    def _init_hardware(self):
        specs = get_system_specs()
        luid_map = detect_gpu_luids(specs["gpus"], self.cfg.get("gpu_labels", {}))
        self.root.after(0, lambda: self._apply_hardware(specs, luid_map))

    def _apply_hardware(self, specs, luid_map):
        self.specs = specs
        self.luid_map = luid_map
        self.gpu_labels = list(luid_map.values())
        with self.gpu_lock:
            self.latest_gpus = {lbl: 0.0 for lbl in self.gpu_labels}

        self.lbl_specs.config(text=f"{specs['cpu']}  |  {specs['ram_gb']} GB RAM ({specs['ram_speed']} MHz)  |  {len(self.gpu_labels)} GPU LUID(s)")

        for w in self.gpu_entries_frame.winfo_children():
            w.destroy()
        self.gpu_entries = {}
        if not luid_map:
            tk.Label(self.gpu_entries_frame, text="No GPU Engine counters returned (try Run as Admin).", bg="#0f172a", fg="#f87171").pack(anchor="w")
        else:
            for luid, label in luid_map.items():
                f = tk.Frame(self.gpu_entries_frame, bg="#0f172a")
                f.pack(fill="x", pady=5)
                tk.Label(f, text=f"{luid.split('_')[-1]}:", bg="#0f172a", fg="#38bdf8", font=("Consolas", 9), width=12, anchor="w").pack(side="left")
                e = tk.Entry(f, bg="#1e293b", fg="#f8fafc", insertbackground="#00f0ff", relief="flat", font=("Segoe UI", 9))
                e.insert(0, label)
                e.pack(side="left", fill="x", expand=True, ipady=4, padx=4)
                self.gpu_entries[luid] = e

        self.gpu_bar.config(text="GPUs: " + "  |  ".join(self.gpu_labels) if self.gpu_labels else "GPUs: None detected")
        self.lbl_status.config(text="Hardware detected. Ready to record.")

    def save_settings_from_ui(self):
        self.cfg["cpu_threshold"] = round(float(self.var_cpu.get()), 1)
        self.cfg["ram_threshold"] = round(float(self.var_ram.get()), 1)
        self.cfg["gpu_threshold"] = round(float(self.var_gpu.get()), 1)
        self.cfg["jitter_threshold"] = round(float(self.var_jit.get()), 1)
        self.cfg["disk_threshold"] = round(float(self.var_dsk.get()), 1)
        self.cfg["sample_interval"] = round(float(self.var_int.get()), 2)
        self.cfg["auto_open_report"] = bool(self.var_auto_open.get())

        new_gpu_labels = {}
        new_map = {}
        for luid, entry in self.gpu_entries.items():
            val = entry.get().strip() or luid
            new_gpu_labels[luid] = val
            new_map[luid] = val
        if new_map:
            self.cfg["gpu_labels"] = new_gpu_labels
            self.luid_map = new_map
            self.gpu_labels = list(new_map.values())

        save_config(self.cfg)
        self.lbl_status.config(text=f"Settings saved to {CONFIG_FILE}")
        messagebox.showinfo("Saved", "All thresholds and GPU labels have been saved and applied live.")

    def clear_events(self):
        self.events.clear()
        for row in self.tree.get_children():
            self.tree.delete(row)
        self.lbl_event_count.config(text="Flagged Lag Events: 0")

    def toggle_recording(self):
        if not self.recording:
            self.recording = True
            self.stop_threads.clear()
            self.samples.clear()
            self.clear_events()
            self.btn_toggle.config(text="⏹ STOP RECORDING", bg="#dc2626", activebackground="#ef4444")
            self.lbl_status.config(text="Recording live telemetry... Use your browser/VLC normally.")
            threading.Thread(target=self._gpu_worker, daemon=True).start()
            threading.Thread(target=self._monitor_worker, daemon=True).start()
        else:
            self.recording = False
            self.stop_threads.set()
            self.btn_toggle.config(text="▶ START RECORDING", bg="#0891b2", activebackground="#06b6d4")
            self.lbl_status.config(text=f"Stopped. Captured {len(self.samples)} samples and {len(self.events)} flagged events.")
            if self.cfg.get("auto_open_report") and self.samples:
                self.export_html()

    def _gpu_worker(self):
        ps_script = r"""
$samples = (Get-Counter '\GPU Engine(*)\Utilization Percentage' -ErrorAction SilentlyContinue).CounterSamples
$byLuid = @{}
foreach ($s in $samples) {
    if ($s.InstanceName -match '(luid_0x[0-9a-fA-F]+_0x[0-9a-fA-F]+)') {
        $id = $matches[1]
        $val = [double]$s.CookedValue
        if (-not $byLuid.ContainsKey($id) -or $val -gt $byLuid[$id]) {
            $byLuid[$id] = $val
        }
    }
}
$byLuid.GetEnumerator() | ForEach-Object { "$($_.Key)=$([math]::Round($_.Value,1))" }
"""
        while not self.stop_threads.is_set():
            out = run_ps(ps_script, timeout=6)
            if out:
                vals = {}
                for line in out.splitlines():
                    if "=" in line:
                        k, v = line.split("=", 1)
                        try:
                            vals[k.strip()] = min(100.0, max(0.0, float(v.strip())))
                        except ValueError:
                            pass
                with self.gpu_lock:
                    for luid, label in self.luid_map.items():
                        self.latest_gpus[label] = vals.get(luid, 0.0)
            time.sleep(0.5)

    def _monitor_worker(self):
        prev_disks = psutil.disk_io_counters(perdisk=True)
        prev_time = time.perf_counter()
        psutil.cpu_percent(interval=None)
        for p in psutil.process_iter():
            try:
                p.cpu_percent(interval=None)
            except Exception:
                pass

        while not self.stop_threads.is_set():
            interval = max(0.25, float(self.cfg.get("sample_interval", 1.0)))
            t_start = time.perf_counter()
            time.sleep(interval)
            t_end = time.perf_counter()

            elapsed = t_end - prev_time
            jitter_ms = round(max(0.0, (t_end - t_start - interval) * 1000.0), 1)
            cpu_pct = round(psutil.cpu_percent(interval=None), 1)
            ram_pct = round(psutil.virtual_memory().percent, 1)

            prev_disks, disk_stats = get_per_disk_stats(prev_disks, elapsed)
            prev_time = t_end
            max_disk_busy = max((v["busy_ms"] for v in disk_stats.values()), default=0.0)

            with self.gpu_lock:
                gpu_snap = dict(self.latest_gpus)
            peak_gpu = max(gpu_snap.values(), default=0.0)

            now_str = datetime.datetime.now().strftime("%H:%M:%S")
            sample = {
                "time": now_str,
                "cpu_pct": cpu_pct,
                "ram_pct": ram_pct,
                "max_disk_busy_ms": max_disk_busy,
                "jitter_ms": jitter_ms,
                "gpus": gpu_snap,
            }
            self.samples.append(sample)

            reasons = []
            if cpu_pct >= self.cfg["cpu_threshold"]:
                reasons.append("CPU Spike")
            if ram_pct >= self.cfg["ram_threshold"]:
                reasons.append("RAM High")
            if jitter_ms > self.cfg["jitter_threshold"]:
                reasons.append("DPC/Jitter")
            if max_disk_busy > self.cfg["disk_threshold"]:
                reasons.append("Disk Stall")
            for label, val in gpu_snap.items():
                if val >= self.cfg["gpu_threshold"]:
                    short = label.split("(")[0].strip()[:14]
                    reasons.append(f"{short} Spike")

            event = None
            if reasons:
                top_procs = get_top_processes(5)
                event = {
                    "time": now_str,
                    "reason": " + ".join(reasons),
                    "cpu_pct": cpu_pct,
                    "ram_pct": ram_pct,
                    "jitter_ms": jitter_ms,
                    "disk_ms": max_disk_busy,
                    "top_procs": top_procs,
                }
                self.events.append(event)

            self.root.after(0, lambda s=sample, g=peak_gpu, ev=event: self._update_ui(s, g, ev))

    def _update_ui(self, s, peak_gpu, event):
        self.kpi_cpu.config(text=f"{s['cpu_pct']:.1f}%")
        self.kpi_ram.config(text=f"{s['ram_pct']:.1f}%")
        self.kpi_gpu.config(text=f"{peak_gpu:.1f}%")
        self.kpi_jit.config(text=f"{s['jitter_ms']:.1f} ms")
        self.kpi_dsk.config(text=f"{s['max_disk_busy_ms']:.0f} ms")

        if s["gpus"]:
            parts = [f"{lbl}: {val:.1f}%" for lbl, val in s["gpus"].items()]
            self.gpu_bar.config(text="  |  ".join(parts))

        self.hist_cpu.append(s["cpu_pct"])
        self.hist_ram.append(s["ram_pct"])
        self.hist_jit.append(min(100.0, s["jitter_ms"]))
        self.hist_gpu.append(peak_gpu)
        self._draw_charts()

        if event:
            culprits = ", ".join(f"{p['name']} ({p['cpu']}%)" for p in event["top_procs"][:3])
            self.tree.insert(
                "", 0,
                values=(
                    event["time"], event["reason"], f"{event['cpu_pct']}%",
                    f"{event['ram_pct']}%", f"{event['jitter_ms']} ms",
                    f"{event['disk_ms']:.0f} ms", culprits
                )
            )
            self.lbl_event_count.config(text=f"Flagged Lag Events: {len(self.events)}")

    def _draw_charts(self):
        c = self.canvas
        c.delete("all")
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 50 or h < 50:
            return

        for pct in (25, 50, 75):
            y = h - (pct / 100.0) * (h - 20) - 10
            c.create_line(0, y, w, y, fill="#1e293b", dash=(3, 3))
            c.create_text(6, y - 8, text=f"{pct}%", fill="#475569", anchor="w", font=("Segoe UI", 8))

        def plot(data, color, width=2):
            pts = []
            n = len(data)
            if n < 2:
                return
            for i, val in enumerate(data):
                x = (i / (n - 1)) * w
                y = h - (min(100.0, max(0.0, val)) / 100.0) * (h - 20) - 10
                pts.extend([x, y])
            c.create_line(pts, fill=color, width=width, smooth=True)

        plot(self.hist_ram, "#818cf8", 2)
        plot(self.hist_gpu, "#22c55e", 2)
        plot(self.hist_jit, "#f43f5e", 2)
        plot(self.hist_cpu, "#00f0ff", 2)

    def export_html(self):
        if not self.samples:
            messagebox.showinfo("No Data", "Record some telemetry first before generating a report.")
            return
        findings = diagnose(self.samples, self.events, self.gpu_labels, self.cfg)
        path = generate_html_report(self.specs, self.samples, self.events, findings, self.gpu_labels)
        self.lbl_status.config(text=f"HTML report saved: {path}")
        webbrowser.open(f"file://{path}")

    def export_csv(self):
        if not self.samples:
            messagebox.showinfo("No Data", "No samples to export yet.")
            return
        fname = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv")],
            initialfile=f"lag_hunter_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        )
        if not fname:
            return
        with open(fname, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            headers = ["time", "cpu_pct", "ram_pct", "jitter_ms", "max_disk_busy_ms"] + self.gpu_labels
            writer.writerow(headers)
            for s in self.samples:
                row = [s["time"], s["cpu_pct"], s["ram_pct"], s["jitter_ms"], s["max_disk_busy_ms"]]
                for lbl in self.gpu_labels:
                    row.append(s["gpus"].get(lbl, 0.0))
                writer.writerow(row)
        self.lbl_status.config(text=f"CSV exported: {fname}")
        messagebox.showinfo("Exported", f"Saved {len(self.samples)} samples to:\n{fname}")


def main():
    root = tk.Tk()
    app = LagHunterGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
