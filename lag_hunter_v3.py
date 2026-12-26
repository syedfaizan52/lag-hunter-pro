"""
LAG HUNTER PRO v3.0 // Glassmorphic HUD Edition (pywebview + Chart.js)
Features:
- Persistent PowerShell pipe for near-zero GPU polling overhead
- Aggregated culprit process grouping (sums child threads like brave.exe)
- One-click Kill Process / Lower Priority / Open File Location actions
- CPU clock speed monitoring (MHz) on KPI card
- Auto-saved session history in sessions/ folder + interactive history viewer
- Export standalone Chart.js HTML report & CSV
"""

import os
import sys
import json
import time
import csv
import datetime
import platform
import subprocess
import threading
import webbrowser
from collections import Counter, defaultdict

try:
    import psutil
except ImportError:
    print("Missing psutil. Run: py -3.11 -m pip install psutil pywebview")
    sys.exit(1)

try:
    import webview
except ImportError:
    print("Missing pywebview. Run: py -3.11 -m pip install pywebview")
    sys.exit(1)

CONFIG_FILE = "lag_hunter_config.json"
SESSIONS_DIR = "sessions"
DEFAULT_CONFIG = {
    "cpu_threshold": 50.0,
    "ram_threshold": 85.0,
    "gpu_threshold": 30.0,
    "jitter_threshold": 15.0,
    "disk_threshold": 250.0,
    "sample_interval": 1.5,
    "gpu_labels": {},
    "auto_open_report": True,
    "save_sessions": True,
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
        si = None
        if os.name == "nt":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        return subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", command],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            startupinfo=si,
        ).strip()
    except Exception:
        return ""


class PersistentGPUWorker:
    """Keeps a single PowerShell process alive to eliminate spawn overhead."""

    def __init__(self, luid_map_getter, callback, stop_event):
        self.get_luid_map = luid_map_getter
        self.callback = callback
        self.stop_event = stop_event
        self.proc = None

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _spawn(self):
        si = None
        if os.name == "nt":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        ps_cmd = r"""
$ErrorActionPreference = 'SilentlyContinue'
while ($true) {
    $line = [Console]::ReadLine()
    if ($line -eq 'EXIT' -or $null -eq $line) { break }
    $samples = (Get-Counter '\GPU Engine(*)\Utilization Percentage').CounterSamples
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
    $out = ($byLuid.GetEnumerator() | ForEach-Object { "$($_.Key)=$([math]::Round($_.Value,1))" }) -join ';'
    Write-Output "GPU_DATA:$out"
}
"""
        self.proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
            startupinfo=si,
        )

    def _loop(self):
        try:
            self._spawn()
            while not self.stop_event.is_set():
                if self.proc.poll() is not None:
                    self._spawn()
                try:
                    self.proc.stdin.write("POLL\n")
                    self.proc.stdin.flush()
                    line = self.proc.stdout.readline()
                    if line and line.startswith("GPU_DATA:"):
                        raw = line.replace("GPU_DATA:", "").strip()
                        vals = {}
                        for pair in raw.split(";"):
                            if "=" in pair:
                                k, v = pair.split("=", 1)
                                try:
                                    vals[k.strip()] = min(100.0, max(0.0, float(v.strip())))
                                except ValueError:
                                    pass
                        luid_map = self.get_luid_map()
                        mapped = {label: vals.get(luid, 0.0) for luid, label in luid_map.items()}
                        self.callback(mapped)
                except Exception:
                    pass
                time.sleep(0.8)
        finally:
            self.stop()

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.write("EXIT\n")
                self.proc.stdin.flush()
                self.proc.terminate()
            except Exception:
                pass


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
        'Get-CimInstance Win32_DiskDrive | Sort-Object Index | ForEach-Object { "$($_.Index)|$($_.Model)" }'
    )
    for line in disk_out.splitlines():
        if "|" in line:
            idx, model = line.split("|", 1)
            specs["disks"].append(f"Disk {idx.strip()}: {model.strip()}")

    gpu_out = run_ps('Get-CimInstance Win32_VideoController | ForEach-Object { "$($_.Name)" }')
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
            luid_map[luid] = saved_labels[luid].strip()
        elif i < len(gpu_names):
            luid_map[luid] = f"{gpu_names[i]} ({short_id})"
        else:
            luid_map[luid] = f"GPU Adapter {i} ({short_id})"
    return luid_map


def get_per_disk_stats(prev_disks):
    cur_disks = psutil.disk_io_counters(perdisk=True)
    stats = {}
    for name, cur in cur_disks.items():
        if name in prev_disks:
            prev = prev_disks[name]
            busy_ms = (cur.read_time - prev.read_time) + (cur.write_time - prev.write_time)
            stats[name] = round(busy_ms, 1)
    return cur_disks, stats


def get_grouped_processes(limit=6):
    """Aggregates multi-process apps (like brave.exe, chrome.exe) into one total row."""
    grouped = defaultdict(lambda: {"cpu": 0.0, "ram_mb": 0.0, "count": 0, "pids": [], "exe": ""})
    num_cpus = psutil.cpu_count() or 1
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info", "exe"]):
        try:
            info = p.info
            name = info["name"] or "unknown"
            if name.lower() in ("system idle process", "idle"):
                continue
            raw_cpu = info["cpu_percent"] or 0.0
            norm_cpu = raw_cpu / num_cpus
            ram_mb = (info["memory_info"].rss / (1024 * 1024)) if info.get("memory_info") else 0.0
            g = grouped[name]
            g["cpu"] += norm_cpu
            g["ram_mb"] += ram_mb
            g["count"] += 1
            g["pids"].append(info["pid"])
            if not g["exe"] and info.get("exe"):
                g["exe"] = info["exe"]
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    result = []
    for name, d in grouped.items():
        result.append({
            "name": name,
            "cpu": round(d["cpu"], 1),
            "ram_mb": round(d["ram_mb"], 1),
            "count": d["count"],
            "pids": d["pids"],
            "exe": d["exe"],
        })
    result.sort(key=lambda x: (x["cpu"], x["ram_mb"]), reverse=True)
    return result[:limit]


