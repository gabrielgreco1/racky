<p align="center">
  <a href="https://racky-site.vercel.app"><img src="site/assets/icon-256.png" width="96" height="96" alt="Racky app icon"></a>
</p>

<h1 align="center">Racky</h1>

<p align="center"><strong>Give every agent its own computer.</strong></p>

<p align="center">
  A Mac app for Claude Code, Codex and OpenCode. When your agent hands web work to subagents,<br>
  each one gets a small Linux computer on your Mac with its own Chrome.
</p>

<p align="center">
  <a href="https://github.com/gabrielgreco1/racky/releases/latest/download/Racky.dmg"><strong>Download for Mac</strong></a>
  &nbsp;·&nbsp;
  <a href="#install">Install</a>
  &nbsp;·&nbsp;
  <a href="https://racky-site.vercel.app">Website</a>
  &nbsp;·&nbsp;
  <a href="#faq">FAQ</a>
  &nbsp;·&nbsp;
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

<p align="center">
  <a href="https://github.com/gabrielgreco1/racky/releases/latest"><img src="https://img.shields.io/github/v/release/gabrielgreco1/racky?label=release&color=0a0b0d" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/macOS-Apple%20silicon-0a0b0d" alt="macOS on Apple silicon">
  <img src="https://img.shields.io/badge/price-free-0a0b0d" alt="Free">
</p>

<p align="center">
  <img src="site/assets/shots/hero-2560.webp" width="100%" alt="Racky with a subagent's computer open: its own Chrome on the European Commission's VAT page, marked Claude is using, with a Take Over button. The sidebar shows another computer under Needs You and the VAT audit session with its subagents.">
</p>

Racky runs the agent CLIs you already use in organized sessions. When an agent splits its work, every subagent that needs
the web gets a computer of its own: a small Linux machine on your Mac, with its own Chrome. It is kept apart from your
browser, your logins and your files. You can watch it work, step in when it gets stuck, and check every request it made.

## Features

<table>
<tr>
<td width="44%" valign="middle">

### It asks you when it's stuck

A captcha or a login puts the computer under **Needs You**. Take over its browser, solve it, and hand it back with a note.
The agent carries on from there.

</td>
<td width="56%">
<img src="site/assets/shots/takeover-2x.webp" width="100%" alt="Racky with a subagent's computer stopped on a reCAPTCHA. The sidebar lists it under Needs You with a Take Over button, and a banner names the captcha.">
</td>
</tr>
<tr>
<td width="44%" valign="middle">

### Every request, on the record

Each computer's traffic is recorded. Filter by host or type, open any request, and copy it as cURL.

</td>
<td width="56%">
<img src="site/assets/shots/traffic-2x.webp" width="100%" alt="The Traffic view of a computer: hosts on the left and fifty requests with status, method and path.">
</td>
</tr>
<tr>
<td width="44%" valign="middle">

### Sign in once

Log in during a take over and save it. The agent's next computers start signed in. Racky keeps the site's cookies,
encrypted in its vault on your Mac, and never your password. When a saved login expires, the agent's page shows it.

</td>
<td width="56%">
<img src="site/assets/shots/sites-2x.webp" width="100%" alt="The Logged-in sites list on an agent's page: dashboard.stripe.com saved two days ago, admin.shopify.com expired with a prompt to log in again.">
</td>
</tr>
<tr>
<td width="44%" valign="middle">

### Data that stays on your Mac

Tables your agents collect are saved as datasets on your Mac. Your own databases open read-only beside them: Postgres,
MySQL and MariaDB, SQL Server and Oracle.

</td>
<td width="56%">
<img src="site/assets/shots/data-2x.webp" width="100%" alt="A Postgres table open in Racky, marked Browsing your database, Racky doesn't write here.">
</td>
</tr>
<tr>
<td width="44%" valign="middle">

### Agents that remember

Give an agent instructions, skills, memory and logged-in sites once. Start it in Claude Code, Codex or OpenCode.

</td>
<td width="56%">
<img src="site/assets/shots/agents-2x.webp" width="100%" alt="The page of an agent called checkout-qa: description, tone, instructions, skills and the sites it's logged in to.">
</td>
</tr>
</table>

### Uses the agents you already have

<p>
  <a href="https://claude.com/claude-code"><kbd><img src="site/assets/logos/claude.png" width="14" height="14" alt=""> Claude Code</kbd></a>&nbsp;
  <a href="https://github.com/openai/codex"><kbd><img src="site/assets/logos/codex.png" width="14" height="14" alt=""> Codex</kbd></a>&nbsp;
  <a href="https://opencode.ai"><kbd><img src="site/assets/logos/opencode.png" width="14" height="14" alt=""> OpenCode</kbd></a>
</p>

- **Your CLIs, your subscriptions.** Racky runs `claude`, `codex` and `opencode` as they are installed on your Mac. It never
  signs in for you and resells nothing.
