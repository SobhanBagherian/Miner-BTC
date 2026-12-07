<div align="center">

  <a href="#-quick-overview"><img src="assets/banner.png" alt="Miner-BTC Banner" width="100%"/></a>

  <br/>
  <br/>

  <p align="center">
    <a href="https://github.com/SobhanBagherian/Miner-BTC"><img src="assets/badges/repo.png" height="20" alt="SobhanBagherian/Miner-BTC"/></a>
    <a href="https://github.com/SobhanBagherian/Miner-BTC/stargazers"><img src="https://badgen.net/github/stars/SobhanBagherian/Miner-BTC?icon=github&color=00bcd4" height="20" alt="Stars"/></a>
    <a href="https://github.com/SobhanBagherian/Miner-BTC/network/members"><img src="https://badgen.net/github/forks/SobhanBagherian/Miner-BTC?icon=github&color=00bcd4" height="20" alt="Forks"/></a>
    <a href="https://www.python.org/"><img src="assets/badges/python.png" height="20" alt="Python 3.10+"/></a>
    <a href="#-features"><img src="assets/badges/mining.png" height="20" alt="Mining GPU OpenCL + CPU"/></a>
    <a href="#robot-telegram-bot-setup-optional"><img src="assets/badges/telegram.png" height="20" alt="Telegram Remote Control"/></a>
    <a href="LICENSE"><img src="assets/badges/license.png" height="20" alt="License MIT"/></a>
  </p>

  <p align="center">
    <a href="https://github.com/SobhanBagherian"><img src="assets/badges/github.png" height="20" alt="GitHub"/></a>
    <a href="mailto:sobhanbagherian01@gmail.com"><img src="assets/badges/email.png" height="20" alt="Email"/></a>
  </p>

</div>

## 📖 Quick Overview

A self-contained Linux **Bitcoin Solo Miner** written in Python, combining an **OpenCL GPU SHA-256d kernel**, **multi-core CPU workers**, a flicker-free **`curses` Terminal UI**, **AMD `hwmon` fan control**, **automatic thermal sleep**, and full **Telegram Bot remote control** — all managed through a first-run interactive setup wizard and `config.json`.

<div>&nbsp;</div>

<h2>🛠 Functionality Status and Reliability</h2>

<table>
  <thead>
    <tr>
      <th>Feature</th>
      <th>Status</th>
      <th>Reliability</th>
      <th>Notes</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td><strong>GPU OpenCL Miner</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Double-SHA256 OpenCL kernel with reusable VRAM buffers, configurable batch power (<code>2^16</code>–<code>2^26</code>), and duty-cycle limit (<code>10%</code>–<code>100%</code>).</td>
    </tr>
    <tr>
      <td><strong>CPU Multi-Core Miner</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Spawns isolated worker processes (<code>1</code> to all cores) with live CPU duty-cycle throttling and zero manager-process overhead.</td>
    </tr>
    <tr>
      <td><strong>Telegram Bot Control</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Keep-alive HTTPS polling, inline control panels, instant settings tuning, proxy fallback, and toggleable high-temp alerts.</td>
    </tr>
    <tr>
      <td><strong>Thermal Sleep Guard</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Monitors GPU &amp; CPU temperatures every second; pauses workers at <code>temp_max</code> and automatically resumes at <code>temp_cool</code>.</td>
    </tr>
    <tr>
      <td><strong>AMD Fan Control</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Direct Linux <code>sysfs</code> PWM control with 4 presets (<code>Auto</code>, <code>Quiet 35%</code>, <code>Medium 55%</code>, <code>Full 90%</code>) and 5% fine stepping. Requires <code>sudo</code>.</td>
    </tr>
    <tr>
      <td><strong>Extra Apps Cleanup</strong></td>
      <td>Stable</td>
      <td>High</td>
      <td>Scans <code>/proc</code> for heavy non-essential user apps (browsers, messengers, games) while protecting OS, desktop shell, terminal, and miner PIDs.</td>
    </tr>
  </tbody>
