# PopHood Vitals

A focused hardware & system dashboard for Linux. One window with the machine
details you actually reach for — distro, kernel, CPU, GPU, RAM, live metrics,
sensors, disks and network — without a wall of terminal output.

![PopHood Vitals – System Info tab](assets/screenshot-system-info.png)

## What it does

PopHood Vitals is a read-only viewer. It never changes your system: it collects
data from `/proc`, `/sys`, `psutil`, and the standard Linux tools (`lsblk`,
`lspci`, `lsusb`, `smartctl`). No telemetry, no network calls, no accounts.

| Tab | What it shows |
| --- | --- |
| **System Info** | Distribution, kernel, CPU model/cores/threads, GPU, usable RAM |
| **Overview Metrics** | Live CPU, memory and disk usage |
| **Processes** | Top 10 by total CPU, or per-core, sampled over a real interval |
| **Temperatures** | hwmon sensors with a 60-second chart |
| **Storage** | `lsblk` tree with sizes, models and mount points |
| **S.M.A.R.T.** | Drive health via `smartctl` (asks for admin rights with polkit) |
| **USB** | `lsusb` devices |
| **PCI** | `lspci` devices |
| **Network** | Interfaces, addresses and link state |
| **Network Traffic** | Live download/upload with a 60-second chart |
| **About** | Version and credits |

![Overview tab](assets/screenshot-overview.png)

## Install

### AppImage (no Python required)

Download `PopHood-Vitals-x86_64.AppImage` from the
[latest release](../../releases/latest), then run:

```bash
chmod +x PopHood-Vitals-x86_64.AppImage
./PopHood-Vitals-x86_64.AppImage
```

Double-clicking works too, once the file is executable.

Requirements:

- x86_64 Linux
- glibc **2.34+** — Ubuntu 22.04+, Debian 12+, Fedora 35+, Arch/CachyOS
- `libfuse2` to mount the AppImage (`fuse2` on Arch, `libfuse2` on Debian/Ubuntu)

### From source

Requires Python 3.10+.

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/python app.py
```

## Build the AppImage

The build bundles a portable Python runtime, PySide6 and psutil, then packs an
AppDir with `appimagetool`:

```bash
scripts/build_appimage.sh    # writes dist/PopHood-Vitals-x86_64.AppImage
scripts/install_appimage.sh  # installs to ~/Applications + desktop entry
```

The first build downloads the pinned portable Python and `appimagetool`
(about 40 MB total). Everything else comes from the local `venv`.

## Notes and limitations

- **GUI only.** A headless server needs a desktop session, VNC or X11 forwarding.
- **Sensors are best-effort.** Common desktop CPU/GPU/NVMe hwmon sensors are
  covered; server BMC/IPMI sensors, fans and pumps may not appear.
- **S.M.A.R.T. needs root.** `smartctl` is called through `pkexec` (polkit), with
  `sudo -n` as a fallback for passwordless sudo setups.
- **Host tools are not bundled.** `lsblk`, `lspci`, `lsusb` and `smartctl` come
  from the system, so missing tools show a message instead of crashing.
- **Containers** may report host CPU/RAM limits rather than cgroup limits.
- The AppImage does not auto-update; rebuild and reinstall to upgrade.

## Credits

![About tab](assets/screenshot-about.png)

| Role | Name |
| --- | --- |
| Senior Developer | DeepSeek V4.1 Flash Free |
| Lead Noob | Bjørn Helge Alnes |

Built with [PySide6](https://doc.qt.io/qtforpython/) and
[psutil](https://github.com/giampaolo/psutil).

## License

MIT — see [LICENSE](LICENSE).
