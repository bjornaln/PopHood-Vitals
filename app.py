#!/usr/bin/env python3
import sys
import glob
import math
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import psutil
import time

# ─────────────────────────────────────────────────────────────────────────────
# Qt imports
# ─────────────────────────────────────────────────────────────────────────────
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QTabWidget, QTextEdit, QLabel, QProgressBar, QTableWidget,
    QTableWidgetItem, QHeaderView, QPushButton, QMessageBox, QCheckBox,
    QAbstractItemView, QComboBox, QGridLayout
)
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QIcon, QPainter, QColor, QPen
from PySide6.QtCharts import QChart, QChartView, QLineSeries, QValueAxis

# ─────────────────────────────────────────────────────────────────────────────
# Main window
# ─────────────────────────────────────────────────────────────────────────────
class PopHoodVitalsApp(QMainWindow):
    APP_VERSION = "1.0.0"
    # keep the last 60 seconds of temperature data per sensor
    MAX_TEMP_POINTS = 60
    # keep the last 60 one-second network traffic samples
    MAX_NET_POINTS = 60
    # dark background colour that matches the rest of the UI
    CHART_BG_COLOR = "#1e1e1e"

    # pci.ids locations used to turn GPU IDs into readable names when
    # lspci is unavailable (Fedora/Arch vs Debian/Ubuntu).
    PCI_IDS_PATHS = ("/usr/share/hwdata/pci.ids", "/usr/share/misc/pci.ids")

    @staticmethod
    def _asset_path(name):
        """Locate a bundled asset next to app.py (also inside an AppImage)."""
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
        for candidate in (os.path.join(base, name),
                          os.path.join(base, "assets", name)):
            if os.path.exists(candidate):
                return candidate
        return os.path.join(base, name)

    # ------------------------------------------------------------------ #
    #  Sensor curation
    # ------------------------------------------------------------------ #
    # hwmon chip names that represent the CPU, in order of preference.
    CPU_CHIPS = ("k10temp", "coretemp", "zenpower", "cpu_thermal", "soc_thermal")
    # Preferred label inside the CPU chip (first match wins).
    CPU_LABELS = ("Tctl", "Package id 0", "Tdie", "CPU")

    # GPU hwmon chips → preferred labels (first match wins).
    GPU_CHIPS = {
        "amdgpu": ("edge", "junction"),
        "radeon": ("edge", "temp1"),
        "nouveau": ("GPU core", "temp1"),
    }

    # hwmon chips that belong to physical disks.  These are read straight
    # from sysfs because psutil merges same-named chips (every NVMe drive is
    # just "nvme"), which makes labels such as "Composite" collide.
    DISK_CHIPS = {"nvme", "drivetemp"}

    # one colour per series
    SERIES_COLOURS = (
        "#ff6f61", "#61a0ff", "#ffb74d", "#81c784",
        "#ba68c8", "#4dd0e1", "#f06292", "#aed581",
    )

    # ARPHRD_* interface types → human readable names
    NET_TYPES = {
        1: "Ethernet",
        24: "IEEE 802.11",
        32: "InfiniBand",
        512: "PPP",
        768: "IPIP tunnel",
        769: "GRE tunnel",
        772: "Loopback",
        776: "SIT tunnel",
        778: "GRE tap",
        65534: "Tunnel",
    }

    def __init__(self):
        super().__init__()
        self.setWindowTitle("PopHood Vitals – Hardware & System Dashboard")
        self.setWindowIcon(QIcon(self._asset_path("pophood-vitals.png")))
        self.resize(1100, 700)

        # ---------- central widget ----------
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)

        # ---------- title ----------
        title = QLabel("🔍 PopHood Vitals Dashboard")
        title.setStyleSheet("font-size: 20px; font-weight: bold; margin: 10px;")
        main_layout.addWidget(title)

        # ---------- tab widget ----------
        self.tabs = QTabWidget()
        main_layout.addWidget(self.tabs)

        # ---------- data containers ----------
        # sensor_name → [(timestamp, temperature), …]
        self.temp_history: dict[str, list[tuple[float, float]]] = {}
        # sensor_name → QLineSeries currently attached to the chart
        self.temp_series: dict[str, QLineSeries] = {}

        # ---------- build each tab ----------
        self.init_system_info_tab()
        self.init_overview_tab()
        self.init_processes_tab()
        self.init_temps_tab()          # chart version
        self.init_storage_tab()
        self.init_smart_tab()
        self.init_usb_tab()
        self.init_pci_tab()
        self.init_network_tab()
        self.init_network_traffic_tab()
        self.init_about_tab()

        # Refresh network info whenever its tab becomes visible.
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # ---------- timer for live updates ----------
        # Prime psutil so the first cpu_percent() call returns a real value
        # instead of the documented 0.0 of a "first call".
        psutil.cpu_percent(interval=None)

        self.timer = QTimer(self)
        self.timer.setInterval(1000)               # 1 s
        self.timer.timeout.connect(self.update_metrics)
        self.timer.timeout.connect(self._update_temp_chart)   # chart updater
        self.timer.timeout.connect(self._update_net_traffic)  # traffic sampler
        self.timer.start()

        # ---------- initial data load ----------
        self.update_metrics()          # fill CPU/RAM/disk right away
        self.load_command_data()

    # --------------------------------------------------------------------- #
    #  Overview / Metrics tab
    # --------------------------------------------------------------------- #
    def init_overview_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        self.cpu_label = QLabel("CPU Usage: 0%")
        self.cpu_progress = QProgressBar()
        self.cpu_progress.setRange(0, 100)

        self.mem_label = QLabel("Memory Usage: 0 / 0 GB (0%)")
        self.mem_progress = QProgressBar()
        self.mem_progress.setRange(0, 100)

        self.disk_label = QLabel("Disk Usage:")
        self.disk_text = QTextEdit()
        self.disk_text.setReadOnly(True)
        self.disk_text.setFontFamily("Monospace")

        for w in (self.cpu_label, self.cpu_progress,
                  self.mem_label, self.mem_progress,
                  self.disk_label, self.disk_text):
            layout.addWidget(w)

        self.tabs.addTab(tab, "Overview Metrics")

    # --------------------------------------------------------------------- #
    #  System Info tab (KDE-style static summary)
    # --------------------------------------------------------------------- #
    def init_system_info_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        heading = QLabel("System Information")
        heading.setStyleSheet("font-size: 18px; font-weight: bold;")
        layout.addWidget(heading)

        grid = QGridLayout()
        grid.setHorizontalSpacing(28)
        grid.setVerticalSpacing(12)
        grid.setColumnStretch(1, 1)

        rows = (
            ("Distribution", self._distribution_name(),
             "Read from os-release (the host's when inside Flatpak)."),
            ("Kernel", self._kernel_description(),
             "Running kernel version."),
            ("CPU", self._cpu_description(),
             "Model, physical cores, and logical threads."),
            ("GPU", self._gpu_description(),
             "Detected via lspci, with a sysfs fallback."),
            ("Memory", self._memory_description(),
             "Total usable physical memory."),
        )

        for row, (label, value, tip) in enumerate(rows):
            name = QLabel(label)
            name.setStyleSheet("font-weight: bold;")
            name.setAlignment(
                Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
            )
            name.setMinimumWidth(110)
            name.setToolTip(tip)

            text = QLabel(value)
            text.setWordWrap(True)
            text.setTextFormat(Qt.TextFormat.PlainText)
            text.setToolTip(tip)
            text.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            text.setAlignment(
                Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
            )

            grid.addWidget(name, row, 0)
            grid.addWidget(text, row, 1)

        layout.addLayout(grid)
        layout.addStretch(1)

        self.system_info_tab = tab
        self.tabs.addTab(tab, "System Info")

    # ---- System Info helpers ------------------------------------------- #
    @staticmethod
    def _distribution_name():
        """Read PRETTY_NAME from os-release, with sensible fallbacks."""
        data = {}
        # Inside Flatpak, /etc/os-release describes the runtime; the host's
        # real distribution is exposed at /run/host/os-release.
        for path in (
            "/run/host/os-release", "/etc/os-release", "/usr/lib/os-release"
        ):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        key, _, value = line.partition("=")
                        value = value.strip()
                        if (
                            len(value) >= 2
                            and value[0] == value[-1]
                            and value[0] in "\"'"
                        ):
                            value = value[1:-1]
                        data[key] = value
            except OSError:
                continue
            break

        pretty = data.get("PRETTY_NAME")
        if pretty:
            return pretty
        name = data.get("NAME") or platform.system() or "Linux"
        version = data.get("VERSION")
        if version and version not in name:
            return f"{name} {version}"
        return name

    @staticmethod
    def _kernel_description():
        release = platform.release() or "Unknown"
        machine = platform.machine()
        if machine and machine not in release:
            return f"{release} ({machine})"
        return release

    @classmethod
    def _cpu_description(cls):
        model = cls._cpu_model()
        physical = psutil.cpu_count(logical=False)
        logical = psutil.cpu_count(logical=True)

        if physical and logical and physical != logical:
            cores = f"{physical} cores • {logical} threads"
        elif physical:
            cores = f"{physical} cores"
        elif logical:
            cores = f"{logical} logical CPUs"
        else:
            cores = ""

        return f"{model}\n{cores}" if cores else model

    @staticmethod
    def _cpu_model():
        try:
            with open(
                "/proc/cpuinfo", "r", encoding="utf-8", errors="replace"
            ) as fh:
                for line in fh:
                    key, sep, value = line.partition(":")
                    if not sep:
                        continue
                    if key.strip().lower() in ("model name", "hardware"):
                        value = value.strip()
                        if value:
                            return value
        except OSError:
            pass
        return platform.processor() or "Unknown CPU"

    @classmethod
    def _gpu_description(cls):
        names = cls._gpu_names_from_lspci()
        if not names:
            names = cls._gpu_names_from_sysfs()
        return " • ".join(names) if names else "Not detected"

    @classmethod
    def _gpu_names_from_lspci(cls):
        """Human-readable GPU names from lspci's display-controller lines."""
        lspci = cls._find_tool(
            "lspci", ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
        )
        if lspci is None:
            return []

        try:
            result = subprocess.run(
                [lspci], capture_output=True, text=True, timeout=3,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return []

        if result.returncode != 0:
            return []

        pattern = re.compile(
            r"^[0-9a-fA-F:.]+\s+"
            r"(?:VGA compatible controller|3D controller|Display controller)"
            r"(?:\s+\[[0-9a-fA-F]{4}\])?:\s*(.+)$"
        )
        names = []
        for line in result.stdout.splitlines():
            match = pattern.match(line)
            if not match:
                continue
            name = re.sub(
                r"\s*\(rev [0-9a-fA-F]+\)\s*$", "", match.group(1)
            ).strip()
            if name:
                names.append(cls._short_gpu_name(name))
        return names

    @staticmethod
    def _short_gpu_name(name):
        """Turn lspci/pci.ids vendor strings into a compact marketing name."""
        vendors = (
            ("Advanced Micro Devices, Inc. [AMD/ATI]", "AMD"),
            ("Advanced Micro Devices, Inc. [AMD]", "AMD"),
            ("Advanced Micro Devices, Inc.", "AMD"),
            ("NVIDIA Corporation", "NVIDIA"),
            ("Intel Corporation", "Intel"),
        )
        for long_name, short_name in vendors:
            if not name.startswith(long_name):
                continue
            rest = name[len(long_name):].strip()
            models = re.findall(r"\[([^\]]+)\]", rest)
            if models and re.match(
                r"(Radeon|GeForce|Arc|Iris|UHD)", models[-1]
            ):
                return f"{short_name} {models[-1]}"
            return f"{short_name} {rest}".strip()
        return name

    @classmethod
    def _gpu_names_from_sysfs(cls):
        """Fallback: identify display devices through /sys/class/drm."""
        names = []
        seen = set()
        for card in sorted(glob.glob("/sys/class/drm/card[0-9]*")):
            if "-" in os.path.basename(card):
                continue

            device = os.path.join(card, "device")
            key = os.path.realpath(device)
            if key in seen:
                continue
            seen.add(key)

            class_id = cls._read_sysfs(os.path.join(device, "class"))
            if not class_id.startswith("0x03"):
                continue

            vendor = cls._read_sysfs(os.path.join(device, "vendor"))
            dev_id = cls._read_sysfs(os.path.join(device, "device"))
            if not vendor or not dev_id:
                continue

            vendor_id = vendor.removeprefix("0x").lower()
            device_id = dev_id.removeprefix("0x").lower()
            name = cls._pci_name(vendor_id, device_id)

            if not name:
                vendor_name = {
                    "1002": "AMD",
                    "10de": "NVIDIA",
                    "8086": "Intel",
                    "1af4": "Red Hat (virtio)",
                    "15ad": "VMware",
                }.get(vendor_id, f"GPU {vendor_id}")
                name = f"{vendor_name} GPU {device_id}"

            name = cls._short_gpu_name(name)
            uevent = cls._read_sysfs(os.path.join(device, "uevent"))
            driver = re.search(r"^DRIVER=(.+)$", uevent, re.MULTILINE)
            if driver:
                name = f"{name} ({driver.group(1).strip()})"

            names.append(name)
        return names

    @classmethod
    def _pci_name(cls, vendor_id, device_id):
        """Look up a PCI vendor/device pair in the system's pci.ids."""
        for path in cls.PCI_IDS_PATHS:
            try:
                with open(
                    path, "r", encoding="utf-8", errors="replace"
                ) as fh:
                    vendor_name = None
                    in_vendor = False
                    for line in fh:
                        if not line.strip() or line.startswith("#"):
                            continue

                        if line[0] not in "\t ":
                            vendor, sep, name = line.partition("  ")
                            if not sep:
                                continue
                            in_vendor = vendor.lower() == vendor_id
                            if in_vendor:
                                vendor_name = name.strip()
                        elif in_vendor:
                            device, sep, name = line.strip().partition("  ")
                            if sep and device.lower() == device_id:
                                return (
                                    f"{vendor_name} {name.strip()}".strip()
                                )
            except OSError:
                continue
        return None

    @staticmethod
    def _memory_description():
        try:
            total = psutil.virtual_memory().total
        except Exception:
            return "Unknown"
        if not total:
            return "Unknown"
        return f"{total / (1024 ** 3):.1f} GiB"

    # --------------------------------------------------------------------- #
    #  About tab (version + credits)
    # --------------------------------------------------------------------- #
    def init_about_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)

        title = QLabel("PopHood Vitals")
        title.setStyleSheet("font-size: 24px; font-weight: bold;")
        layout.addWidget(title)

        subtitle = QLabel("Hardware & System Dashboard")
        subtitle.setStyleSheet("color: #9e9e9e;")
        layout.addWidget(subtitle)

        version = QLabel(f"Version {self.APP_VERSION}")
        version.setStyleSheet("color: #9e9e9e;")
        layout.addWidget(version)

        layout.addSpacing(18)

        credits_title = QLabel("Credits")
        credits_title.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(credits_title)

        grid = QGridLayout()
        grid.setHorizontalSpacing(28)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)

        credits = (
            (
                "Senior Developer",
                "DeepSeek V4.1 Flash Free",
                "AI pair programmer running in OpenCode.",
            ),
            (
                "Lead Noob",
                "Bjørn Helge Alnes",
                "Project lead and hardware wrangler.",
            ),
        )

        for row, (role, name, tip) in enumerate(credits):
            role_label = QLabel(role)
            role_label.setStyleSheet("font-weight: bold;")
            role_label.setMinimumWidth(140)
            role_label.setToolTip(tip)

            name_label = QLabel(name)
            name_label.setWordWrap(True)
            name_label.setTextFormat(Qt.TextFormat.PlainText)
            name_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            name_label.setToolTip(tip)

            grid.addWidget(role_label, row, 0)
            grid.addWidget(name_label, row, 1)

        layout.addLayout(grid)
        layout.addSpacing(18)

        footer = QLabel("Built with PySide6 and psutil.")
        footer.setStyleSheet("color: #9e9e9e;")
        layout.addWidget(footer)

        layout.addStretch(1)

        self.about_tab = tab
        self.tabs.addTab(tab, "About")

    # --------------------------------------------------------------------- #
    #  Top processes tab (read-only, 10 rows)
    # --------------------------------------------------------------------- #
    def init_processes_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        # last sampled rows, reused when only the sort order changes
        self.proc_rows = []
        self.proc_sample_time = "—"
        # which CPU unit the CPU column shows: "total" or "per core"
        self.proc_cpu_unit = "total"

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Sort by:"))
        self.proc_sort = QComboBox()
        self.proc_sort.addItems(["CPU (Total)", "CPU (Per Core)", "Memory"])
        self.proc_sort.setToolTip(
            "The two CPU options rank processes identically; they only "
            "change whether CPU % is shown as a share of all CPUs or of "
            "one core."
        )
        # Re-sorting must not take a new CPU sample: a sample taken only a
        # few milliseconds after the previous one produces bogus percentages.
        self.proc_sort.currentIndexChanged.connect(self._render_processes)
        controls.addWidget(self.proc_sort)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.proc_summary = QLabel("Collecting process information …")
        self.proc_summary.setWordWrap(True)
        layout.addWidget(self.proc_summary)

        self.proc_table = QTableWidget(0, 5)
        self.proc_table.setHorizontalHeaderLabels(
            ["PID", "Process", "User", "CPU %", "Memory"]
        )
        self.proc_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.proc_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.proc_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.proc_table.verticalHeader().setVisible(False)
        self.proc_table.setSortingEnabled(False)

        header = self.proc_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.proc_table.horizontalHeaderItem(3).setToolTip(
            "Total: percentage of all logical CPUs. "
            "Per core: 100% = one full core (can exceed 100%)."
        )
        self.proc_table.horizontalHeaderItem(4).setToolTip(
            "Resident set size (RSS)."
        )
        layout.addWidget(self.proc_table, 1)

        self.tabs.addTab(tab, "Processes")

        # Prime psutil so the first cpu_percent() reading isn't all zeros.
        for _ in psutil.process_iter(["cpu_percent"]):
            pass

        self.proc_timer = QTimer(self)
        self.proc_timer.setInterval(2000)          # 2 s
        self.proc_timer.timeout.connect(self._refresh_processes)
        self.proc_timer.start()

        # Deliberately no immediate sample: the CPU delta would cover only the
        # milliseconds since priming above.  The first timer tick (2 s later)
        # gives a meaningful percentage.

    def _refresh_processes(self):
        """Take a CPU/memory sample (called by the 2 s timer)."""
        try:
            processes = list(psutil.process_iter(
                ["pid", "name", "username", "cpu_percent", "memory_info"],
                ad_value=None,
            ))
        except Exception as exc:
            self.proc_summary.setText(f"Could not read process list: {exc}")
            return

        rows = []
        for proc in processes:
            info = proc.info
            memory = info.get("memory_info")
            rows.append({
                "pid": info.get("pid") or 0,
                "name": info.get("name") or "?",
                "user": info.get("username") or "—",
                "cpu": float(info.get("cpu_percent") or 0.0),
                "rss": memory.rss if memory is not None else 0,
            })

        self.proc_rows = rows
        self.proc_sample_time = time.strftime("%H:%M:%S")
        self._render_processes()

    def _render_processes(self, *_):
        """Sort the last sample and fill the table (no new sampling)."""
        index = self.proc_sort.currentIndex()
        by_memory = index == 2

        # Remember the CPU unit independently of the memory sort.
        if index == 0:
            self.proc_cpu_unit = "total"
        elif index == 1:
            self.proc_cpu_unit = "per core"
        per_core = self.proc_cpu_unit == "per core"

        num_cpus = psutil.cpu_count(logical=True) or 1
        cpu_scale = 1.0 if per_core else 1.0 / num_cpus

        rows = list(self.proc_rows)
        if by_memory:
            rows.sort(key=lambda r: (r["rss"], r["cpu"]), reverse=True)
        else:
            rows.sort(key=lambda r: (r["cpu"], r["rss"]), reverse=True)
        top = rows[:10]

        self.proc_table.horizontalHeaderItem(3).setText(
            f"CPU % ({self.proc_cpu_unit})"
        )

        self.proc_table.setRowCount(len(top))
        for row, info in enumerate(top):
            cpu_value = info["cpu"] * cpu_scale
            cpu_text = (
                f"{cpu_value:.1f}" if per_core else f"{cpu_value:.2f}"
            )
            values = [
                str(info["pid"]),
                info["name"],
                info["user"],
                cpu_text,
                self._format_memory(info["rss"]),
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col in (0, 3, 4):
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight
                        | Qt.AlignmentFlag.AlignVCenter
                    )
                if col == 3:
                    # thresholds depend on the unit: 50/80% of one core is
                    # very different from 50/80% of the whole machine
                    hot, very_hot = (50, 80) if per_core else (25, 50)
                    if cpu_value >= hot:
                        item.setForeground(
                            QColor("#ff6f61" if cpu_value >= very_hot else "#ffb74d")
                        )
                self.proc_table.setItem(row, col, item)

        mode = "memory" if by_memory else "CPU"
        self.proc_summary.setText(
            f"Top {len(top)} by {mode} • {len(rows)} processes • "
            f"CPU % ({self.proc_cpu_unit}) • updated {self.proc_sample_time}"
        )

    @staticmethod
    def _format_memory(rss_bytes):
        if not rss_bytes:
            return "—"
        mb = rss_bytes / (1024 ** 2)
        if mb >= 1024:
            return f"{mb / 1024:.2f} GB"
        return f"{mb:.1f} MB"

    # ─────────────────────────────────────────────────────────────────────────────
    #  Temperatures tab – live chart (fixed)
    # ─────────────────────────────────────────────────────────────────────────────
    def init_temps_tab(self):
        """Create the Temperatures tab with a live line‑chart."""
        tab = QWidget()
        layout = QVBoxLayout(tab)

        # ---- Controls -----------------------------------------------------
        controls = QHBoxLayout()
        btn_reset = QPushButton("Reset History")
        btn_reset.clicked.connect(self.reset_temp_history)
        controls.addWidget(btn_reset)

        self.show_all_sensors = QCheckBox("Show all sensors")
        self.show_all_sensors.setToolTip(
            "Plot every sensor the kernel exposes instead of the curated "
            "CPU / GPU / disk view."
        )
        self.show_all_sensors.toggled.connect(self._on_temp_mode_changed)
        controls.addWidget(self.show_all_sensors)
        controls.addStretch(1)
        layout.addLayout(controls)

        # ---- Chart --------------------------------------------------------
        self.chart = QChart()
        self.chart.setTheme(QChart.ChartThemeDark)
        self.chart.setTitle("CPU / GPU / Disk Temperatures (last 60 s)")
        self.chart.setBackgroundBrush(QColor(self.CHART_BG_COLOR))
        self.chart.legend().setVisible(True)

        # Create the axes **once** and keep references
        self.axis_x = QValueAxis()
        self.axis_x.setLabelFormat("%d")
        self.axis_x.setTitleText("seconds ago")
        self.axis_x.setRange(0, self.MAX_TEMP_POINTS)   # 0 = now, 60 = 60 s ago
        self.axis_x.setReverse(True)                    # newest reading on the right
        self.axis_x.setTickCount(7)

        self.axis_y = QValueAxis()
        self.axis_y.setLabelFormat("%d")
        self.axis_y.setTitleText("°C")
        self.axis_y.setRange(0, 100)   # will be stretched later if needed

        # Attach the axes to the (initially empty) chart
        self.chart.addAxis(self.axis_x, Qt.AlignBottom)
        self.chart.addAxis(self.axis_y, Qt.AlignLeft)

        self.chart_view = QChartView(self.chart)
        self.chart_view.setRenderHint(QPainter.Antialiasing)
        self.chart_view.setRenderHint(QPainter.TextAntialiasing)
        layout.addWidget(self.chart_view)

        self.temp_status = QLabel("Waiting for temperature readings …")
        layout.addWidget(self.temp_status)

        self.tabs.addTab(tab, "Temperatures")

    def reset_temp_history(self):
        """Clear stored points and remove all series from the chart."""
        self.temp_history.clear()
        self.chart.removeAllSeries()
        self.temp_series.clear()
        self.axis_y.setRange(0, 100)
        self.temp_status.setText("History cleared.")

    def _on_temp_mode_changed(self, _checked):
        """Switch between curated and full sensor list."""
        # Labels differ between modes, so don't mix the two histories.
        self.reset_temp_history()
        self._update_temp_chart()

    # ------------------------------------------------------------------ #
    #  Sensor selection / reading
    # ------------------------------------------------------------------ #
    def _collect_temp_readings(self):
        """Return ({display_name: °C}, error_message_or_None)."""
        try:
            temps = psutil.sensors_temperatures()
        except Exception as exc:
            return {}, str(exc)

        if self.show_all_sensors.isChecked():
            return self._all_sensor_readings(temps), None
        return self._curated_sensor_readings(temps), None

    def _curated_sensor_readings(self, temps):
        """One line for the CPU, one for the GPU, one per physical disk."""
        readings = {}

        # --- CPU -----------------------------------------------------------
        for chip in self.CPU_CHIPS:
            entries = temps.get(chip)
            if not entries:
                continue
            entry = self._pick_entry(entries, self.CPU_LABELS)
            if entry is not None and entry.current is not None:
                readings[f"CPU ({entry.label or chip})"] = entry.current
            break

        # --- GPU -----------------------------------------------------------
        for chip, preferred in self.GPU_CHIPS.items():
            entries = temps.get(chip)
            if not entries:
                continue
            entry = self._pick_entry(entries, preferred)
            if entry is not None and entry.current is not None:
                readings[f"GPU ({entry.label or chip})"] = entry.current
            break

        # --- Disks ---------------------------------------------------------
        readings.update(self._disk_sensor_readings(all_sensors=False))
        return readings

    def _all_sensor_readings(self, temps):
        """Every sensor psutil exposes, with per-chip unique names."""
        readings = {}
        for chip, entries in temps.items():
            if chip in self.DISK_CHIPS:
                continue    # handled via sysfs below (keeps drives distinct)

            seen = {}
            for entry in entries:
                if entry.current is None:
                    continue
                base = entry.label or chip
                seen[base] = seen.get(base, 0) + 1
                suffix = "" if seen[base] == 1 else f" #{seen[base]}"
                readings[f"{chip}: {base}{suffix}"] = entry.current

        readings.update(self._disk_sensor_readings(all_sensors=True))
        return readings

    def _disk_sensor_readings(self, all_sensors=False):
        """Read disk temperatures from sysfs, keyed by real block device.

        sysfs also tells us which hwmon device belongs to which drive, so
        every disk gets its own series and a readable name.
        """
        readings = {}
        for hwmon in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
            chip = self._read_sysfs(os.path.join(hwmon, "name"))
            if chip not in self.DISK_CHIPS:
                continue

            device = self._hwmon_block_device(hwmon, chip)
            if device is None:
                continue

            model = self._read_sysfs(f"/sys/block/{device}/device/model")
            short_model = model.split()[0] if model else ""
            display = f"{device} {short_model}".strip()

            if not all_sensors:
                value = self._read_temp_value(os.path.join(hwmon, "temp1_input"))
                if value is not None:
                    readings[display] = value
                continue

            for path in sorted(glob.glob(os.path.join(hwmon, "temp*_input"))):
                value = self._read_temp_value(path)
                if value is None:
                    continue
                label = self._read_sysfs(
                    path[: -len("_input")] + "_label"
                ) or os.path.basename(path)[: -len("_input")]
                readings[f"{display}: {label}"] = value

        return readings

    @staticmethod
    def _hwmon_block_device(hwmon, chip):
        """Map a hwmon directory to its block device name (e.g. nvme0n1)."""
        # SATA drives (drivetemp): .../device/block/sda
        blocks = sorted(glob.glob(os.path.join(hwmon, "device", "block", "*")))
        if blocks:
            return os.path.basename(blocks[0])

        if chip == "nvme":
            # NVMe: .../device -> .../nvme/nvme0
            controller = os.path.basename(
                os.path.realpath(os.path.join(hwmon, "device"))
            )
            namespaces = sorted(glob.glob(f"/sys/block/{controller}n[0-9]*"))
            if namespaces:
                return os.path.basename(namespaces[0])
        return None

    @staticmethod
    def _pick_entry(entries, preferred_labels):
        """Return the first entry whose label matches, else the first entry."""
        for wanted in preferred_labels:
            for entry in entries:
                if (entry.label or "") == wanted:
                    return entry
        return entries[0] if entries else None

    @staticmethod
    def _read_sysfs(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError:
            return ""

    @classmethod
    def _read_temp_value(cls, path):
        """Read a hwmon temp*_input file (millidegrees) as °C."""
        try:
            return int(cls._read_sysfs(path)) / 1000.0
        except ValueError:
            return None

    def _update_temp_chart(self):
        """Collect temperature data and redraw the chart."""
        readings, error = self._collect_temp_readings()

        if error is not None:
            self.temp_status.setText(f"Could not read temperature sensors: {error}")
            return

        if not readings:
            if self.show_all_sensors.isChecked():
                self.temp_status.setText(
                    "No temperature sensors detected "
                    "(psutil.sensors_temperatures() returned nothing)."
                )
            else:
                self.temp_status.setText(
                    "No CPU / GPU / disk temperature sensors found. "
                    "Tick 'Show all sensors' to plot every available sensor."
                )
            return

        now = time.time()

        # ---- update per‑sensor history -----------------------------------
        for label, value in readings.items():
            hist = self.temp_history.setdefault(label, [])
            hist.append((now, value))
            # keep only the last MAX_TEMP_POINTS seconds
            while hist and (now - hist[0][0]) > self.MAX_TEMP_POINTS:
                hist.pop(0)

        # ---- rebuild series (one series per sensor) ----------------------
        # Reuse the existing QLineSeries objects: the legend stops flickering
        # and the series stay attached to their axes.
        max_temp = 0

        # Drop series whose sensor disappeared.
        for label in list(self.temp_series):
            if label not in self.temp_history:
                self.chart.removeSeries(self.temp_series.pop(label))

        for idx, (label, points) in enumerate(self.temp_history.items()):
            series = self.temp_series.get(label)
            if series is None:
                series = QLineSeries()
                series.setName(label)
                pen = QPen(QColor(self.SERIES_COLOURS[idx % len(self.SERIES_COLOURS)]))
                pen.setWidth(2)
                series.setPen(pen)
                # A series must be added to the chart *before* attaching axes.
                self.chart.addSeries(series)
                series.attachAxis(self.axis_x)
                series.attachAxis(self.axis_y)
                self.temp_series[label] = series

            series.clear()
            for ts, val in points:
                series.append(now - ts, val)   # seconds ago
                max_temp = max(max_temp, val)

        # ---- adjust Y‑axis range if needed --------------------------------
        self.axis_y.setRange(0, max(100, int(max_temp) + 10))
        # X‑axis stays static (0‑MAX_TEMP_POINTS)
        self.temp_status.setText(
            f"Live • {len(self.temp_series)} sensor(s) • "
            f"updated {time.strftime('%H:%M:%S')}"
        )

    # --------------------------------------------------------------------- #
    #  Storage (lsblk) tab
    # --------------------------------------------------------------------- #
    def init_storage_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        btn_refresh = QPushButton("Refresh Storage (lsblk)")
        btn_refresh.clicked.connect(self.load_storage)
        layout.addWidget(btn_refresh)

        self.storage_text = QTextEdit()
        self.storage_text.setReadOnly(True)
        self.storage_text.setFontFamily("Monospace")
        layout.addWidget(self.storage_text)

        self.tabs.addTab(tab, "Storage (lsblk)")

    # --------------------------------------------------------------------- #
    #  S.M.A.R.T. tab
    # --------------------------------------------------------------------- #
    def init_smart_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        btn_refresh = QPushButton("Refresh S.M.A.R.T. Data (Requires Auth)")
        btn_refresh.clicked.connect(self.load_smart)
        layout.addWidget(btn_refresh)

        self.smart_text = QTextEdit()
        self.smart_text.setReadOnly(True)
        self.smart_text.setFontFamily("Monospace")
        layout.addWidget(self.smart_text)

        self.tabs.addTab(tab, "S.M.A.R.T.")

    # --------------------------------------------------------------------- #
    #  USB (lsusb) tab
    # --------------------------------------------------------------------- #
    def init_usb_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        btn_refresh = QPushButton("Refresh USB Devices (lsusb)")
        btn_refresh.clicked.connect(self.load_usb)
        layout.addWidget(btn_refresh)

        self.usb_text = QTextEdit()
        self.usb_text.setReadOnly(True)
        self.usb_text.setFontFamily("Monospace")
        layout.addWidget(self.usb_text)

        self.tabs.addTab(tab, "USB (lsusb)")

    # --------------------------------------------------------------------- #
    #  PCI (lspci) tab
    # --------------------------------------------------------------------- #
    def init_pci_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        btn_refresh = QPushButton("Refresh PCI Devices (lspci)")
        btn_refresh.clicked.connect(self.load_pci)
        layout.addWidget(btn_refresh)

        self.pci_text = QTextEdit()
        self.pci_text.setReadOnly(True)
        self.pci_text.setFontFamily("Monospace")
        layout.addWidget(self.pci_text)

        self.tabs.addTab(tab, "PCI (lspci)")

    # --------------------------------------------------------------------- #
    #  Network tab
    # --------------------------------------------------------------------- #
    def init_network_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        controls = QHBoxLayout()
        btn_refresh = QPushButton("Refresh Network Info")
        btn_refresh.clicked.connect(self.load_network)
        controls.addWidget(btn_refresh)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.net_summary = QLabel("Collecting network information …")
        self.net_summary.setWordWrap(True)
        layout.addWidget(self.net_summary)

        self.wifi_label = QLabel()
        self.wifi_label.setStyleSheet("font-family: monospace;")
        self.wifi_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.wifi_label.setWordWrap(True)
        self.wifi_label.setVisible(False)
        layout.addWidget(self.wifi_label)

        self.net_table = QTableWidget(0, 7)
        self.net_table.setHorizontalHeaderLabels(
            ["Interface", "Type", "State", "Speed", "Duplex",
             "IPv4 address", "MAC address"]
        )
        self.net_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.net_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.net_table.verticalHeader().setVisible(False)
        header = self.net_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        layout.addWidget(self.net_table, 1)

        self.network_tab = tab
        self.tabs.addTab(tab, "Network")

    def load_network(self):
        """Populate the Network tab with interfaces and Wi-Fi details."""
        stats = psutil.net_if_stats()
        addrs = psutil.net_if_addrs()
        wireless = self._wireless_interfaces()
        primary = self._primary_interface()

        # ---- Wi-Fi details first, the table reuses the link rate ----------
        wifi_infos = {}
        for name in sorted(wireless):
            wifi_infos[name] = self._wifi_info(name)

        rows = []
        for name in sorted(stats):
            if name == "lo":
                continue
            st = stats[name]
            iface_addrs = addrs.get(name, [])
            ipv4 = self._first_address(iface_addrs, socket.AF_INET)
            mac = self._first_address(iface_addrs, psutil.AF_LINK)
            ipv6 = [
                a.address for a in iface_addrs
                if a.family == socket.AF_INET6
                and not a.address.lower().startswith("fe80")
            ]

            wifi = wifi_infos.get(name)
            kind = "Wi-Fi" if name in wireless else self._net_type(name)

            speed = self._format_speed(st.speed)
            if kind == "Wi-Fi" and wifi and wifi.get("rate"):
                speed = wifi["rate"]

            rows.append({
                "name": name,
                "type": kind,
                "state": "Up" if st.isup else "Down",
                "speed": speed,
                "duplex": self._format_duplex(st.duplex),
                "ipv4": ipv4,
                "mac": mac,
                "ipv6": ipv6,
            })

        # ---- summary ------------------------------------------------------
        if primary is None:
            # No /proc/net/route (or no default route): use the first up
            # interface that actually has an IPv4 address.
            for info in rows:
                if info["state"] == "Up" and info["ipv4"] != "—":
                    primary = info["name"]
                    break

        if primary and primary in stats:
            st = stats[primary]
            kind = "Wi-Fi" if primary in wireless else self._net_type(primary)
            parts = [f"{primary} ({kind})"]
            speed = self._format_speed(st.speed)
            if kind == "Wi-Fi" and wifi_infos.get(primary, {}).get("rate"):
                speed = wifi_infos[primary]["rate"]
            if speed != "—":
                parts.append(speed)
            duplex = self._format_duplex(st.duplex)
            if duplex != "—":
                parts.append(f"{duplex} duplex")
            ipv4 = self._first_address(addrs.get(primary, []), socket.AF_INET)
            if ipv4:
                parts.append(ipv4)
            wifi = wifi_infos.get(primary)
            if wifi and wifi.get("ssid"):
                parts.append(f'SSID "{wifi["ssid"]}"')
            self.net_summary.setText("Primary connection: " + " • ".join(parts))
        else:
            self.net_summary.setText("No active network connection detected.")

        # ---- interface table ---------------------------------------------
        self.net_table.setRowCount(len(rows))
        for row, info in enumerate(rows):
            values = [
                info["name"], info["type"], info["state"], info["speed"],
                info["duplex"], info["ipv4"], info["mac"],
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 2:
                    item.setForeground(
                        QColor("#81c784" if info["state"] == "Up" else "#ff6f61")
                    )
                if col == 5 and info["ipv6"]:
                    item.setToolTip("IPv6:\n" + "\n".join(info["ipv6"]))
                self.net_table.setItem(row, col, item)

        # ---- Wi-Fi details -------------------------------------------------
        blocks = []
        for name in sorted(wireless):
            blocks.append(self._format_wifi_block(name, wifi_infos[name]))
        if blocks:
            self.wifi_label.setText("\n".join(blocks))
            self.wifi_label.setVisible(True)
        else:
            self.wifi_label.setVisible(False)

    # ------------------------------------------------------------------ #
    #  Network helpers
    # ------------------------------------------------------------------ #
    def _wireless_interfaces(self):
        """Names of interfaces that have a /sys/class/net/*/wireless dir."""
        result = set()
        for path in glob.glob("/sys/class/net/*/wireless"):
            result.add(os.path.basename(os.path.dirname(path)))
        return result

    @staticmethod
    def _first_address(entries, family):
        for entry in entries:
            if entry.family == family and entry.address:
                return entry.address
        return "—"

    @staticmethod
    def _net_type(name):
        raw = PopHoodVitalsApp._read_sysfs(f"/sys/class/net/{name}/type")
        try:
            type_id = int(raw)
        except ValueError:
            return "Unknown"
        label = PopHoodVitalsApp.NET_TYPES.get(type_id, f"Type {type_id}")
        # Ethernet-like interfaces without a backing device are virtual
        # (bridges, veth pairs, VPN leak-protection devices, …).
        if type_id == 1 and not os.path.exists(f"/sys/class/net/{name}/device"):
            return "Virtual Ethernet"
        return label

    @staticmethod
    def _format_speed(speed):
        if not speed:
            return "—"
        if speed >= 1000:
            return f"{speed / 1000:g} Gb/s"
        return f"{speed} Mb/s"

    @staticmethod
    def _format_duplex(duplex):
        if duplex == psutil.NIC_DUPLEX_FULL:
            return "Full"
        if duplex == psutil.NIC_DUPLEX_HALF:
            return "Half"
        return "—"

    @staticmethod
    def _primary_interface():
        """Interface of the IPv4 default route with the lowest metric."""
        routes = []
        try:
            with open("/proc/net/route", "r", encoding="utf-8") as fh:
                next(fh, None)
                for line in fh:
                    fields = line.split()
                    if len(fields) >= 8 and fields[1] == "00000000":
                        try:
                            routes.append((int(fields[6]), fields[0]))
                        except ValueError:
                            continue
        except OSError:
            return None
        return min(routes)[1] if routes else None

    @staticmethod
    def _run_net_cmd(cmd):
        """Run a small network utility, returning stdout or ''."""
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=2, check=False
            )
            return result.stdout.strip() if result.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    def _wifi_info(self, iface):
        """Best-effort Wi-Fi details, using iw → nmcli → iwgetid → sysfs."""
        info = {
            "ssid": None, "signal_dbm": None, "signal_pct": None,
            "rate": None, "freq": None, "security": None,
        }

        # 1) iw dev <iface> link
        out = self._run_net_cmd(["iw", "dev", iface, "link"])
        if out and "Not connected" not in out:
            match = re.search(r"^\s*SSID:\s*(.+)$", out, re.MULTILINE)
            if match:
                info["ssid"] = match.group(1).strip()
            match = re.search(r"^\s*signal:\s*(-?\d+)\s*dBm", out, re.MULTILINE)
            if match:
                info["signal_dbm"] = int(match.group(1))
            match = re.search(
                r"^\s*tx bitrate:\s*([\d.]+)\s*MBit/s", out, re.MULTILINE
            )
            if match:
                info["rate"] = f"{float(match.group(1)):g} Mb/s"
            match = re.search(r"^\s*freq:\s*([\d.]+)", out, re.MULTILINE)
            if match:
                info["freq"] = float(match.group(1))

        # 2) nmcli (also gives security, which iw does not report)
        if info["ssid"] is None or info["security"] is None:
            out = self._run_net_cmd([
                "nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,RATE,SECURITY",
                "dev", "wifi",
            ])
            for line in out.splitlines():
                if not line.startswith("*"):
                    continue
                fields = [f.replace("\\:", ":") for f in re.split(r"(?<!\\):", line)]
                if len(fields) < 5:
                    continue
                if info["ssid"] is None and fields[1]:
                    info["ssid"] = fields[1]
                if info["signal_pct"] is None and fields[2]:
                    try:
                        info["signal_pct"] = int(fields[2])
                    except ValueError:
                        pass
                if info["rate"] is None and fields[3]:
                    info["rate"] = fields[3].replace("MB/s", "Mb/s")
                if fields[4]:
                    info["security"] = fields[4]
                break

        # 3) iwgetid -r <iface>
        if info["ssid"] is None:
            out = self._run_net_cmd(["iwgetid", "-r", iface])
            if out:
                info["ssid"] = out

        # 4) /proc/net/wireless gives signal even without iw/nmcli
        try:
            with open("/proc/net/wireless", "r", encoding="utf-8") as fh:
                for line in fh:
                    name, sep, rest = line.partition(":")
                    if not sep or name.strip() != iface:
                        continue
                    fields = rest.split()
                    # status quality level noise ...
                    quality = float(fields[1].rstrip("."))
                    level = float(fields[2].rstrip("."))
                    if info["signal_pct"] is None:
                        info["signal_pct"] = round(quality / 70 * 100)
                    if info["signal_dbm"] is None:
                        info["signal_dbm"] = int(level)
                    break
        except (OSError, IndexError, ValueError):
            pass

        return info

    @staticmethod
    def _format_wifi_block(iface, info):
        lines = [f"Wi-Fi:     {iface}"]
        lines.append(f"SSID:      {info['ssid'] or 'unknown'}")

        if info["signal_dbm"] is not None:
            signal = f"{info['signal_dbm']} dBm"
            if info["signal_pct"] is not None:
                signal += f" ({info['signal_pct']}%)"
            lines.append(f"Signal:    {signal}")
        elif info["signal_pct"] is not None:
            lines.append(f"Signal:    {info['signal_pct']}%")

        if info["freq"]:
            freq = info["freq"]
            if freq < 3000:
                band = "2.4 GHz"
            elif freq < 5925:
                band = "5 GHz"
            else:
                band = "6 GHz"
            lines.append(f"Band:      {band} ({freq:g} MHz)")
        if info["rate"]:
            lines.append(f"TX rate:   {info['rate']}")
        if info["security"]:
            lines.append(f"Security:  {info['security']}")
        return "\n".join(lines)

    # --------------------------------------------------------------------- #
    #  Network Traffic tab – live throughput (last 60 s)
    # --------------------------------------------------------------------- #
    def init_network_traffic_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        # [(monotonic timestamp, receive B/s, send B/s)]
        self.net_history = []
        self.net_totals = {"rx": 0.0, "tx": 0.0}
        # (timestamp, bytes_recv, bytes_sent) for the selected interface
        self.net_last_sample = None
        self.net_iface = None

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Interface:"))
        self.net_iface_combo = QComboBox()
        self.net_iface_combo.setMinimumWidth(180)
        self.net_iface_combo.currentIndexChanged.connect(
            self._on_net_iface_changed
        )
        controls.addWidget(self.net_iface_combo)

        btn_reset = QPushButton("Reset History")
        btn_reset.clicked.connect(self.reset_net_history)
        controls.addWidget(btn_reset)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.net_traffic_summary = QLabel("Collecting network traffic …")
        self.net_traffic_summary.setWordWrap(True)
        self.net_traffic_summary.setToolTip(
            "Session totals count from the last interface change or reset."
        )
        layout.addWidget(self.net_traffic_summary)

        # ---- chart --------------------------------------------------------
        self.net_chart = QChart()
        self.net_chart.setTheme(QChart.ChartThemeDark)
        self.net_chart.setTitle("Network Traffic (last 60 s)")
        self.net_chart.setBackgroundBrush(QColor(self.CHART_BG_COLOR))
        self.net_chart.legend().setVisible(True)

        self.net_axis_x = QValueAxis()
        self.net_axis_x.setLabelFormat("%d")
        self.net_axis_x.setTitleText("seconds ago")
        self.net_axis_x.setRange(0, self.MAX_NET_POINTS)
        self.net_axis_x.setReverse(True)      # newest sample on the right
        self.net_axis_x.setTickCount(7)

        self.net_axis_y = QValueAxis()
        self.net_axis_y.setLabelFormat("%.1f")
        self.net_axis_y.setTitleText("Speed")
        self.net_axis_y.setRange(0, 1)
        self.net_axis_y.setTickCount(6)

        self.net_chart.addAxis(self.net_axis_x, Qt.AlignBottom)
        self.net_chart.addAxis(self.net_axis_y, Qt.AlignLeft)

        self.net_rx_series = QLineSeries()
        self.net_rx_series.setName("Download")
        pen = QPen(QColor("#61a0ff"))
        pen.setWidth(2)
        self.net_rx_series.setPen(pen)

        self.net_tx_series = QLineSeries()
        self.net_tx_series.setName("Upload")
        pen = QPen(QColor("#ffb74d"))
        pen.setWidth(2)
        self.net_tx_series.setPen(pen)

        # Series must be added to the chart before attaching axes.
        for series in (self.net_rx_series, self.net_tx_series):
            self.net_chart.addSeries(series)
            series.attachAxis(self.net_axis_x)
            series.attachAxis(self.net_axis_y)

        self.net_chart_view = QChartView(self.net_chart)
        self.net_chart_view.setRenderHint(QPainter.Antialiasing)
        self.net_chart_view.setRenderHint(QPainter.TextAntialiasing)
        layout.addWidget(self.net_chart_view, 1)

        self.net_traffic_status = QLabel("Waiting for traffic samples …")
        layout.addWidget(self.net_traffic_status)

        self.net_traffic_tab = tab
        self.tabs.addTab(tab, "Network Traffic")

        self._refresh_net_interfaces()

    def _refresh_net_interfaces(self):
        """Rebuild the interface picker, preserving the choice if possible."""
        try:
            stats = psutil.net_if_stats()
        except Exception:
            stats = {}

        names = sorted(name for name in stats if name != "lo")
        primary = self._primary_interface()
        if primary not in names:
            primary = None

        wanted = self.net_iface
        if wanted not in names:
            wanted = (
                primary
                or self._first_active_interface(names, stats)
                or (names[0] if names else None)
            )

        blocked = self.net_iface_combo.blockSignals(True)
        self.net_iface_combo.clear()
        for name in names:
            label = f"{name} (primary)" if name == primary else name
            self.net_iface_combo.addItem(label, name)
        index = self.net_iface_combo.findData(wanted) if wanted else -1
        if index >= 0:
            self.net_iface_combo.setCurrentIndex(index)
        self.net_iface_combo.blockSignals(blocked)

        if wanted is None:
            self.net_iface = None
            self.net_last_sample = None
            self.net_history.clear()
            self.net_rx_series.clear()
            self.net_tx_series.clear()
            self.net_axis_y.setRange(0, 1)
            self.net_chart.setTitle("Network Traffic (last 60 s)")
            self.net_traffic_summary.setText("No network interfaces found.")
            self.net_traffic_status.setText("")
            return

        if wanted != self.net_iface:
            self._set_net_interface(wanted)

    @staticmethod
    def _first_active_interface(names, stats):
        """Fallback default: an up interface with IPv4, else any up one."""
        try:
            addrs = psutil.net_if_addrs()
        except Exception:
            addrs = {}
        for name in names:
            st = stats.get(name)
            if st and st.isup and any(
                a.family == socket.AF_INET and a.address
                for a in addrs.get(name, [])
            ):
                return name
        for name in names:
            st = stats.get(name)
            if st and st.isup:
                return name
        return None

    def _on_net_iface_changed(self, _index):
        name = self.net_iface_combo.currentData()
        if name and name != self.net_iface:
            self._set_net_interface(name)

    def _set_net_interface(self, name):
        """Switch interfaces and start a fresh history and session total."""
        self.net_iface = name
        self.net_history.clear()
        self.net_totals = {"rx": 0.0, "tx": 0.0}
        self.net_rx_series.clear()
        self.net_tx_series.clear()
        self.net_axis_y.setRange(0, 1)
        self.net_chart.setTitle(f"Network Traffic – {name} (last 60 s)")
        self.net_traffic_summary.setText(f"{name} • waiting for first sample …")
        self.net_traffic_status.setText("Waiting for traffic samples …")
        self._baseline_net_sample()

    def _baseline_net_sample(self):
        """Remember the counters so the next tick measures a full interval."""
        if not self.net_iface:
            self.net_last_sample = None
            return
        try:
            counters = psutil.net_io_counters(pernic=True).get(self.net_iface)
        except Exception:
            counters = None
        if counters is None:
            self.net_last_sample = None
            self.net_traffic_status.setText(
                f"No traffic counters available for {self.net_iface}."
            )
            return
        self.net_last_sample = (
            time.monotonic(), counters.bytes_recv, counters.bytes_sent
        )

    def reset_net_history(self):
        """Clear the chart and session totals, then rebaseline the counters."""
        self.net_history.clear()
        self.net_totals = {"rx": 0.0, "tx": 0.0}
        self.net_rx_series.clear()
        self.net_tx_series.clear()
        self.net_axis_y.setRange(0, 1)
        self._baseline_net_sample()
        if self.net_iface:
            self.net_traffic_summary.setText(
                f"{self.net_iface} • history and session totals cleared"
            )
        else:
            self.net_traffic_summary.setText("No network interface selected.")
        self.net_traffic_status.setText("Waiting for traffic samples …")

    def _update_net_traffic(self):
        """Sample counters once per second and refresh the traffic chart."""
        if not self.net_iface:
            return

        try:
            counters = psutil.net_io_counters(pernic=True).get(self.net_iface)
        except Exception as exc:
            self.net_traffic_status.setText(
                f"Could not read traffic counters: {exc}"
            )
            return

        if counters is None:
            # The interface disappeared (VPN down, USB NIC unplugged, …).
            self.net_last_sample = None
            self.net_traffic_status.setText(
                f"{self.net_iface} is no longer present; refreshing …"
            )
            self._refresh_net_interfaces()
            return

        now = time.monotonic()
        recv, sent = counters.bytes_recv, counters.bytes_sent

        if self.net_last_sample is None:
            self.net_last_sample = (now, recv, sent)
            self.net_traffic_status.setText("Waiting for the next sample …")
            return

        last_time, last_recv, last_sent = self.net_last_sample
        elapsed = now - last_time
        if elapsed <= 0:
            return

        # Counters reset when an interface is restarted. Never let that show
        # up as a negative delta or an absurd spike.
        rx_delta = max(0, recv - last_recv)
        tx_delta = max(0, sent - last_sent)

        self.net_last_sample = (now, recv, sent)
        self.net_totals["rx"] += rx_delta
        self.net_totals["tx"] += tx_delta

        self.net_history.append((
            now, rx_delta / elapsed, tx_delta / elapsed
        ))
        while (
            self.net_history
            and now - self.net_history[0][0] > self.MAX_NET_POINTS
        ):
            self.net_history.pop(0)

        self._render_net_traffic(now)

    def _render_net_traffic(self, now):
        """Redraw the chart and summary from the stored samples."""
        if not self.net_history:
            return

        max_rate = max(max(rx, tx) for _, rx, tx in self.net_history)
        divisor, unit, axis_max = self._net_axis_scale(max_rate)

        self.net_axis_y.setTitleText(f"Speed ({unit})")
        self.net_axis_y.setRange(0, axis_max)
        self.net_axis_y.setLabelFormat("%.1f" if axis_max < 10 else "%.0f")

        self.net_rx_series.clear()
        self.net_tx_series.clear()
        for ts, rx, tx in self.net_history:
            x = now - ts
            self.net_rx_series.append(x, rx / divisor)
            self.net_tx_series.append(x, tx / divisor)

        _, rx, tx = self.net_history[-1]
        self.net_traffic_summary.setText(
            f"{self.net_iface} • ↓ {self._format_rate(rx)} • "
            f"↑ {self._format_rate(tx)} • "
            f"session ↓ {self._format_bytes(self.net_totals['rx'])} • "
            f"↑ {self._format_bytes(self.net_totals['tx'])}"
        )
        samples = len(self.net_history)
        plural = "" if samples == 1 else "s"
        self.net_traffic_status.setText(
            f"Live • {samples} sample{plural} • "
            f"updated {time.strftime('%H:%M:%S')}"
        )

    @classmethod
    def _net_axis_scale(cls, max_rate):
        """Pick a readable unit and a rounded maximum for the Y axis."""
        if max_rate >= 1e9:
            divisor, unit, floor = 1e9, "GB/s", 1.0
        elif max_rate >= 1e6:
            divisor, unit, floor = 1e6, "MB/s", 1.0
        elif max_rate >= 1e3:
            divisor, unit, floor = 1e3, "KB/s", 10.0
        else:
            divisor, unit, floor = 1.0, "B/s", 100.0

        axis_max = max(
            floor, cls._nice_axis_max(max_rate / divisor * 1.15)
        )
        return divisor, unit, axis_max

    @staticmethod
    def _nice_axis_max(value):
        """Round an axis maximum up to a readable 1/1.5/2/3/5/7.5 step."""
        if value <= 0:
            return 1.0
        magnitude = 10 ** math.floor(math.log10(value))
        for step in (1, 1.5, 2, 3, 5, 7.5, 10):
            if value <= step * magnitude:
                return step * magnitude
        return 10 * magnitude

    @staticmethod
    def _format_rate(bytes_per_second):
        if bytes_per_second >= 1e9:
            return f"{bytes_per_second / 1e9:.2f} GB/s"
        if bytes_per_second >= 1e6:
            return f"{bytes_per_second / 1e6:.2f} MB/s"
        if bytes_per_second >= 1e3:
            return f"{bytes_per_second / 1e3:.1f} KB/s"
        return f"{bytes_per_second:.0f} B/s"

    @staticmethod
    def _format_bytes(count):
        if count >= 1e9:
            return f"{count / 1e9:.2f} GB"
        if count >= 1e6:
            return f"{count / 1e6:.1f} MB"
        if count >= 1e3:
            return f"{count / 1e3:.1f} KB"
        return f"{count:.0f} B"

    # --------------------------------------------------------------------- #
    #  Live‑metrics updater (CPU, RAM, disks, also triggers temperature refresh)
    # --------------------------------------------------------------------- #
    def update_metrics(self):
        # CPU
        cpu_percent = psutil.cpu_percent(interval=None)
        self.cpu_progress.setValue(int(cpu_percent))
        self.cpu_label.setText(f"CPU Usage: {cpu_percent}%")

        # Memory
        mem = psutil.virtual_memory()
        used_gb = mem.used / (1024**3)
        total_gb = mem.total / (1024**3)
        self.mem_progress.setValue(int(mem.percent))
        self.mem_label.setText(
            f"Memory Usage: {used_gb:.2f} GB / {total_gb:.2f} GB ({mem.percent}%)"
        )

        # Disk usage summary – one row per device.  btrfs subvolumes and bind
        # mounts all share the same device, so collapse them into one entry.
        by_device = {}
        for part in psutil.disk_partitions(all=False):
            device = part.device or part.mountpoint
            # de-duplicate repeated mountpoint entries (e.g. /proc/mounts)
            by_device.setdefault(device, {})[part.mountpoint] = part

        disk_info = []
        for device, mounts in by_device.items():
            part = self._representative_mount(mounts.values())
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except (PermissionError, OSError):
                continue
            used = usage.used / (1024**3)
            total = usage.total / (1024**3)
            extra = f" (+{len(mounts) - 1} submounts)" if len(mounts) > 1 else ""
            disk_info.append((
                part.mountpoint,
                f"Device: {device} | Mount: {part.mountpoint}{extra} | "
                f"FS: {part.fstype} | "
                f"Used: {used:.2f}/{total:.2f} GB ({usage.percent}%)",
            ))

        disk_info.sort(key=lambda item: item[0])
        self.disk_text.setText(
            "\n".join(line for _, line in disk_info)
            or "No disk information available."
        )

    @staticmethod
    def _representative_mount(parts):
        """Pick the mount to report for a device: '/' first, else shallowest."""
        for part in parts:
            if part.mountpoint == "/":
                return part
        return min(
            parts,
            key=lambda p: (p.mountpoint.count("/"), len(p.mountpoint), p.mountpoint),
        )

    # --------------------------------------------------------------------- #
    #  Helper to run external commands (lsblk, lsusb, lspci, etc.)
    # --------------------------------------------------------------------- #
    def run_cmd(self, cmd):
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, check=True
            )
            return result.stdout.strip()
        except Exception as e:
            return f"Error executing {' '.join(cmd)}: {e}"

    # --------------------------------------------------------------------- #
    #  Loaders for each tab (text‑based)
    # --------------------------------------------------------------------- #
    def load_command_data(self):
        #self.load_temperatures()
        self.load_storage()
        self.load_usb()
        self.load_pci()
        self.load_network()

    def _on_tab_changed(self, index):
        """Refresh data that can change while the app is running."""
        if self.tabs.widget(index) is self.network_tab:
            self.load_network()
        elif self.tabs.widget(index) is self.net_traffic_tab:
            self._refresh_net_interfaces()

    def load_temperatures(self):
        lines = []
        try:
            temps = psutil.sensors_temperatures()
            if not temps:
                lines.append("No temperature sensors detected or supported.")
            else:
                for name, entries in temps.items():
                    lines.append(f"[{name}]")
                    for e in entries:
                        label = f" ({e.label})" if e.label else ""
                        high = f" | High: {e.high}°C" if e.high else ""
                        crit = f" | Critical: {e.critical}°C" if e.critical else ""
                        lines.append(
                            f"  •{label} Current: {e.current}°C{high}{crit}"
                        )
                    lines.append("")
        except Exception as e:
            lines.append(f"Error fetching temperatures: {e}")

        # Ensure the text widget exists before setting text
        if hasattr(self, "temps_text"):
            self.temps_text.setText("\n".join(lines))
        else:
            # Create a hidden placeholder if the UI never shows the text view
            self.temps_text = QTextEdit()
            self.temps_text.setReadOnly(True)
            self.temps_text.setText("\n".join(lines))

    def load_storage(self):
        self.storage_text.setText(self.run_cmd(["lsblk"]))

    def load_smart(self):
        smart_output = []

        drives = self._smart_drives()
        if not drives:
            smart_output.append(
                "No physical drives found under /sys/block."
            )
            self.smart_text.setText("\n".join(smart_output))
            return

        smartctl = self._find_tool(
            "smartctl", ("/usr/sbin", "/usr/local/sbin", "/sbin", "/usr/bin", "/bin")
        )
        if smartctl is None:
            smart_output.append(
                "smartctl was not found.\n\n"
                "Install the 'smartmontools' package (same name on Fedora, "
                "Ubuntu, Arch and openSUSE) and try again."
            )
            self.smart_text.setText("\n".join(smart_output))
            return

        shell = self._find_tool("sh", ("/bin", "/usr/bin"))
        if shell is None:
            smart_output.append("No POSIX shell (/bin/sh) found.")
            self.smart_text.setText("\n".join(smart_output))
            return

        backend, prefix = self._privilege_backend()
        if backend is None:
            smart_output.append(
                "No privilege-escalation tool found.\n\n"
                "PopHood Vitals needs root to read S.M.A.R.T. data. Install "
                "polkit (which provides 'pkexec'; included by default on "
                "Fedora, Ubuntu, KDE and GNOME desktops) or configure "
                "passwordless sudo for smartctl."
            )
            self.smart_text.setText("\n".join(smart_output))
            return

        if backend == "pkexec":
            smart_output.append(
                "A system authentication dialog (polkit) will pop up to grant "
                "root access for smartctl.\n"
            )

        # One authentication prompt for all drives. The marker lets us split
        # the combined output back into per-drive blocks.
        marker = "@@@DRIVE:"
        cmd_str = "; ".join(
            f'echo "{marker}{d}@@@"; '
            f"{shlex.quote(smartctl)} -a {shlex.quote(d)}"
            for d in drives
        )

        try:
            # Do not use check=True: smartctl reports warnings through
            # non-zero exit codes.
            result = self._run_with_auth_dialog(
                [*prefix, shell, "-c", cmd_str]
            )

            if result.returncode in (126, 127):
                err = result.stderr.strip()
                if "No authentication agent" in err:
                    smart_output.append(
                        "No polkit authentication agent is running.\n"
                        "This is common over SSH or in minimal window "
                        "managers. Start a desktop session (GNOME/KDE/XFCE "
                        "provide an agent), or configure passwordless sudo."
                    )
                else:
                    smart_output.append(
                        "Authentication was cancelled or not granted — "
                        "no S.M.A.R.T. data was collected."
                    )
                if err:
                    smart_output.append(f"({err})")
            elif not result.stdout.strip():
                err = result.stderr.strip() or (
                    f"{backend} exited with code {result.returncode}"
                )
                if "password is required" in err:
                    smart_output.append(
                        "sudo needs a password and this app cannot prompt for "
                        "one. Configure passwordless sudo for smartctl, or "
                        "install polkit (pkexec)."
                    )
                else:
                    smart_output.append(
                        f"Could not retrieve S.M.A.R.T. data:\n{err}"
                    )
            else:
                for chunk in result.stdout.split(marker)[1:]:
                    drive, _, body = chunk.partition("@@@")
                    smart_output.append(f"=== S.M.A.R.T. Report for {drive} ===")
                    smart_output.append(body.strip() or "(no output)")
                    smart_output.append("\n" + "=" * 50 + "\n")
                if result.stderr.strip():
                    smart_output.append("stderr:\n" + result.stderr.strip())
        except subprocess.TimeoutExpired:
            smart_output.append(
                "smartctl timed out after 120 seconds — a drive may be "
                "unresponsive."
            )
        except Exception as e:
            smart_output.append(f"Unexpected error while running smartctl: {e}")

        self.smart_text.setText("\n".join(smart_output))

    @staticmethod
    def _smart_drives():
        """Whole physical block devices: SATA, NVMe, virtio, MMC, etc."""
        skip = ("loop", "ram", "zram", "dm-", "md", "sr", "fd")
        keep = ("sd", "hd", "vd", "xvd", "nvme", "mmcblk")
        drives = []
        for path in sorted(glob.glob("/sys/block/*")):
            name = os.path.basename(path)
            if name.startswith(skip) or not name.startswith(keep):
                continue
            drives.append(f"/dev/{name}")
        return drives

    @staticmethod
    def _find_tool(name, extra_dirs=()):
        """Locate an executable even when PATH is minimal (GUI sessions)."""
        path = shutil.which(name)
        if path:
            return path
        for directory in extra_dirs:
            candidate = os.path.join(directory, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return None

    @classmethod
    def _privilege_backend(cls):
        """Return (name, argv_prefix) for the best available escalation tool.

        pkexec/polkit is the freedesktop standard and is used by GNOME, KDE,
        XFCE, Fedora and Ubuntu alike.  ``sudo -n`` is a fallback for systems
        without polkit that have passwordless sudo configured.
        """
        pkexec = cls._find_tool("pkexec", ("/usr/bin", "/bin"))
        if pkexec:
            return "pkexec", [pkexec]
        sudo = cls._find_tool("sudo", ("/usr/bin", "/bin"))
        if sudo:
            return "sudo", [sudo, "-n"]
        return None, None

    def _run_with_auth_dialog(self, argv):
        """Run argv, stepping aside while the polkit dialog is shown.

        The authentication window belongs to the polkit agent, so the app
        cannot raise it directly (and Wayland forbids raising foreign
        windows).  On some desktops — notably KDE with focus-stealing
        prevention — it can open *behind* the main window.  Hiding our window
        while authentication is pending makes sure the dialog is visible; the
        window (and its maximized/full-screen state) is restored afterwards.
        """
        is_pkexec = os.path.basename(argv[0]) == "pkexec"
        if not is_pkexec or not self.isVisible():
            return subprocess.run(
                argv, capture_output=True, text=True, check=False, timeout=120
            )

        was_maximized = self.isMaximized()
        was_fullscreen = self.isFullScreen()
        self.hide()
        QApplication.processEvents()   # let the window manager unmap us
        try:
            return subprocess.run(
                argv, capture_output=True, text=True, check=False, timeout=120
            )
        finally:
            self.show()
            if was_fullscreen:
                self.showFullScreen()
            elif was_maximized:
                self.showMaximized()
            self.raise_()
            self.activateWindow()

    def load_usb(self):
        self.usb_text.setText(self.run_cmd(["lsusb"]))

    def load_pci(self):
        self.pci_text.setText(self.run_cmd(["lspci"]))

# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setApplicationName("PopHood Vitals")
    app.setDesktopFileName("pophood-vitals")
    window = PopHoodVitalsApp()
    window.show()
    sys.exit(app.exec())
