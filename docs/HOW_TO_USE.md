# DenialsDoctor Operator Guide

This guide explains how to check the system every day, work through tonight's US clinic calls, change safe settings, pause outreach, and recover if anything stops.

---

## 1. Where everything lives on this computer

The whole project lives in one folder:

- **Main folder:** `C:\Users\sreer\Revenue\phase0`
- **Desktop launcher:** `DenialsDoctor Console` (on your Desktop)
- **Web console address:** `http://localhost:3000`
- **Settings file:** `C:\Users\sreer\Revenue\phase0\.env`
- **Backup call sheet (Excel-readable):** `C:\Users\sreer\Revenue\phase0\outreach\call_sheet.csv`
- **Backup call tracking log (Excel-readable):** `C:\Users\sreer\Revenue\phase0\data\outreach_log.csv`
- **Ready-to-read call scripts (text backup):** `C:\Users\sreer\Revenue\phase0\outreach\drafts.md`

> **Tip:** You normally do not need to open spreadsheets by hand while calling. Every call outcome you click in the web console updates `C:\Users\sreer\Revenue\phase0\data\outreach_log.csv` automatically in the background.

---

## 2. How to open the Console and check it is running

1. Double-click **DenialsDoctor Console** on your Desktop, or open your browser and go to `http://localhost:3000`.
2. If the console was asleep, the launcher wakes it up automatically (usually in 10 to 20 seconds) and opens the **Today** screen.

![DenialsDoctor Console Today screen on desktop](screenshots/today-desktop.png)

### What to look for on the Today screen

Look at the top status banner under **Today**:

- **Green dot ("Running normally..."):** Everything is healthy. New hiring signals are collected twice daily at **08:00 IST** and **20:00 IST**, and processed 20 minutes later.
- **Amber dot:** Outreach is paused, a daily collection limit was reached (collection rests until tomorrow), or an older task item needs attention under **Needs you**.
- **Red dot:** A collection source failed on its last check. Click **Inspect health** under **Needs you** to see the plain-English reason.
- **Won clients (pilot limit):** Shows `0 of 2 pilot limit`. When 2 pilot clients sign on, the system pauses outreach automatically so onboarding stays manageable.
- **Tonight's calls:** Shows how many clinics are in **Sprint 20 (tonight's active list)**, when US clinics open in **IST** (`20:00-22:30 IST`), and how many calls you have logged so far.

For quick help inside the screen at any time:
- Click **What is this?** at the top right for a quick overview of what you are looking at.
- Click **Glossary** at the top right for plain-English definitions of every label.

### Other Console screens you can open from the top menu
- **Leads:** Search and filter all clinics, check whether a clinic is hiring directly for a billing role or a front-desk role with billing duties, inspect one lead per practice, and review the weekly 10-signal batch.
- **Lead story (click "Open story" on any lead):** Read the exact public quote, Medicare directory match, website check, score reasons, scripts, and timeline, or add notes, schedule callbacks, or exclude a clinic.
- **Hot leads:** Shows every clinic marked Interested or Meeting booked so you can track replies, book calls, mark won clients, and watch your 2-client pilot stop limit.
- **System health:** Shows live background jobs, daily search limits, connected service keys (names only, never secret values), paused/interrupted restarts, and any failed items needing retry.
- **Settings:** Adjust daily search limits, call-list caps, calling hours, excluded organisations, morning summary alerts, and run an alert connection test.

---

## 3. Which files and screens to use for tonight's calls

- **Primary daily tool (recommended):** Open `http://localhost:3000` and click **Start calling** (or click **Call desk** in the top bar).
- **Mobile-friendly view:** The same screen also stacks neatly on narrower phone or tablet windows if you prefer checking notes beside your phone.
- **Printable/Excel backup only:**
  - Read-only call queue and scripts: `C:\Users\sreer\Revenue\phase0\outreach\call_sheet.csv` and `C:\Users\sreer\Revenue\phase0\outreach\drafts.md`
  - Call outcomes ledger: `C:\Users\sreer\Revenue\phase0\data\outreach_log.csv`

![DenialsDoctor Console Call desk on desktop](screenshots/calls-desktop.png)

---

## 4. How to work a call and log an outcome

1. On **Call desk**, look at the **Call queue** on the left (or at the top on small screens).
   - Use the time-zone buttons (**All**, **EST**, **CST**, **MST**) to filter by US region.
   - Start with clinics marked **Open now** (green dot). Each row also shows the recommended **IST** window alongside US local time.
2. Click any practice in the queue to load its card:
   - **Phone number & Copy button:** Click **Copy number** to copy the clinic's phone number to your clipboard (or tap the phone number link directly to dial from a connected calling app).
   - **Why we are calling:** Shows the exact job posting title, date, and quoted line that shows why the clinic is a fit.
   - **What to say (decision-maker opener) & Gatekeeper script:** Tailored scripts ready to read aloud.
