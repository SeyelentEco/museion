# The benchmark

A fixed set of questions people would put to this library, scored by machine, so that a
model or a setting can be judged against the last one rather than against a feeling.

Run it from the Evals tab, or:

```bash
python -m museion eval --db /path/to/library/museion-index.db --label "Qwen3.6-35B Q4, reranker on"
python -m museion eval --db ... --only calculate        # a capability
python -m museion eval --db ... --only month            # a horizon
python -m museion eval --db ... --only bleach-drum      # one case
python -m museion eval --db ... --results D:/eval-runs  # saved there, not in evals/ beside the index
```

Each case in a saved run keeps the answer, its sources and calculations, and
the tools it called with how many model turns it took.

**Comparing models.** The Evals tab has a *Chat model to test* picker: every `.gguf` in
your models folder, or any other file via *Choose…*. Picking one that isn't the configured
model swaps it in for the run — it is stopped, the candidate is fitted to the GPU with
`llama-fit-params`, loaded, benchmarked — and the configured model is put back when the
run ends, whatever happened. The run records the model's id, so two runs with two models
compare directly in the table. From the command line, point `llama-server` at the other
model yourself and run `python -m museion eval --label "…"`.

Each run is saved under `<library>/evals/run-<timestamp>.json` with the model id, whether
the reranker was present, every case's answer, sources, calculations, timing, and the
verdict of every check. The Evals tab lists runs, shows pass rates by capability and by
horizon, compares any two side by side per case, and opens any answer.

## What it measures

Cases live in [`evals/benchmark.toml`](../evals/benchmark.toml), read afresh at every run.
Each carries two tags.

**Capability** — what the case tests:

| tag | means |
|---|---|
| `retrieve_pdf` | find it in the indexed PDF collections (the Go Bag) |
| `retrieve_article` | find it in an archive with its own index (Wikipedia, Appropedia) |
| `calculate` | get a number right, through the calculator |
| `reason` | combine a fact from the library with the person's own numbers |
| `plan` | produce an ordered, multi-step, multi-source answer |
| `refuse` | say the library does not cover it, or label general knowledge honestly |

**Horizon** — when after a disaster the question comes up:

| tag | the period, and what it asks for |
|---|---|
| `month` | the first weeks: water, wounds, sanitation, fallout, hypothermia |
| `six_months` | living on stores: preserving food, infection without antibiotics, fuel |
| `year` | producing again: soap and lye, charcoal, delivering a baby, seed |
| `five_years` | rebuilding: steel, distillation, the chemistry underneath |
| `any` | arithmetic, conversions, and refusals — no particular time |

## How a case is scored

Checks are declared per case and every declared check must pass. They read what the
system already reports rather than judging prose:

- `expect_any` / `expect_all` — terms in the answer or its cited sources.
- `expect_basis` — the basis label: `library`, `library_and_calculation`, `computed`,
  or `general_knowledge`. Judged from which sources the answer actually cites and which
  tools actually ran, so a model cannot pass a refusal case by *claiming* a source, and
  a pure calculation is not labelled *from your library* because the search happened to
  turn something up. Alternatives are written `computed|library_and_calculation`, for a
  case where the model may legitimately add what the library says.
- `expect_number` — a value with tolerance, looked for in the **calculator's log first**
  and the prose second. The bleach-drum case also declares `must_not_contain: ["343"]`,
  because a model once produced that figure by relabelling a correct result and
  multiplying again; it is the failure this whole design exists to catch.
- `min_sources`, `min_steps`, `source_from` — for planning and retrieval cases. Sources
  are the ones the answer cites, not everything retrieval returned.

A failed check records why: *"none of [bowline, loop] found"*, *"wanted
library_and_calculation, got computed"*, *"3 steps, wanted at least 4"*.

## Reading a run honestly

- A failure is a fact about the **system** — model, retrieval, prompt, index — not
  necessarily the model. `retrieve_pdf` failing on a machine without the Go Bag is a
  library problem.
- The `refuse` cases are the ones to watch when trying a new model. A model that scores
  higher on retrieval by answering from its own knowledge will fail them, and that is the
  worse trade.
- Cases with `expect_number` at zero tolerance are deterministic once the calculator is
  used; if they vary between runs, the model is doing arithmetic in prose.
- Times are wall-clock per case and include retrieval and reranking. Compare them only
  between runs on the same machine.

## Adding a case

Add an entry to `evals/benchmark.toml` with a unique `id`, a capability, a horizon, and
at least one check. Prefer checks on the basis, a number, or a source over long term
lists; a case that can only be judged by reading the prose is a case that will be judged
differently next month. The suite's own test asserts every case has a known capability and
horizon and a unique id.

## Retrieval alone

`python -m museion retrieval-eval --library <library>` asks only the retrieval half: for
each question in [`evals/retrieval.toml`](../evals/retrieval.toml) it runs the search (or,
with a reranker running, the search and the reranking) and checks the passages found. It
loads no chat model, so it takes a minute or two and is the one to run after every change
to ranking. The last case asks about the Bronze Age collapse, which the Go Bag does not
cover; finding nothing is the pass.

There are two kinds of case. The first nine name words a right answer needs (`expect`) and
pass when a passage shown contains one. The rest, written to find where keyword search
fails, name the pages that answer them (`pages = ["Where there is no Doctor:353-354"]`,
the page as the index counts it) or words only an answering passage holds (`contains`),
and pass only when a kept passage is one of those: naming the topic is not enough. Each has
a `kind` -- `paraphrase` (a person's words, not the book's), `vague`, `exact` (a drug or
knot by name, keyword search's strength, so a change that helps the others cannot quietly
lose it), `follow_up` (with the earlier `history`) and `refuse` (`find_nothing = true`).

For those cases the check also says where the answer was lost. "No answer among the 80
candidates" is a search problem: the reranker never saw it. "The answer was candidate 12 of
80" with the case failing is a reranking problem: it was found and then dropped. They are
fixed in different places, so the summary counts how often the answer was a candidate at
all.

`--rewrite` has the chat model write the searches first, as an answer does (it needs the
chat model running); without it the question alone is searched. `--kind paraphrase` runs
one kind. The cases and how each is scored are in `museion/retrieval_eval.py`; the command
is `museion/retrieval_cli.py`.
