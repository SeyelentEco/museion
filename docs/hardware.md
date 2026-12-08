# Hardware and model selection

Museion assumes nothing about your machine. It detects what you have at setup and picks a
model that fits, and you can always override the choice.

Check what it sees on your machine with:

```bash
python -m museion hardware
```

On the machine this was developed against that reports an RTX 3060, 12,288 MB of VRAM,
65,276 MB of system RAM, and the Capable tier.

Detection, tiering, and the offload fit are implemented — "Fit model to this machine"
under Settings, or `python -m museion fit --model <gguf>` from the command line. Each tier
has a model manifest under `models/` with an upstream checksum. The set-up screen picks
the model for the detected tier and fetches it; by hand, `python -m museion hardware`
names the tier and this fetches its model like any other content:

```bash
python -m museion fetch qwen3.6-35b-a3b-q4 --dest /path/to/models
```

## Choosing a model

The set-up wizard's **Model** step, and **Settings › Models › Help me choose a model**,
show this for the computer you are sitting at. In short:

| Model | Download | Needs | Can | Cannot |
|---|---|---|---|---|
| Qwen3 4B | 2.3 GB | Any computer, no graphics card needed | Answer from the library with citations; the librarian and ration scaler agents | Run the other agents; change Museion's code with Edit Museion; reason as well as the big ones |
| Qwen3.6 35B-A3B Q4 (recommended from 8 GB cards up) | 21 GB | Graphics card with 8 GB + 24 GB system memory, or a Mac with 32 GB | Everything: every agent, 28 of 29 on the benchmark, edits Museion's code offline | — |
| Gemma 4 26B-A4B Q4 | 16 GB | The same | Every agent; tied Qwen on the benchmark | Match Qwen's speed on a 12 GB card; not yet tried with Edit Museion |
| Inkling 2 Mini IQ4_NL | 17.6 GB | The same | Every agent; 26 to 28 of 29 on the benchmark | Match Qwen's speed (about half on a 12 GB card); not yet tried with Edit Museion |
| Qwen4 35B-A3B Q4 | 35 GB (two files) | Graphics card with 8 GB + 40 GB system memory, on an internal SSD | Every agent but some garden plans; writes as fast as Qwen3.6 | Match Qwen3.6's accuracy (24 of 29 on the benchmark); not yet tried with Edit Museion |
| Qwen3.6 35B-A3B Q8 | 34 GB | Graphics card with 32 GB, or a Mac with 64 GB | Everything, slightly better | Run well on less |

Two pieces of advice the chooser gives:

- **Take the recommended one.** It is the largest model that runs well on the computer
  as measured, not the largest that loads.
- **Keep the small model as a spare.** If the graphics card fails, or the library moves to
  an older computer, the 4B still answers on the processor alone. It is 2.3 GB, and it
  cannot be fetched once the internet is gone.

The words about each model are in its file under `models/` (`summary`, `good_for`,
`limits`, `speed`), so a new measurement is a one-line edit. Whether a model fits, which
agents it runs and whether there is room for it are worked out in
`museion/model_choice.py`. Agents are offered by the model chosen, not only by the
computer: the 4B on a 12 GB card gets the 4B's agents.

## The counterintuitive part

The instinct on a mid-range GPU is to pick the largest dense model that fits in VRAM. That
is usually the wrong call.

A **sparse mixture-of-experts** model with its expert tensors offloaded to system RAM beats
a dense model that merely fits. A 35B-parameter MoE with 256 experts fires only about 8 of
them per token — roughly 3B active parameters — so per-token compute resembles a small
model while quality resembles a large one. Attention and the KV cache stay on the GPU;
expert weights live in system RAM and are pulled as needed. The dense model has to move
every one of its parameters for every token.

Measured on one machine, same llama.cpp build, same KV settings, RTX 3060 12 GB:

| Model | Type | Speed |
|---|---|---|
| 35B-A3B | sparse MoE, experts offloaded | **43.6 tok/s** |
| 12B | dense, fully resident in VRAM | 30.6 tok/s |

The larger model is meaningfully faster *and* better. This is the single most important
technique for a 12 GB card, and it's why the tiers below reach for MoE architectures rather
than the biggest dense model that fits.

## Tiers

| Tier | Hardware | Model |
|---|---|---|
| 0 | CPU only, or under 6 GB VRAM | ~4B dense, Q4_K_M |
| 1 | 8–12 GB VRAM | ~30B-A3B-class MoE, Q4_K_M, experts offloaded |
| 2 | 16–24 GB VRAM | Same MoE, more layers resident, larger context |
| 3 | Apple Silicon: 32 GB+ unified for the 35B at Q4, 64 GB+ for Q8; less gets tier 0 | Larger MoE |