- **Free.** No account, no waitlist, no subscription.
- **Local.** Computers run on your Mac. Nothing leaves your Mac because of Racky itself ([details](#updates-and-privacy)).

### And the workspace around them

- **A worktree per session.** Each session gets its own branch and folder, with tabs and splits for agents and shells.
- **Keeps running when you close it.** A background agent holds the terminals. Open Racky again and every session is where
  you left it.
- **See who needs you.** The sidebar shows every agent and subagent as working, done or waiting for you.

## Install

**[Download Racky.dmg](https://github.com/gabrielgreco1/racky/releases/latest/download/Racky.dmg)**, open it and drag
Racky to Applications. Or install from Terminal:

```sh
curl -fsSL https://github.com/gabrielgreco1/racky/releases/latest/download/install.sh | bash
```

The script downloads the latest `Racky.dmg` from GitHub Releases, checks its SHA-256, copies Racky to Applications and opens
it. Run it again to update. It is short: [read it first](site/install.sh) if you like.

### The first time you open it

Racky is not signed with an Apple Developer ID, so the first time you open the DMG copy, macOS says it can't verify the
developer. This is expected:

1. Click **Done**.
2. Open **System Settings › Privacy & Security**, scroll down and click **Open Anyway**, then confirm.

You only do this once. The Terminal install skips this step.

Then follow the checklist in the app. It finds your agent CLIs and asks you to allow Racky's background agent in
**System Settings › General › Login Items & Extensions**. That agent keeps your terminals running when the window is closed.

### Requirements

- A Mac with **Apple silicon**.
- **macOS 26 or later.** Racky then runs the computers itself, with no Docker. The app also opens on macOS 15, where it runs
  computers in Docker Desktop or OrbStack if you have one installed. The Terminal install needs macOS 26.
- At least one agent CLI installed and signed in: [Claude Code](https://claude.com/claude-code),
  [Codex](https://github.com/openai/codex) or [OpenCode](https://opencode.ai).
- About **3.6 GB** of free disk the first time a computer starts. Racky checks before it downloads anything; about 2 GB
  stays on disk after setup (see below).
- For Python notebooks in Data: [uv](https://docs.astral.sh/uv/) (`brew install uv`). The first notebook downloads
  JupyterLab and pandas through it, once.

### What gets downloaded on first use

The app is small. The first time an agent asks for a computer, Racky downloads the computer runtime once: about 600 MB
(a Linux kernel, the guest init and the computer image), from this repository's releases. It checks every file against a
SHA-256 built into the app, prepares it (about a minute) and never needs the network for it again. Progress shows on the
computer's row and in **Settings › Computers**. Setup briefly needs about 3.6 GB free; afterwards the runtime takes about
2 GB under `~/Library/Application Support/Racky/vz`. After that a computer starts in a few seconds.

## How it works

- **Sessions.** A session is a folder or a git worktree with its own tabs. Agents and shells run in a background process
  (`rackyd`) that keeps going when you close the window.
- **Computers.** When an agent in a session hands work to subagents, Racky gives each subagent that needs the web a computer:
  a Linux environment with Chrome, a work folder and the usual tools. Racky gives the agent tools to drive it, and you can
  watch the screen live or take it over.
- **Isolation.** The computers of one session share one Linux virtual machine. Inside it, each computer has its own
  namespaces, its own network with a firewall, and its own memory, CPU and process limits, so one runaway computer can't take
  down its neighbours. Different sessions always get different virtual machines. A computer sees its own folder of the
  session, not the rest of your Mac.
- **Lifetime.** Computers stop when you quit Racky, unless you choose **Keep Running** when you quit.

### Security model

- An agent running on your Mac (the usual way to run Claude Code, Codex or OpenCode) has the same powers as you: shell,
  files, and Docker if you have it. Racky does not isolate the agent itself and does not claim to. Computers isolate the
  **browser, the network and the work tools** its subagents use.
- The virtual machine is the boundary between sessions. Computers in the same session share a Linux kernel, so a kernel
  exploit from one computer could reach the other computers of that session. Reaching your Mac or another session would
  also take an escape from the virtual machine.
- Saved logins, database passwords and other secrets live in Racky's vault, encrypted with one key kept in your Keychain.
  No secret goes in command lines, logs or the diagnostics bundle.
- Local sockets are readable only by your user and check the caller's user ID. Release builds are ad-hoc signed, so the
  background agent accepts any process running as you; a build signed with a certificate accepts only the Racky app.
- Racky never asks for Screen Recording, and only asks to send notifications when you click **Allow Notifications**.

## Updates and privacy

- **Updates.** When Racky opens and about once a day, it asks `api.github.com` for this repository's public release list.
  The request carries no identifier, no cookie and not your Racky version; GitHub sees your IP address, as any site you visit
  does. A newer version shows as a quiet **Update available** at the bottom of the sidebar. Racky never downloads or
  installs an update by itself: run the Terminal install again, or download the new DMG. Turn the check off in
  **Settings › General › Check for updates automatically**; after that only **Racky › Check for Updates…** asks.
- **After an update**, macOS may ask for your login keychain password so Racky can read its vault key. Choose
  **Always Allow**. Because the app is ad-hoc signed, each new version looks like a new app to the Keychain.
- **What leaves your Mac.** Nothing, because of Racky itself. Racky contacts this repository on GitHub for two things: the
  runtime download and the update check. Your agents talk to their own providers as they always do, and the computers
  browse the sites your agents open. If you connect your own AWS account in Settings, computers can run there instead;
  that is off until you set it up.
- **Uninstall.** Quit Racky and drag it to the Trash. Delete `~/Library/Application Support/Racky` if you also want the data
  and the runtime gone, and remove Racky from Login Items in System Settings if it is still listed.

## Keyboard shortcuts

| Shortcut | Action |
| --- | --- |
| <kbd>⌘</kbd> <kbd>N</kbd> | New session |
| <kbd>⌘</kbd> <kbd>J</kbd> | Jump To palette |
| <kbd>⇧</kbd> <kbd>⌘</kbd> <kbd>A</kbd> | Next session that needs you |
| <kbd>⌥</kbd> <kbd>⌘</kbd> <kbd>T</kbd> | New agent tab |
| <kbd>⌘</kbd> <kbd>T</kbd> | New terminal |
| <kbd>⌘</kbd> <kbd>D</kbd> / <kbd>⇧</kbd> <kbd>⌘</kbd> <kbd>D</kbd> | Split right / down |
| <kbd>⌘</kbd> <kbd>1</kbd>…<kbd>9</kbd> | Select session 1 to 9 |
| <kbd>⌃</kbd> <kbd>1</kbd>…<kbd>9</kbd> | Select tab 1 to 9 |
| <kbd>⇧</kbd> <kbd>⌘</kbd> <kbd>C</kbd> | Computers panel |
| <kbd>⇧</kbd> <kbd>⌘</kbd> <kbd>R</kbd> | Take over a computer / hand it back |
| <kbd>⌘</kbd> <kbd>⎋</kbd> | Release the keyboard from a computer |
| <kbd>⌘</kbd> <kbd>/</kbd> | All keyboard shortcuts |

## FAQ

<details>
<summary><strong>Is Racky free?</strong></summary>
<br>
Yes. Download it from GitHub Releases; there is no account, no waitlist and no subscription. You use your own Claude Code,
Codex or OpenCode account, and Racky never signs in for you.
</details>

<details>
<summary><strong>Do I need Docker?</strong></summary>
<br>
Not on macOS 26 with Apple silicon: Racky runs the computers itself. On macOS 15, Racky uses Docker Desktop or OrbStack if
you have one installed.
</details>

<details>
<summary><strong>What does it download?</strong></summary>
<br>
The app is small. The first time an agent asks for a computer, Racky downloads the computer runtime once (about 600 MB),
checks every file against a SHA-256 built into the app, and never needs the network for it again. It takes about 2 GB on
disk.
</details>

<details>
<summary><strong>Does my code leave my Mac?</strong></summary>
<br>
Nothing leaves your Mac because of Racky itself. Your agents talk to their own providers as they always do; the only thing
Racky downloads is the runtime, from this project's GitHub Releases.
</details>

<details>
<summary><strong>Can a subagent see my browser, my logins or my files?</strong></summary>
<br>
Not through its computer. A computer has its own Chrome and its own folder, apart from your browser, your logins and your
files. It only gets a saved login if you saved one for that agent. The agent that runs on your Mac is a different matter:
it has the same access as you, as it does without Racky.
</details>

<details>
<summary><strong>What happens when I close the window?</strong></summary>
<br>
Racky's background agent keeps your terminals running. Open Racky again and you're back in every session, with the same
output and the same agents still working.
</details>

<details>
<summary><strong>Why does macOS ask me to Open Anyway?</strong></summary>
<br>
Racky isn't signed with an Apple Developer ID, so macOS can't verify who made it. Allowing it once in
System Settings › Privacy &amp; Security is enough. Installing with the Terminal command avoids the prompt.
</details>

## Development

Racky is a native Swift 6 app (SwiftUI and AppKit) built from one Swift package, `Packages/RackyKit`. The computer image
lives in `runtime/computer` and the database helper in `helpers/racky-db` (Go).

```sh
scripts/bootstrap.sh --fonts   # checks Xcode 26.3+, fetches pinned tools and the Geist font
scripts/build.sh               # builds build/Racky/Racky.app
scripts/test.sh unit           # the package's unit tests
```

Building from source, tests, lint rules, the runtime and releases are covered in [CONTRIBUTING.md](CONTRIBUTING.md).
Open work is tracked in [docs/BACKLOG.md](docs/BACKLOG.md).

## License

This repository does not include a license file yet. Until one is added, the source is public to read, but no license to
reuse it is granted.

Claude Code, Codex and OpenCode belong to their owners.
