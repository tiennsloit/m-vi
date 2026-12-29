# m-vi Deploy

Desktop app (macOS and Windows 11) to fine-tune a Vietnamese model on your own GPU PCs: connect over SSH, run or schedule each step, and keep training out of the hours when you need the PCs.

Plan: https://github.com/tiennsloit/m-vi/issues/1

**How the pipeline works, step by step:** [animated walkthrough](https://tiennsloit.github.io/m-vi/pipeline-animation.html), from checking the PC to exporting the GGUF. Source: [`docs/pipeline-animation.html`](docs/pipeline-animation.html), served by GitHub Pages.

**Videos:** [the four phases, step by step](https://videos.getmarsic.cc/v/m-vi/m-vi-four-phases.mp4) (4 minutes), [m-vi in 52 seconds](https://videos.getmarsic.cc/v/m-vi/m-vi-promo.mp4), and [the two prompts that made it](https://videos.getmarsic.cc/v/m-vi/m-vi-two-prompts.mp4), a replay of the Claude Code session. Sources: [`marketing/`](marketing/).

## Install

Download from [Releases](https://github.com/tiennsloit/m-vi/releases):

- **macOS:** the DMG for your Mac (`arm64` = Apple Silicon, `x64` = Intel). Signed and notarized.
- **Windows 11:** the `.exe` installer. It isn't code-signed yet, so SmartScreen may say "Windows protected your PC": **More info → Run anyway**.

## Settings on several computers

**Save settings** (bottom of the sidebar) uploads both PCs to a private S3 bucket in your AWS account, `m-vi-deploy-settings-<account id>`: address, username, training settings, and the password where **Remember** is ticked. Passwords are encrypted with a key kept in AWS Parameter Store (`/m-vi-deploy/settings-key`), so the S3 file alone reveals nothing.

On another computer: install the [AWS CLI](https://aws.amazon.com/cli/), run `aws configure` with the same AWS access, and open the app. On its first start it loads everything by itself; later, press **Load settings**. Schedules, queues and logs live on the PCs, so every computer sees the same ones.

## Develop and release

```bash
npm install
npm start           # run the app
npm run dist        # macOS DMGs in release/
npm run dist:win    # Windows installer in release/
npm run release     # signed + notarized macOS and Windows, published as a GitHub release
```

`npm run release` uses the version in `package.json` (bump it first) and needs the Developer ID Application certificate, an App Store Connect API key in `~/.appstoreconnect/private_keys/`, `ASC_ISSUER_ID`, and `gh` logged in.

## What each PC needs, once

Ubuntu (or similar Linux) with SSH, the NVIDIA driver, cron, curl and git:

```bash
sudo apt install openssh-server cron curl git nvidia-driver-580
sudo reboot
```

Driver branch 580 is the last one that supports Maxwell (M6000) and Pascal (1080 Ti). Everything else is installed by the app into `~/.mvi`, without sudo.

## First use

1. Enter the IP or domain, username and password. **Save & connect**, then **Install / update agent**.
2. **Schedule**: press **Only at night**, or set your own hours. For exceptions, paint the week and save. Each PC has its own schedule.
3. **Steps**: run **Check the PC**, **Install training environment**, **Smoke test + speed**.
4. Tick the steps you want and press **Run selected**, or pick a date and **Schedule selected**.

## How it works

```
m-vi Deploy  ──ssh──▶  PC: ~/.mvi/agent.py   (queue + blocked hours)
                                   ▲
                                   └── cron, every minute
                                         │
                                         └─▶ steps/  (data, train, eval, export)
```

The scheduler runs on the PC, so the app can be closed and your computer can be off.

- Steps queued together run in order. If one fails, the ones after it are skipped.
- Before a blocked period, a training step saves a checkpoint and exits, then resumes when the period ends. Training also checkpoints every 15 minutes, so a power cut loses at most that much.
- Steps that can't checkpoint (data prep, scoring, export, setup) are stopped and start over in the next free period.

### Other programs on the GPUs

Programs like musicgen (pm2) or whisper (systemd) show up in the app once they use a GPU.

- **Stop** frees the GPU memory. The program stays stopped, also after the PC restarts, until you press **Start**.
- **Auto-start: on/off** chooses whether it starts when the PC restarts. It doesn't change what is running now.

#### Whisper watchdog

whisper's `/health` answers even when whisper can't transcribe (for example, the GPU is out of memory beside training). So every 5 minutes the agent sends a short speech sample (`~/whisper/jfk.wav`) to whisper on the PC. It uses the key from `~/whisper/whisper.env` and checks that the words come back. The app shows the result under the whisper row.

- After 2 failed checks in a row it restarts `whisper.service`, at most once every 15 minutes. It never does this while whisper is stopped (Stop in the app).
- The restart runs from cron, with no password. Allow it once on the PC:
  `echo "$USER ALL=(root) NOPASSWD: /usr/bin/systemctl restart whisper.service" | sudo tee /etc/sudoers.d/mvi-whisper-restart`
- Check now, on the PC: `python3 ~/.mvi/agent.py whisper-check`. Settings go under `"whisper_check"` in `~/.mvi/config.json` (`url`, `sample`, `expect`, `every`, `fails`, `cooldown`; `"on": false` turns it off).

## Files

| Path | What |
|---|---|
| `electron/` | the desktop app |
| `remote/agent.py` | queue and scheduler, Python stdlib only |
| `remote/steps.json` | the phases and steps shown in the app |
| `remote/steps/` | what each step actually runs |

After changing anything in `remote/`, press **Install / update agent** for each PC.

On a PC, everything lives in `~/.mvi`: logs in `jobs/`, checkpoints and adapters in `work/<model>/`, the GGUF in `work/export/`. To uninstall: remove the `m-vi-agent` line with `crontab -e` and delete `~/.mvi`.
