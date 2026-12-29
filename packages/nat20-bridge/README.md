# nat20-bridge

> **Deprecated since 29 December 2026.** The bridge gets no new features. For fifth edition rules in
> SillyTavern, use [SillyTavern-Glitnir](https://github.com/tapestria/SillyTavern-Glitnir):
> there is nothing to run beside SillyTavern, the model calls the tools by itself, and characters and
> campaigns are saved. The bridge keeps working, and it is still the way to play offline, without an account,
> with a model that has no function calling, or with homebrew spells and classes.

[Doomring](https://doomring.tapestria.quest/), the 5e rules engine for Python, over HTTP: a
localhost REST API that puts the [`dnd5e-engine`](https://pypi.org/project/dnd5e-engine/)
SRD 5.2 rules engine (backed by
[`dnd5e-srd-data`](https://pypi.org/project/dnd5e-srd-data/)) behind
a small FastAPI surface. Any client that speaks HTTP can roll dice, resolve checks and
run a full fight with real rules. It is the backend of the
[SillyTavern nat20 extension](https://github.com/tapestria/SillyTavern-nat20).

The bridge binds to `127.0.0.1` by default — it is not intended to be exposed on
the network. CORS is permissive because the SillyTavern browser page fetches it
cross-origin from a loopback address.

The package keeps its name from when Doomring was called Nat20.

## Running

```bash
uvx nat20-bridge      # from PyPI
uv run nat20-bridge   # from a checkout of this repository
```

Options:

- `--host` (default `127.0.0.1`)
- `--port` (default `8020`)
- `--data-dir` (default `~/.nat20-bridge`) — where `homebrew.json` persists.
- `--max-combats` (default `16`) — how many combats stay live at once; starting
  one more ends the least recently used.

## Development

```bash
uv sync --extra dev
make check
```

---

[Glitnir](https://glitnir.tapestria.quest/), the game master toolkit for AI chat apps, is built on
Doomring. Both come from [Tapestria](https://tapestria.quest), a persistent AI RPG by a solo
developer.
