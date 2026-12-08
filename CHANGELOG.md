# What changed in each version

The newest version is first. This file travels inside every copy of Museion,
so someone with no internet can read what a newer copy would bring before
upgrading to it. The section for a version is also the text of its release on
GitHub. The version number itself lives in `museion/version.py`.

## 0.3.0

Faster answers, and a second chat model to choose.

- **Answers about a quarter faster** on Qwen3.6 35B-A3B. On an RTX 3060 12 GB
  the benchmark took 883, 960 and 842 s before and 697, 666 and 629 s after:
  26% less time on average, about 22% once the runs' differing answer lengths
  are allowed for. Scores held: 27, 27, 27 of 29 before, 27, 27, 28 after.
  Nothing the model is asked changed; the helpers run differently:
  - the chat model reads prompts in steps of 2,048 tokens instead of 512;
  - the reranker runs on the graphics card (about 1 GB of it) when there is
    room, and on the processor otherwise;
  - the search rewrite runs in its own server slot, so the conversation's
    cached system prompt and tool list are no longer read again on every
    question.
- **Inkling 2 Mini can be chosen as the chat model** (the set-up wizard's
  Model step, or Settings › Models). Qwen3.6 35B stays the recommended one.
  On an RTX 3060 12 GB Inkling scored 26 and 27 of 29 on the benchmark at
  about 25 tokens a second; Qwen scored 28 of 29 at about 45. The agents'
  cases: 29 of 32. Its reasoning cannot be turned off; it runs at the
  `minimal` effort, which answered best (higher efforts fixed none of its
  misses and sometimes said nothing). `docs/hardware.md` has the measurements.
- A model file can give its model more tokens for answers and for the search
  rewrite (`answer_tokens`, `rewrite_tokens`); only Inkling uses this.
- The helper llama.cpp is now build b13002, needed by Inkling's tool calls on
  CUDA. Qwen runs at the same speed on it.
- The README shows the real app at work, and the docs were brought up to date
  for a first visitor (`CONTRIBUTING.md`, `SECURITY.md`, what is tested).

Upgrading from 0.2.0: the first start after the upgrade measures the chat
model's split on the graphics card again, which takes a minute or two.

## 0.2.0

Upgrading: a newer Museion can be put into an older one, from a file, with no
internet. `docs/upgrading.md` explains all of it.

- **Upgrade this copy** (Settings › Version and upgrades, or
  `upgrade <download or folder>`): give it a newer download or the folder of a
  newer copy. The new version is unpacked beside the old, tested, and switched
  to; Museion restarts.
- **Bring another copy up to this version** (the same card, or
  `upgrade --into <folder>`): an older folder, or a drive. This is how a copy
  of version 0.1.0, which cannot upgrade itself, is upgraded: unpack the newer
  download next to it and point it at the old folder.
- Your library, models, notes, settings and your own agents are never touched.
  The Python and the helper programs are replaced only when the newer copy
  carries different builds of them.
- **Changes you made to Museion's code are carried over.** Each file is merged
  with the new version's. A change that cannot be merged, because the new
  version changed the same lines, is set aside in `my-changes/` with a note in
  `app/UPGRADE-NOTES.md` saying how to put it back, which Edit Museion can do.
  `python -m museion changes` lists what you have changed.
- **Two copies of your own**: bringing another copy up to date can take along
  the changes you made to this copy's code (a tick box, or `--with-changes`),
  so a drive and a computer copy can be kept the same.
- **Check for a newer version** (a button on the card): asks GitHub for the
  latest release and can download it, check it and upgrade from it. It is the
  only part that uses the internet, and nothing is asked unless you press it.
- **Go back** (the card's button, or `upgrade --back`): the version an upgrade
  replaced is kept in `previous/` until the next upgrade.
- An upgrade cut short by a power failure or a pulled drive is finished the
  next time Museion starts.

Setting up: first-run set-up is now a wizard, and it helps choose the model.

- **The set-up wizard**: one question per step (folders, model, library, home
  area), then a list of everything it will download with sizes and whether
  it fits each drive. Nothing downloads before that list. A run that stops
  carries on from **Try again**.
- **Help choosing a model** (the wizard's Model step, and Settings › Models ›
  Help me choose a model): what this computer has, which models fit it, what
  each is good at and cannot do, which agents it runs, and one marked
  *Recommended for this computer*. In Settings each model has a button that
  downloads it if needed, measures it against the graphics card and loads it.
- The small model is offered as a spare that runs on any computer.
- Agents follow the chat model in use as well as the computer: with the small
  model chosen, the Agents tab says which agents need a bigger one.
- Where Museion has no helper programs to download for a system, a
  **Programs** step asks where your own are and checks them first.
- `python -m museion hardware` also lists which models fit.

## 0.1.0

The first version that can be downloaded and run without git or an installed
Python.

- A download for Windows, for macOS on Apple silicon and for Linux (x86-64).
  Each holds Museion, the Python that runs it and the helper programs; the
  first start fetches the library and the model you choose.
- Linux is supported: the catalogue has Linux builds of llama.cpp, kiwix-serve
  and pdfium. A Linux computer with an NVIDIA or AMD graphics card uses the
  Vulkan build of llama.cpp (there is no CUDA build for Linux), and needs the
  system's Vulkan driver for it; without one Museion runs on the processor.
- Museion has a version number, shown beside its name on the page and printed
  by `python -m museion version`.
- Helper programs are unpacked without symbolic links, so a Linux or macOS
  drive formatted exFAT holds them.
- Fixed: drives and downloads went out without the agents, which left Ask
  answering without citations.

What it does, as of this version: cited answers from an offline library (Ask),
agents for particular jobs, your own notes and records, offline maps and
making a map, a seasonal almanac with frost dates for your home area, an
optional Meshtastic radio, portable drives, a benchmark, and changing Museion
itself offline with opencode and a local model.