class LagHunterAPI:
    def __init__(self):
        self.cfg = load_config()
        self.specs = {"os": "", "cpu": "Detecting...", "ram_gb": 0, "ram_speed": "", "disks": [], "gpus": []}
        self.luid_map = {}
        self.gpu_labels = []
        self.gpu_lock = threading.Lock()
        self.latest_gpus = {}
        self.recording = False
        self.stop_event = threading.Event()
        self.gpu_worker = None
        self.samples = []
        self.events = []
        self._window = None
        self._init_done = False

        os.makedirs(SESSIONS_DIR, exist_ok=True)
        threading.Thread(target=self._init_hardware, daemon=True).start()

    def _init_hardware(self):
        try:
            print("[INIT] Reading CPU, RAM, and disks...")
            self.specs = get_system_specs()
            print("[INIT] Scanning GPU LUIDs...")
            self.luid_map = detect_gpu_luids(self.specs["gpus"], self.cfg.get("gpu_labels", {}))
            self.gpu_labels = list(self.luid_map.values())
            with self.gpu_lock:
                self.latest_gpus = {lbl: 0.0 for lbl in self.gpu_labels}
            print(f"[INIT] Ready! Found {len(self.gpu_labels)} GPU adapter(s): {self.gpu_labels}")
        except Exception as e:
            print(f"[INIT ERROR] {e}")
            self.specs["cpu"] = f"Hardware scan fallback ({platform.processor()})"
        finally:
            self._init_done = True

    def _on_gpu_update(self, mapped):
        with self.gpu_lock:
            self.latest_gpus = mapped

    def get_bootstrap(self):
        return {
            "ready": self._init_done,
            "specs": self.specs,
            "luid_map": self.luid_map,
            "cfg": self.cfg,
            "recording": self.recording,
            "event_count": len(self.events),
            "sessions": self.list_sessions(),
        }

    def save_settings(self, new_cfg, new_luid_labels):
        self.cfg.update(new_cfg)
        if new_luid_labels:
            self.cfg["gpu_labels"] = new_luid_labels
            self.luid_map = dict(new_luid_labels)
            self.gpu_labels = list(self.luid_map.values())
            with self.gpu_lock:
                self.latest_gpus = {lbl: 0.0 for lbl in self.gpu_labels}
        save_config(self.cfg)
        return {"ok": True, "luid_map": self.luid_map}

    def toggle_recording(self):
        if not self.recording:
            self.recording = True
            self.stop_event.clear()
            self.samples.clear()
            self.events.clear()
            self.gpu_worker = PersistentGPUWorker(lambda: self.luid_map, self._on_gpu_update, self.stop_event)
            self.gpu_worker.start()
            threading.Thread(target=self._monitor_worker, daemon=True).start()
            return {"recording": True}
        else:
            self.recording = False
            self.stop_event.set()
            if self.gpu_worker:
                self.gpu_worker.stop()
            saved_session = None
            if self.cfg.get("save_sessions") and self.samples:
                saved_session = self._save_session()
            if self.cfg.get("auto_open_report") and self.samples:
                self.export_html()
            return {
                "recording": False,
                "samples": len(self.samples),
                "events": len(self.events),
                "saved_session": saved_session,
                "sessions": self.list_sessions(),
            }

    def _save_session(self):
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        fname = os.path.join(SESSIONS_DIR, f"session_{ts}.json")
        data = {
            "id": ts,
            "created": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "sample_count": len(self.samples),
            "event_count": len(self.events),
            "max_cpu": max((s["cpu_pct"] for s in self.samples), default=0.0),
            "max_gpu": max((s["peak_gpu"] for s in self.samples), default=0.0),
            "max_jitter": max((s["jitter_ms"] for s in self.samples), default=0.0),
            "samples": self.samples,
            "events": self.events,
            "gpu_labels": self.gpu_labels,
        }
        try:
            with open(fname, "w", encoding="utf-8") as f:
                json.dump(data, f)
            return ts
        except Exception:
            return None

    def list_sessions(self):
        if not os.path.exists(SESSIONS_DIR):
            return []
        items = []
        for f in sorted(os.listdir(SESSIONS_DIR), reverse=True)[:20]:
            if f.endswith(".json"):
                path = os.path.join(SESSIONS_DIR, f)
                try:
                    with open(path, "r", encoding="utf-8") as fp:
                        d = json.load(fp)
                    items.append({
                        "file": f,
                        "created": d.get("created", f),
                        "samples": d.get("sample_count", 0),
                        "events": d.get("event_count", 0),
                        "max_cpu": d.get("max_cpu", 0),
                        "max_gpu": d.get("max_gpu", 0),
                        "max_jitter": d.get("max_jitter", 0),
                    })
                except Exception:
                    continue
        return items

    def delete_session(self, filename):
        safe = os.path.basename(filename)
        path = os.path.join(SESSIONS_DIR, safe)
        if os.path.exists(path):
            try:
                os.remove(path)
            except Exception:
                pass
        return {"ok": True, "sessions": self.list_sessions()}

    def kill_process_group(self, proc_name):
        killed = 0
        for p in psutil.process_iter(["name"]):
            try:
                if (p.info["name"] or "").lower() == proc_name.lower():
                    p.terminate()
                    killed += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return {"ok": True, "msg": f"Terminated {killed} instance(s) of {proc_name}"}

    def lower_priority(self, proc_name):
        changed = 0
        for p in psutil.process_iter(["name"]):
            try:
                if (p.info["name"] or "").lower() == proc_name.lower():
                    p.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
                    changed += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return {"ok": True, "msg": f"Lowered priority for {changed} instance(s) of {proc_name}"}

    def open_file_location(self, exe_path):
        if exe_path and os.path.exists(exe_path):
            subprocess.Popen(["explorer", "/select,", exe_path])
            return {"ok": True, "msg": f"Opened folder for {os.path.basename(exe_path)}"}
        return {"ok": False, "msg": "Executable path not accessible (system process)."}

    def clear_events(self):
        self.events.clear()
        return {"ok": True}

    def _monitor_worker(self):
        prev_disks = psutil.disk_io_counters(perdisk=True)
        psutil.cpu_percent(interval=None)
        for p in psutil.process_iter():
            try:
                p.cpu_percent(interval=None)
            except Exception:
                pass

        while not self.stop_event.is_set():
            interval = max(0.5, float(self.cfg.get("sample_interval", 1.5)))
            t_start = time.perf_counter()
            time.sleep(interval)
            t_end = time.perf_counter()

            jitter_ms = round(max(0.0, (t_end - t_start - interval) * 1000.0), 1)
            cpu_pct = round(psutil.cpu_percent(interval=None), 1)
            ram_pct = round(psutil.virtual_memory().percent, 1)
            cpu_freq = psutil.cpu_freq()
            cpu_mhz = round(cpu_freq.current, 0) if cpu_freq else 0

            prev_disks, disk_stats = get_per_disk_stats(prev_disks)
            max_disk_busy = max(disk_stats.values(), default=0.0)

            with self.gpu_lock:
                gpu_snap = dict(self.latest_gpus)
            peak_gpu = max(gpu_snap.values(), default=0.0)

            now_str = datetime.datetime.now().strftime("%H:%M:%S")
            sample = {
                "time": now_str,
                "cpu_pct": cpu_pct,
                "cpu_mhz": cpu_mhz,
                "ram_pct": ram_pct,
                "max_disk_busy_ms": max_disk_busy,
                "jitter_ms": jitter_ms,
                "peak_gpu": peak_gpu,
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
                top_procs = get_grouped_processes(5)
                event = {
                    "time": now_str,
                    "reason": " + ".join(reasons),
                    "cpu_pct": cpu_pct,
                    "cpu_mhz": cpu_mhz,
                    "ram_pct": ram_pct,
                    "jitter_ms": jitter_ms,
                    "disk_ms": max_disk_busy,
                    "top_procs": top_procs,
                }
                self.events.append(event)

            if self._window:
                payload = json.dumps({"sample": sample, "event": event, "event_count": len(self.events)})
                try:
                    self._window.evaluate_js(f"window.onTelemetry && window.onTelemetry({payload})")
                except Exception:
                    pass

    def export_html(self):
        if not self.samples:
            return {"ok": False, "msg": "No telemetry recorded yet."}
        findings = []
        max_cpu = max(s["cpu_pct"] for s in self.samples)
        high_cpu = sum(1 for s in self.samples if s["cpu_pct"] >= self.cfg["cpu_threshold"])
        if high_cpu > 0:
            findings.append(f"CPU SPIKE DETECTED: Peak {max_cpu:.1f}% (>= {self.cfg['cpu_threshold']}% for {high_cpu} sample(s)).")
        max_jit = max(s["jitter_ms"] for s in self.samples)
        if max_jit > self.cfg["jitter_threshold"]:
            findings.append(f"DPC / JITTER STALL: Timer jitter peaked at {max_jit:.1f} ms.")
        max_dsk = max(s["max_disk_busy_ms"] for s in self.samples)
        if max_dsk > self.cfg["disk_threshold"]:
            findings.append(f"DISK QUEUE STALL: Response wait peaked at {max_dsk:.0f} ms.")
        if self.events:
            culprits = Counter()
            for e in self.events:
                for p in e["top_procs"][:3]:
                    culprits[p["name"]] += 1
            top_list = ", ".join(f"{name} ({cnt}x)" for name, cnt in culprits.most_common(5))
            findings.append(f"TOP CULPRIT APPS (GROUPED): {top_list}")
        if not findings:
            findings.append("No bottleneck crossed your configured alert thresholds.")

        labels = [s["time"] for s in self.samples]
        cpu = [s["cpu_pct"] for s in self.samples]
        ram = [s["ram_pct"] for s in self.samples]
        jitter = [s["jitter_ms"] for s in self.samples]
        disk = [s["max_disk_busy_ms"] for s in self.samples]
        colors = ["#22c55e", "#a855f7", "#f59e0b", "#ec4899"]
        gpu_ds = [
            {
                "label": lbl,
                "data": [s["gpus"].get(lbl, 0.0) for s in self.samples],
                "borderColor": colors[i % len(colors)],
                "tension": 0.3,
                "pointRadius": 0,
            }
            for i, lbl in enumerate(self.gpu_labels)
        ]

        rows = []
        for e in self.events:
            top = ", ".join(f"{p['name']} [{p['count']}p] ({p['cpu']}%)" for p in e["top_procs"][:3])
            rows.append(
                f"<tr><td>{e['time']}</td><td>{e['reason']}</td><td>{e['cpu_pct']}%</td>"
                f"<td>{e['ram_pct']}%</td><td>{e['jitter_ms']} ms</td><td>{top}</td></tr>"
            )
        rows_html = "".join(rows) or "<tr><td colspan='6'>No spikes exceeded threshold.</td></tr>"
        findings_html = "".join(f"<div class='finding'>{f}</div>" for f in findings)

        html = f"""<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<title>Lag Hunter Pro v3.0 Report</title><script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<style>
body{{margin:0;font-family:'Segoe UI',system-ui,sans-serif;background:#050810;color:#e2e8f0;padding:24px}}
.box{{background:rgba(15,23,42,.82);border:1px solid rgba(56,189,248,.22);border-radius:14px;padding:18px;margin-bottom:16px}}
h1{{margin:0 0 6px;color:#00f0ff;font-size:20px}}h2{{margin:0 0 12px;color:#38bdf8;font-size:13px;letter-spacing:1px;text-transform:uppercase}}
.finding{{padding:10px 14px;background:rgba(0,240,255,.07);border-left:3px solid #00f0ff;border-radius:8px;margin-bottom:8px;font-size:14px}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}
table{{width:100%;border-collapse:collapse;font-size:12px}}th,td{{padding:8px;text-align:left;border-bottom:1px solid rgba(148,163,184,.15)}}th{{color:#00f0ff}}
</style></head><body>
<div class="box"><h1>LAG HUNTER PRO v3.0 // REPORT</h1><div>Generated {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | Samples: {len(self.samples)} | Events: {len(self.events)}</div></div>
<div class="box"><h2>Diagnosis</h2>{findings_html}</div>
<div class="grid">
<div class="box"><h2>CPU & RAM %</h2><canvas id="c1"></canvas></div>
<div class="box"><h2>GPU Adapters %</h2><canvas id="c2"></canvas></div>
<div class="box"><h2>Jitter (ms)</h2><canvas id="c3"></canvas></div>
<div class="box"><h2>Disk Wait (ms)</h2><canvas id="c4"></canvas></div>
</div>
<div class="box"><h2>Flagged Lag Events (Grouped Culprits)</h2><table><thead><tr><th>Time</th><th>Trigger</th><th>CPU</th><th>RAM</th><th>Jitter</th><th>Culprits</th></tr></thead><tbody>{rows_html}</tbody></table></div>
<script>
const L={json.dumps(labels)},O={{responsive:true,plugins:{{legend:{{labels:{{color:'#cbd5e1'}}}}}},scales:{{x:{{ticks:{{color:'#64748b',maxTicksLimit:8}}}},y:{{ticks:{{color:'#94a3b8'}}}}}}}};
new Chart(c1,{{type:'line',data:{{labels:L,datasets:[{{label:'CPU %',data:{json.dumps(cpu)},borderColor:'#00f0ff',tension:.3,pointRadius:0}},{{label:'RAM %',data:{json.dumps(ram)},borderColor:'#818cf8',tension:.3,pointRadius:0}}]}},options:O}});
new Chart(c2,{{type:'line',data:{{labels:L,datasets:{json.dumps(gpu_ds)}}},options:O}});
new Chart(c3,{{type:'line',data:{{labels:L,datasets:[{{label:'Jitter ms',data:{json.dumps(jitter)},borderColor:'#f43f5e',tension:.3,pointRadius:0}}]}},options:O}});
new Chart(c4,{{type:'line',data:{{labels:L,datasets:[{{label:'Disk ms',data:{json.dumps(disk)},borderColor:'#f59e0b',tension:.3,pointRadius:0}}]}},options:O}});
</script></body></html>"""
        out_path = os.path.abspath("lag_report.html")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(html)
        webbrowser.open(f"file://{out_path}")
        return {"ok": True, "path": out_path}

    def export_csv(self):
        if not self.samples:
            return {"ok": False, "msg": "No telemetry recorded yet."}
        fname = f"lag_hunter_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        with open(fname, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["time", "cpu_pct", "cpu_mhz", "ram_pct", "jitter_ms", "max_disk_busy_ms"] + self.gpu_labels)
            for s in self.samples:
                w.writerow([s["time"], s["cpu_pct"], s.get("cpu_mhz", 0), s["ram_pct"], s["jitter_ms"], s["max_disk_busy_ms"]] + [s["gpus"].get(l, 0.0) for l in self.gpu_labels])
        return {"ok": True, "path": os.path.abspath(fname)}


HTML_UI = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>LAG HUNTER PRO v3.0</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<style>
  :root {
    --bg: #050811;
    --panel: rgba(13, 20, 36, 0.72);
    --border: rgba(0, 240, 255, 0.18);
    --cyan: #00f0ff;
    --green: #22c55e;
    --purple: #a78bfa;
    --red: #f43f5e;
    --amber: #f59e0b;
    --text: #e2e8f0;
    --muted: #94a3b8;
  }
  * { box-sizing: border-box; user-select: none; }
  body {
    margin: 0; height: 100vh; overflow: hidden;
    font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
    background:
      radial-gradient(circle at 12% 10%, rgba(0, 240, 255, 0.10), transparent 36%),
      radial-gradient(circle at 88% 85%, rgba(167, 139, 250, 0.10), transparent 40%),
      var(--bg);
    color: var(--text);
    display: flex; flex-direction: column;
  }
  .topbar {
    display: flex; align-items: center; justify-content: space-between;
    padding: 13px 22px; background: rgba(9, 14, 26, 0.88);
    backdrop-filter: blur(16px); border-bottom: 1px solid var(--border);
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--muted); transition: 0.25s; }
  .dot.live { background: var(--red); box-shadow: 0 0 14px var(--red); animation: pulse 1.2s infinite; }
  @keyframes pulse { 50% { opacity: 0.45; } }
  .brand h1 { margin: 0; font-size: 17px; letter-spacing: 1.5px; color: var(--cyan); font-weight: 700; }
  .specs { font-size: 11px; color: var(--muted); margin-top: 2px; }
  .actions { display: flex; gap: 8px; }
  button {
    border: 1px solid rgba(148, 163, 184, 0.2); border-radius: 9px;
    padding: 7px 13px; font-size: 12px; font-weight: 600; cursor: pointer;
    color: var(--text); background: rgba(30, 41, 59, 0.75); transition: 0.2s;
  }
  button:hover { border-color: var(--cyan); transform: translateY(-1px); }
  .btn-mini { padding: 3px 7px; font-size: 10px; border-radius: 6px; margin-left: 4px; }
  .btn-danger { border-color: rgba(244,63,94,0.4); color: #fda4af; }
  .btn-danger:hover { background: rgba(244,63,94,0.2); }
  .btn-primary {
    background: linear-gradient(135deg, #06b6d4, #0284c7); border: none; color: #fff;
    box-shadow: 0 0 18px rgba(6, 182, 212, 0.35);
  }
  .btn-stop {
    background: linear-gradient(135deg, #f43f5e, #e11d48); border: none; color: #fff;
    box-shadow: 0 0 18px rgba(244, 63, 94, 0.35);
  }
  .tabs { display: flex; gap: 6px; padding: 10px 22px 0; }
  .tab {
    padding: 8px 16px; border-radius: 9px 9px 0 0; font-size: 12px; font-weight: 600;
    color: var(--muted); cursor: pointer; border: 1px solid transparent; border-bottom: none;
  }
  .tab.active { color: var(--cyan); background: var(--panel); border-color: var(--border); }
  .content { flex: 1; padding: 12px 22px 18px; overflow-y: auto; }
  .view { display: none; height: 100%; }
  .view.active { display: flex; flex-direction: column; gap: 12px; }
  .kpi-grid { display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; }
  .card {
    background: var(--panel); backdrop-filter: blur(14px);
    border: 1px solid rgba(148, 163, 184, 0.14); border-radius: 14px;
    padding: 13px 16px; box-shadow: 0 8px 28px rgba(0,0,0,0.35);
  }
  .kpi-label { font-size: 10px; text-transform: uppercase; letter-spacing: 1px; color: var(--muted); display:flex; justify-content:space-between; }
  .kpi-val { font-size: 25px; font-weight: 700; margin: 4px 0 6px; font-variant-numeric: tabular-nums; }
  .bar { height: 4px; background: rgba(148,163,184,0.16); border-radius: 4px; overflow: hidden; }
  .bar > div { height: 100%; width: 0%; transition: width 0.35s ease; }
  .chart-card { flex: 1; min-height: 270px; display: flex; flex-direction: column; }
  .chart-wrap { flex: 1; position: relative; min-height: 210px; }
  .gpu-strip { display: flex; gap: 10px; flex-wrap: wrap; }
  .gpu-pill {
    flex: 1; min-width: 190px; background: rgba(15, 23, 42, 0.8);
    border: 1px solid rgba(34, 197, 94, 0.25); border-radius: 10px; padding: 9px 12px;
    display: flex; justify-content: space-between; align-items: center; font-size: 12px;
  }
  table { width: 100%; border-collapse: collapse; font-size: 12px; }
  th { text-align: left; padding: 10px; color: var(--cyan); border-bottom: 1px solid var(--border); position: sticky; top: 0; background: #0c1424; z-index: 1; }
  td { padding: 8px 10px; border-bottom: 1px solid rgba(148,163,184,0.1); vertical-align: top; }
  .badge { padding: 3px 8px; border-radius: 99px; background: rgba(244,63,94,0.16); color: #fda4af; font-size: 11px; font-weight: 600; white-space: nowrap; }
  .proc-item { display: flex; align-items: center; justify-content: space-between; margin-bottom: 4px; background: rgba(15,23,42,0.55); padding: 4px 8px; border-radius: 6px; }
  .settings-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
  .slider-row { margin-bottom: 12px; }
  .slider-head { display: flex; justify-content: space-between; font-size: 12px; margin-bottom: 4px; }
  input[type=range] { width: 100%; accent-color: var(--cyan); }
  input[type=text] {
    width: 100%; background: rgba(15,23,42,0.9); border: 1px solid rgba(148,163,184,0.25);
    border-radius: 8px; padding: 7px 10px; color: var(--text); font-size: 12px; margin-top: 4px;
  }
  .toast {
    position: fixed; bottom: 18px; right: 22px; background: rgba(15,23,42,0.95);
    border: 1px solid var(--cyan); color: var(--cyan); padding: 9px 16px;
    border-radius: 10px; font-size: 12px; opacity: 0; transform: translateY(10px);
    transition: 0.25s; pointer-events: none; z-index: 99;
  }
  .toast.show { opacity: 1; transform: translateY(0); }
</style>
</head>
<body>
  <div class="topbar">
    <div class="brand">
      <div class="dot" id="liveDot"></div>
      <div>
        <h1>LAG HUNTER PRO <span style="font-size:11px;color:var(--purple);letter-spacing:0">v3.0</span></h1>
        <div class="specs" id="specsText">Scanning hardware...</div>
      </div>
    </div>
    <div class="actions">
      <button class="btn-primary" id="btnRec" onclick="toggleRec()">▶ Start Recording</button>
      <button onclick="exportHtml()">HTML Report</button>
      <button onclick="exportCsv()">Export CSV</button>
    </div>
  </div>

  <div class="tabs">
    <div class="tab active" onclick="switchTab('dash', this)">Live Monitor</div>
    <div class="tab" onclick="switchTab('events', this)">Spikes & Culprits (<span id="evCount">0</span>)</div>
    <div class="tab" onclick="switchTab('history', this)">Session History</div>
    <div class="tab" onclick="switchTab('settings', this)">Settings & GPU Labels</div>
  </div>

  <div class="content">
    <div class="view active" id="view-dash">
      <div class="kpi-grid">
        <div class="card"><div class="kpi-label"><span>CPU Load</span><span id="kMhz" style="color:var(--cyan)">0 MHz</span></div><div class="kpi-val" style="color:var(--cyan)" id="kCpu">0.0%</div><div class="bar"><div id="bCpu" style="background:var(--cyan)"></div></div></div>
        <div class="card"><div class="kpi-label">Memory</div><div class="kpi-val" style="color:var(--purple)" id="kRam">0.0%</div><div class="bar"><div id="bRam" style="background:var(--purple)"></div></div></div>
        <div class="card"><div class="kpi-label">Peak GPU</div><div class="kpi-val" style="color:var(--green)" id="kGpu">0.0%</div><div class="bar"><div id="bGpu" style="background:var(--green)"></div></div></div>
        <div class="card"><div class="kpi-label">Timer Jitter</div><div class="kpi-val" style="color:var(--red)" id="kJit">0.0 ms</div><div class="bar"><div id="bJit" style="background:var(--red)"></div></div></div>
        <div class="card"><div class="kpi-label">Disk Wait</div><div class="kpi-val" style="color:var(--amber)" id="kDsk">0 ms</div><div class="bar"><div id="bDsk" style="background:var(--amber)"></div></div></div>
      </div>

      <div class="card chart-card">
        <div class="kpi-label" style="margin-bottom:8px">Real-Time Telemetry Stream (Persistent Pipe)</div>
        <div class="chart-wrap"><canvas id="liveChart"></canvas></div>
      </div>

      <div class="gpu-strip" id="gpuStrip"></div>
    </div>

    <div class="view" id="view-events">
      <div class="card" style="flex:1; overflow:auto; padding:0">
        <table>
          <thead><tr><th>Time</th><th>Trigger</th><th>CPU / RAM</th><th>Jitter</th><th>Grouped Culprit Apps (Actions)</th></tr></thead>
          <tbody id="eventsBody"><tr><td colspan="5" style="color:var(--muted);text-align:center;padding:24px">No spikes flagged yet. Start recording to catch culprits.</td></tr></tbody>
        </table>
      </div>
    </div>

    <div class="view" id="view-history">
      <div class="card" style="flex:1; overflow:auto; padding:0">
        <table>
          <thead><tr><th>Recorded At</th><th>Samples</th><th>Spikes</th><th>Peak CPU</th><th>Peak GPU</th><th>Peak Jitter</th><th>Action</th></tr></thead>
          <tbody id="historyBody"><tr><td colspan="7" style="color:var(--muted);text-align:center;padding:24px">No saved sessions yet.</td></tr></tbody>
        </table>
      </div>
    </div>

    <div class="view" id="view-settings">
      <div class="settings-grid">
        <div class="card">
          <div class="kpi-label" style="margin-bottom:14px">Alert Thresholds</div>
          <div class="slider-row"><div class="slider-head"><span>CPU Spike Alert</span><span id="vCpu">50%</span></div><input type="range" id="sCpu" min="20" max="99" step="1" oninput="vCpu.textContent=this.value+'%'"></div>
          <div class="slider-row"><div class="slider-head"><span>RAM High Alert</span><span id="vRam">85%</span></div><input type="range" id="sRam" min="40" max="99" step="1" oninput="vRam.textContent=this.value+'%'"></div>
          <div class="slider-row"><div class="slider-head"><span>GPU Spike Alert</span><span id="vGpu">30%</span></div><input type="range" id="sGpu" min="10" max="99" step="1" oninput="vGpu.textContent=this.value+'%'"></div>
          <div class="slider-row"><div class="slider-head"><span>Jitter / Stall Alert</span><span id="vJit">15 ms</span></div><input type="range" id="sJit" min="5" max="150" step="1" oninput="vJit.textContent=this.value+' ms'"></div>
          <div class="slider-row"><div class="slider-head"><span>Disk Wait Alert</span><span id="vDsk">250 ms</span></div><input type="range" id="sDsk" min="50" max="1000" step="10" oninput="vDsk.textContent=this.value+' ms'"></div>
          <div class="slider-row"><div class="slider-head"><span>Sampling Interval</span><span id="vInt">1.5 s</span></div><input type="range" id="sInt" min="0.5" max="5" step="0.5" oninput="vInt.textContent=this.value+' s'"></div>
          <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:8px;margin-top:6px">
            <input type="checkbox" id="cAuto"> Auto-open HTML report when stopping
          </label>
          <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:8px;margin-top:6px">
            <input type="checkbox" id="cSave"> Save session snapshots to sessions/ folder
          </label>
        </div>
        <div class="card" style="display:flex;flex-direction:column;justify-content:space-between">
          <div>
            <div class="kpi-label" style="margin-bottom:14px">Custom GPU Adapter Names</div>
            <div id="gpuInputs" style="font-size:12px;color:var(--muted)">Detecting GPU LUIDs...</div>
          </div>
          <button class="btn-primary" style="margin-top:16px;padding:10px" onclick="saveSettings()">Save All Settings</button>
        </div>
      </div>
    </div>
  </div>

  <div class="toast" id="toast"></div>

<script>
const MAX_PTS = 50;
const labels = Array(MAX_PTS).fill('');
const dCpu = Array(MAX_PTS).fill(0);
const dRam = Array(MAX_PTS).fill(0);
const dGpu = Array(MAX_PTS).fill(0);
const dJit = Array(MAX_PTS).fill(0);

const chart = new Chart(document.getElementById('liveChart'), {
  type: 'line',
  data: {
    labels,
    datasets: [
      { label: 'CPU %', data: dCpu, borderColor: '#00f0ff', backgroundColor: 'rgba(0,240,255,0.08)', fill: true, tension: 0.35, pointRadius: 0, borderWidth: 2 },
      { label: 'GPU %', data: dGpu, borderColor: '#22c55e', tension: 0.35, pointRadius: 0, borderWidth: 2 },
      { label: 'RAM %', data: dRam, borderColor: '#a78bfa', tension: 0.35, pointRadius: 0, borderWidth: 1.8 },
      { label: 'Jitter ms', data: dJit, borderColor: '#f43f5e', tension: 0.35, pointRadius: 0, borderWidth: 1.8 }
    ]
  },
  options: {
    responsive: true, maintainAspectRatio: false, animation: { duration: 180 },
    plugins: { legend: { labels: { color: '#cbd5e1', font: { size: 11 } } } },
    scales: {
      x: { ticks: { color: '#64748b', maxTicksLimit: 8 }, grid: { color: 'rgba(148,163,184,0.06)' } },
      y: { min: 0, max: 100, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.08)' } }
    }
  }
});

let currentLuids = {};
let firstEvent = true;

function toast(msg) {
  const t = document.getElementById('toast');
  t.textContent = msg; t.classList.add('show');
  setTimeout(() => t.classList.remove('show'), 2600);
}

function switchTab(id, el) {
  document.querySelectorAll('.tab').forEach(x => x.classList.remove('active'));
  document.querySelectorAll('.view').forEach(x => x.classList.remove('active'));
  el.classList.add('active');
  document.getElementById('view-' + id).classList.add('active');
}

async function pollBootstrap() {
  if (!window.pywebview) { setTimeout(pollBootstrap, 150); return; }
  const b = await window.pywebview.api.get_bootstrap();
  if (!b.ready) { setTimeout(pollBootstrap, 300); return; }

  document.getElementById('specsText').textContent =
    `${b.specs.cpu}  •  ${b.specs.ram_gb} GB RAM (${b.specs.ram_speed} MHz)  •  ${Object.keys(b.luid_map).length} GPU Adapters`;

  const c = b.cfg;
  sCpu.value = c.cpu_threshold; vCpu.textContent = c.cpu_threshold + '%';
  sRam.value = c.ram_threshold; vRam.textContent = c.ram_threshold + '%';
  sGpu.value = c.gpu_threshold; vGpu.textContent = c.gpu_threshold + '%';
  sJit.value = c.jitter_threshold; vJit.textContent = c.jitter_threshold + ' ms';
  sDsk.value = c.disk_threshold; vDsk.textContent = c.disk_threshold + ' ms';
  sInt.value = c.sample_interval; vInt.textContent = c.sample_interval + ' s';
  cAuto.checked = !!c.auto_open_report;
  cSave.checked = c.save_sessions !== false;

  renderGpuInputs(b.luid_map);
  renderHistory(b.sessions || []);
}

function renderGpuInputs(luidMap) {
  currentLuids = luidMap;
  const wrap = document.getElementById('gpuInputs');
  const strip = document.getElementById('gpuStrip');
  const keys = Object.keys(luidMap);
  if (!keys.length) { wrap.textContent = 'No GPU Engine counters found (try Run as Admin).'; return; }
  wrap.innerHTML = ''; strip.innerHTML = '';
  keys.forEach(k => {
    const shortId = k.split('_').pop();
    wrap.innerHTML += `<div style="margin-bottom:10px"><div style="font-size:11px;color:var(--cyan)">${shortId}</div><input type="text" data-luid="${k}" value="${luidMap[k]}"></div>`;
    strip.innerHTML += `<div class="gpu-pill"><span>${luidMap[k]}</span><strong style="color:var(--green)" id="gp-${shortId}">0.0%</strong></div>`;
  });
}

function renderHistory(sessions) {
  const tb = document.getElementById('historyBody');
  if (!sessions.length) {
    tb.innerHTML = '<tr><td colspan="7" style="color:var(--muted);text-align:center;padding:24px">No saved sessions yet.</td></tr>';
    return;
  }
  tb.innerHTML = sessions.map(s => `
    <tr>
      <td>${s.created}</td>
      <td>${s.samples}</td>
      <td><span class="badge">${s.events}</span></td>
      <td>${s.max_cpu}%</td>
      <td>${s.max_gpu}%</td>
      <td>${s.max_jitter} ms</td>
      <td><button class="btn-mini btn-danger" onclick="delSession('${s.file}')">Delete</button></td>
    </tr>
  `).join('');
}

async function delSession(file) {
  const r = await window.pywebview.api.delete_session(file);
  renderHistory(r.sessions || []);
  toast('Session deleted');
}

async function saveSettings() {
  const newCfg = {
    cpu_threshold: parseFloat(sCpu.value),
    ram_threshold: parseFloat(sRam.value),
    gpu_threshold: parseFloat(sGpu.value),
    jitter_threshold: parseFloat(sJit.value),
    disk_threshold: parseFloat(sDsk.value),
    sample_interval: parseFloat(sInt.value),
    auto_open_report: cAuto.checked,
    save_sessions: cSave.checked
  };
  const newLabels = {};
  document.querySelectorAll('#gpuInputs input[data-luid]').forEach(inp => {
    newLabels[inp.dataset.luid] = inp.value.trim() || inp.dataset.luid;
  });
  const res = await window.pywebview.api.save_settings(newCfg, newLabels);
  if (res.ok) {
    renderGpuInputs(res.luid_map);
    toast('Settings & GPU labels saved');
  }
}

async function toggleRec() {
  const res = await window.pywebview.api.toggle_recording();
  const btn = document.getElementById('btnRec');
  const dot = document.getElementById('liveDot');
  if (res.recording) {
    btn.textContent = '■ Stop Recording'; btn.className = 'btn-stop'; dot.classList.add('live');
    firstEvent = true; document.getElementById('evCount').textContent = '0';
    document.getElementById('eventsBody').innerHTML = '<tr><td colspan="5" style="color:var(--muted);text-align:center;padding:24px">Monitoring live...</td></tr>';
    toast('Recording started (persistent GPU pipe)');
  } else {
    btn.textContent = '▶ Start Recording'; btn.className = 'btn-primary'; dot.classList.remove('live');
    if (res.sessions) renderHistory(res.sessions);
    toast(`Stopped (${res.samples || 0} samples)`);
  }
}

async function killProc(name) {
  const r = await window.pywebview.api.kill_process_group(name);
  toast(r.msg);
}
async function lowerProc(name) {
  const r = await window.pywebview.api.lower_priority(name);
  toast(r.msg);
}
async function openLoc(exe) {
  const r = await window.pywebview.api.open_file_location(exe);
  toast(r.msg);
}

window.onTelemetry = function(payload) {
  const s = payload.sample;
  kCpu.textContent = s.cpu_pct.toFixed(1) + '%'; bCpu.style.width = s.cpu_pct + '%';
  kMhz.textContent = (s.cpu_mhz || 0) + ' MHz';
  kRam.textContent = s.ram_pct.toFixed(1) + '%'; bRam.style.width = s.ram_pct + '%';
  kGpu.textContent = s.peak_gpu.toFixed(1) + '%'; bGpu.style.width = s.peak_gpu + '%';
  kJit.textContent = s.jitter_ms.toFixed(1) + ' ms'; bJit.style.width = Math.min(100, s.jitter_ms) + '%';
  kDsk.textContent = s.max_disk_busy_ms.toFixed(0) + ' ms'; bDsk.style.width = Math.min(100, s.max_disk_busy_ms / 5) + '%';

  Object.keys(currentLuids).forEach(luid => {
    const lbl = currentLuids[luid];
    const shortId = luid.split('_').pop();
    const el = document.getElementById('gp-' + shortId);
    if (el && s.gpus[lbl] !== undefined) el.textContent = s.gpus[lbl].toFixed(1) + '%';
  });

  labels.push(s.time); labels.shift();
  dCpu.push(s.cpu_pct); dCpu.shift();
  dRam.push(s.ram_pct); dRam.shift();
  dGpu.push(s.peak_gpu); dGpu.shift();
  dJit.push(Math.min(100, s.jitter_ms)); dJit.shift();
  chart.update();

  if (payload.event) {
    const e = payload.event;
    document.getElementById('evCount').textContent = payload.event_count;
    const tb = document.getElementById('eventsBody');
    if (firstEvent) { tb.innerHTML = ''; firstEvent = false; }
    const procsHtml = e.top_procs.slice(0, 3).map(p => {
      const safeName = p.name.replace(/'/g, "\\'");
      const safeExe = (p.exe || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");
      return `<div class="proc-item">
        <span><strong>${p.name}</strong> <span style="color:var(--muted)">(${p.count}p • ${p.cpu}% • ${p.ram_mb.toFixed(0)}MB)</span></span>
        <span>
          <button class="btn-mini" onclick="lowerProc('${safeName}')" title="Lower CPU Priority">Low Prio</button>
          <button class="btn-mini" onclick="openLoc('${safeExe}')" title="Open File Location">Folder</button>
          <button class="btn-mini btn-danger" onclick="killProc('${safeName}')" title="Terminate App">Kill</button>
        </span>
      </div>`;
    }).join('');
    const tr = document.createElement('tr');
    tr.innerHTML = `<td>${e.time}</td><td><span class="badge">${e.reason}</span></td><td>${e.cpu_pct}% / ${e.ram_pct}%</td><td>${e.jitter_ms} ms</td><td>${procsHtml}</td>`;
    tb.prepend(tr);
  }
};

async function exportHtml() {
  const r = await window.pywebview.api.export_html();
  toast(r.ok ? 'Opened HTML report' : r.msg);
}
async function exportCsv() {
  const r = await window.pywebview.api.export_csv();
  toast(r.ok ? 'Saved CSV: ' + r.path.split('\\').pop() : r.msg);
}

pollBootstrap();
</script>
</body>
</html>
"""


def main():
    api = LagHunterAPI()
    window = webview.create_window(
        "LAG HUNTER PRO // v3.0",
        html=HTML_UI,
        js_api=api,
        width=1220,
        height=780,
        min_size=(980, 660),
        background_color="#050811",
    )
    api._window = window
    webview.start(gui="edgechromium")


if __name__ == "__main__":
    main()