</table>

> [!NOTE]
> - **Fan Control Permissions**: Writing to Linux `hwmon` PWM sysfs files (`/sys/class/drm/card*/device/hwmon/...`) requires root privileges. Run with `sudo .venv/bin/python3 miner.py` if you want manual fan speeds; otherwise leave fan on `AUTO`.
> - **AMD Mesa RustiCL**: On modern AMD Radeon GPUs on Ubuntu/Debian, `miner.py` automatically sets `RUSTICL_ENABLE=radeonsi` inside the GPU worker (configurable in `config.json`).
> - **Solo Mining Reality Check**: Solo mining Bitcoin against mainnet difficulty is a lottery with extremely low block-discovery probability. Best suited for learning, hardware stress-testing, and solo-lottery runs.

<div>&nbsp;</div>

<!-- About the Project -->
## :star2: About the Project
**Miner-BTC** is built as a single-file, zero-bloat Python mining suite for Linux rigs. Instead of juggling separate miners, watchdog scripts, fan controllers, and SSH sessions, Miner-BTC unifies Stratum solo-pool mining, live hardware telemetry, thermal protection, system cleanup, and Telegram remote management into one clean tool with persistent `config.json` configuration.

<!-- Features -->
### 🎯 Features

- **Dual Engine (GPU + CPU + BOTH)** - Mine using OpenCL GPU, multi-core CPU, or both simultaneously, and switch modes live.
- **First-Run Setup Wizard** - Automatically prompts for your BTC wallet address, Telegram Bot Token, Chat ID, and optional variables on first launch, saving everything to `config.json`.
- **Flicker-Free Curses TUI** - Real-time dashboard for hashrate, per-device nonces, CPU/GPU temperatures, fan speed, uptime, and next report ETA.
- **Telegram Inline Control Panel** - Start/stop mining, tweak CPU cores (`- Core` / `Cores` / `+ Core`), adjust GPU batch & usage limits, pick fan presets (`Auto`, `Quiet`, `Medium`, `Full 90%`), toggle high-temperature Telegram alerts (`ON`/`OFF`), and run extra-app cleanup from your phone.
- **Thermal Sleep & Auto-Wake** - Automatically suspends workers if temperature hits `temp_max` and wakes them safely at `temp_cool`, with optional Telegram alert notifications.
- **Safe System Cleanup** - Scans and terminates heavy background GUI apps to free RAM/CPU without touching your desktop session, terminal, or miner workers.

<div>&nbsp;</div>

<!-- Installation -->
## :gear: Installation (From Scratch)

Follow these steps from a clean **Ubuntu / Debian** installation:

### 1. Update System & Install Dependencies

```bash
sudo apt update
sudo apt install -y git python3 python3-pip python3-venv clinfo
```

Install the OpenCL driver matching your GPU:

- **AMD Radeon (Mesa RustiCL — Recommended on Ubuntu 22.04+ / 24.04+):**
  ```bash
  sudo apt install -y mesa-opencl-icd
  ```
- **NVIDIA GPU:**
  ```bash
  sudo apt install -y nvidia-opencl-icd
  ```
- **Intel GPU:**
  ```bash
  sudo apt install -y intel-opencl-icd
  ```

Verify OpenCL sees your GPU:

```bash
RUSTICL_ENABLE=radeonsi clinfo | grep -E "Platform Name|Device Name|Device Type"
```
*(For NVIDIA or Intel GPUs, run `clinfo` without `RUSTICL_ENABLE`.)*

### 2. Clone the Repository

```bash
git clone https://github.com/SobhanBagherian/Miner-BTC.git
cd Miner-BTC
```

### 3. Create Virtual Environment & Install Python Packages

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

> [!TIP]
> - **CPU-only mode** needs **zero** external packages (uses Python standard library only).
> - If `pyopencl` fails to compile a wheel on your distro, install OpenCL dev headers first:
>   ```bash
>   sudo apt install -y ocl-icd-opencl-dev python3-dev
>   pip install -r requirements.txt
>   ```

