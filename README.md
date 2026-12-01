# Nexus.-One-client-for-all-ai-s
**One chat for ChatGPT, Claude and Gemini.** Nexus picks the right AI for each message, fails over to the next one when a limit is hit, and keeps one shared history. It runs on **Linux, Windows and Android**, with a Material-3 dark desktop UI and an Apple-style mobile app.
> Nexus is an independent project. It is not affiliated with or endorsed by OpenAI, Anthropic, Google or Puter.

## Features

- **Smart routing.** Easy questions go to the fastest AI, hard ones to the best one for the job (code, maths, images, long documents). Nexus learns how fast each model really answers on your machine.
- **Automatic failover.** If a model fails or runs out of quota, the next AI continues the same conversation with the shared history.
- **Three ways to connect, use any mix:**
  | Source | What you need | Notes |
  |---|---|---|
  | **CLI** | The official Claude, Antigravity (`agy`) or Codex CLI, signed in | Live steps while the AI works (searching, reading files, running commands) |
  | **Puter** | A free [Puter](https://puter.com) account | ChatGPT, Claude and Gemini models with no API key and no CLI |
  | **API keys** | Your own provider keys (stored encrypted) | Optional |
  | **Local** | Ollama / LM Studio | Offline models, optional |
- **Texting-style chat** with streaming answers, a Stop button, image and file attachments, chat import, and a model picker grouped by CLI / Puter / API / Local.
- **Usage tab** (desktop): requests, estimated tokens and seconds per model, per day and per month, all counted locally.
- **Appearance:** light, dark or system theme, six colour palettes, time-of-day greeting with your name.
- **Private by design:** chats and settings stay on your device. Passwords are never collected or replayed. Nexus does not scrape websites or automate logins; you sign in to each service yourself.


### Connect your AIs

Open **Settings** and pick what you have:

1. **Puter tab:** click *Sign in to Puter*. Puter's own sign-in window opens inside Nexus. Your models appear in the picker under *Puter*.
2. **CLI Tools & Auth tab:** install and sign in to the Claude, Antigravity or Codex CLI, then press *Verify*.
3. **Accounts, Keys & Agent tab:** paste an API key if you want API access.

Then leave the model on **Auto** and just chat.

### Agent mode (CLI models)

In *Settings > Accounts, Keys & Agent* choose what a CLI model may do while answering: full agent (run commands, edit files, search the web), read-only, or chat only (fastest). You can also pick the folder it works in.

## Good to know

- **Puter limits:** every Puter account has a free monthly allowance and rate limits set by Puter. Nexus counts usage locally, but Puter's own dashboard shows the real balance. Model names and limits can change.
- **Token numbers are estimates** (characters / 4). The CLIs, API providers and Puter do not report remaining limits to the app.
- **Unsigned builds:** Windows may show a SmartScreen warning on first launch (*More info > Run anyway*). Some antivirus programs flag PyInstaller apps.
- **AppImage:** some systems need `libfuse2`, or run it with `--appimage-extract-and-run`.
- **CLI features** only work on computers that have those CLIs installed and signed in.

Gallery

Desktop version:

<img width="2480" height="1050" alt="captura_20261201_100946" src="https://github.com/user-attachments/assets/93bbe898-9501-4e22-8748-daef6a352c7d" />

<img width="900" height="740" alt="captura_20261201_101015" src="https://github.com/user-attachments/assets/0cf66654-c11e-4c3b-9ea2-42f49f2552a2" />

<img width="900" height="740" alt="captura_20261201_101001" src="https://github.com/user-attachments/assets/4e57997e-0cc6-4d65-9171-1ad3d441ddb5" />

Mobile version:

<img width="122" height="265" alt="Screenshot_2026-12-01-10-39-00-187_com aistudio nexusfree nxai" src="https://github.com/user-attachments/assets/af22d1a3-cc4d-4513-98b1-e1449b8a542d" />

<img width="122" height="265" alt="Screenshot_2026-12-01-10-39-04-780_com aistudio nexusfree nxai" src="https://github.com/user-attachments/assets/6e4345fe-a226-4af4-b52f-e56f051ccab8" />

<img width="122" height="265" alt="Screenshot_2026-12-01-10-38-51-102_com aistudio nexusfree nxai" src="https://github.com/user-attachments/assets/8d545a41-7cd4-492f-8f90-7596eb206dd8" />

<img width="122" height="265" alt="Screenshot_2026-12-01-10-38-57-268_com aistudio nexusfree nxai" src="https://github.com/user-attachments/assets/608f8a57-f8b2-4f1e-a56d-83cbbfbbc3f7" />




