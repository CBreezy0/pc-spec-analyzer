# PC Spec Analyzer

One small Windows program that checks a gaming PC, runs a 45 second benchmark, and tells you in plain English:

- what hardware is inside
- whether anything is running slower or hotter than it should
- roughly what FPS it gets in 11 popular games
- what is holding it back, what to fix for free, and what to upgrade

It then opens a report in the browser and (if set up) emails a text summary to the person who shared it.

---

## If someone sent you this: how to run it

1. Download **PC-Spec-Analyzer.exe** from the [latest release](../../releases/latest).
2. Double-click it. If Windows shows "Windows protected your PC", click **More info**, then **Run anyway**.
   (That box appears for any small program that has not paid for a code-signing certificate.)
3. Type a nickname if you want (or just press Enter), then leave the PC alone for about a minute.

That's it. Your report opens in the browser when it finishes. Two files are saved next to the program:

- `PC_Report_[date].html` is the full report
- `PC_Summary_[date].txt` is the short text version (this is the exact text that gets emailed)

Tips for an accurate result: close your games first, and plug in the charger if it is a laptop.

Want to keep it on your PC only? Type `local` at the nickname prompt and nothing is sent.

## What it reads, and what it never touches

| It reads | It never reads |
|---|---|
| CPU, graphics card, RAM, motherboard, drives, monitors | Your name or Windows user name |
| Windows version and power plan | IP address or MAC address |
| Benchmark scores from the tests it runs | Wi-Fi network name or password |
| Names of startup programs and the top background programs | Serial numbers |
| Wi-Fi or Ethernet link speed, ping, internet speed | Files, folders or file paths |

No games are launched. The drive test writes one 256 MB temporary file and deletes it right away.

The program talks to these servers and no others:

| Server | Why |
|---|---|
| `1.1.1.1` and `8.8.8.8` | Ping, jitter and packet loss test |
| `speed.cloudflare.com` | Download and upload speed test (uses up to about 350 MB of data on a fast connection, skip with `--no-speedtest`) |
| `api.web3forms.com` | Sends the text summary by email, only if the build has an email key |
| Your own router | One ping test. Its address is not saved anywhere. |

Like any website you visit, those servers see the IP address the request comes from. The program itself never looks it up, saves it or puts it in a report.

---

## If this is your copy: setting it up

You only do this once. After that, every push builds a fresh `.exe` for you.

### 1. Put the code on GitHub

Create a new repository and push this folder to it (branch name `main`). If you forked this, swap the repo name in the download link below for your own.

### 2. Get a Web3Forms key (this is where the summaries get emailed)

