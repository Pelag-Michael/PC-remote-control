# Remote PC Control

Minimalist Web Dashboard to control a Windows PC from an **iPhone** or another computer over local Wi-Fi — with optional **Outside Access** via Tailscale.

## Implemented Features
- **Multi-PC Switcher & Wi-Fi Discovery:** Tap the PC hostname in the top bar to add multiple Windows PCs (each with its own PIN) or scan local Wi-Fi (`/api/peers/discover`) and switch between them in 1 tap from one iPhone/browser dashboard.
- **Audio & Media (M1 + M2):** Master Volume slider, Mute/Unmute, per-app Windows audio mixer, Media keys (`Prev`, `Play/Pause`, `Next`), **Output Device Switcher** (Speakers / Headphones), and **Sleep & Media Timer** (`15m` / `30m` / `60m`).
- **Apps, Spotify, Scenes & Clipboard (M1 + M3):** Start Menu auto-discovery, pinned quick-launch tiles, **Zero-Setup Spotify Controller** (auto-shown in `Apps` when Spotify is running: Now Playing, Offline Mode toggle, and saved playlist/track URIs), Open URL on PC, **One-Tap Scenes**, and **Clipboard Sync**.
- **Live Terminal & AI CLI Console (M3):** Windows ConPTY terminal (`pywinpty`) inside the Web UI for `PowerShell`, `CMD`, `agy`, `claude`, or `codex`, with Read-Only lock and mobile quick-keys.
- **AI-to-AI Bridge & Remote CLI MCP (M3):** Local SQLite job queue (`/api/agent/*`), HMAC-SHA256 peer auth, IoC long-poll (`/api/agent/wait`), human Approve/Reject gate in the UI, Kill Switch, optional `Kellysync 2` mailbox fallback, `agent_bridge_cli.py`, and `agent_mcp.py` (`peer_*` + `remote_cli_presets`, `remote_cli_sessions`, `remote_cli_start`, `remote_cli_send`, `remote_cli_read`, `remote_cli_close`). Pair any peer PC directly in **CLI → AI Bridge → Pair Peer** (with optional Peer PIN). See [docs/AI_BRIDGE_RESEARCH.md](docs/AI_BRIDGE_RESEARCH.md).
- **System & Screen (M1 + M2):** Real-time CPU, RAM, Network, Storage, Uptime, NVIDIA GPU stats, Task Killer (with protected system process guard), **Desktop Screenshot Preview**, and **Display Brightness**.
- **Power & Outside Access (M1 + M4):** Display Off, Lock PC, Sleep, Restart, Shutdown (3s abortable timer), **Tailscale 4G / Outside Access status + QR code**, and in-app PIN hardening.

## Setup on a Windows PC
1. Copy `remote-pc-control` to the target PC (safe inside a Syncthing folder; `.venv`, logs, and peer secrets live in `%LOCALAPPDATA%\RemotePCControl`).
2. Run **`setup.bat`** (auto-detects standard or embeddable Python 3.10+ and installs dependencies).
3. Right-click **`allow_firewall.bat`** -> **Run as administrator** (allows inbound TCP port `38417`).
4. Run **`install_start_menu.bat`** to add **Remote PC Control** to the Windows Start Menu, and optionally **`install_startup.bat`** to start silently on login.
5. For 4G / outside-home access, run **`setup_outside_access.bat`** (Tailscale) and change the default PIN (`1234`) in the Power tab or `config.json`.