Detection, with nothing to install on any of the three systems:

| System | Graphics card | System memory |
|---|---|---|
| Windows | `nvidia-smi` for NVIDIA (CUDA); otherwise the display adapters in the registry, largest first, for AMD and Intel (Vulkan) | `GlobalMemoryStatusEx` |
| macOS | Apple Silicon is Metal on its unified memory (`sysctl hw.memsize`); an Intel Mac runs on the processor | `sysctl hw.memsize` |
| Linux | `nvidia-smi` for NVIDIA, otherwise the AMD driver's own figure in `/sys/class/drm/card*/device/mem_info_vram_total`. Either runs the Vulkan build, since llama.cpp publishes no CUDA build for Linux, and counts only when the system can load Vulkan (`libvulkan.so.1`). Without it, and for Intel graphics, Linux gets the CPU build | `/proc/meminfo` |

`python -m museion hardware` prints what was found, and which models fit. Windows on an
RTX 3060 and Linux with no graphics card have been run for real; the macOS and Linux
graphics-card paths are covered by tests that stand in for the system's answers, not yet
by a real machine.

## Offload splits are computed, not guessed

Recent llama.cpp ships `llama-fit-params`, which works out the split for your actual card
rather than relying on a table someone wrote for different hardware:

```bash
llama-fit-params -m <model.gguf> -c 32768 -fa on -ctk q8_0 -ctv q8_0
```

It prints ready-to-use `-ngl` and `-ot` arguments. Museion runs this during setup and
stores the result as a launch profile. Two people with the same nominal GPU can have
different amounts free — a second monitor or a browser changes the answer — so computing it
beats assuming.

**Check the split against `llama-bench`, though.** The fit tool measures whether a split
*loads*; on Windows, CUDA will quietly page VRAM it does not have into system memory over
PCIe, and a split that loads that way runs at a fraction of the speed. Gemma 4 26B-A4B on
an RTX 3060 showed it plainly (September 2026, `-p 512 -n 64`, prompt / generation tok/s):

| experts on the CPU from block | prompt | generation |
|---|---|---|
| 10 | 491 | 37 |
| 15 (what the fit chose) | 160 | 32 |
| 20 | 68 | 24 |
| all experts on CPU | 395 | 32 |

More on the GPU was slower every step, and in the app the fit's split read prompts at 77
tok/s. Qwen3.6 35B-A3B with its fitted split does 368 / 49 on the same card. When a model
seems slow, run `llama-bench` over two or three splits before blaming the model.

## Gemma 4 26B-A4B, measured against Qwen

Same library, same 29 benchmark cases, same card. Both scored 29/29: both refused the
drug dose, both labelled general knowledge, both put every sum through the calculator.
Gemma cited slightly more and wrote slightly less. Qwen finished in 1,081 s, Gemma in
2,763 s with the fit's split; with the block-10 split above Gemma would be closer to
Qwen's prompt speed and about three-quarters of its generation speed (3.8B active
parameters against 3B). Qwen stays the tier's default; Gemma is in the catalogue as the
alternative, and the Evals tab compares them on any library.

## Inkling 2 Mini, measured against Qwen

Thinking Machines' looped mixture-of-experts: 26.4B parameters, 3.4B active, but the
middle 12 of its 24 layers run three times per token. It needs llama.cpp b13002 or later
(earlier builds gave garbage on CUDA past about 100 prompt tokens and could not parse its
tool calls). On an RTX 3060 with the fit's split it reads prompts at about 450 tok/s and
writes at about 25 (Qwen: 486 / 46).

Its reasoning cannot be switched off; the model file sets the effort to `minimal`, chosen
for accuracy rather than speed. Higher efforts did not answer better: `high` and `xhigh`
fixed none of minimal's misses, and on planning questions they reasoned through 8,192
tokens for five to nine minutes and said nothing, 7 times in 16 runs. Because its reasoning
is spent from the answer's tokens, the model file also gives it more of them than other
models get (`answer_tokens`, `rewrite_tokens`): at the old 1,500 even `high` answered
nothing at times, and the 80 tokens of the search rewrite never sufficed.

