# Security Policy

## Supported Versions

Security fixes target the latest release and the current `main` branch.
Update older versions before you report a vulnerability.

## Report a Vulnerability

Use the repository's **Security → Advisories → Report a vulnerability**
button to submit a private report.

Do not publish exploit details or sensitive information in public issues.

Include:

- The affected version or commit.
- Your operating system and game mode.
- Steps to reproduce the problem.
- The possible security impact.

Remove API keys, passwords, and personal data from attachments.

Relevant reports include unauthorized multiplayer actions, private data
exposure, and unsafe handling of imported files.

Use GitHub issues for ordinary gameplay bugs.

## Mods

Install only mods you trust.
The Python mod sandbox is not a secure boundary for untrusted code.

See [Mod Sandbox Security Model](documentation/other/SANDBOX_SECURITY.md)
for details.

### Known limits of Restricted mods

A Restricted mod can still do harmful things. This is known and documented.
Do not report these as new vulnerabilities:

- A mod schedules a built-in or game function with `threading.Timer`,
  `atexit`, a signal handler, or asyncio. That function runs without the
  restriction.
- A mod uses CPython internals, such as `ctypes.pythonapi` or code objects
  that it builds, to turn off the restriction.
- On the web build, a mod uses `platform.window` to reach the browser:
  `fetch`, cookies, `localStorage`, and `eval`. Every mod on web is
  Unrestricted.
- A mod reads game data in memory, such as settings, saves, and LLM API keys.
- A mod gets information through game functions that return it, such as
  lists of saves.
- A mod changes game rules, damages saves, uses all of the CPU, or stops the
  game. A mod replaces game code, so it can do anything that code does.

A real fix needs process-level or WebAssembly isolation. Issue #51 proposed
this, and it is not planned.

These reports are still relevant:

- A way for a Restricted mod to reach files, processes, or the network that
  the list above and the Mod Sandbox Security Model do not describe.
- A way to install or turn on a mod, or to make a mod Unrestricted, without
  the player's action. Examples are a mod that arrives in a save, a map, a
  tournament file, or a multiplayer match.
- A mod-loading problem that affects players who have no mods installed.