3. *(Optional)* Type anything useful into **Optional call note** before clicking a button (for example: `"Front desk Maria said billing manager returns at 2 PM"`).
4. Click **one** of the 9 outcome buttons at the bottom:
   - **No answer** / **Voicemail left** / **Reached gatekeeper**: logs your attempt, adds 1 to **Dials tonight**, and advances smoothly to your next unlogged clinic.
   - **Wrong number**: clears the broken number and removes the clinic from tonight's queue into research follow-up.
   - **Not interested**: logs declined outreach so the clinic is not called again.
   - **Callback scheduled**: opens a pop-up box where you pick the callback **date** and **practice local time** plus who asked for the callback.
   - **Interested** / **Meeting booked**: opens a short pop-up form for the contact's **name**, **role**, optional **email**, and **notes**, then saves the clinic as a hot lead immediately.

<details>
<summary>Mobile screenshots (narrow phone views of Today and Call desk)</summary>

| Today (mobile) | Call desk (mobile) |
| --- | --- |
| ![Today mobile](screenshots/today-mobile.png) | ![Call desk mobile](screenshots/calls-mobile.png) |

</details>

---

## 5. How to pause and resume outreach

### Quick pause from the Console (recommended)
1. Open `http://localhost:3000` on the **Today** screen.
2. Click **Pause outreach** in the top banner. The status dot turns amber and all outreach stops immediately while signal collection history stays safe.
3. When ready to continue, click **Resume system** in the same spot.

### Pause only automated morning summaries or keep email sending off
Those live in your settings file (`.env`), explained next.

---

## 6. How to change a setting in `.env`

1. Open File Explorer and go to `C:\Users\sreer\Revenue\phase0`.
2. Right-click `.env` -> **Open with** -> **Notepad**. (If `.env` looks hidden, turn on **View -> Show -> File name extensions / Hidden items** in File Explorer.)
3. Find the line you want to adjust and change only the part after `=`:

   | Line in `.env` | What it controls | Safe values |
   | --- | --- | --- |
   | `SENDER_NAME=` | Your name read inside call openers | Any text (e.g. `Rajesh Kantubhukta`) |
   | `POSTAL_ADDRESS=` | Business address shown on email footers | Your mailing address |
   | `SCHEDULER_ENABLED=` | Turns twice-daily automatic signal collection on or off | `true` or `false` |
   | `MORNING_DIGEST_ENABLED=` | Turns daily morning digest notifications on or off | `false` (quiet) or `true` |
   | `EMAIL_SENDING_ENABLED=` | Keeps automated email sending off during phone sprints | `false` |
   | `TELEGRAM_BOT_TOKEN=` / `TELEGRAM_CHAT_ID=` | Connects instant hot-lead phone alerts to your Telegram | Leave blank to disable, or fill both |

   > **Important:** Never delete quotes/lines you do not recognize, and never share `.env` with anyone outside your team because it holds private service keys.

4. Press **Ctrl + S** in Notepad to save, then close Notepad.
5. For `.env` edits to take effect, restart the background runner (Step 7 below) and refresh `http://localhost:3000`.

---

## 7. What to do if the Console, Scheduler, or Docker is down

### A. Console page (`http://localhost:3000`) says "This site can't be reached"
1. Double-click **DenialsDoctor Console** on your Desktop.
2. Wait 15 to 20 seconds while it wakes up the database and starts the console automatically.

### B. Background scheduler is down (last check says "hours ago" across a scheduled window)
1. Press the **Windows key**, type **Task Scheduler**, and open it.
2. Click **Task Scheduler Library** on the left.
3. Find **`DenialsDoctorConsoleAutostart`**.
4. Right-click it -> **Run** (or **Restart** if it already says Running, wait 5 seconds, then click **Run**).
5. Refresh `http://localhost:3000` and confirm the status dot at the top turns green or amber.

### C. Docker or database is down (status stays red or Console fails to load data)
1. Double-click **DenialsDoctor Console** on your Desktop first: it checks Ubuntu's background Docker engine and wakes up the local database automatically (wait 20 seconds).
2. If you run **Docker Desktop** directly on Windows, open it from the Start menu and wait until it says **Engine running**, then double-click **DenialsDoctor Console** again.
3. If the screen still cannot reach the database after those two steps, restart Windows once: `DenialsDoctorConsoleAutostart` is set to start automatically when Windows boots.

---

## Quick safety rules

- **Sprint 20 stays active until done:** Next sprint's queued calls stay in reserve until every clinic in Sprint 20 has an outcome logged.
- **Email stays off until ready:** Because your internet connection cannot verify mailboxes directly yet, Phone is the active channel on `Call desk` and Email remains safely locked.