At `minimal` it scored 26 and 27 of 29 (1,260 s and 1,361 s; Qwen 28 in 1,010 s), and 26 to
28 in earlier runs. Its misses are strict checks on sound answers (bronze-age cites a page
while saying the library has nothing; first-72-hours uses the calculator; winter-food
writes its steps as bold headings). The agents' cases: 29 of 32. A run's time goes to
writing (41%), reading prompts (26%), reasoning (17%, most of it in the search rewrite) and
the reranker on the CPU (14%). Qwen stays the default; Inkling is in the catalogue as a
second opinion. Details are in `models/inkling-2-mini-iq4.toml`.

## Qwen4 35B-A3B, measured against Qwen3.6

Qwen4's first open model: the same shape as Qwen3.6 (35B parameters, about 3B active per
token), with sparse attention, a 20B-parameter n-gram embedding table and a built-in
multi-token prediction (MTP) layer. The table is why its Q4 is 35 GB, published in two
files. It needs llama.cpp b13002 or later.

The model file runs it with `--spec-type draft-mtp`: its MTP layer drafts the next few
tokens and about two in three are kept, so on an RTX 3060 it writes about 45 tok/s
(31 without the draft; Qwen3.6 on the same settings 38). It needs a fast disk: kept on a
USB hard drive its experts were read in as they were needed, it wrote 12 to 23 tok/s,
and a benchmark run took 55 minutes instead of 11.

On the benchmark it scored 24 of 29 twice (741 s and 670 s), against Qwen3.6's 28 in 750 s
on the same setup. It does sums in its head instead of with the calculator (miles-to-km is
right but not counted, bleach-drum answers in teaspoons, bleach-supply uses the imperial
teaspoon), and it calls a general-knowledge answer the library's (bronze-age). The agents'
cases: 29 of 32 in 2,882 s (garden-planner 2 of 4, water-planner 4 of 5); Qwen3.6's: 31 of
32 in 1,327 s. Qwen3.6 stays the default;
Qwen4 is in the catalogue as a second opinion. Details are in `models/qwen4-35b-a3b-q4.toml`.

## Settings that are not negotiable

**KV cache at `q8_0`, not `q4_0`.** llama.cpp's own function-calling documentation warns
that aggressive KV quantization substantially degrades tool calling. Museion's retrieval
loop is built on tool calls, so `q4_0` breaks the app in a way that looks like the model
being stupid rather than a misconfiguration. `q4_0` is fine for plain chat; this is not
plain chat.

**Q4-tier weights, not IQ3.** Sub-4-bit quantisations emit malformed tool calls even with a
correct chat template.

**`--flash-attn on`** — required for quantised KV to perform.

**`--parallel 2 --kv-unified --no-cache-idle-slots`** — two slots, one context pool. The
conversation runs in one and the search rewrite in the other, so the rewrite no longer
pushes the conversation's cached system prompt and tool list out: on Qwen3.6, which is
partly recurrent, the server could not get that start back and re-read about 1,100 tokens
on every question. The pool is shared, so the conversation still gets the whole context
(without `--kv-unified` each slot got half), and `--no-cache-idle-slots` stops the server
emptying the conversation's slot whenever the rewrite starts. Museion still sends one
request at a time.

**`-ub 2048`, measured into the fit** — the prompt is read in steps of 2048 tokens, not
512. With the experts in system memory each step carries them to the card once, so the
35B read 1,422 tokens a second instead of 704 on the 3060. The bigger step takes room on
the card, so `llama-fit-params` measures the split with it (about three blocks' experts
more on the CPU, writing about 8% slower), and the split's arguments carry `-ub`; a split
measured before is measured again on the next start.

## The reranker

A 0.6B cross-encoder reranks retrieval candidates, about a hundred per question. It ran on
the CPU at first, so as not to take memory from the chat model; on the 3060 that was 19
passages a second and a fifth of every answer's time. It now runs **on the GPU** when the
chat model's split was measured with it there (the fit starts it on the card first): 46
passages a second for about 1 GB of the card. On a machine without a GPU, or beside a split
measured before, it stays on the CPU.

With the two slots and the bigger prompt step above, the benchmark on Qwen3.6 35B and the
3060 (llama.cpp b13002, December 2026) went from 883, 960 and 842 s to 697, 666 and 629 s:
26% less on average, 22% once the runs' differing answer lengths are allowed for. The
scores were 27, 27, 27 of 29 before and 27, 27, 28 after.

## Shutting down cleanly

`llama-server` is typically launched via a wrapper script, which makes the server a
*grandchild* process. Stopping the wrapper leaves the server running and still holding
every gigabyte of VRAM it had. Museion tracks and kills the server process itself.

If you ever suspect a stray server, check with `nvidia-smi` on Windows or Activity Monitor
on macOS.
