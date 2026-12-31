<h2>Open Web Vibes</h2>

<p align="center">
  <img src="docs/screenshots/owv-icon.png" width="110" alt="Open Web Vibes icon" />
</p>

<p><strong>Open Web Vibes</strong> is a fork of <a href="https://docs.openwebui.com/">Open WebUI</a>
built for people who run their own models on their own hardware and want the interface to feel
like theirs. It keeps the upstream chat experience you know and changes three things: the app is
themeable down to the hex value, the numbers it shows you are honest, and a useful agent toolset
ships built in and enabled by default.</p>

<p align="center">
  <img src="docs/screenshots/main-screen.jpg" width="420" alt="New chat: wrapped model name, context ring, empty composer" />
  <img src="docs/screenshots/test-chat.jpg" width="420" alt="Test chat: user bubble right, assistant reply left, context ring with used and total" />
</p>

<p align="center">
  <img src="docs/screenshots/themes-screen.jpg" width="420" alt="Themes tab: presets, hex ramp fields, WCAG-measured pairings" />
  <img src="docs/screenshots/openwebvibes-menu.jpg" width="420" alt="OpenWebVibes tab: engine status, per-chip toggles, memory and tool settings" />
</p>

<p align="center">
  <img src="docs/screenshots/setup-menu.jpg" width="420" alt="Setup tab: component checker (work in progress, not functional yet)" />
</p>

