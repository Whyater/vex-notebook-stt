# VEX Engineering Notebook Speech To Text

Records your build sessions, works out who said what, and writes a structured
engineering-notebook entry your documenter can use with little or no editing.

Everything runs locally. No cloud services, no API keys, no per-minute costs, and your
team's audio never leaves the laptop. Most importantly, NO AI PAYWALL SLOP! 

macOS has a native app. Windows and Linux run the same engine behind a browser-based
interface; see [Windows](#windows).

---

## What it actually does

1. **Records** a build session from the microphone (or imports a phone voice memo).
2. **Transcribes** it with a local Whisper model.
3. **Identifies who spoke** by matching each line against enrolled teammate voices.
4. **Writes a draft** organised into notebook sections, Problem/Goal, Design
   Decisions, Build & Testing Steps, Results, Next Steps, using a local language model.
5. **Stores everything** in one SQLite file that accumulates every session.

There's a native macOS app for everyday use, and a CLI for scripting and recovery. Just think of voice memos just better

---

## Requirements

- macOS 14 (Sonoma) or newer, Apple Silicon or Intel
- About 8 GB of free disk space for the models
- 8 GB RAM recommended (6 GB works with a smaller language model, but ngl goodluck getting accuracy)
   - My personal favorite model is Gemma 3 4b, but go wild

---

## Installation

Everything below is copy-pasteable into Terminal. Nothing needs to be run as root.

### 1. Install Homebrew

Skip if `brew --version` already works.

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

### 2. Install Python 3.11

```bash
brew install python@3.11
```

> **Use Homebrew's Python, not the installer from python.org.** The reason is explained
> in [Why the engine lives outside the project folder](#why-the-engine-lives-outside-the-project-folder).

### 3. Get the code

```bash
git clone https://github.com/Whyater/vex-notebook-stt.git
cd vex-notebook-stt
```

### 4. Install the engine

```bash
./scripts/install_engine.sh
```

This creates a self-contained install at
`~/Library/Application Support/VEXNotebook/engine`. Re-run it any time you change the
Python code.

### 5. Install LM Studio (recommended)

Download it from [lmstudio.ai](https://lmstudio.ai), open it once, and download one chat
model — `google/gemma-3-4b` is a good default and runs comfortably on 16 (or even 8) GB of RAM. On a
lower-spec machine use a 1–3B model instead.

You never have to launch LM Studio again: **the app starts and stops it for you.**

Without a language model, drafts fall back to a rule-based writer that groups sentences
by keyword. It works, but it needs editing. With one, drafts are lwk
notebook-ready on occasion.

### 6. Build the app

```bash
cd VexNotebookApp && ./bundle.sh release && cd ..
open VexNotebookApp/.build/release
```

Drag **VEX Notebook.app** into your Applications folder.

Building needs the Xcode Command Line Tools. If they're missing, macOS will offer to
install them, or run `xcode-select --install`.

### 7. First launch

Open **VEX Notebook** from Applications. macOS will ask for microphone access the first
time you record — allow it.

> Because the app isn't signed with a paid Apple Developer certificate, macOS may warn
> that it's from an unidentified developer. Right-click the app and choose **Open**, then
> confirm. You only need to do this once.

---

## Using it

### Recording

Press **Record** (or ⌘N), give the session a name, and talk. Press **Stop** when you're
done — the transcript and notebook draft are written automatically. When it finishes, the
session opens with the draft ready to **Copy** or **Export**.

> **Keep the laptop lid open while recording.** Every MacBook with a T2 chip or Apple
> Silicon physically disconnects the built-in microphone when the lid closes. It's a
> hardware cutoff below the operating system, so staying awake with `caffeinate` or
> `disablesleep` makes no difference — the recording continues and captures pure silence.
> If you need to pass the machine around with the lid shut, plug in a USB or lavalier
> mic; external inputs keep working.

If a session captures far less speech than its length implies, the app says so and points
at the likely cause, rather than quietly handing you a thin draft.

### Importing a recording

A session doesn't have to be recorded in the app. **File ▸ Import a Recording…**
(⇧⌘I), the **Import** button in the browser interface, or just drag the file onto the
window — it's transcribed, attributed and written up exactly like one recorded here,
and ends up in the same list.

This is mainly for phone voice memos, which is what most people already have:

| Where it came from | What you'll get |
| --- | --- |
| iPhone **Voice Memos** | `.m4a` |
| Samsung **Voice Recorder** | `.m4a`, or `.3ga` on older handsets |
| Other Android recorders | `.m4a`, `.ogg`, `.opus`, `.amr` |
| Desktop / anything else | `.wav`, `.mp3`, `.flac`, `.aac`, `.aiff`, `.caf` |

Send the file over however you like — AirDrop, a cable, email to yourself. Whatever the
sample rate or channel count, it's converted to the 16 kHz mono the models expect, so an
imported session behaves like any other afterwards: you can correct a misattributed line
and the voice profile learns from it just the same.

Two things it won't do. It won't accept a file with no audio track (export the audio from
a video first), and if the audio turns out to contain no speech you get **no draft at
all** rather than an invented one — the same rule that applies to a silent recording.

You can also do it from a terminal:

```bash
vex-notebook record import ~/Downloads/"New Recording 12.m4a" --title "Drivetrain rebuild"
```

### Watching it listen

While you're recording, the window shows the conversation as it happens rather than a
timer and a waveform:

```
Abyan:    Oh so for odom we actually have a huge issue
Riley:    What do you mean, the tracking wheels?
Abyan:    Yeah the vertical one keeps slipping when we hit the bar
Unknown:  did we try the spring loading
```

Lines appear a few seconds behind the talking, grouped at natural pauses. Names come from
the same enrolled voice profiles the saved transcript uses, and a voice it isn't sure
about is shown as **Unknown** rather than guessed at.

**This is a preview, not the transcript.** It's produced by a smaller, faster model
working a few seconds at a time, and it's discarded the moment you press Stop — the
transcript that gets saved is made from scratch out of the complete recording, with the
full-size model. Expect the preview to be rougher, and don't read anything into the
difference.

It is useful for three things: seeing that the microphone is actually picking people up,
noticing when someone isn't being recognised so you can reinforce their voice later, and
following along if you missed something. If nothing appears for the first half minute,
it says so — which is the earliest warning you'll get that the lid is shut and the
built-in mic is switched off in hardware.

To turn it off (worth doing on an older machine, since it costs CPU while recording):

```bash
vex-notebook config set live_preview false
```

### The language model

The app starts LM Studio for you, brings its local server up, and loads a chat model —
you don't need to open it yourself. Closing the app reverses all three: the model is
unloaded, the server is stopped, and LM Studio quits, so nothing is left holding a few
gigabytes after you're done.

The rule is that it undoes whatever it caused. If LM Studio's server was already up
*and* already had a model loaded, you were using it for your own work and nothing is
touched. If the engine loaded the model — which it does whenever nothing is loaded, even
into a server that was already running — it releases it again on the way out.

**Record is unavailable until a model is loaded.** This is deliberate. A session with no
model still records and transcribes perfectly well, but its write-up falls back to the
rule-based structurer, which groups sentences by keyword and needs real editing — and you
would only find that out after the meeting, when it's too late to run it again. The
button says why it's disabled, and re-enables itself once the model finishes loading
(about twenty seconds from cold).

To record without a language model on purpose:

```bash
vex-notebook config set require_llm false
```

### Enrolling voices

Transcripts say "Unknown" until the app knows who's who. Go to **File ▸ Enroll a Voice**
(⇧⌘E), type a name, and have that person talk normally for about fifteen seconds.

Do this once per teammate. Profiles persist across sessions and seasons.

### Reinforcing a voice

A head cold, a whisper across a noisy bay, or a different microphone can shift someone's
voice enough that they stop being recognised.

Right-click a name in the sidebar and choose **Reinforce**, then pick how they sound
right now — *Unwell*, *Quiet / whispering*, *Raised voice*, *Different mic*.

Each condition is stored as a **separate** voice profile rather than averaged into one.
That matters: a single averaged profile drifts toward the middle and ends up matching
neither the normal voice nor the altered one. Recognition compares against every stored
version and takes the best match.

In a controlled test, a voice the tool couldn't recognise at all (similarity 0.05, well
below the 0.45 threshold) matched at 0.80 after one reinforcement — while the normal
voice stayed at 0.99, undisturbed.

Repeating the same condition sharpens it. Once someone is better, remove the condition
from the same menu, or with `vex-notebook speaker forget-variant "Johnny" sick`.

### Fixing attribution from the transcript

The fastest way to teach a voice is to correct a line it got wrong.

Right-click any transcript line and pick who actually said it. Three things happen:

1. The line is attributed, and marked as set by hand — re-matching never overwrites it.
2. That line's audio becomes a labelled sample, added to the person's profile under a
   `corrected` condition. It's real shop audio, which is usually a better match for the
   next noisy session than a quiet enrolment recording.
3. The rest of the session is re-checked against the improved profile, so other lines by
   the same person get named automatically.

In a noisy three-line test, correcting one line named a second immediately (81% match)
and correctly left the third — a different speaker — alone.

"Someone else…" creates a person from that line alone, so you don't have to enrol
someone before you can attribute them.

This needs the session's audio, which is kept for 48 hours. After that a line can still
be attributed by hand, but nothing can be learned from it.

---

## Windows

The engine is the same on every platform; only the interface differs. On Windows you get
a Fluent-styled interface in a browser window instead of a native app.

### Install

Clone the repository, open PowerShell in that folder, and run one command:

```powershell
.\install.ps1
```

That's the whole install. It:

- installs Python 3.11 with winget if you don't have it
- installs LM Studio the same way
- sets up the engine in `%LOCALAPPDATA%\VEXNotebook\engine`
- downloads the speech models up front, so your first recording isn't slow
- puts a **VEX Notebook** shortcut on your Desktop and in the Start Menu

Then open LM Studio once and download a chat model (`gemma-3-4b` is a good default), and
launch **VEX Notebook** from the Start Menu. The interface opens in your browser; a small
console window stays open behind it while the app runs. Leave it open — it's also where
any error message appears, and it waits for a keypress rather than vanishing if the
engine fails to start.

If PowerShell refuses to run the script, Windows is blocking downloaded files. Allow it
for this session only:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

Options: `.\install.ps1 -SkipLMStudio` or `-SkipModelDownload` if you'd rather handle
those yourself.

### Why it installs quickly

PyTorch publishes a CUDA build as the Windows default, which pulls in well over a
gigabyte of GPU libraries — cuDNN alone is about 740 MB. Everything here runs on the CPU,
so the installer pulls from PyTorch's CPU-only index instead. That's roughly 200 MB
rather than 2 GB, and it's the difference between a long install and a short one.

The speech models (~500 MB) are fetched during install rather than on first use, so the
first time you press Record it starts immediately.

### On a low-spec laptop

```powershell
vex-notebook config set stt_model tiny.en
```

and load a 1–3B model in LM Studio (Llama 3.2 3B, Qwen2.5 3B, or Phi-3.5 mini). `tiny.en`
transcribes several times faster than real time on modest hardware, at some cost in
accuracy on noisy audio; `base.en` is a good middle ground if the machine can manage it.

### If the install fails

The installer stops at the first real failure and says which step it was — it will not
leave you with a shortcut to an engine that isn't there. Run it again once you've fixed
the cause; a half-built environment is detected and rebuilt rather than reused.

### What's verified, and what isn't

Honest status, because it matters more than a checkmark.

**Verified:** the browser interface has every feature the macOS app has, and two the app
doesn't — viewing and removing a person's voice conditions, and retiring a teammate. All
of it was driven and checked in a browser against the same engine Windows runs.

`install.ps1` parses under PowerShell 7 and passes PSScriptAnalyzer with no errors. Its
functions are lifted out of the script and executed against real interpreters and real
`pip`: the exit-code checking (including that stderr output alone is not treated as a
failure), the Python discovery, the LM Studio discovery, the launcher text, and the
step-2 environment logic — a half-built environment is detected and rebuilt rather than
reused, a failing `pip` aborts the install, and the post-install check rejects an engine
that resolves outside the runtime directory or is missing any extra.

**Not verified on real hardware:** microphone capture through WASAPI, and the Windows-only
API calls — `winget`, the PATH refresh it makes necessary, the OEM-code-page write of the
launcher, and `WScript.Shell` shortcut creation. Those paths are ordinary, but no Windows
machine has run them.

The macOS installer has been run end to end, including its recovery path.

If something breaks on Windows, `%LOCALAPPDATA%\VEXNotebook\engine` can be deleted and
reinstalled safely — your notebook database lives elsewhere and isn't touched.

---

## Command line

The app covers everyday use. The CLI is for scripting, bulk imports, and recovery.

```bash
# Point your shell at the installed engine
alias vex-notebook="$HOME/Library/Application Support/VEXNotebook/engine/bin/vex-notebook"
```

| Command | What it does |
| --- | --- |
| `vex-notebook record start --title "Intake redesign"` | Record until you press Enter |
| `vex-notebook record import memo.m4a` | Process an existing recording |
| `vex-notebook record devices` | List microphones |
| `vex-notebook session list` | List sessions |
| `vex-notebook session show 7` | Print a transcript and draft |
| `vex-notebook session export 7 --format md --out entry.md` | Export a draft |
| `vex-notebook session repair` | Clear sessions interrupted by a crash |
| `vex-notebook speaker enroll "Johnny"` | Enrol a voice |
| `vex-notebook speaker reinforce "Johnny" --label sick` | Add a voice condition |
| `vex-notebook speaker variants "Johnny"` | Show recorded conditions |
| `vex-notebook speaker forget-variant "Johnny" sick` | Remove a condition |
| `vex-notebook session assign 7 113 "Abyan"` | Attribute one line, and learn that voice |
| `vex-notebook session reattribute 7` | Re-check unnamed lines against current profiles |
| `vex-notebook app` | Open the browser interface (Windows/Linux) |
| `vex-notebook speaker list` | List enrolled speakers |
| `vex-notebook speaker deactivate "Alex"` | Retire someone, keeping their transcripts |
| `vex-notebook config show` | Show settings |
| `vex-notebook gc` | Delete expired retained audio |

Recorded on a phone? Any format Whisper reads works — `.m4a` voice memos, `.mp3`,
`.wav`. Your original file is never modified or deleted.

```bash
vex-notebook record import ~/Downloads/voice-memo.m4a --title "Drivetrain test"
```

---

## Configuration

```bash
vex-notebook config show
vex-notebook config set stt_model small.en
```

| Setting | Meaning |
| --- | --- |
| `db_path` | Where the notebook database lives |
| `stt_model` | Whisper size: `tiny.en`, `base.en`, `small.en`, `medium.en` |
| `speaker_match_threshold` | How similar a voice must be to be named; lower names more, higher says "Unknown" more |
| `retain_audio_hours` | Hours to keep raw audio; `0` deletes it after transcription |
| `autostart_llm` | Whether the app starts LM Studio for you |
| `close_llm_on_exit` | Quit LM Studio when the app closes, freeing the model's memory |
| `require_llm` | Refuse to record until a chat model is actually loaded |
| `live_preview` | Show the running transcript while recording |
| `live_preview_model` | Whisper size used for that preview only — smaller is better here |
| `openai_compat_url` | LM Studio endpoint |
| `ollama_model` | Ollama model, if you use Ollama instead |

`base.en` is roughly real-time on a modern laptop. `small.en` is noticeably better on
noisy shop audio and is the default.

`live_preview_model` is deliberately separate from `stt_model` and defaults to `tiny.en`.
The preview has to keep up with people talking; the transcript that gets kept does not,
and uses `stt_model` however long that takes. Raising the preview model buys accuracy in
text that is thrown away anyway, at the cost of CPU during capture — which is the one
thing worth protecting while a session is being recorded.

### On an older or lower-spec Mac

```bash
vex-notebook config set stt_model base.en
vex-notebook config set live_preview false
```

and load a 1–3B model in LM Studio (Llama 3.2 3B, Phi-3.5 mini, or Qwen2.5 3B).

Turning the live preview off costs you nothing in the saved transcript — it only stops
the running text during recording, and frees the CPU it was using for capture.

---

## Where your data lives

One SQLite file, by default at
`~/Library/Application Support/vex-notebook-stt/notebook.db`.

To share it with the team, point it at a synced folder:

```bash
vex-notebook config set db_path "$HOME/Library/CloudStorage/Dropbox/vex/notebook.db"
```

Raw audio is **not** stored in the database — it's kept alongside it as plain WAV files
for 48 hours, then deleted automatically. That window exists so a session that comes back
thin can be examined and re-run instead of being gone forever; without it there's no way
to tell a microphone problem from a quiet meeting. Change it with `retain_audio_hours`
(`0` deletes immediately), or reclaim space early with `vex-notebook gc`.

Deleting a session deletes its retained audio too.

**Only one person should record into a shared database at a time.** SQLite and file
sync don't mix well under concurrent writes. The tool refuses to start a second
recording while one is already active, but it can't see what a teammate's laptop is
doing.

### The engine's lifetime

The app starts the Python engine when it opens and stops it when it closes; you never
run anything in a terminal for normal use. Both halves matter, because macOS does not
kill a child process when its parent exits — without them an engine would outlive every
run and sit on the port and the microphone.

- **Quitting the app** signals the engine to shut down. It releases the microphone,
  finalizes anything in flight, and closes LM Studio, which takes a few seconds. It is
  left to finish rather than being killed part-way.
- **Force-quitting or crashing** is covered by the engine itself: it knows which process
  it belongs to and exits within a couple of seconds of that process disappearing.
- **If the engine dies** while the app is open — crashed, out of memory — the app
  notices and restarts it on its own. **Restart Engine** in the window is still there if
  you want to force it.
- **An engine you started yourself** (`vex-notebook serve`) is never touched. The app
  uses it and leaves it running.

### Why the engine lives outside the project folder

macOS protects `~/Desktop`, `~/Documents` and `~/Downloads` with TCC. An app launched
from Finder gets "Operation not permitted" for anything inside them, and a background
process can't display the permission prompt — it just blocks forever with no error.

If the project sits on your Desktop, an engine run from the source tree starts, imports a
few builtin modules, then hangs. `scripts/install_engine.sh` installs it to Application
Support instead, which isn't protected. Keep the source wherever you like.

Engine output is logged to `~/Library/Logs/VEXNotebook/engine.log`.

---

## Accuracy

This produces a record that gets submitted for judging, so the tool is deliberately
conservative:

- **A silent recording produces no draft at all.** Given an empty transcript and a
  template to fill, small models will confidently invent an entire session — fake
  teammates, fake measurements, fake results. The engine refuses to send an empty
  transcript to a model for exactly that reason.
- **Attendees come from enrolled voices, not from the model.** It can't add someone who
  wasn't there.
- **Short sessions get short entries.** The model is told that a brief accurate entry is
  correct and a detailed invented one is an error.
- **The full transcript is always one click away**, so anything that looks off can be
  checked against what was actually said.

Drafts still deserve a skim before they go in the notebook.

## Known limitations

- **Unenrolled voices become "Unknown."** Guests and visitors won't be named — though you
  can right-click a line and name them from it.
- **Overlapping speech** — when two people talk at once, expect one of them to win.
- **Noisy workshops hurt accuracy.** A cheap USB mic near the conversation beats the built-in
  mic next to a drill bro. `vex-notebook record devices` lists your options.
- **The Windows build hasn't been run on Windows hardware yet** — see
  [What's verified](#whats-verified-and-what-isnt).

---

## Troubleshooting

**"The transcription engine isn't installed yet"**
Run `./scripts/install_engine.sh`.

**Drafts say "Rule-based draft — needs editing"**
No language model was reachable. Open LM Studio once and download a chat model; the app
starts it from then on.

**A session is stuck, or recording won't start**
Something was interrupted mid-recording. The app offers **Clear It and Record**, or run
`vex-notebook session repair`.

**"Engine unavailable" and it doesn't come back**
The app retries on its own every few seconds. If it stays down, the reason is in
`~/Library/Logs/VEXNotebook/engine.log`; the usual cause is that the engine was never
installed, so run `./scripts/install_engine.sh`.

**LM Studio stays open after quitting the app**
It's left alone only when you were already using it: server up *and* a model loaded
before the app started. Otherwise the model is released and LM Studio is closed. Set
`close_llm_on_exit false` if you'd rather it stayed open.

**Several copies of the same model are loaded**
An engine older than this one loaded a model on every startup without checking whether
one was already resident, and LM Studio starts a *new instance* each time rather than
reusing — so a copy accumulated per launch, named `model`, `model:2`, `model:3` and so
on, each holding the full weight. On an 8 GB machine a few of those is the difference
between working and swapping. The engine now refuses to load when one is already
resident, and clears up any leftovers on startup. To do it by hand:

```bash
lms unload --all
```

**Recording captured nothing**
Check the input device with `vex-notebook record devices`, and that no other app (Zoom,
screen recording) is stealing the microphone (consistent issues with this at the moment)

---

## Development

```bash
/opt/homebrew/opt/python@3.11/bin/python3.11 -m venv .venv
.venv/bin/pip install -e ".[speaker,llm,gui,pdf,dev]"
.venv/bin/python -m pytest tests/ -q
```

The source tree venv is for tests only — the app always runs the installed engine.

### Layout

```
vex_notebook_stt/      Python engine
  audio/               capture, format conversion
  stt/                 faster-whisper wrapper
  speaker/             ECAPA embeddings, enrolment, voice conditions
  structuring/         LLM and rule-based draft writers
  storage/             SQLite schema and access
  session/             recording orchestration, live controllers
  api.py               localhost HTTP API used by the app
  cli.py               command line interface
  web/                 browser interface (Windows and Linux)
VexNotebookApp/        SwiftUI macOS app
scripts/install_engine.sh, install_engine.ps1
tests/
```

The app never touches the database directly because it talks to the engine over
`127.0.0.1:8756`, which is also what makes the CLI and the GUI consistent.

## License

MIT — see [LICENSE](LICENSE).