1. Go to [web3forms.com](https://web3forms.com) and create an access key with the email address you want the reports sent to.
2. In your GitHub repository open **Settings > Secrets and variables > Actions > New repository secret**.
3. Name it `EMAIL_ACCESS_KEY` and paste the key as the value.

The key is never committed. The build writes it into a git-ignored file (`pcanalyzer/_build_config.py`) just before packaging.

### 3. Let GitHub build the .exe

Open the **Actions** tab. The "Build PC-Spec-Analyzer.exe" workflow runs on every push to `main`, runs the tests, builds the `.exe`, test-runs it, and updates a release called **Latest build**.

Added or changed the `EMAIL_ACCESS_KEY` secret? The key only gets baked in at build time, so rebuild once: **Actions > Build PC-Spec-Analyzer.exe > Run workflow**.

The link to give your friends:

```
https://github.com/CBreezy0/pc-spec-analyzer/releases/latest/download/PC-Spec-Analyzer.exe
```

Publishing a normal GitHub Release (for example `v1.1.0`) also attaches the `.exe` to that release.

### Things to know about the email

- Each summary arrives with the subject `PC Spec Report - [nickname] - [date]`.
- The person running the tool is told up front that a summary gets emailed, and can type `local` to opt out.
- If the PC is offline or the email service says no, the tool stays quiet about it, saves the report locally and opens it as normal.
- Web3Forms is built to be called from a web browser. Their docs say calls from other programs can need a paid plan. So the tool tries a direct send first, and if Web3Forms refuses it (HTTP 403) it sends the same summary through a small page in the user's browser, then jumps straight to the report. **Send yourself one real report after setup to confirm it lands in your inbox** (check spam too).
- The key sits inside the `.exe`, so someone determined could dig it out. All that key can do is send messages to your own inbox, which is why Web3Forms treats it as public. If it ever gets abused, make a new key and update the secret.
- The report always has a **Copy summary** button, so a friend can paste the results to you by hand if the email does not go through.

---

## Running from source

Needs Windows 10 or 11 and Python 3.11 or newer (the release build uses 3.13).

```powershell
pip install -r requirements-dev.txt
python main.py
python -m pytest tests -q
```

Options:

| Flag | What it does |
|---|---|
| `--nickname NAME` | Sets the nickname and skips the prompt |
| `--no-email` | Never sends anything |
| `--no-open` | Does not open the browser |
| `--no-speedtest` | Skips the internet speed test |
| `--skip-bench` | Hardware and FPS estimates only, no benchmarks |
| `--quick` | Shorter, less accurate benchmarks |
| `--out DIR` | Where to save the report files |
| `--json` | Also saves the raw scan data |
| `--yes` | No prompts at all |
| `--calibrate` | Maintainers: measure the benchmark baseline on this PC |

To send email from a source run, set the key for that terminal session first: `$env:EMAIL_ACCESS_KEY = "your-key"`.

Build the `.exe` yourself:

```powershell
pyinstaller --onefile --console --name PC-Spec-Analyzer --add-data "data/hardware_db.json;data" main.py
```

---

## How the numbers work

**Benchmark points.** The CPU test runs a fixed mix of integer math, floating point math, compression and hashing for 5 seconds on one core, then 5 seconds on all cores. Scores are scaled so a Ryzen 5 5600X is 1000 points. The tool then compares your score with what your exact CPU model should get: 86% or more of expected passes single-core, 80% or more passes multi-core. Low scores usually mean heat, a power-saving setting or something heavy running in the background.

**Heat.** Windows does not let normal programs read the CPU temperature on most desktops without a driver. The tool reads it where it can (laptops, or when a hardware monitor is running), always reads the GPU temperature, and otherwise judges throttling from what it can measure directly: whether the CPU clock and the score fall during the full-load test.

**FPS estimates.** No game is run. Every CPU and GPU in `data/hardware_db.json` has a relative score. For each game the tool works out two limits, how many frames the CPU can prepare and how many the GPU can draw at that resolution and quality, and blends them. It then adjusts for what the scan found: single-channel or slow RAM, low RAM, a CPU scoring under its baseline, throttling, running on battery, a hard drive as the Windows drive, and VRAM shortfalls. Hardware that is not in the database gets an estimate from its name, its VRAM and the live benchmark, so the tool never stops on an unknown part.

**Accuracy.** Treat FPS numbers as within roughly 15 to 25 percent. Real results move with the scene, the driver and game patches. The bottleneck verdict and the fix list are the dependable part.

**Calibration.** The benchmark baseline was measured on one reference PC (Ryzen 7 5800X, Python 3.13). Other CPU families can land a few percent off, which is why the pass marks are generous. If you have a healthy PC whose CPU is in the database, `python main.py --calibrate` prints fresh values for the `calibration` block.

## Keeping the hardware list current

Everything lives in [data/hardware_db.json](data/hardware_db.json). No code changes needed.

- **New CPU:** add a line under `cpus`. The key is the model in lowercase the way Windows names it, for example `i5-14600k` or `ryzen 9800x3d`. Scores are relative to a Ryzen 5 5600X = 100.
- **New graphics card:** add a line under `gpus`, for example `rtx 5070 ti`. Score is relative to an RTX 3060 12GB = 100. Give it an `upgrade_tier` if it should show up in upgrade advice.
- **New game:** copy an entry under `games` and adjust its numbers.
- **Startup programs:** add to `startup_known` to label a program and say how heavy it is.

Run `python -m pytest tests -q` after editing. The tests catch broken entries.

## What is in the box

```
main.py                     launcher
pcanalyzer/
  cli.py                    prompts, progress, runs everything in order
  hardware.py               CPU, GPU, RAM, board, drives, displays, Windows
  netinfo.py                Wi-Fi or Ethernet, link speed
  startup.py                what starts with Windows
  benchmarks.py             CPU, heat, RAM, drive, ping, speed test, background usage
  cpubench.py               the CPU workload itself
  native.py, winquery.py    Windows APIs (DXGI, performance counters, WMI, registry)
  hwdb.py                   matches hardware names to the database
  estimator.py              FPS model
  analyzer.py               bottleneck, quick fixes, upgrade tiers
  facts.py, report_html.py, report_text.py    the two reports
  mailer.py                 Web3Forms email
data/hardware_db.json       CPUs, GPUs, games, platforms, startup programs
tests/                      unit tests, including low, mid and high-end mock PCs
tools/write_build_config.py bakes the email key in at build time
.github/workflows/build.yml builds and publishes the .exe
```

## Known limits

- Windows only.
- The background-program list is a snapshot from the moment of the scan. It shows what will be competing with a game, but it does not measure usage during a real match.
- Startup programs come from the same places Task Manager's Startup tab reads. Services and scheduled tasks are not listed.
- Upgrade advice names parts but not prices, and cannot see the power supply. Check the wattage before buying a graphics card.
- Laptop graphics chips vary a lot by power limit, so laptop FPS estimates are looser.
