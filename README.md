# Remote PC Control

Minimalist local Wi-Fi Web Dashboard to control a Windows PC from an **iPhone** or another computer on the same network — no VPN or cloud relay required.

## Features
- **Audio & Media:** Master Volume slider + quick steps (`-10%`, `-5%`, `+5%`, `+10%`), Mute/Unmute, per-app Windows audio mixer, and Media keys (`Prev`, `Play/Pause`, `Next`).
- **Quick App Launch:** Auto-discovers installed Windows Start Menu apps, lets you pin favorite tiles, add custom `.exe`/`.lnk`/URLs, and open links directly in the PC browser.
- **System Telemetry & Task Killer:** Real-time CPU, RAM, Network, Storage, Uptime, optional NVIDIA GPU stats, plus process search/grouping and safe task termination (protected Windows system processes are blocked).
- **Power & Display:** Display Off, Lock PC, Sleep, Restart, Shutdown (3-second abortable timer), and Cancel Timer.
- **iPhone Ready:** Built-in LAN URL + offline SVG QR code banner, PIN protection (`config.json`), and Night / Warm Paper minimalist themes.
- **Roadmap Tab:** Pre-laid Milestone 2–4 placeholders (including the researched [AI-to-AI Bridge](docs/AI_BRIDGE_RESEARCH.md)).

## Setup on a Windows PC
1. Copy `remote-pc-control` to the target PC (safe to place inside a Syncthing folder; Python virtual environments are stored per-machine under `%LOCALAPPDATA%\RemotePCControl` so synced machines never conflict).
2. Run **`setup.bat`** (auto-detects standard or embeddable Python 3.10+ and installs dependencies).
3. Right-click **`allow_firewall.bat`** -> **Run as administrator** (allows inbound TCP port `38417`).
4. Edit **`config.json`** to customize the access PIN (default `1234`, set `""` to disable) or port.
5. Run **`install_start_menu.bat`** to add **Remote PC Control** to the Windows Start Menu, and optionally **`install_startup.bat`** to start silently on login.

## iPhone Usage
1. Launch **Remote PC Control** from the PC Start Menu — the browser opens with your LAN link and QR code.
2. Scan the QR code with the iPhone Camera (on the same Wi-Fi) -> open in Safari -> tap **Share** -> **Add to Home Screen**.