<div>&nbsp;</div>

<!-- Telegram Setup -->
## :robot: Telegram Bot Setup (Optional)

1. Open Telegram and start a chat with **`@BotFather`**.
2. Run `/newbot`, follow the prompts, and copy your **Bot Token** (`123456789:ABCdef...`).
3. Open your new bot and send `/start` so it is allowed to message you.
4. Message **`@userinfobot`** (or `@raw_data_bot`) to get your numeric **Chat ID**.

<div>&nbsp;</div>

<!-- Usage -->
## :rocket: Usage & First-Time Run

Launch the miner (normal user):

```bash
.venv/bin/python3 miner.py
```

Or launch with `sudo` if you want **AMD GPU manual fan control**:

```bash
sudo .venv/bin/python3 miner.py
```

On the **first run**, `miner.py` detects that `config.json` does not exist and launches the interactive setup wizard:
1. **Bitcoin Wallet Address** *(required)*
2. **Telegram Bot Token** *(optional — press `Enter` to skip)*
3. **Telegram Chat ID** *(optional)*
4. **Customize Pool, Mining, Thermal & Log variables?** *(press `Enter` to review/edit or `n` to save defaults)*

### Useful CLI Flags

```bash
python3 miner.py --setup                      # Re-run setup wizard anytime
python3 miner.py --config /path/config.json   # Use a custom config.json path
```

### Terminal UI Shortcuts

| Screen | Keys | Action |
| :--- | :--- | :--- |
| **Main Menu** | `UP` / `DOWN` / `ENTER` | Navigate (`Start Mining`, `Settings`, `Wallet & Bot Config`, `Close Extra Apps`, `Exit`) |
| **Mining** | `S` / `K` / `T` / `M` / `Q` | Settings / Close Extra Apps / Test Telegram Report / Stop & Menu / Quit |
| **Settings** | `UP` / `DOWN` / `LEFT` / `RIGHT` / `ENTER` | Select and adjust values, then apply & persist to `config.json` |

### Telegram Bot Commands

| Command | Description |
| :--- | :--- |
| `/menu` or `/status` | Open live control panel & inline buttons |
| `/settings` | Open interactive settings panel |
| `/start_mine` / `/stop_mine` | Start or stop mining remotely |
| `/tempalert on` / `/tempalert off` | Enable or disable high-temperature Telegram alerts |
| `/fan <auto\|quiet\|medium\|full\|20-100>` | Set GPU fan preset or manual percentage |
| `/mode <gpu\|cpu\|both>` | Switch mining mode |
| `/cpu <count>` | Set active CPU threads |
| `/cpulimit <10-100>` / `/gpulimit <10-100>` | Throttle CPU or GPU usage percentage |
| `/temp <max_c> [cool_c]` | Set thermal sleep trigger & wake temperatures |
| `/cleanup` | Scan & close extra background apps |

<div>&nbsp;</div>

<!-- Config Reference -->
## :page_facing_up: `config.json` Reference

All variable parameters live in `config.json` (auto-created with `0600` permissions and ignored by Git via `.gitignore`):