![GitHub stars](https://img.shields.io/github/stars/RiRiRawrZ615/openwebui-ex-vibe-ed?style=social)
![GitHub forks](https://img.shields.io/github/forks/RiRiRawrZ615/openwebui-ex-vibe-ed?style=social)
![GitHub repo size](https://img.shields.io/github/repo-size/RiRiRawrZ615/openwebui-ex-vibe-ed)
![GitHub last commit](https://img.shields.io/github/last-commit/RiRiRawrZ615/openwebui-ex-vibe-ed?color=red)
[![Release](https://img.shields.io/badge/release-1.3.0-orange.svg)](https://github.com/RiRiRawrZ615/openwebui-ex-vibe-ed/releases)

---

## Why this fork exists

Three reasons, in order of how much they hurt:

1. **Stock Open WebUI does not let you theme it.** You get the palette you are given. This fork
   treats color as a first-class setting: accent, surface, text, gradient stops, wallpaper and
   fork-owned icon paths, with every text-on-background pairing measured against WCAG AA and
   reported instead of silently shipped.
2. **It feels too corporate.** Teams admin panels, activity feeds, enterprise orchestration. A
   household or a single tinkerer does not want any of that shipped on by default and paid for
   with complexity.
3. **Development is too slow for what local-first users actually need.** Features land on an
   enterprise roadmap first. This fork moves at the speed of the people running it.

Upstream licence and notices are unchanged. Open WebUI remains the project this is built on, and
the fork says so everywhere it matters.

## What it does differently than stock

- **Real theming.** Eleven presets to start from, then light, dark and OLED-dark class swapping
  plus a user-editable color ramp, all measured for contrast before a pairing is allowed to emit
  CSS. See the Themes screenshot.
- **A built-in agent toolset.** Nine tools ship with the app, enabled by default, each switchable
  and each editable with edits that survive updates (details below).
- **Reasoning stays next to the answer.** Thinking renders as its own collapsible line, in place,
  grouped into a "Thoughts (N)" stack when several happen between tool calls, instead of being
  bundled with tool activity or dumped as a wall.
- **Tool calls are collected, not inline.** A turn's tool activity goes into one collapsible panel
  so the reply body stays continuous prose.
- **Stats are honest and out of the way.** The context window is a ring beside the terminal
  icon that fills as the chat grows, click it for the exact used and total. The live tok/s chip
  sits by the engine phase chip above the composer, and only while a turn is running. Each of
  those is its own toggle, and the row under a finished message no longer ticks while text
  streams in.
- **Streaming is paced** so a backend that sends text in bursts still reads smoothly.
- **The composer is compact on mobile.** Model and terminal selectors collapse to icon plus
  chevron on small screens so the row never scrolls or clips.
- **Storage is capped.** Tool results are trimmed at save time so one fat command log cannot eat
  a conversation's context window.

### The built-in tools

You do not install these. They ship with the app and are enabled by default, so they work on
first launch. Each can be switched off individually under **Settings → OpenWebVibes → Builtin
tools**.

| Tool | What it does |
| --- | --- |
| **Web Search** | Fetches pages and keeps them on disk, so a follow-up question about the same page does not refetch it. Can slice or search a page instead of pulling it in whole, and does multi-source research. |
| **Reddit + X Reader** | Reads posts, threads, timelines and profiles from Reddit and X. |
| **YouTube Video Parser** | Reads a video's transcript. |
| **YouTube Visual Reader** | Describes what is on screen, with timestamps. |
| **Reverse Engineering** | Helpers for inspecting binaries: triage, decompilation, disassembly, string and symbol search. |
| **Fleet Ops** | Operates a fleet of machines: discovery, sessions, persistent shells. |
| **Fleet SSH + RustDesk** | Runs commands over SSH, transfers files, manages a credential vault and remote sessions. |
| **Calculator** | Expression evaluation and equation solving. |
| **Cognitive Memory Vault** | Indexes and searches your own saved context. |

**Two of these reach beyond the local machine.** Fleet Ops and Fleet SSH can run commands on
remote hosts over SSH and read credentials from a local vault. They are inert on a machine with
no vault; if you do not run a fleet, that is the pair to switch off first.

### Edits survive updates

Any builtin can be edited, and your edit is stored **separately from the tool**. It is used
instead of the built-in one, and an app update does not overwrite it. If the shipped tool changes
after you edited it, the row is marked so you can see that your edit is hiding a newer version.
There is a one-click revert.

## Engines

This fork is built and tuned around **strata**, a local inference engine, and that is the
experience it ships for. It is not limited to it:

- **llama.cpp** builds (llama-server) work as the local backend.
- **Ternary / Bonsai** builds are supported as lower-footprint local options.
- **Remote models** work through OpenAI-compatible connections, same as stock.

The OpenWebVibes settings tab reports what the connected engine actually is, from the engine's
own log, instead of guessing.

## Known limitations

> **The Setup screen is not working yet.** The Setup tab under Settings (component install and
> machine checker) is unfinished and not functional on packaged installs. Detection and install
> are done today through the RPM and the launcher scripts on the machine. Treat that screen as a
> preview and do not rely on it.

- There is no in-app updater. The version check only reports the latest tag; it does not install
  or restart anything.
- The fork targets Fedora-style RPM installs first. The upstream pip and Docker paths exist but
  are not what packaged installs use.

## Installation

Packaged installs use an RPM:

```bash
dnf install ./openwebvibes-<version>.noarch.rpm     # or: dnf upgrade ./openwebvibes-<version>.noarch.rpm
```

Then start the instance with the launcher (`launch-owv`) and open the web UI. Release RPMs are
attached to each [GitHub release](https://github.com/RiRiRawrZ615/openwebui-ex-vibe-ed/releases),
and the fork's own release notes live in [CHANGELOG.md](CHANGELOG.md).

For configuration and usage of stock features, see the
[upstream docs](https://docs.openwebui.com/).

## Reporting something

Open an issue with what you did, what you expected, and what happened. If a tool failed, its row
under Builtin tools shows the exception; that text is the most useful thing to include.

#### License

Includes code under the Open WebUI License, which requires preserving the Open WebUI branding,
and prior contributions under their original licenses. See [LICENSE](./LICENSE) and
[LICENSE_HISTORY](./LICENSE_HISTORY) for terms and history.

Created by [Timothy Jaeryang Baek](https://github.com/tjbck). Fork maintained by
[RiRiRawrZ615](https://github.com/RiRiRawrZ615).