<table>
  <thead>
    <tr>
      <th>Key</th>
      <th>Default</th>
      <th>Description</th>
    </tr>
  </thead>
  <tbody>
    <tr><td><code>wallet_address</code></td><td><code>""</code></td><td>Bitcoin payout address (Stratum username)</td></tr>
    <tr><td><code>pool_host</code></td><td><code>"solo.ckpool.org"</code></td><td>Stratum solo pool hostname</td></tr>
    <tr><td><code>pool_port</code></td><td><code>3333</code></td><td>Stratum pool TCP port</td></tr>
    <tr><td><code>pool_password</code></td><td><code>"x"</code></td><td>Stratum worker password</td></tr>
    <tr><td><code>telegram_bot_token</code></td><td><code>""</code></td><td>Telegram Bot API token (blank disables bot)</td></tr>
    <tr><td><code>telegram_chat_id</code></td><td><code>""</code></td><td>Authorized Telegram user/chat ID</td></tr>
    <tr><td><code>telegram_proxy</code></td><td><code>"127.0.0.1:7890"</code></td><td>Fallback HTTP/HTTPS tunnel proxy (blank disables fallback)</td></tr>
    <tr><td><code>report_interval_sec</code></td><td><code>3600</code></td><td>Interval (seconds) for status log &amp; Telegram reports</td></tr>
    <tr><td><code>log_file</code></td><td><code>"miner_stats.log"</code></td><td>Stats/error log filename or absolute path</td></tr>
    <tr><td><code>mode</code></td><td><code>"gpu"</code></td><td><code>"gpu"</code>, <code>"cpu"</code>, or <code>"both"</code></td></tr>
    <tr><td><code>cpu_threads</code></td><td><code>CPU_COUNT - 1</code></td><td>Active CPU mining worker count</td></tr>
    <tr><td><code>cpu_limit_pct</code></td><td><code>100</code></td><td>CPU usage duty cycle (<code>10</code>–<code>100</code>%)</td></tr>
    <tr><td><code>gpu_power</code></td><td><code>22</code></td><td>OpenCL batch size exponent <code>2^N</code> (<code>16</code>–<code>26</code>)</td></tr>
    <tr><td><code>gpu_limit_pct</code></td><td><code>100</code></td><td>GPU usage duty cycle (<code>10</code>–<code>100</code>%)</td></tr>
    <tr><td><code>fan_percent</code></td><td><code>0</code></td><td><code>0</code> (Auto), <code>35</code> (Quiet), <code>55</code> (Medium), <code>90</code> (Full), or <code>20</code>–<code>100</code></td></tr>
    <tr><td><code>temp_max</code></td><td><code>80</code></td><td>Thermal sleep trigger temperature (°C, <code>55</code>–<code>95</code>)</td></tr>
    <tr><td><code>temp_cool</code></td><td><code>60</code></td><td>Resume mining temperature (°C, <code>35</code>–<code>temp_max - 5</code>)</td></tr>
    <tr><td><code>thermal_tg_alert</code></td><td><code>true</code></td><td>Enable/disable high-temperature Telegram alert messages</td></tr>
    <tr><td><code>rusticl_enable</code></td><td><code>"radeonsi"</code></td><td><code>RUSTICL_ENABLE</code> value passed to GPU worker</td></tr>
    <tr><td><code>shared_job_bytes</code></td><td><code>65536</code></td><td>Shared memory buffer size for Stratum jobs</td></tr>
    <tr><td><code>error_report_cooldown_sec</code></td><td><code>300</code></td><td>Cooldown (seconds) between duplicate error alerts</td></tr>
    <tr><td><code>thermal_tg_cooldown_sec</code></td><td><code>180</code></td><td>Cooldown (seconds) between thermal sleep alerts</td></tr>
  </tbody>
</table>

<div>&nbsp;</div>

<!-- License -->
## :warning: License

Distributed under the MIT License. See [LICENSE](LICENSE) for more information.

<!-- Contact -->
## :handshake: Contact

SobhanBagherian - `sobhanbagherian01@gmail.com`

Project Link: [https://github.com/SobhanBagherian/Miner-BTC](https://github.com/SobhanBagherian/Miner-BTC)

<!-- Acknowledgments -->
## :gem: Acknowledgements

**Core technologies and protocols powering Miner-BTC:**
- [PyOpenCL](https://documen.tician.de/pyopencl/) - Python OpenCL bindings for GPU hashing
- [NumPy](https://numpy.org/) - Host/device buffer management
- [Mesa RustiCL](https://docs.mesa3d.org/envvars.html#rusticl-environment-variables) - Open-source OpenCL driver for AMD GPUs
- [Stratum Mining Protocol](https://en.bitcoin.it/wiki/Stratum_mining_protocol) - Pool job subscription and share submission
- [Telegram Bot API](https://core.telegram.org/bots/api) - Remote monitoring and inline panel control
